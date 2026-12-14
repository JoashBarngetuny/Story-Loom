"""Helpers that turn pasted text, Word files and pictures into site content."""
import re
import zipfile
from datetime import datetime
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


HEADER_KEYS = {"tags", "category", "lang", "access", "free_chapters", "tip"}
LANG_CODES = {"english": "en", "kiswahili": "sw", "swahili": "sw", "sheng": "sw", "kikuyu": "ki", "gikuyu": "ki",
              "luo": "luo", "dholuo": "luo", "kalenjin": "kln", "luhya": "luy", "yoruba": "yo", "igbo": "ig",
              "hausa": "ha", "zulu": "zu", "isizulu": "zu", "xhosa": "xh", "isixhosa": "xh", "amharic": "am",
              "arabic": "ar", "french": "fr", "portuguese": "pt", "somali": "so"}


def split_header(lines):
    """Read optional 'key: value' lines (tags, category, lang, ...) that follow the date.
    Returns (settings, remaining body lines). Old files with no header still work."""
    meta, i = {}, 0
    while i < len(lines):
        m = re.match(r"^([A-Za-z_]+):\s*(.*)$", lines[i].strip())
        if m and m.group(1).lower() in HEADER_KEYS:
            meta[m.group(1).lower()] = m.group(2).strip()
            i += 1
        else:
            break
    if i < len(lines) and not lines[i].strip():
        i += 1
    return meta, lines[i:]


def split_chapter_heading(text):
    """'Chapter 4 | 2027-02-05' -> ('Chapter 4', date). Without a date -> (text, None)."""
    title, sep, when = (text or "").partition("|")
    if sep:
        try:
            return title.strip(), datetime.strptime(when.strip(), "%Y-%m-%d").date()
        except ValueError:
            pass
    return (text or "").strip(), None


def lang_code(name):
    return LANG_CODES.get((name or "").strip().lower(), "")