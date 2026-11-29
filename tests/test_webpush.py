import json
import struct

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from zkbot.webpush import Vapid, b64u, b64u_dec, encrypt


def _hkdf(salt, ikm, info, n):
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)


def decrypt(body, ua_key, auth):
    """What the browser does (RFC 8291), to prove our encryption is right."""
    salt, rs, idlen = body[:16], *struct.unpack("!IB", body[16:21])
    as_pub = body[21:21 + idlen]
    ct = body[21 + idlen:]
    ua_pub = ua_key.public_key().public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    assert pt.endswith(b"\x02")
    return pt[:-1]


def test_encrypt_roundtrip():
    ua = ec.generate_private_key(ec.SECP256R1())
    ua_pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    msg = json.dumps({"title": "Naujas valymas", "body": "Dovydaitis 94-1B"}).encode()
    body = encrypt(msg, b64u(ua_pub), b64u(auth))
    assert decrypt(body, ua, auth) == msg


def test_vapid_header_is_a_valid_es256_jwt(tmp_path):
    v = Vapid.load_or_create(tmp_path / "v.pem", "https://zaliakopa.lt")
    hdr = v.auth_header("https://fcm.googleapis.com/fcm/send/abc", now=1_000_000)
    t = hdr.split("t=")[1].split(",")[0]
    k = hdr.split("k=")[1]
    head, claims, sig = t.split(".")
    c = json.loads(b64u_dec(claims))
    assert c["aud"] == "https://fcm.googleapis.com" and c["sub"] == "https://zaliakopa.lt"
    raw = b64u_dec(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64u_dec(k))
    pub.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if invalid
    # Same key on reload
    assert Vapid.load_or_create(tmp_path / "v.pem", "x").public_key_b64 == v.public_key_b64
