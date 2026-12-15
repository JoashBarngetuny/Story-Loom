#!/usr/bin/env python3
"""Backs up everything that lives only on the server.

    python3 backup.py            makes today's backups (and emails the content copy on Sundays)
    python3 backup.py --email    also emails the content copy today

Two zip files are made in the folder "backups", next to the project folder (so Git never sees them):
  content-DATE.zip   stories, video descriptions and pictures. No personal data, so it is safe to email.
  full-DATE.zip      everything above plus the subscriber list, writers' forms and uploaded video clips.
Passwords and keys (settings.json, admin_password.txt, secret_key.txt) are never included.
"""
import json
import os
import smtplib
import ssl
import sys
import zipfile
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT = BASE.parent / "backups"
KEEP = 10
SECRETS = {"settings.json", "admin_password.txt", "secret_key.txt"}
MAX_EMAIL_BYTES = 20 * 1024 * 1024


def files_in(folder, skip_names=()):
    folder = BASE / folder
    if not folder.exists():
        return []
    return [p for p in sorted(folder.rglob("*"))
            if p.is_file() and p.name not in SECRETS and p.name not in skip_names]


def content_files():
    return files_in("data/stories") + files_in("videos") + files_in("static/images")


def full_files():
    return files_in("data") + files_in("videos") + files_in("static/images") + files_in("static/videos")


def make_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in dict.fromkeys(files):
            z.write(p, p.relative_to(BASE).as_posix())
    os.chmod(path, 0o600)
    return path


def rotate(prefix):
    old = sorted(OUT.glob(prefix + "-*.zip"))
    for p in old[:-KEEP]:
        p.unlink()


def email_copy(path):
    try:
        cfg = json.loads((BASE / "data" / "settings.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        print("Not emailed: could not read data/settings.json:", e)
        return
    to = cfg.get("contact_email") or cfg.get("user")
    if not (to and all(cfg.get(k) for k in ("host", "user", "password", "from"))):
        print("Not emailed: the email settings are incomplete.")
        return
    if path.stat().st_size > MAX_EMAIL_BYTES:
        print("Not emailed: the content backup is over 20 MB. Download it from the Files tab instead.")
        return
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "Backup of the stories " + path.stem[-10:], cfg["from"], to
    msg.set_content("The weekly backup of the stories, video descriptions and pictures is attached.\n"
                    "It contains no subscriber data and no passwords.")
    msg.add_attachment(path.read_bytes(), maintype="application", subtype="zip", filename=path.name)
    try:
        ctx = ssl.create_default_context()
        port = int(cfg.get("port", 587))
        if port == 465:
            srv = smtplib.SMTP_SSL(cfg["host"], port, context=ctx, timeout=30)
        else:
            srv = smtplib.SMTP(cfg["host"], port, timeout=30)
            srv.starttls(context=ctx)
        with srv:
            srv.login(cfg["user"], cfg["password"])
            srv.send_message(msg)
        print("Emailed", path.name, "to", to)
    except Exception as e:
        print("Could not email the backup:", e)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)
    day = datetime.now().strftime("%Y-%m-%d")
    content = make_zip(OUT / f"content-{day}.zip", content_files())
    full = make_zip(OUT / f"full-{day}.zip", full_files())
    for prefix in ("content", "full"):
        rotate(prefix)
    print(f"Backups made in {OUT}: {content.name} ({content.stat().st_size // 1024} KB), "
          f"{full.name} ({full.stat().st_size // 1024} KB)")
    if "--email" in sys.argv or datetime.now().weekday() == 6:  # Sunday
        email_copy(content)


if __name__ == "__main__":
    main()