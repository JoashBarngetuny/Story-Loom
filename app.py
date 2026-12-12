import csv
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


@app.post("/subscribe")
def subscribe():
    if request.form.get("website"):  # hidden trap field: real people leave it empty
        return redirect(url_for("home"))
    email = request.form.get("email", "").strip().lower()
    if not EMAIL.match(email) or len(email) > 120:
        return redirect(url_for("home", sub="bad") + "#contact")
    SUBS_FILE.parent.mkdir(exist_ok=True)
    known = set()
    if SUBS_FILE.exists():
        with SUBS_FILE.open(newline="", encoding="utf-8") as f:
            known = {row[1] for row in csv.reader(f) if len(row) > 1}
    if email in known:
        return redirect(url_for("home", sub="dup") + "#contact")
    with SUBS_FILE.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([datetime.now().isoformat(timespec="seconds"), email])
    return redirect(url_for("home", sub="ok") + "#contact")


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