"""Ride-day authorization for RideTribe's LiveKit call rooms."""

import os
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from store import ApiError


class RideVoice:
    def __init__(self, tribe, auth_enabled=True):
        self.tribe = tribe
        self.url = os.environ.get("RIDETRIBE_VOICE_URL", "")
        self.key = os.environ.get("RIDETRIBE_VOICE_API_KEY", "")
        self.secret = os.environ.get("RIDETRIBE_VOICE_API_SECRET", "")
        url = urlparse(self.url)
        self.enabled = bool(
            auth_enabled and self.key and len(self.secret) >= 32
            and (url.scheme == "wss" and url.hostname
                 or url.scheme == "ws" and url.hostname in {"localhost", "127.0.0.1"})
        )
        timezone = os.environ.get("RIDETRIBE_VOICE_TIMEZONE")
        self.timezone = ZoneInfo(timezone) if self.enabled and timezone else None

    def now(self):
        return datetime.now(self.timezone).astimezone(self.timezone)

    def eligible_rides(self, uid, today):
        rooms = []
        for ride in self.tribe.my_rides(uid):
            organizer_id = ride["organizer"]
            if ride["ride_date"] != today or (organizer_id != uid and ride["rsvp"] != "yes"):
                continue
            organizer = self.tribe.s.user(organizer_id)
            if organizer and not organizer["disabled"] and not self.tribe.blocked(uid, organizer_id):
                rooms.append({"id": ride["id"], "title": ride["title"]})
        return rooms

    def list_rooms(self, uid):
        return {"enabled": self.enabled, "rides": self.eligible_rides(uid, self.now().date().isoformat()) if self.enabled else []}

    def join(self, uid, ride_id):
        if not self.enabled:
            raise ApiError(503, "Group calls are unavailable on this server.")
        if type(ride_id) is not int:
            raise ApiError(400, "Choose a ride.")
        now = self.now()
        if not any(ride["id"] == ride_id for ride in self.eligible_rides(uid, now.date().isoformat())):
            raise ApiError(404, "No group call is available for that ride.")
        import jwt

        issued = int(now.timestamp())
        claims = {
            "iss": self.key,
            "sub": f"rider-{uid}",
            "name": self.tribe.profile_view(uid, uid)["display_name"],
            "nbf": issued,
            "exp": issued + 300,
            "video": {
                "room": f"ridetribe-ride-{ride_id}",
                "roomJoin": True,
                "canPublish": True,
                "canPublishSources": ["microphone"],
                "canSubscribe": True,
                "canPublishData": False,
            },
        }
        return {"url": self.url, "token": jwt.encode(claims, self.secret, algorithm="HS256")}
