from datetime import datetime

from tests.test_web import NOW, env, login  # noqa: F401

from zkbot import notifs


def test_queue_and_pusher_record_without_duplicates(env, tmp_path):
    _, store, _ = env
    asta = store.get("A").cleaner_id
    store.queue(asta, "Reikia pagalbos", "Satrijos 7-38", "/?d=2026-12-05")
    assert notifs.unread(store.db, asta) == 1
    # the push that later delivers the queued one (tag q-…) is not listed twice
    from zkbot.web.server import Pusher
    p = Pusher.__new__(Pusher)
    p._store = lambda: store
    assert p(asta, {"title": "Reikia pagalbos", "body": "x", "url": "/", "tag": "q-1"}) == 0
    assert notifs.unread(store.db, asta) == 1
    # a direct push is listed even with no phone subscribed; same tag replaces the unread one
    p(asta, {"title": "Naujas valymas", "body": "Dovydaitis", "url": "/darbas/A", "tag": "job-A-naujas"})
    p(asta, {"title": "Primename", "body": "Dovydaitis", "url": "/darbas/A", "tag": "job-A-naujas"})
    rows = notifs.listing(store.db, asta)
    assert [r["title"] for r in rows] == ["Primename", "Reikia pagalbos"]


def test_bell_list_open_and_mark_read(env):
    c, store, _ = env
    asta = store.get("A").cleaner_id
    notifs.record(store.db, asta, "Naujas valymas", "Dovydaitis 94-1B", "/darbas/A", "t1", NOW)
    nid = notifs.record(store.db, asta, "Reikia pagalbos", "Satrijos", "/?d=2026-12-05", "t2", NOW)
    login(c, "4821")
    home = c.get("/").text
    assert 'class="bell-n">2<' in home and 'data-unread="2"' in home
    lst = c.get("/pranesimai").text
    assert "Šiandien" in lst and "Reikia pagalbos" in lst and "Pažymėti visus perskaitytais" in lst
    c.get("/darbas/A")  # opening the job marks its notification read
    assert notifs.unread(store.db, asta) == 1
    r = c.get(f"/pranesimai/{nid}", follow_redirects=False)
    assert r.headers["location"] == "/?d=2026-12-05" and notifs.unread(store.db, asta) == 0
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get(f"/pranesimai/{nid}").status_code == 404
    c.get("/atsijungti")
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    notifs.record(store.db, None, "Nedirbs: Asta", "12-05", "/admin/nedirba", "", NOW)
    assert "/admin/pranesimai" in c.get("/admin").text and "Nedirbs: Asta" in c.get("/admin/pranesimai").text
    c.post("/pranesimai/visi")
    assert notifs.unread(store.db, None) == 0
