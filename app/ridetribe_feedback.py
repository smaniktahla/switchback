"""Send rider-submitted reports to the configured development inbox."""

import base64
import binascii
import io
import os
from email.message import EmailMessage

from PIL import Image

from ridetribe_mail import send_mail
from store import ApiError


def send_report(uid, req, user_agent):
    note = req.get("note", "")
    screen = req.get("screen", "")
    if not isinstance(note, str) or not note.strip() or len(note) > 2000:
        raise ApiError(400, "Enter a description of up to 2,000 characters.")
    if not isinstance(screen, str) or len(screen) > 40 or not screen.isidentifier():
        raise ApiError(400, "Invalid screen name.")

    message = EmailMessage()
    message["Subject"] = "RideTribe problem report"
    message["To"] = os.environ.get("RIDETRIBE_REPORT_TO", "salil@ninjamonkey.dev")
    version = os.environ.get("RIDETRIBE_VERSION", "unknown")
    message.set_content(
        f"Rider ID: {uid}\nScreen: {screen}\nVersion: {version}\n"
        f"Browser: {user_agent[:300]}\n\n{note.strip()}"
    )
    screenshot = req.get("screenshot")
    if screenshot is not None:
        if not isinstance(screenshot, str) or len(screenshot) > 1_800_000:
            raise ApiError(400, "The screenshot is too large.")
        try:
            raw = base64.b64decode(screenshot, validate=True)
            with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
                if image.width * image.height > 12_000_000:
                    raise ValueError("Image exceeds pixel limit")
                image.thumbnail((1800, 1800))
                clean = io.BytesIO()
                image.convert("RGB").save(clean, "JPEG", quality=88)
        except (binascii.Error, ValueError, OSError, Image.DecompressionBombError):
            raise ApiError(400, "Choose a valid PNG, JPEG, or WebP screenshot.") from None
        message.add_attachment(clean.getvalue(), maintype="image", subtype="jpeg", filename="screenshot.jpg")

    send_mail(message)
    return {"ok": True}
