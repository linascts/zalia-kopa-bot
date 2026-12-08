"""Firebase Cloud Messaging (HTTP v1) for the iPhone and Android apps.

The store apps load the same website, but inside an app the browser's Web Push is not
available (iPhone) or not reliable (Android), so the app registers an FCM token instead.
Those tokens are kept with the Web Push subscriptions, as endpoint "fcm:<token>", and
`Pusher` sends to them through here.

Credentials: a Firebase service-account JSON, given in the FCM_SERVICE_ACCOUNT environment
variable (the JSON itself, or base64 of it). Signed with `cryptography`, no Google SDK.
"""

from __future__ import annotations

import base64
import json
import threading
import time

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

PREFIX = "fcm:"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
CHANNEL = "darbai"  # Android notification channel the app creates


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def is_fcm(endpoint: str) -> bool:
    return endpoint.startswith(PREFIX)


class TokenGone(Exception):
    """The app was uninstalled or the token was replaced."""


class Fcm:
    def __init__(self, service_account: dict, *, http: httpx.Client | None = None):
        self.project_id = service_account["project_id"]
        self.email = service_account["client_email"]
        self.token_uri = service_account.get("token_uri") or "https://oauth2.googleapis.com/token"
        self.key = serialization.load_pem_private_key(service_account["private_key"].encode(), password=None)
        self.http = http or httpx.Client(timeout=15)
        self._access: tuple[str, float] | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, value: str | None) -> "Fcm | None":
        value = (value or "").strip()
        if not value:
            return None
        if not value.startswith("{"):
            value = base64.b64decode(value).decode()
        return cls(json.loads(value))

    def assertion(self, now: float | None = None) -> str:
        now = int(now or time.time())
        claims = {"iss": self.email, "scope": SCOPE, "aud": self.token_uri, "iat": now, "exp": now + 3600}
        signing_input = (b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + "."
                         + b64u(json.dumps(claims, separators=(",", ":")).encode()))
        sig = self.key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
        return signing_input + "." + b64u(sig)

    def access_token(self) -> str:
        with self._lock:
            if self._access and self._access[1] > time.time() + 60:
                return self._access[0]
            resp = self.http.post(self.token_uri, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": self.assertion()})
            resp.raise_for_status()
            body = resp.json()
            self._access = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
            return self._access[0]

    @staticmethod
    def payload(token: str, message: dict) -> dict:
        """The FCM v1 message for one device, from the same dict the Web Push gets."""
        tag = str(message.get("tag") or "")
        data = {"url": str(message.get("url") or "/"), "tag": tag}
        android_note: dict = {"channel_id": CHANNEL, "default_sound": True, "default_vibrate_timings": True}
        aps: dict = {"sound": "default"}
        if isinstance(message.get("unread"), int):
            aps["badge"] = message["unread"]
            android_note["notification_count"] = message["unread"]
        apns_headers = {"apns-priority": "10", "apns-push-type": "alert"}
        if tag:
            android_note["tag"] = tag
            apns_headers["apns-collapse-id"] = tag[:64]
        return {"message": {
            "token": token,
            "notification": {"title": message.get("title") or "Žalia Kopa", "body": message.get("body") or ""},
            "data": data,
            "android": {"priority": "high", "notification": android_note},
            "apns": {"headers": apns_headers, "payload": {"aps": aps}},
        }}

    def send(self, endpoint: str, message: dict) -> None:
        token = endpoint[len(PREFIX):] if is_fcm(endpoint) else endpoint
        resp = self.http.post(
            f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send",
            json=self.payload(token, message),
            headers={"Authorization": f"Bearer {self.access_token()}"})
        if resp.status_code == 404 or (resp.status_code == 400 and "registration token" in resp.text.lower()):
            raise TokenGone(resp.status_code)
        if resp.status_code >= 400:
            raise RuntimeError(f"FCM answered {resp.status_code}: {resp.text[:200]}")
