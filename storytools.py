"""Helpers that turn pasted text, Word files and pictures into site content."""
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
IMAGE_SIG = {".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".png": b"\x89PNG", ".webp": b"RIFF"}


def clean_story_text(text):
    """Tidy pasted text so every paragraph is separated by one blank line."""
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    if "\n\n" not in text:  # pasted from a place that uses single line breaks
        text = text.replace("\n", "\n\n")
    return re.sub(r"\n{3,}", "\n\n", text)


def docx_to_text(stream):
    """Read a .docx file. Returns (title, text); headings become '## ' chapter lines."""
    with zipfile.ZipFile(stream) as z:
        if z.getinfo("word/document.xml").file_size > 20_000_000:
            raise ValueError("That Word file is too large to read.")
        root = ET.fromstring(z.read("word/document.xml"))
    title, parts = "", []
    for p in root.iter(W + "p"):
        text = "".join(t.text or "" for t in p.iter(W + "t")).strip()
        if not text:
            continue
        st = p.find(f"{W}pPr/{W}pStyle")
        style = (st.get(W + "val") or "").lower() if st is not None else ""
        if style == "title" and not title:
            title = text
        elif style.startswith("heading"):
            parts.append("## " + text)
        else:
            parts.append(text)
    return title, "\n\n".join(parts)


def save_cover(file, slug, images_dir):
    """Crop an uploaded picture to 16:9 and save the two WebP sizes the site uses."""
    from PIL import Image  # raises ImportError if Pillow is missing

    ext = Path(file.filename).suffix.lower()
    sig = IMAGE_SIG.get(ext)
    if not sig or not file.stream.read(4).startswith(sig):
        raise ValueError("Please choose a .jpg, .png or .webp picture for the cover.")
    file.stream.seek(0)
    img = Image.open(file.stream).convert("RGB")
    w, h = img.size
    if w / h > 16 / 9:
        nw = int(h * 16 / 9)
        left = (w - nw) // 2
        img = img.crop((left, 0, left + nw, h))
    else:
        nh = int(w * 9 / 16)
        top = (h - nh) // 2
        img = img.crop((0, top, w, top + nh))
    Path(images_dir).mkdir(parents=True, exist_ok=True)
    for width in (1400, 800):
        img.resize((width, round(width * 9 / 16))).save(
            Path(images_dir) / f"{slug}-cover-{width}.webp", "WEBP", quality=82)
    img.resize((1200, 675)).save(Path(images_dir) / f"{slug}-share.jpg", "JPEG", quality=85)  # link previews


def clean_tags(raw):
    """'Culture, growth ,culture' -> ['Culture', 'growth'] (max 6, no duplicates)."""
    seen, out = set(), []
    for t in re.split(r"[,;\n]", raw or ""):
        t = " ".join(t.split())[:30]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:6]