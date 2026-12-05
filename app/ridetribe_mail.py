"""Shared SMTP transport for RideTribe reports and buddy invites."""

import os
import smtplib
import ssl

from store import ApiError


def send_mail(message, sender=None):
    host = os.environ.get("RIDETRIBE_REPORT_SMTP_HOST")
    relay_port = os.environ.get("RIDETRIBE_REPORT_LOCAL_RELAY_PORT")
    sender = sender or os.environ.get("RIDETRIBE_REPORT_FROM")
    if not (host or relay_port) or not sender:
        raise ApiError(503, "Email is unavailable on this server.")
    try:
        message["From"] = sender
        # A local relay can be backed by an SSH tunnel. Remote SMTP always uses STARTTLS.
        endpoint = ("127.0.0.1", int(relay_port)) if relay_port else (host, 587)
        with smtplib.SMTP(*endpoint, timeout=10) as smtp:
            if not relay_port:
                smtp.starttls(context=ssl.create_default_context())
                username = os.environ.get("RIDETRIBE_REPORT_SMTP_USER")
                if username:
                    smtp.login(username, os.environ.get("RIDETRIBE_REPORT_SMTP_PASSWORD", ""))
            smtp.send_message(message)
    except (OSError, ValueError, smtplib.SMTPException):
        raise ApiError(503, "The email could not be sent. Try again later.") from None
