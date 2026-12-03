"""Several cleaners on one apartment: new cleanings are free, everyone there may take one."""
from datetime import timedelta

from tests.test_web import NOW, TZ, env, login  # noqa: F401
from zkbot import notify
from zkbot.sync import sync
from zkbot.turnovers import Turnover


def admin(c):
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})


def test_shared_apartment_free_cleaning_taken_by_one(env):
    c, store, pushes = env
    asta, jurga = store.get("A").cleaner_id, store.get("B").cleaner_id
    store.db.execute("UPDATE cleaners SET see_team=0")  # sharing works even without seeing the team
    store.db.commit()
    admin(c)
    c.post("/admin/objektai/L1", data={"cleaner_id": [str(asta), str(jurga)], "access_info": "Kodas 4821#"})
    assert store.property_team("L1") == [asta, jurga] and store.property_cleaner("L1") is None
    assert store.get("A").cleaner_id == asta            # what she had stays hers
    assert store.property("L1")["access_info"] == "Kodas 4821#"
    # a new booking at the shared apartment: the cleaning is free and both are told
    d = NOW.replace(hour=0) + timedelta(days=3)
    ts = [Turnover("A", "L1", "Dovydaitis 94-1B", "Kaunas", NOW.replace(hour=11), NOW.replace(hour=15), "N", 5, "atvyksta_siandien"),
          Turnover("B", "L2", "Krokuvos 60", "Vilnius", NOW.replace(hour=11), NOW.replace(hour=15), "N", 2, "atvyksta_siandien"),
          Turnover("C", "L1", "Dovydaitis 94-1B", "Kaunas", d.replace(hour=11), d.replace(hour=16), None, 0, "")]
    sync(store, ts, start=NOW.replace(hour=0), end=NOW + timedelta(days=14), now=NOW)
    assert store.get("C").cleaner_id is None
    queued = [r["cleaner_id"] for r in store.pending() if r["url"] == "/perimti/C"]
    assert sorted(queued) == sorted([asta, jurga])
    # Jurga sees it on that day and takes it
    c.get("/atsijungti")
    login(c, "1937")
    page = c.get(f"/?d={d.date().isoformat()}").text
    assert "Laisvi valymai" in page and "/perimti/C" in page
    assert "Laisvų valymų" in c.get("/").text          # and a hint on other days
    assert c.get("/perimti/C").status_code == 200
    c.post("/perimti/C", data={"confirm": "taip"})
    assert store.get("C").cleaner_id == jurga
    assert not [r for r in store.pending() if r["cleaner_id"] is None and "perėmė" in r["title"]]  # normal: no admin push


def test_free_shared_cleaning_nobody_took_alerts_admin_once(env):
    c, store, _ = env
    asta, jurga = store.get("A").cleaner_id, store.get("B").cleaner_id
    store.set_property_team("L1", [asta, jurga], None)
    j = store.get("A")
    j.cleaner_id, j.acked_at = None, NOW
    store.upsert(j)
    due = [p for _, p in notify.due_pushes(store, NOW) if p.cleaner_id is None and p.title == "Niekas nepaėmė valymo"]
    assert len(due) == 1
    job = store.get("A")
    notify.mark_sent(store, job, due[0], NOW)
    assert not [p for _, p in notify.due_pushes(store, NOW) if p.title == "Niekas nepaėmė valymo"]


def test_one_cleaner_still_gets_everything(env):
    c, store, _ = env
    asta = store.get("A").cleaner_id
    admin(c)
    c.post("/admin/objektai/L2", data={"cleaner_id": str(asta), "access_info": ""})
    assert store.property_cleaner("L2") == asta and store.get("B").cleaner_id == asta
    assert store.listing_ids_for_cleaner(asta) == {"L1", "L2"}
