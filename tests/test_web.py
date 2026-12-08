from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from zkbot.store import Store
from zkbot.sync import sync
from zkbot.turnovers import Turnover
from zkbot.web.app import Ctx, create_app

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)


@pytest.fixture
def env(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    pushes = []
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB",
              lambda cid, msg: pushes.append((cid, msg)) or 1, lambda: None,
              now=lambda: NOW, secure_cookies=False)
    asta = store.add_cleaner("Asta", ctx.pin_hash("4821"), "Kaunas")
    jurga = store.add_cleaner("Jurga", ctx.pin_hash("1937"), "Vilnius")
    store.set_property("L1", asta, "Kodas 4821#")
    store.set_property("L2", jurga)
    d = NOW.replace(hour=0)
    ts = [Turnover("A", "L1", "Dovydaitis 94-1B", "Kaunas", d.replace(hour=11), d.replace(hour=15), "N", 5, "atvyksta_siandien"),
          Turnover("B", "L2", "Krokuvos 60", "Vilnius", d.replace(hour=11), d.replace(hour=15), "N", 2, "atvyksta_siandien")]
    sync(store, ts, start=d, end=d + timedelta(days=14), now=NOW)
    for rid in ("A", "B"):  # pretend these arrived after the first import
        j = store.get(rid)
        j.acked_at = None
        store.upsert(j)
    return TestClient(create_app(ctx)), store, pushes


def login(c, pin):
    return c.post("/prisijungti", data={"pin": pin}, follow_redirects=False)


def test_wrong_pin_and_redirects(env):
    c, _, _ = env
    assert c.get("/", follow_redirects=False).headers["location"] == "/prisijungti"
    assert login(c, "0000").headers["location"].startswith("/prisijungti?klaida")


def test_cleaner_sees_only_her_jobs_and_flow(env):
    c, store, pushes = env
    assert login(c, "4821").headers["location"] == "/"
    page = c.get("/").text
    assert 'id="daypane"' in page and "Dovydaitis 94-1B" in page and "Krokuvos 60" not in page
    assert "Naujas! Atidarykite" in page
    assert c.get("/darbas/B").status_code == 404  # not hers

    job = c.get("/darbas/A").text
    assert "Pradedu valymą" in job and "Kodas 4821#" in job
    assert store.get("A").acked_at is not None  # opening = seen

    c.post("/darbas/A/pradedu")
    assert store.get("A").status == "vyksta"
    r = c.post("/darbas/A/nuotrauka", files={"photo": ("a.jpg", b"\xff\xd8jpeg", "image/jpeg")})
    assert r.status_code == 200 and len(store.photos("A")) == 1
    pid = store.photos("A")[0]["id"]
    assert c.get(f"/nuotrauka/{pid}").content == b"\xff\xd8jpeg"

    assert "Valymas baigtas" in c.post("/darbas/A/baigiau").text
    assert store.get("A").status == "baigta"
    assert pushes[-1][0] is None  # admin told


def test_problem_report(env):
    c, store, pushes = env
    login(c, "4821")
    c.post("/darbas/A/problema", data={"kind": "Kažkas sugedo", "note": "Neveikia virdulys"})
    j = store.get("A")
    assert j.status == "problema" and "Neveikia virdulys" in j.note
    assert pushes[-1][0] is None and pushes[-1][1]["title"].startswith("Problema (Asta)")


def test_other_cleaner_cannot_see_photo(env):
    c, store, _ = env
    login(c, "4821")
    c.post("/darbas/A/nuotrauka", files={"photo": ("a.jpg", b"x", "image/jpeg")})
    pid = store.photos("A")[0]["id"]
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get(f"/nuotrauka/{pid}").status_code == 404


def test_admin_board_assign_and_cleaners(env):
    c, store, _ = env
    assert c.get("/admin", follow_redirects=False).headers["location"] == "/admin/prisijungti"
    assert "klaida" in c.post("/admin/prisijungti", data={"password": "blogas"}, follow_redirects=False).headers["location"]
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    board = c.get("/admin").text
    assert "Dovydaitis 94-1B" in board and "Krokuvos 60" in board

    jurga = [x for x in store.cleaners() if x["name"] == "Jurga"][0]["id"]
    c.post("/admin/darbas/A/valytoja", data={"cleaner_id": str(jurga), "back": "/admin"})
    j = store.get("A")
    assert j.cleaner_id == jurga and j.acked_at is None and j.notify_count == 0

    r = c.post("/admin/valytojos", data={"name": "Vijolė", "region": "Pajūris"}, follow_redirects=False)
    assert r.headers["location"].startswith("/admin/valytojos/")
    page = c.get(r.headers["location"]).text
    import re
    pin = re.search(r'<div class="pin">(\d{4})</div>', page).group(1)
    assert "Vijolė" in page
    c.get("/atsijungti")
    assert login(c, pin).headers["location"] == "/"


def test_push_subscribe_requires_login(env):
    c, store, _ = env
    sub = {"endpoint": "https://push.example/1", "keys": {"p256dh": "p", "auth": "a"}}
    assert c.post("/api/push", json=sub).status_code == 401
    login(c, "4821")
    assert c.post("/api/push", json=sub).status_code == 200
    assert len(store.subs_for(store.cleaners()[0]["id"])) == 1


def test_native_app_token_requires_login_and_is_stored_as_fcm(env):
    c, store, _ = env
    tok = {"token": "f" * 40}
    assert c.post("/api/push/native", json=tok).status_code == 401
    login(c, "4821")
    assert c.post("/api/push/native", json={"token": "short"}).status_code == 400
    assert c.post("/api/push/native", json=tok).status_code == 200
    subs = store.subs_for(store.cleaners()[0]["id"])
    assert [s["endpoint"] for s in subs] == ["fcm:" + "f" * 40]


def test_manifest_and_sw(env):
    c, _, _ = env
    assert c.get("/manifest.webmanifest").json()["lang"] == "lt"
    assert "showNotification" in c.get("/sw.js").text


def test_pin_bruteforce_lockout(env):
    c, _, _ = env
    for _ in range(8):
        login(c, "0000")
    assert "Per daug bandymų" in c.post("/prisijungti", data={"pin": "4821"}).text
