import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from zkbot import fcm
from zkbot.web.server import Pusher
from zkbot.webpush import Vapid
from zkbot.store import Store


def account():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return key, {"project_id": "zk-darbai", "client_email": "push@zk-darbai.iam.gserviceaccount.com",
                 "private_key": pem, "token_uri": "https://oauth2.googleapis.com/token"}


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def test_from_env_accepts_json_or_base64_and_empty():
    _, acc = account()
    assert fcm.Fcm.from_env("") is None
    assert fcm.Fcm.from_env(json.dumps(acc)).project_id == "zk-darbai"
    assert fcm.Fcm.from_env(base64.b64encode(json.dumps(acc).encode()).decode()).project_id == "zk-darbai"


def test_assertion_is_signed_by_the_service_account():
    key, acc = account()
    jwt = fcm.Fcm(acc).assertion(now=1000)
    h, c, sig = jwt.split(".")
    claims = json.loads(unb64(c))
    assert claims["iss"] == acc["client_email"] and claims["scope"] == fcm.SCOPE and claims["exp"] == 4600
    key.public_key().verify(unb64(sig), f"{h}.{c}".encode(), padding.PKCS1v15(), hashes.SHA256())


def test_payload_carries_url_badge_and_collapse_tag():
    m = fcm.Fcm.payload("tok", {"title": "Naujas valymas", "body": "Dovydaitis", "url": "/darbas/A",
                                "tag": "job-A", "unread": 3})["message"]
    assert m["token"] == "tok" and m["notification"]["title"] == "Naujas valymas"
    assert m["data"] == {"url": "/darbas/A", "tag": "job-A"}
    assert m["apns"]["payload"]["aps"]["badge"] == 3 and m["apns"]["headers"]["apns-collapse-id"] == "job-A"
    assert m["android"]["notification"]["channel_id"] == "darbai"


def make_http(send_status=200, send_text="{}"):
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.x", "expires_in": 3600})
        return httpx.Response(send_status, text=send_text)
    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_send_uses_one_access_token_and_detects_gone_tokens():
    _, acc = account()
    http, calls = make_http()
    f = fcm.Fcm(acc, http=http)
    f.send("fcm:abc", {"title": "t"})
    f.send("fcm:def", {"title": "t"})
    sends = [r for r in calls if r.url.host == "fcm.googleapis.com"]
    assert len(calls) == 3 and len(sends) == 2
    assert sends[0].url.path == "/v1/projects/zk-darbai/messages:send"
    assert sends[0].headers["authorization"] == "Bearer ya29.x"
    assert json.loads(sends[0].content)["message"]["token"] == "abc"

    http, _ = make_http(404, '{"error":{"status":"NOT_FOUND","details":[{"errorCode":"UNREGISTERED"}]}}')
    with pytest.raises(fcm.TokenGone):
        fcm.Fcm(acc, http=http).send("fcm:abc", {})


def test_pusher_sends_app_tokens_through_fcm_and_drops_gone_ones(tmp_path):
    _, acc = account()
    store = Store(tmp_path / "db.sqlite")
    store.save_sub("fcm:" + "a" * 30, "", "", None)
    vapid = Vapid.load_or_create(tmp_path / "v.pem", "https://zaliakopa.lt")

    http, calls = make_http()
    assert Pusher(tmp_path / "db.sqlite", vapid, fcm.Fcm(acc, http=http))(None, {"title": "x", "tag": "test-1"}) == 1
    assert store.subs_for(None)[0]["last_ok"]

    no_fcm = Pusher(tmp_path / "db.sqlite", vapid, None)
    assert no_fcm(None, {"title": "x", "tag": "test-2"}) == 0
    assert "FCM_SERVICE_ACCOUNT" in Store(tmp_path / "db.sqlite").subs_for(None)[0]["last_error"]

    http, _ = make_http(404, "{}")
    assert Pusher(tmp_path / "db.sqlite", vapid, fcm.Fcm(acc, http=http))(None, {"title": "x", "tag": "test-3"}) == 0
    assert Store(tmp_path / "db.sqlite").subs_for(None) == []
