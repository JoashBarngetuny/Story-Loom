from pathlib import Path
from flask import Flask, render_template, abort
from datetime import datetime

app = Flask(__name__)
STORIES_DIR = Path(__file__).parent / "stories"

def load_story(slug):
    path = STORIES_DIR / f"{slug}.txt"
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    title = lines[0]
    try:
        published = datetime.strptime(lines[1].strip(), "%Y-%m-%d")
        body_lines = lines[3:]          # title, date, blank line, then story
    except (ValueError, IndexError):
        published = datetime.fromtimestamp(path.stat().st_mtime)
        body_lines = lines[2:]          # old format still works
    text = "\n".join(body_lines)
    paragraphs = text.split("\n\n")
    minutes = max(1, round(len(text.split()) / 200))
    return {"slug": slug, "title": title, "paragraphs": paragraphs,
            "minutes": minutes, "published": published,
            "date": published.strftime("%B %d, %Y")}

def all_stories():
    stories = [load_story(p.stem) for p in STORIES_DIR.glob("*.txt")]
    return sorted(stories, key=lambda s: s["published"], reverse=True)

@app.route("/")
def home():
    return render_template("home.html", stories=all_stories())

@app.route("/story/<slug>")
def story(slug):
    s = load_story(slug)
    if s is None:
        abort(404)
    return render_template("story.html", story=s)

if __name__ == "__main__":
    app.run(debug=True)