import re
from datetime import datetime
from pathlib import Path
from flask import Flask, render_template, abort

app = Flask(__name__)
STORIES_DIR = Path(__file__).parent / "stories"

IMAGE = re.compile(r'^!\[(.*?)\]\((\S+?)(?:\s+"(.*?)")?\)$')
BREAK = re.compile(r"^([*\-_]\s*){3,}$")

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
        cover = (Path(__file__).parent / "static" / "images"
             / f"{slug}-cover-800.webp").exists()        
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
            "cover": (STORIES_DIR.parent / "static" / "images" / f"{slug}-cover-800.webp").exists()}

def all_stories():
    stories = [load_story(p.stem) for p in STORIES_DIR.glob("*.txt")]
    return sorted(stories, key=lambda s: s["published"], reverse=True)


@app.route("/")
def home():
    return render_template("home.html", stories=all_stories())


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


if __name__ == "__main__":
    app.run(debug=True)