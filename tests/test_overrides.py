"""Admin moves a cleaning or marks it not needed; the Guesty sync keeps that."""
from datetime import timedelta

from tests.test_web import NOW, TZ, env, login  # noqa: F401
from zkbot import overrides
from zkbot.notify import due_pushes
from zkbot.sync import sync
from zkbot.turnovers import Turnover


def guesty(store):
    d = NOW.replace(hour=0)
    ts = [Turnover("A", "L1", "Dovydaitis 94-1B", "Kaunas", d.replace(hour=11), d.replace(day=3, hour=15), "N", 5, "iprastas"),
          Turnover("B", "L2", "Krokuvos 60", "Vilnius", d.replace(hour=11), d.replace(hour=15), "N", 2, "atvyksta_siandien")]
    return sync(store, ts, start=d, end=d + timedelta(days=14), now=NOW)


def admin(c):
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})


def test_move_to_next_day_survives_sync_and_tells_cleaner(env):
    c, store, _ = env
    guesty(store)  # next guests arrive 12-03 15:00
    admin(c)
    page = c.get("/admin/darbas/A").text
    assert "Perkelti į kitą dieną" in page and "Valymo nereikia" in page
    r = c.post("/admin/darbas/A/perkelti", data={"diena": "2026-12-02", "nuo": "10:00", "iki": ""}, follow_redirects=False)
    assert r.status_code == 303
    j = store.get("A")
    assert j.window_start == NOW.replace(day=2, hour=10) and j.window_end == NOW.replace(day=3, hour=15)  # until next guests
    assert j.change_kind == "data" and j.acked_at is None
    guesty(store)  # Guesty still says 12-01: the move stays
    j = store.get("A")
    assert j.window_start == NOW.replace(day=2, hour=10)
    pushes = [p for _, p in due_pushes(store, NOW)]
    assert any(p.title == "Pakeista valymo data" for p in pushes)
    assert "Valymas perkeltas" in c.get("/admin/darbas/A").text
    c.post("/admin/darbas/A/grazinti")
    assert store.get("A").window_start == NOW.replace(hour=11) and overrides.get(store.db, "A") is None


def test_not_needed_stays_off_and_can_be_restored(env):
    c, store, _ = env
    admin(c)
    c.post("/admin/darbas/B/nereikia", data={"priezastis": "neatvyko", "pastaba": ""})
    j = store.get("B")
    assert j.status == "atsaukta" and j.note == "Svečias neatvyko" and j.change_kind == "atsauktas"
    res = guesty(store)
    assert store.get("B").status == "atsaukta" and not any(x.reservation_id == "B" for x in res.new)
    assert any(p.title == "Atšauktas valymas" for _, p in due_pushes(store, NOW))
    c.post("/admin/darbas/B/grazinti")
    j = store.get("B")
    assert j.status == "naujas" and j.change_kind == "naujas"
    guesty(store)
    assert store.get("B").status == "naujas"


def test_cleaner_cannot_edit(env):
    c, store, _ = env
    login(c, "4821")
    r = c.post("/admin/darbas/A/nereikia", data={"priezastis": "kita"}, follow_redirects=False)
    assert r.status_code == 303 and "prisijungti" in r.headers["location"]
    assert store.get("A").status != "atsaukta"



def test_admin_logs_in_with_pin(env):
    c, store, _ = env
    store.db.execute("UPDATE cleaners SET roles='admin' WHERE name='Asta'")
    store.db.execute("UPDATE cleaners SET roles='valytoja,admin' WHERE name='Jurga'")
    store.db.commit()
    # admin-only person: the PIN opens the admin side
    assert login(c, "4821").headers["location"] == "/admin"
    assert c.get("/admin").status_code == 200
    c.get("/atsijungti")
    # cleaner + admin: the cleaner app, and the admin side from the admin login or Profilis
    assert login(c, "1937").headers["location"] == "/"
    assert "Administravimas" in c.get("/profilis").text
    assert c.post("/admin/perjungti", follow_redirects=False).headers["location"] == "/admin"
    c.get("/atsijungti")
    r = c.post("/prisijungti", data={"pin": "1937", "admin": "1"}, follow_redirects=False)
    assert r.headers["location"] == "/admin"
    c.get("/atsijungti")
    # not an admin: refused on the admin login, and cleaner pickers skip admin-only people
    store.db.execute("UPDATE cleaners SET roles='valytoja' WHERE name='Jurga'")
    store.db.commit()
    r = c.post("/prisijungti", data={"pin": "1937", "admin": "1"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/prisijungti?klaida=1"
    assert "Administravimas" in c.get("/admin/prisijungti").text


def test_moved_to_next_day_is_not_cancelled_when_guesty_day_has_passed(env):
    """Moved from 12-01 to 12-02. On 12-02 the sync only fetches check-outs from 12-02 on, so the
    reservation is missing from Guesty's answer: that is not a cancellation."""
    c, store, _ = env
    guesty(store)
    admin(c)
    c.post("/admin/darbas/A/perkelti", data={"diena": "2026-12-02", "nuo": "11:00", "iki": ""})
    d2 = NOW.replace(day=2, hour=0)
    only_b = [Turnover("B", "L2", "Krokuvos 60", "Vilnius", d2.replace(hour=11), d2.replace(hour=15), "N", 2, "iprastas")]
    res = sync(store, only_b, start=d2, end=d2 + timedelta(days=14), now=NOW + timedelta(days=1))
    j = store.get("A")
    assert j.status != "atsaukta" and j.cleaner_id and not res.cancelled


def test_wrongly_cancelled_moved_cleaning_comes_back(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    c.post("/admin/darbas/A/perkelti", data={"diena": "2026-12-02", "nuo": "11:00", "iki": ""})
    store.set_status("A", "atsaukta")   # what the old sync did
    j = store.get("A"); j.change_kind = "atsauktas"; store.upsert(j)
    d2 = NOW.replace(day=2, hour=0)
    res = sync(store, [], start=d2, end=d2 + timedelta(days=14), now=NOW + timedelta(days=1))
    j = store.get("A")
    assert j.status == "naujas" and j.change_kind == "naujas" and j.acked_at is None
    assert any(x.reservation_id == "A" for x in res.new)
