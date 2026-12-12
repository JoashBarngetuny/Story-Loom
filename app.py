import csv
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
from flask import (Flask, render_template, abort, request, redirect,
                   url_for, session, flash)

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


def load_story(slug):
    path = STORIES_DIR / f"{slug}.txt"
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    title = lines[0].strip()
    try:
        published = datetime.strptime(lines[1].strip(), "%Y-%m-%d")
        body_lines = lines[3:]
    except (ValueError, IndexError):
        published = datetime.fromtimestamp(path.stat().st_mtime)
        body_lines = lines[2:]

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

    chapters = []
    total_words = 0
    for c in raw:
        body = "\n".join(c["lines"]).strip()
        words = len(body.split())
        total_words += words
        chapters.append({"title": c["title"],
                         "blocks": make_blocks(body),
                         "minutes": max(1, round(words / 200))})

    return {"slug": slug, "title": title, "published": published,
            "date": published.strftime("%B %d, %Y"),
            "minutes": max(1, round(total_words / 200)),
            "chapters": chapters,
            "cover": (BASE / "static" / "images" / f"{slug}-cover-800.webp").exists()}


def all_stories():
    stories = [load_story(p.stem) for p in STORIES_DIR.glob("*.txt")]
    return sorted(stories, key=lambda s: s["published"], reverse=True)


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
    return render_template("home.html", stories=all_stories(),
                           videos=all_videos()[:3], has_photo=photo)


@app.route("/watch")
def watch():
    return render_template("watch.html", videos=all_videos())


@app.route("/watch/<slug>")
def video(slug):
    v = load_video(slug)
    if v is None:
        abort(404)
    return render_template("video.html", video=v)


PENDING_FILE = DATA_DIR / "pending.csv"
ATTEMPTS = {}
NEEDED = ("host", "user", "password", "from", "site_url", "turnstile_site_key", "turnstile_secret")


def settings():
    try:
        return json.loads((DATA_DIR / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@app.context_processor
def inject_turnstile():
    return {"turnstile_site_key": settings().get("turnstile_site_key", "")}


def read_rows(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.reader(f) if len(r) >= 2]


def write_rows(path, rows):
    DATA_DIR.mkdir(exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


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
    ip = request.headers.get("CF-Connecting-IP") or request.remote_addr or "?"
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
    write_rows(PENDING_FILE, [r for r in pending if r is not match])
    return render_template("message.html", heading="You’re subscribed",
                           text="Thank you for subscribing to Real Talk With Simantoi.")


@app.route("/story/<slug>")
@app.route("/story/<slug>/<int:n>")
def story(slug, n=1):
    s = load_story(slug)
    if s is None:
        abort(404)
    total = len(s["chapters"])
    if n < 1 or n > total:
        abort(404)
    return render_template("story.html", story=s,
                           chapter=s["chapters"][n - 1], n=n, total=total)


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


@app.route("/admin")
def admin():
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
        return redirect(url_for("admin"))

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
            return redirect(url_for("admin"))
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
        return redirect(url_for("admin"))

    VIDEOS_DIR.mkdir(exist_ok=True)
    (VIDEOS_DIR / f"{slug}.txt").write_text(f"{title}\n{date}\n{link}\n\n{desc}\n", encoding="utf-8")
    flash("Published! It’s live on the site now.")
    return redirect(url_for("admin"))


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
    return redirect(url_for("admin"))


@app.errorhandler(413)
def too_big(e):
    if not is_admin():
        return "That upload is too large.", 413
    flash(f"That file is over {MAX_MB} MB. For longer videos, upload to YouTube and paste the link instead.")
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(debug=True)