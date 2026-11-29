"""Web Push (RFC 8030/8291/8292) using only `cryptography` and `httpx`.

Implemented here instead of pulling in pywebpush, whose http-ece dependency
fails to build on some systems. It is small: encrypt the payload for the
browser's key (aes128gcm) and sign a VAPID JWT so the push service accepts it.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def _pub_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
            server_key: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """aes128gcm body for one push message (RFC 8291)."""
    ua_pub_bytes = b64u_dec(p256dh)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    auth_secret = b64u_dec(auth)
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _pub_bytes(server_key.public_key())
    salt = salt or os.urandom(16)

    shared = server_key.exchange(ec.ECDH(), ua_pub)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_pub_bytes + as_pub, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub
    return header + ciphertext


@dataclass
class Vapid:
    private_key: ec.EllipticCurvePrivateKey
    subject: str  # "mailto:..." or "https://..."

    @property
    def public_key_b64(self) -> str:
        """For the browser's applicationServerKey."""
        return b64u(_pub_bytes(self.private_key.public_key()))

    @classmethod
    def load_or_create(cls, path: Path, subject: str) -> "Vapid":
        if path.exists():
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        else:
            key = ec.generate_private_key(ec.SECP256R1())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
            os.chmod(path, 0o600)
        return cls(key, subject)

    def auth_header(self, endpoint: str, now: float | None = None) -> str:
        u = urlsplit(endpoint)
        claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600),
                  "sub": self.subject}
        signing_input = (b64u(json.dumps({"typ": "JWT", "alg": "ES256"}).encode()) + "."
                         + b64u(json.dumps(claims, separators=(",", ":")).encode()))
        der = self.private_key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        jwt = signing_input + "." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={jwt}, k={self.public_key_b64}"


class PushGone(Exception):
    """The subscription no longer exists (user removed it, app uninstalled)."""


def send(vapid: Vapid, sub: dict, message: dict, *, http: httpx.Client | None = None,
         ttl: int = 24 * 3600, urgency: str = "high") -> None:
    """Send one message to a subscription {endpoint, keys: {p256dh, auth}}."""
    body = encrypt(json.dumps(message).encode(), sub["keys"]["p256dh"], sub["keys"]["auth"])
    client = http or httpx.Client(timeout=15)
    resp = client.post(sub["endpoint"], content=body, headers={
        "Authorization": vapid.auth_header(sub["endpoint"]),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(ttl),
        "Urgency": urgency,
    })
    if resp.status_code in (404, 410):
        raise PushGone(resp.status_code)
    if resp.status_code >= 400:
        raise RuntimeError(f"Push service answered {resp.status_code}: {resp.text[:200]}")
