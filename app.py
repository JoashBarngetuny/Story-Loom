import csv
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
import textwrap
import zipfile
import json
import smtplib
import ssl
import threading
from email.message import EmailMessage
from urllib import request as urlreq
import hmac
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from markupsafe import escape
from flask import (Flask, render_template, abort, request, redirect,
                   url_for, session, flash, Response, send_from_directory)

from storytools import (clean_story_text, clean_tags, docx_to_text, lang_code, save_cover,
                        split_chapter_heading, split_header)

app = Flask(__name__)
BASE = Path(__file__).parent
STORIES_DIR = BASE / "stories"

IMAGE = re.compile(r'^!\[(.*?)\]\((\S+?)(?:\s+"(.*?)")?\)$')
BREAK = re.compile(r"^([*\-_]\s*){3,}$")
VIDEOS_DIR = BASE / "videos"
SUBS_FILE = BASE / "data" / "subscribers.csv"
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
YT = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|embed/))([\w-]{11})")
DATA_DIR = BASE / "data"
VIDEO_FILES = BASE / "static" / "videos"
IMAGES_DIR = BASE / "static" / "images"
STORY_DIRS = [DATA_DIR / "stories", BASE / "stories"]  # server-made stories first, then ones from the code
MAX_MB = 50
POSTER_SIG = {".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".png": b"\x89PNG", ".webp": b"RIFF"}


def _secret_key():
    DATA_DIR.mkdir(exist_ok=True)
    f = DATA_DIR / "secret_key.txt"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()


app.config.update(SECRET_KEY=_secret_key(),
                  MAX_CONTENT_LENGTH=(MAX_MB + 5) * 1024 * 1024,
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=__name__ != "__main__")


def find_poster(slug):
    for ext in POSTER_SIG:
        if (IMAGES_DIR / f"{slug}-poster{ext}").exists():
            return f"{slug}-poster{ext}"
    return None


@app.context_processor
def inject_year():
    return {"year": datetime.now().year}


def make_blocks(text):
    blocks = []
    for chunk in text.split("\n\n"):
        chunk = chunk.strip()
        if not chunk:
            continue
        img = IMAGE.match(chunk)
        if img:
            blocks.append({"type": "img", "alt": img.group(1),
                           "name": Path(img.group(2)).stem,
                           "caption": img.group(3) or ""})
        elif BREAK.match(chunk):
            blocks.append({"type": "break"})
        else:
            blocks.append({"type": "p", "text": chunk})
    return blocks


def story_path(slug):
    for d in STORY_DIRS:
        p = d / f"{slug}.txt"
        if p.exists():
            return p
    return None


def story_slugs():
    slugs = []
    for d in STORY_DIRS:
        for p in d.glob("*.txt"):
            if p.stem not in slugs:
                slugs.append(p.stem)
    return slugs


def nairobi_today():
    try:
        return datetime.now(ZoneInfo("Africa/Nairobi")).date()
    except Exception:
        return datetime.now().date()


def load_story(slug):
    path = story_path(slug)
    if path is None:
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < 2:
        return None
    title = lines[0].strip()
    meta = {}
    try:
        published = datetime.strptime(lines[1].strip(), "%Y-%m-%d")
        meta, body_lines = split_header(lines[2:])
    except ValueError:
        published = datetime.fromtimestamp(path.stat().st_mtime)
        body_lines = lines[2:]
    tags = [t.strip() for t in meta.get("tags", "").split(",") if t.strip()]
    text = "\n".join(body_lines).strip()

    raw = []
    current = {"title": None, "lines": []}
    for line in text.splitlines():
        if line.startswith("## "):
            if current["title"] or current["lines"]:
                raw.append(current)
            current = {"title": line[3:].strip(), "lines": []}
        else:
            current["lines"].append(line)
    raw.append(current)

    today = nairobi_today()
    chapters, live_words = [], 0
    for c in raw:
        ctitle, when = split_chapter_heading(c["title"]) if c["title"] else (None, None)
        body = "\n".join(c["lines"]).strip()
        words = len(body.split())
        live = when is None or when <= today  # chapters with a future date stay hidden
        if live:
            live_words += words
        chapters.append({"title": ctitle, "blocks": make_blocks(body), "minutes": max(1, round(words / 200)),
                         "publish_at": when, "live": live})

    access = "members" if meta.get("access", "").lower() == "members" else "free"
    try:
        free_chapters = max(0, int(meta.get("free_chapters", "2")))
    except ValueError:
        free_chapters = 2
    open_part = chapters[:free_chapters] if access == "members" else chapters
    lang = meta.get("lang", "")
    return {"slug": slug, "tags": tags, "title": title, "published": published,
            "date": published.strftime("%B %d, %Y"),
            "category": meta.get("category", ""), "lang": lang, "lang_code": lang_code(lang),
            "access": access, "free_chapters": free_chapters, "tip": meta.get("tip", "").lower() != "off",
            "minutes": max(1, round(live_words / 200)),
            "chapters": chapters,
            "excerpt": next((b["text"] for c in open_part if c["live"] for b in c["blocks"] if b["type"] == "p"), ""),
            "text": " ".join(b["text"] for c in chapters if c["live"] for b in c["blocks"] if b["type"] == "p"),
            "cover": (BASE / "static" / "images" / f"{slug}-cover-800.webp").exists()}


def all_stories():
    stories = [load_story(slug) for slug in story_slugs()]
    return sorted([s for s in stories if s], key=lambda s: s["published"], reverse=True)


def load_video(slug):
    """videos/<slug>.txt: line 1 title, line 2 date (YYYY-MM-DD), line 3 link or file name, then description."""
    path = VIDEOS_DIR / f"{slug}.txt"
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < 3:
        return None
    title, link = lines[0].strip(), lines[2].strip()
    try:
        published = datetime.strptime(lines[1].strip(), "%Y-%m-%d")
    except ValueError:
        published = datetime.fromtimestamp(path.stat().st_mtime)
    v = {"slug": slug, "title": title, "published": published,
         "date": published.strftime("%B %d, %Y"),
         "desc": "\n".join(lines[3:]).strip(), "thumb": None,
         "poster": find_poster(slug)}
    m = YT.search(link)
    if m:
        v.update(kind="youtube", id=m.group(1), vertical="/shorts/" in link,
                 thumb=f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg")
    elif link.lower().endswith((".mp4", ".webm")):
        v.update(kind="file", file=link, vertical=False)
    else:
        return None
    return v


def all_videos():
    videos = [load_video(p.stem) for p in VIDEOS_DIR.glob("*.txt")]
    return sorted([v for v in videos if v], key=lambda v: v["published"], reverse=True)


@app.route("/")
def home():
    photo = (BASE / "static" / "images" / "simantoi.webp").exists()
    everything = all_stories()
    return render_template("home.html", stories=everything[:6], more_stories=len(everything) > 6,
                           videos=all_videos()[:3], has_photo=photo, meta=page_meta())


SITE_DESC = ("Honest stories about life, growth, culture and community, "
             "shared with warmth and authenticity.")


def site_root():
    return (settings().get("site_url") or request.url_root).rstrip("/")


def page_meta(title=None, description=None, image=None, kind="website"):
    """Details used for the page title, search results and link previews."""
    root = site_root()
    if not image:
        image = url_for("static", filename="share-default.png")
    if image.startswith("/"):
        image = root + image
    return {"title": title, "description": description or SITE_DESC, "image": image,
            "type": kind, "url": root + request.path}


def safe_url(url):
    """Only allow secure links typed into settings.json."""
    url = (url or "").strip()
    return url if url.startswith("https://") else ""


def blurb(text, limit=160):
    return textwrap.shorten(" ".join((text or "").split()), limit, placeholder="…")


def share_image(slug):
    for name in (f"{slug}-share.jpg", f"{slug}-cover-1400.webp"):
        if (IMAGES_DIR / name).exists():
            return url_for("static", filename="images/" + name)
    return None


@app.route("/privacy")
def privacy():
    return render_template("privacy.html", meta=page_meta("Privacy Policy", "How Real Talk With Simantoi looks after your email address and other personal information."))


@app.route("/terms")
def terms():
    return render_template("terms.html", meta=page_meta("Terms & Copyright", "Copyright and terms of use for Real Talk With Simantoi."))


@app.route("/contact")
def contact():
    return render_template("contact.html", meta=page_meta("Contact", "Get in touch with Real Talk With Simantoi."))


PER_PAGE = 12


@app.route("/stories")
def stories():
    q = request.args.get("q", "").strip()[:80]
    tag = request.args.get("tag", "").strip().lower()
    cat = request.args.get("cat", "").strip().lower()
    lang = request.args.get("lang", "").strip().lower()
    everything = all_stories()

    def names(values):
        found = {}
        for v in values:
            if v:
                found.setdefault(v.lower(), v)
        return sorted(found.items(), key=lambda kv: kv[1].lower())

    tag_names = names(t for st in everything for t in st["tags"])
    cat_names = names(st["category"] for st in everything)
    lang_names = names(st["lang"] for st in everything)
    items = everything
    if tag:
        items = [st for st in items if tag in [t.lower() for t in st["tags"]]]
    if cat:
        items = [st for st in items if st["category"].lower() == cat]
    if lang:
        items = [st for st in items if st["lang"].lower() == lang]
    if q:
        words = q.lower().split()
        items = [st for st in items
                 if all(w in " ".join([st["title"], " ".join(st["tags"]), st["text"]]).lower() for w in words)]
    pages = max(1, -(-len(items) // PER_PAGE))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    shown = items[(page - 1) * PER_PAGE: page * PER_PAGE]
    return render_template("stories.html", stories=shown, total=len(items), q=q, tag=tag, cat=cat, lang=lang,
                           tag_names=tag_names, cat_names=cat_names, lang_names=lang_names,
                           page=page, pages=pages,
                           meta=page_meta("Stories", "Browse and search every story on Real Talk With Simantoi."))


@app.route("/watch")
def watch():
    return render_template("watch.html", videos=all_videos(),
                           meta=page_meta("Watch", "Videos and clips from Simantoi."))


@app.route("/watch/<slug>")
def video(slug):
    v = load_video(slug)
    if v is None:
        abort(404)
    image = v["thumb"] or (url_for("static", filename="images/" + v["poster"]) if v["poster"] else None)
    return render_template("video.html", video=v,
                           meta=page_meta(v["title"], blurb(v["desc"]) or None, image, "video.other"))


PENDING_FILE = DATA_DIR / "pending.csv"
ATTEMPTS = {}
NEEDED = ("host", "user", "password", "from", "site_url", "turnstile_site_key", "turnstile_secret")


def settings_status():
    """Returns (settings, problem). A typo in settings.json switches sign-up, tips and the bot check off,
    so the problem is written to the server log and shown to the admin."""
    path = DATA_DIR / "settings.json"
    if not path.exists():
        return {}, ""
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise ValueError("the file must be one { ... } block")
        return cfg, ""
    except (OSError, ValueError) as e:
        print("PROBLEM in data/settings.json:", e)
        return {}, str(e)


def settings():
    return settings_status()[0]


@app.context_processor
def inject_turnstile():
    cfg, problem = settings_status()
    sponsor = {"name": cfg.get("sponsor_name", ""), "url": safe_url(cfg.get("sponsor_url", "")),
               "text": cfg.get("sponsor_text", "")}
    return {"turnstile_site_key": cfg.get("turnstile_site_key", ""),
            "contact_email": cfg.get("contact_email", ""),
            "legal_updated": "December 2026",
            "settings_problem": problem if is_admin() else "",
            "tip_url": safe_url(cfg.get("tip_url", "")),
            "tip_label": cfg.get("tip_label") or "Leave a tip",
            "membership_url": safe_url(cfg.get("membership_url", "")),
            "sponsor": sponsor if sponsor["name"] and sponsor["url"] else None}


def read_rows(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.reader(f) if len(r) >= 2]


def write_rows(path, rows):
    DATA_DIR.mkdir(exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


def client_ip():
    """The visitor's real address. Behind the hosting proxy, request.remote_addr is the proxy itself,
    so use the last entry of X-Forwarded-For (the one the proxy added; earlier entries can be faked)."""
    parts = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
    return parts[-1] if parts else (request.remote_addr or "?")


def too_many(ip):
    now = time.time()
    hits = [t for t in ATTEMPTS.get(ip, []) if now - t < 3600] + [now]
    ATTEMPTS[ip] = hits
    return len(hits) > 5


def human_ok(token, ip):
    secret = settings().get("turnstile_secret", "")
    if not secret or not token:
        return False
    body = json.dumps({"secret": secret, "response": token, "remoteip": ip}).encode()
    req = urlreq.Request("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                         data=body, headers={"Content-Type": "application/json"})
    try:
        with urlreq.urlopen(req, timeout=8) as r:
            return json.load(r).get("success") is True
    except Exception as e:
        print("Turnstile check failed:", e)
        return False


def send_confirmation(email, token):
    s = settings()
    link = f"{s['site_url'].rstrip('/')}/confirm/{token}"
    msg = EmailMessage()
    msg["Subject"] = "Please confirm your subscription"
    msg["From"] = s["from"]
    msg["To"] = email
    msg.set_content(
        "Hello,\n\nSomeone (hopefully you) asked to subscribe this address to "
        "Real Talk With Simantoi.\n"
        f"Please confirm by opening this link:\n\n{link}\n\n"
        "If this wasn't you, just ignore this email and you won't be added.\n")
    try:
        ctx = ssl.create_default_context()
        port = int(s.get("port", 587))
        if port == 465:
            srv = smtplib.SMTP_SSL(s["host"], port, context=ctx, timeout=20)
        else:
            srv = smtplib.SMTP(s["host"], port, timeout=20)
            srv.starttls(context=ctx)
        with srv:
            srv.login(s["user"], s["password"])
            srv.send_message(msg)
    except Exception as e:
        print("Could not send confirmation email:", e)


@app.post("/subscribe")
def subscribe():
    def back(code):
        return redirect(url_for("home", sub=code) + "#contact")

    s = settings()
    if not all(s.get(k) for k in NEEDED):
        return back("off")
    if request.form.get("website"):  # hidden trap field: real people leave it empty
        return back("check")
    ip = client_ip()
    if too_many(ip):
        return back("wait")
    if not human_ok(request.form.get("cf-turnstile-response", ""), ip):
        return back("bot")
    email = request.form.get("email", "").strip().lower()
    if not EMAIL.match(email) or len(email) > 120:
        return back("bad")
    if any(r[1] == email for r in read_rows(SUBS_FILE)):
        return back("check")  # same answer either way, so nobody can probe who is subscribed
    now = time.time()
    pending = [r for r in read_rows(PENDING_FILE) if now - float(r[0]) < 48 * 3600]
    if not any(r[1] == email and now - float(r[0]) < 600 for r in pending):
        token = secrets.token_urlsafe(24)
        pending.append([str(now), email, token])
        threading.Thread(target=send_confirmation, args=(email, token), daemon=True).start()
    write_rows(PENDING_FILE, pending)
    return back("check")


@app.route("/confirm/<token>", methods=["GET", "POST"])
def confirm(token):
    now = time.time()
    pending = read_rows(PENDING_FILE)
    match = next((r for r in pending if len(r) >= 3 and same(r[2], token)
                  and now - float(r[0]) < 48 * 3600), None)
    if match is None:
        return render_template("message.html", heading="Link expired",
                               text="This confirmation link isn’t valid any more. "
                                    "Please subscribe again from the bottom of the site."), 400
    if request.method == "GET":  # a button, so email scanners can't confirm by accident
        return render_template("message.html", heading="One last step",
                               text="Press the button to confirm your subscription.", token=token)
    email = match[1]
    if not any(r[1] == email for r in read_rows(SUBS_FILE)):
        with SUBS_FILE.open("a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([datetime.now().isoformat(timespec="seconds"), email])
        threading.Thread(target=send_welcome, args=(email,), daemon=True).start()
    write_rows(PENDING_FILE, [r for r in pending if r is not match])
    return render_template("message.html", heading="You’re subscribed",
                           text="Thank you for subscribing to Real Talk With Simantoi.")


def is_member():
    """Becomes real when paid membership and member login are built. For now nobody is a member."""
    return False


def chapter_state(s, n, public=False):
    """'open', 'soon' (scheduled for later) or 'members' (locked) for chapter number n."""
    ch = s["chapters"][n - 1]
    if is_admin() and not public:
        return "open"  # the admin can preview everything
    if not ch["live"]:
        return "soon"
    gate = s["access"] == "members" and bool(settings().get("membership_open"))
    if gate and n > s["free_chapters"] and not (is_member() and not public):
        return "members"
    return "open"


@app.route("/story/<slug>")
@app.route("/story/<slug>/<int:n>")
def story(slug, n=1):
    s = load_story(slug)
    if s is None:
        abort(404)
    total = len(s["chapters"])
    if n < 1 or n > total:
        abort(404)
    chapter = s["chapters"][n - 1]
    state = chapter_state(s, n)
    toc = [{"n": i, "title": c["title"] or f"Part {i}", "state": chapter_state(s, i), "publish_at": c["publish_at"]}
           for i, c in enumerate(s["chapters"], 1)]
    title = s["title"] + (": " + chapter["title"] if n > 1 and chapter["title"] else "")
    common = dict(story=s, chapter=chapter, n=n, total=total, toc=toc, page_lang=s["lang_code"])
    if state != "open":
        return render_template("locked.html", state=state, **common,
                               meta=page_meta(title, None, share_image(slug), "article"))
    first = next((b["text"] for b in chapter["blocks"] if b["type"] == "p"), "")
    nxt = s["chapters"][n] if n < total else None
    return render_template("story.html", **common, nxt=nxt,
                           nxt_state=chapter_state(s, n + 1) if nxt else None,
                           preview=is_admin() and not chapter["live"],
                           meta=page_meta(title, blurb(first) or None, share_image(slug), "article"))


# ---------- Writers' interest form and sponsor page ----------

WRITERS_FILE = DATA_DIR / "writers.csv"
GENRES = ["Modern African fiction", "Poetry", "Spoken word", "Cultural essays",
          "Local-language works", "English-language works"]


def cell(value):
    """Keep spreadsheet programs from running text that starts with = + - or @."""
    value = " ".join(str(value).split())
    return "'" + value if value[:1] in "=+-@" else value


def _smtp_send(msg):
    s = settings()
    ctx = ssl.create_default_context()
    port = int(s.get("port", 587))
    if port == 465:
        srv = smtplib.SMTP_SSL(s["host"], port, context=ctx, timeout=20)
    else:
        srv = smtplib.SMTP(s["host"], port, timeout=20)
        srv.starttls(context=ctx)
    with srv:
        srv.login(s["user"], s["password"])
        srv.send_message(msg)


def notify_owner(subject, body):
    s = settings()
    to = s.get("contact_email") or s.get("user")
    if not to or not all(s.get(k) for k in ("host", "user", "password", "from")):
        return
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, s["from"], to
    msg.set_content(body)
    try:
        _smtp_send(msg)
    except Exception as e:
        print("Could not send the notification email:", e)


@app.route("/write-with-us", methods=["GET", "POST"])
def write_with_us():
    s = settings()
    ready = bool(s.get("turnstile_site_key") and s.get("turnstile_secret"))
    form = {"name": "", "email": "", "langs": "", "sample": "", "message": "", "genres": []}
    error = None
    if request.method == "POST":
        form = {"name": " ".join(request.form.get("name", "").split())[:80],
                "email": request.form.get("email", "").strip().lower()[:120],
                "langs": " ".join(request.form.get("langs", "").split())[:120],
                "sample": request.form.get("sample", "").strip()[:300],
                "message": request.form.get("message", "").strip()[:1500],
                "genres": [g for g in request.form.getlist("genres") if g in GENRES]}
        ip = client_ip()
        if not ready:
            error = "This form isn’t available right now. Please email us instead."
        elif request.form.get("website"):  # hidden trap field
            return redirect(url_for("write_with_us", sent=1))
        elif too_many(ip):
            error = "Too many attempts. Please try again later."
        elif not human_ok(request.form.get("cf-turnstile-response", ""), ip):
            error = "We couldn’t verify that you’re human. Please try again."
        elif not form["name"] or not EMAIL.match(form["email"]) or not request.form.get("consent"):
            error = "Please add your name, a valid email address, and tick the box to agree."
        elif form["sample"] and not form["sample"].startswith(("http://", "https://")):
            error = "A sample link should start with http:// or https://"
        else:
            write_header = not WRITERS_FILE.exists()
            DATA_DIR.mkdir(exist_ok=True)
            with WRITERS_FILE.open("a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if write_header:
                    w.writerow(["time", "name", "email", "writes", "languages", "sample", "message"])
                w.writerow([datetime.now().isoformat(timespec="seconds"), cell(form["name"]), cell(form["email"]),
                            cell(", ".join(form["genres"])), cell(form["langs"]), cell(form["sample"]),
                            cell(form["message"])])
            threading.Thread(target=notify_owner, daemon=True, args=(
                "New writer interest: " + form["name"],
                f"Name: {form['name']}\nEmail: {form['email']}\nWrites: {', '.join(form['genres'])}\n"
                f"Languages: {form['langs']}\nSample: {form['sample']}\n\n{form['message']}\n")).start()
            return redirect(url_for("write_with_us", sent=1))
    return render_template("write_with_us.html", genres=GENRES, form=form, error=error,
                           sent=bool(request.args.get("sent")),
                           meta=page_meta("Write with us", "African writers: tell us what you write and be part of a growing home for African voices."))


@app.route("/partner")
def partner():
    return render_template("partner.html",
                           meta=page_meta("Partner with us", "Sponsor stories, series and videos on Real Talk With Simantoi."))


# ---------- Admin: password-protected video upload ----------

def admin_password():
    f = DATA_DIR / "admin_password.txt"
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


def is_admin():
    return session.get("admin") is True


def same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


def check_csrf():
    if not same(request.form.get("csrf", ""), session.get("csrf", "")):
        abort(400)


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "video"


def looks_like_video(head, ext):
    if ext == ".mp4":
        return head[4:8] == b"ftyp"
    if ext == ".webm":
        return head[:4] == b"\x1a\x45\xdf\xa3"
    return False


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    pw = admin_password()
    if request.method == "POST" and pw:
        check_csrf()
        time.sleep(1)  # slows down password guessing
        if same(request.form.get("password", ""), pw):
            session["admin"] = True
            return redirect(url_for("admin"))
        flash("That password isn’t right.")
    return render_template("admin_login.html", configured=bool(pw))


@app.post("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/admin/videos")
def admin_videos():
    if not is_admin():
        return redirect(url_for("admin_login"))
    return render_template("admin.html", videos=all_videos(), max_mb=MAX_MB,
                           today=datetime.now().strftime("%Y-%m-%d"))


@app.post("/admin/upload")
def admin_upload():
    if not is_admin():
        abort(403)
    check_csrf()
    title = " ".join(request.form.get("title", "").split())[:120]
    desc = request.form.get("desc", "").strip()
    link = request.form.get("link", "").strip()
    date = request.form.get("date", "").strip()
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        date = datetime.now().strftime("%Y-%m-%d")
    if not title:
        flash("Please give the video a title.")
        return redirect(url_for("admin_videos"))

    slug = slugify(title)
    while (VIDEOS_DIR / f"{slug}.txt").exists():
        slug += "-" + secrets.token_hex(2)

    video = request.files.get("video")
    if video and video.filename:
        ext = Path(video.filename).suffix.lower()
        head = video.stream.read(12)
        video.stream.seek(0)
        if ext not in (".mp4", ".webm") or not looks_like_video(head, ext):
            flash("Please choose an .mp4 or .webm video file.")
            return redirect(url_for("admin_videos"))
        VIDEO_FILES.mkdir(parents=True, exist_ok=True)
        video.save(VIDEO_FILES / f"{slug}{ext}")
        link = f"{slug}{ext}"
        poster = request.files.get("poster")
        if poster and poster.filename:
            pext = Path(poster.filename).suffix.lower()
            sig = POSTER_SIG.get(pext)
            if sig and poster.stream.read(4).startswith(sig):
                poster.stream.seek(0)
                IMAGES_DIR.mkdir(parents=True, exist_ok=True)
                poster.save(IMAGES_DIR / f"{slug}-poster{pext}")
    elif not YT.search(link):
        flash("Paste a YouTube link or choose a video file.")
        return redirect(url_for("admin_videos"))

    VIDEOS_DIR.mkdir(exist_ok=True)
    (VIDEOS_DIR / f"{slug}.txt").write_text(f"{title}\n{date}\n{link}\n\n{desc}\n", encoding="utf-8")
    flash("Published! It’s live on the site now.")
    return redirect(url_for("admin_videos"))


@app.post("/admin/delete/<slug>")
def admin_delete(slug):
    if not is_admin():
        abort(403)
    check_csrf()
    v = load_video(slug)
    if v:
        (VIDEOS_DIR / f"{slug}.txt").unlink(missing_ok=True)
        if v["kind"] == "file":
            (VIDEO_FILES / Path(v["file"]).name).unlink(missing_ok=True)
        if v["poster"]:
            (IMAGES_DIR / v["poster"]).unlink(missing_ok=True)
        flash("Video deleted.")
    return redirect(url_for("admin_videos"))


# ---------- Newsletter, sent from the site ----------

NEWS_DIR = DATA_DIR / "newsletters"
NEWS_LOCK = DATA_DIR / "newsletter.lock"
SEND_LOG = DATA_DIR / "newsletter-sends.log"  # one timestamp per email sent, never the address
NEWS_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


def mail_ready():
    cfg = settings()
    return all(cfg.get(k) for k in ("host", "user", "password", "from", "site_url"))


def open_smtp():
    cfg = settings()
    ctx = ssl.create_default_context()
    port = int(cfg.get("port", 587))
    if port == 465:
        srv = smtplib.SMTP_SSL(cfg["host"], port, context=ctx, timeout=30)
    else:
        srv = smtplib.SMTP(cfg["host"], port, timeout=30)
        srv.starttls(context=ctx)
    srv.login(cfg["user"], cfg["password"])
    return srv


def daily_limit():
    try:
        return max(1, int(settings().get("newsletter_daily_limit") or 150))
    except (TypeError, ValueError):
        return 150


def sent_today():
    if not SEND_LOG.exists():
        return 0
    today = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for line in SEND_LOG.read_text(encoding="utf-8").splitlines() if line.startswith(today))


def log_send():
    with SEND_LOG.open("a", encoding="utf-8") as f:
        f.write(datetime.now().isoformat(timespec="seconds") + "\n")


def build_message(subject, body, email, unsub):
    """One personal email, with a plain version, a simple designed version and a one-click unsubscribe."""
    cfg = settings()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body.strip()) if p.strip()]
    footer = "You’re receiving this because you subscribed to Real Talk With Simantoi."
    text = "\n\n".join(paragraphs) + f"\n\n--\n{footer}\nUnsubscribe: {unsub}\n"

    def linked(t):
        return re.sub(r"(https?://[^\s<]+)", r'<a href="\1" style="color:#7a1235">\1</a>', str(escape(t)))

    html_paras = "".join('<p style="margin:0 0 1em">' + linked(p).replace("\n", "<br>") + "</p>" for p in paragraphs)
    html = ('<div style="max-width:560px;margin:0 auto;padding:16px;font-family:Georgia,serif;'
            'font-size:17px;line-height:1.6;color:#2a1424">' + html_paras +
            '<hr style="border:0;border-top:1px solid #e8dfe3;margin:1.5em 0">'
            f'<p style="font-size:13px;color:#6f5a66">{footer} '
            f'<a href="{escape(unsub)}" style="color:#6f5a66">Unsubscribe</a></p></div>')
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())
    msg["From"], msg["To"] = cfg["from"], email
    if cfg.get("contact_email"):
        msg["Reply-To"] = cfg["contact_email"]
    msg["List-Unsubscribe"] = f"<{unsub}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    return msg


def take_lock():
    try:
        if NEWS_LOCK.exists() and time.time() - NEWS_LOCK.stat().st_mtime > 3600:
            NEWS_LOCK.unlink()  # a send that stopped unexpectedly an hour ago
        NEWS_LOCK.open("x").close()
        return True
    except FileExistsError:
        return False


def run_newsletter(nid):
    """Background job. Safe to run again: it skips anyone already emailed and obeys the daily limit."""
    try:
        rec = json.loads((NEWS_DIR / f"{nid}.json").read_text(encoding="utf-8"))
        sent_path = NEWS_DIR / f"{nid}.sent"
        done = set(sent_path.read_text(encoding="utf-8").split()) if sent_path.exists() else set()
        current = {r[1] for r in read_rows(SUBS_FILE)}
        limit = daily_limit()
        srv = open_smtp()
        try:
            for email in rec["recipients"]:
                if email in done:
                    continue
                if sent_today() >= limit:
                    print("Newsletter paused: the daily limit was reached. Continue tomorrow.")
                    break
                if email in current:  # people who unsubscribed meanwhile are skipped
                    try:
                        srv.send_message(build_message(rec["subject"], rec["body"], email, unsub_url(email)))
                    except smtplib.SMTPServerDisconnected:
                        srv = open_smtp()
                        srv.send_message(build_message(rec["subject"], rec["body"], email, unsub_url(email)))
                    except smtplib.SMTPRecipientsRefused:
                        print("Newsletter: an address was refused and skipped.")
                    except Exception as e:
                        print("Newsletter: could not send one email, will retry on Continue:", e)
                        continue
                    log_send()
                    time.sleep(1.2)
                with sent_path.open("a", encoding="utf-8") as f:
                    f.write(email + "\n")
        finally:
            try:
                srv.quit()
            except Exception:
                pass
    except Exception as e:
        print("Newsletter job failed:", e)
    finally:
        NEWS_LOCK.unlink(missing_ok=True)


def newsletter_history():
    out = []
    for f in sorted(NEWS_DIR.glob("*.json"), reverse=True) if NEWS_DIR.exists() else []:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        sp = NEWS_DIR / f"{rec['id']}.sent"
        done = len(sp.read_text(encoding="utf-8").split()) if sp.exists() else 0
        out.append({"id": rec["id"], "subject": rec["subject"], "created": rec["created"][:16].replace("T", " "),
                    "total": len(rec["recipients"]), "done": done})
    return out[:15]


def send_welcome(email):
    """Short welcome email after someone confirms. Change the wording with a welcome_text line in settings.json."""
    cfg = settings()
    if not mail_ready():
        return
    root = cfg["site_url"].rstrip("/")
    text = cfg.get("welcome_text") or (
        "Welcome, and thank you for subscribing to Real Talk With Simantoi.\n\n"
        "Here you’ll find honest stories about life, growth, culture and community, shared with warmth. "
        "New stories and chapters will reach your inbox as they are published.\n\n"
        f"If you’d like to start reading now, visit {root}/stories\n\n"
        "With thanks,\nReal Talk With Simantoi")
    try:
        srv = open_smtp()
        srv.send_message(build_message("Welcome to Real Talk With Simantoi", text, email, unsub_url(email)))
        srv.quit()
        log_send()
    except Exception as e:
        print("Could not send the welcome email:", e)


@app.route("/admin/newsletter", methods=["GET", "POST"])
def admin_newsletter():
    if not is_admin():
        return redirect(url_for("admin_login"))
    subject, body, error = "", "", None
    if request.method == "POST":
        check_csrf()
        action = request.form.get("action", "")
        subject = " ".join(request.form.get("subject", "").split())[:150]
        body = request.form.get("body", "").strip()[:20000]
        cfg = settings()
        if not mail_ready():
            error = "The email settings in settings.json are incomplete, so nothing can be sent."
        elif action in ("test", "send") and (not subject or not body):
            error = "Please add a subject and some text."
        elif action == "test":
            me = cfg.get("contact_email") or cfg.get("user")
            try:
                srv = open_smtp()
                srv.send_message(build_message("[Test] " + subject, body, me, unsub_url(me)))
                srv.quit()
                log_send()
                flash(f"A test email was sent to {me}. Check your inbox (and spam) before sending to everyone.")
                return redirect(url_for("admin_newsletter"))
            except Exception as e:
                error = f"The test email could not be sent: {e}"
        elif action in ("send",) or action.startswith("resume:"):
            if action.startswith("resume:"):
                nid = action.split(":", 1)[1]
                if not NEWS_ID.match(nid) or not (NEWS_DIR / f"{nid}.json").exists():
                    abort(400)
            else:
                recipients = [r[1] for r in read_rows(SUBS_FILE)]
                if not recipients:
                    error = "There are no confirmed subscribers yet."
            if not error:
                if not take_lock():
                    error = "A newsletter is already being sent. Please wait a few minutes."
                else:
                    if action == "send":
                        NEWS_DIR.mkdir(parents=True, exist_ok=True)
                        nid = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
                        (NEWS_DIR / f"{nid}.json").write_text(json.dumps(
                            {"id": nid, "subject": subject, "body": body,
                             "created": datetime.now().isoformat(timespec="seconds"),
                             "recipients": recipients}), encoding="utf-8")
                    threading.Thread(target=run_newsletter, args=(nid,), daemon=True).start()
                    flash("Sending has started. It takes about a second per subscriber. Refresh this page to see progress.")
                    return redirect(url_for("admin_newsletter"))
    return render_template("admin_newsletter.html", subject=subject, body=body, error=error,
                           subs=len(read_rows(SUBS_FILE)), limit=daily_limit(), today=sent_today(),
                           history=newsletter_history(), busy=NEWS_LOCK.exists(), ready=mail_ready())


BACKUP_DIR = BASE.parent / "backups"


def last_backup():
    files = sorted(BACKUP_DIR.glob("full-*.zip"), key=lambda p: p.stat().st_mtime) if BACKUP_DIR.exists() else []
    if not files:
        return None
    st = files[-1].stat()
    return {"when": datetime.fromtimestamp(st.st_mtime).strftime("%d %B %Y, %H:%M"),
            "mb": round(st.st_size / 1e6, 1), "stale": (time.time() - st.st_mtime) > 2 * 86400}


def unsub_token(email):
    key = app.config["SECRET_KEY"].encode()
    return hmac.new(key, b"unsubscribe:" + email.lower().encode(), "sha256").hexdigest()[:32]


def unsub_url(email):
    """Full unsubscribe link for one subscriber. Use it in every email sent to the list."""
    root = (settings().get("site_url") or "").rstrip("/")
    return root + "/unsubscribe?" + urlencode({"e": email, "t": unsub_token(email)})


@app.route("/unsubscribe", methods=["GET", "POST"])
def unsubscribe():
    email = (request.values.get("e") or "").strip().lower()
    token = request.values.get("t") or ""
    if not EMAIL.match(email) or not same(token, unsub_token(email)):
        return render_template("message.html", heading="Link not valid",
                               text="This unsubscribe link isn’t valid. Please email us and we’ll remove you by hand."), 400
    if request.method == "GET":  # a button, so email scanners can't unsubscribe anyone by accident
        return render_template("message.html", heading="Unsubscribe",
                               text=f"Press the button to stop emails to {email}.",
                               unsub=(email, token), button="Unsubscribe")
    rows = read_rows(SUBS_FILE)
    keep = [r for r in rows if r[1] != email]
    if len(keep) != len(rows):
        write_rows(SUBS_FILE, keep)
        with (DATA_DIR / "unsubscribed.log").open("a", encoding="utf-8") as f:
            f.write(datetime.now().isoformat(timespec="seconds") + "\n")  # date only, never the address
    return render_template("message.html", heading="You’re unsubscribed",
                           text="You won’t receive any more emails from us. We’re sorry to see you go, and you’re always welcome back.")


@app.route("/admin")
def admin():
    if not is_admin():
        return redirect(url_for("admin_login"))
    stories = sorted(all_stories(), key=lambda s: s["published"], reverse=True)
    mine = {p.stem for p in (DATA_DIR / "stories").glob("*.txt")}
    return render_template("admin_stories.html", stories=stories, editable=mine, backup=last_backup())


CATEGORIES = ["Fiction", "Novel", "Poetry", "Essay", "Spoken word"]
LANGUAGES = ["English", "Kiswahili", "Kikuyu", "Luo", "Kalenjin", "Luhya", "Yoruba", "Igbo", "Hausa",
             "Zulu", "Xhosa", "Amharic", "Arabic", "French", "Portuguese"]


def story_header(f):
    rows = []
    if f["tags"]:
        rows.append("tags: " + f["tags"])
    if f["category"]:
        rows.append("category: " + f["category"])
    if f["lang"]:
        rows.append("lang: " + f["lang"])
    if f["access"] == "members":
        rows += ["access: members", f"free_chapters: {f['free_chapters']}"]
    if not f["tip"]:
        rows.append("tip: off")
    return "".join(r + "\n" for r in rows)


@app.route("/admin/story", methods=["GET", "POST"])
@app.route("/admin/story/<slug>", methods=["GET", "POST"])
def admin_story(slug=None):
    if not is_admin():
        return redirect(url_for("admin_login"))
    folder = DATA_DIR / "stories"
    form = {"title": "", "date": datetime.now().strftime("%Y-%m-%d"), "tags": "", "category": "", "lang": "",
            "access": "free", "free_chapters": "2", "tip": True, "text": ""}
    if slug:
        path = folder / f"{slug}.txt"
        if not path.exists():
            abort(404)
        lines = path.read_text(encoding="utf-8").splitlines() + ["", ""]
        meta, body = split_header(lines[2:])
        form.update(title=lines[0], date=lines[1], tags=meta.get("tags", ""), category=meta.get("category", ""),
                    lang=meta.get("lang", ""),
                    access="members" if meta.get("access", "").lower() == "members" else "free",
                    free_chapters=meta.get("free_chapters", "2"), tip=meta.get("tip", "").lower() != "off",
                    text="\n".join(body).strip())
    error = None
    if request.method == "POST":
        check_csrf()
        title = " ".join(request.form.get("title", "").split())[:150]
        date = request.form.get("date", "").strip()
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            date = datetime.now().strftime("%Y-%m-%d")
        category = request.form.get("category", "").strip()
        try:
            free_chapters = max(0, min(999, int(request.form.get("free_chapters", "2"))))
        except ValueError:
            free_chapters = 2
        text = request.form.get("text", "")
        form.update(title=title, date=date, text=text,
                    tags=", ".join(clean_tags(request.form.get("tags", ""))),
                    category=category if category in CATEGORIES else "",
                    lang=" ".join(request.form.get("lang", "").split())[:40],
                    access="members" if request.form.get("access") == "members" else "free",
                    free_chapters=free_chapters, tip=request.form.get("tip") == "on")
        try:
            doc = request.files.get("docx")
            if doc and doc.filename:
                if not doc.filename.lower().endswith(".docx"):
                    raise ValueError("Please choose a Word file ending in .docx.")
                try:
                    doc_title, text = docx_to_text(doc.stream)
                except (zipfile.BadZipFile, KeyError):
                    raise ValueError("That doesn’t look like a Word .docx file.")
                title = title or doc_title[:150]
            text = clean_story_text(text)
            form.update(title=title, text=text)
            if not title or not text:
                raise ValueError("A story needs a title and some text.")
            new_slug = slug or slugify(title)
            while not slug and story_path(new_slug):
                new_slug += "-" + secrets.token_hex(2)
            cover = request.files.get("cover")
            if cover and cover.filename:
                try:
                    save_cover(cover, new_slug, IMAGES_DIR)
                except ImportError:
                    raise ValueError("The picture tools aren’t installed on the server yet.")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{new_slug}.txt").write_text(
                f"{title}\n{date}\n{story_header(form)}\n{text}\n", encoding="utf-8")
            flash("Saved! The story is live on the site.")
            return redirect(url_for("admin"))
        except ValueError as e:
            error = str(e)
    return render_template("admin_story.html", form=form, slug=slug, error=error,
                           categories=CATEGORIES, languages=LANGUAGES)


@app.post("/admin/story/<slug>/delete")
def admin_story_delete(slug):
    if not is_admin():
        abort(403)
    check_csrf()
    path = DATA_DIR / "stories" / f"{slug}.txt"
    if path.exists():
        path.unlink()
        for width in (800, 1400):
            (IMAGES_DIR / f"{slug}-cover-{width}.webp").unlink(missing_ok=True)
        (IMAGES_DIR / f"{slug}-share.jpg").unlink(missing_ok=True)
        flash("Story deleted.")
    return redirect(url_for("admin"))


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(BASE / "static", "favicon.ico")


@app.route("/robots.txt")
def robots():
    body = f"User-agent: *\nDisallow: /admin\nDisallow: /confirm/\nSitemap: {site_root()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    root = site_root()
    urls = [(root + url_for(e), None) for e in ("home", "stories", "watch", "write_with_us", "partner", "privacy", "terms", "contact")]
    for s in all_stories():
        day = s["published"].strftime("%Y-%m-%d")
        for n in range(1, len(s["chapters"]) + 1):
            if chapter_state(s, n, public=True) != "open":
                continue
            path = url_for("story", slug=s["slug"], n=n) if n > 1 else url_for("story", slug=s["slug"])
            urls.append((root + path, day))
    for v in all_videos():
        urls.append((root + url_for("video", slug=v["slug"]), v["published"].strftime("%Y-%m-%d")))
    rows = "".join("<url><loc>%s</loc>%s</url>" % (escape(u), "<lastmod>%s</lastmod>" % d if d else "") for u, d in urls)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + rows + "</urlset>")
    return Response(xml, mimetype="application/xml")


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


@app.errorhandler(413)
def too_big(e):
    if not is_admin():
        return "That upload is too large.", 413
    flash(f"That file is over {MAX_MB} MB. For longer videos, upload to YouTube and paste the link instead.")
    return redirect(request.referrer or url_for("admin"))


if __name__ == "__main__":
    app.run(debug=True)