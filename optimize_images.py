"""Turn pictures in raw-images/ into small webp files in static/images/."""
from pathlib import Path
from PIL import Image, ImageOps

RAW = Path("raw-images")
OUT = Path("static/images")
WIDTHS = [800, 1400]
RATIO = 16 / 9
QUALITY = 78

OUT.mkdir(parents=True, exist_ok=True)

for src in sorted(RAW.iterdir()):
    if src.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        continue

    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    if img.width < max(WIDTHS):
        print(f"SKIPPED {src.name}: only {img.width}px wide, needs {max(WIDTHS)}+")
        continue

    # centre-crop to 16:9 so every illustration has the same shape
    w, h = img.size
    if w / h > RATIO:
        new_w = int(h * RATIO)
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    else:
        new_h = int(w / RATIO)
        top = (h - new_h) // 2
        img = img.crop((0, top, w, top + new_h))

    base = src.stem.lower().replace(" ", "-")
    for width in WIDTHS:
        small = img.resize((width, round(width / RATIO)), Image.LANCZOS)
        out_path = OUT / f"{base}-{width}.webp"
        small.save(out_path, "WEBP", quality=QUALITY, method=6)
        print(f"{out_path.name}: {out_path.stat().st_size // 1024} KB")