"""Send rider-submitted reports to the configured development inbox."""

import base64
import binascii
import io
import os
import smtplib
import ssl
from email.message import EmailMessage

from PIL import Image

from store import ApiError


def send_report(uid, req, user_agent):
    host = os.environ.get("RIDETRIBE_REPORT_SMTP_HOST")
    relay_port = os.environ.get("RIDETRIBE_REPORT_LOCAL_RELAY_PORT")
    sender = os.environ.get("RIDETRIBE_REPORT_FROM")
    if not (host or relay_port) or not sender:
        raise ApiError(503, "Problem reports are unavailable on this server.")
    note = req.get("note", "")
    screen = req.get("screen", "")
    if not isinstance(note, str) or not note.strip() or len(note) > 2000:
        raise ApiError(400, "Enter a description of up to 2,000 characters.")
    if not isinstance(screen, str) or len(screen) > 40 or not screen.isidentifier():
        raise ApiError(400, "Invalid screen name.")

    message = EmailMessage()
    message["Subject"] = "RideTribe problem report"
    message["From"] = sender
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

    try:
        # Local relays may be backed by an SSH tunnel. Remote SMTP always uses STARTTLS.
        endpoint = ("127.0.0.1", int(relay_port)) if relay_port else (host, 587)
        with smtplib.SMTP(*endpoint, timeout=10) as smtp:
            if not relay_port:
                smtp.starttls(context=ssl.create_default_context())
                username = os.environ.get("RIDETRIBE_REPORT_SMTP_USER")
                if username:
                    smtp.login(username, os.environ.get("RIDETRIBE_REPORT_SMTP_PASSWORD", ""))
            smtp.send_message(message)
    except (OSError, ValueError, smtplib.SMTPException):
        raise ApiError(503, "The report could not be sent. Try again later.") from None
    return {"ok": True}
