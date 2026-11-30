"""One apartment listed twice in Guesty: suggest, merge, combined cleanings, split."""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from zkbot.__main__ import make_fetcher
from zkbot.store import Store
from zkbot.sync import sync, sync_stays
from zkbot.turnovers import Stay
from zkbot.units import name_key, suggest
from zkbot.web.app import Ctx, create_app

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
D0 = datetime.combine(NOW.date(), datetime.min.time(), tzinfo=TZ)

LISTINGS = [
    {"_id": "SA", "nickname": "Satrijos 7-38 (Linas)", "address": {"city": "Vilnius", "full": "Šatrijos g. 7, Vilnius"}},
    {"_id": "SB", "nickname": "Satrijos 7-38 (Linas-2)", "address": {"city": "Vilnius", "full": "Šatrijos g. 7, Vilnius"}},
    {"_id": "G1", "nickname": "Genio 9E-1 (Aiste)", "address": {"city": "Kunigiškės", "full": "Genio g. 9"}},
    {"_id": "G2", "nickname": "Genio 9E-2 (Aiste)", "address": {"city": "Kunigiškės", "full": "Genio g. 9"}},
]


def res(rid, listing, ci_day, co_day):
    ci = (NOW.date() + timedelta(days=ci_day)).isoformat()
    co = (NOW.date() + timedelta(days=co_day)).isoformat()
    return {"_id": rid, "reservationId": rid, "listingId": listing, "status": "confirmed", "channel": "airbnb",
            "checkIn": f"{ci}T15:00:00.000Z", "checkOut": f"{co}T11:00:00.000Z",
            "checkInDateLocalized": ci, "checkOutDateLocalized": co, "guestsCount": 2, "adults": 2}


class FakeGuesty:
    def __init__(self, reservations):
        self.reservations = reservations

    def listings(self):
        return LISTINGS

    def reservations_between(self, field, a, b):
        key = "checkInDateLocalized" if field == "checkIn" else "checkOutDateLocalized"
        return [r for r in self.reservations if a <= r[key] <= b]


def stay(sid, listing, ci, co):
    return Stay(sid, listing, listing, "Vilnius", D0 + timedelta(days=ci, hours=15), D0 + timedelta(days=co, hours=11),
                "confirmed", "airbnb", 2, 0, 0, 0, 2)


def test_name_key_ignores_owner_tag_accents_and_case():
    assert name_key("Satrijos 7-38 (Linas-2)") == name_key("  satrijos 7-38 (Linas) ") == "satrijos 7-38"
    assert name_key("Užkanavės 37-3") == "uzkanaves 37-3"


def test_suggestions_find_the_same_apartment_and_flag_overlaps():
    rows = [{"listing_id": l["_id"], "name": l["nickname"], "city": l["address"]["city"],
             "address": l["address"]["full"], "unit_id": None} for l in LISTINGS]
    rows.append({"listing_id": "G1b", "name": "Genio 9E-1 (X)", "city": "Kunigiškės", "address": "Genio g. 9", "unit_id": None})
    stays = [stay("a", "SA", 0, 2), stay("b", "SB", 2, 4),          # back to back: fine
             stay("c", "G1", 0, 3), stay("d", "G1b", 1, 2)]          # overlap: different flats
    groups = suggest(rows, stays)
    sat = next(g for g in groups if g["name"].startswith("Satrijos"))
    assert set(sat["ids"]) == {"SA", "SB"} and sat["overlaps"] == 0 and "vienodas adresas" in sat["reasons"]
    gen = next(g for g in groups if g["name"].startswith("Genio 9E-1"))
    assert gen["overlaps"] == 1 and groups[-1] is gen  # risky groups go last
    assert not any(set(g["ids"]) == {"G1", "G2"} for g in groups)  # 9E-1 and 9E-2 are different flats


def test_merged_unit_pairs_checkout_on_one_listing_with_arrival_on_the_other():
    """Guests leave listing SA on day 3; new guests arrive on listing SB the same day."""
    g = FakeGuesty([res("R1", "SA", 0, 3), res("R2", "SB", 3, 5)])
    fetch = make_fetcher(g)
    first, last = NOW.date(), NOW.date() + timedelta(days=13)

    apart = {t.reservation_id: t for t in fetch(first, last).turnovers}
    assert apart["R1"].next_reservation_id is None  # unmerged: looks like nobody arrives

    snap = fetch(first, last, alias={"SB": "SA"}, names={"SA": "Satrijos 7-38"})
    jobs = {t.reservation_id: t for t in snap.turnovers}
    r1 = jobs["R1"]
    assert r1.listing_id == "SA" and r1.listing_name == "Satrijos 7-38"
    assert r1.next_reservation_id == "R2" and r1.priority in ("atvyksta_siandien", "skubu")
    assert jobs["R2"].listing_id == "SA"
    assert {s.listing_id for s in snap.stays} == {"SA", "SB"}  # stays keep their real listing (admin)


@pytest.fixture
def env(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    syncs = []
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB", lambda cid, msg: 1, lambda: syncs.append(1),
              now=lambda: NOW, secure_cookies=False)
    linas = store.add_cleaner("Linas", ctx.pin_hash("4821"), "Vilnius", ctx.encrypt_pin("4821"))
    store.save_listings([(l["_id"], l["nickname"], l["address"]["city"], l["address"]["full"]) for l in LISTINGS])
    store.set_property("SB", linas, "Kodas 1234")  # assigned on the second listing only
    sync_stays(store, [stay("R1", "SA", -1, 3), stay("R2", "SB", 3, 5)], checkout_from=NOW.date(),
               checkout_to=NOW.date() + timedelta(days=45), checkin_from=NOW.date(),
               checkin_to=NOW.date() + timedelta(days=45))
    return TestClient(create_app(ctx)), store, syncs, linas


def test_admin_merges_a_suggestion_and_cleaner_sees_one_apartment(env):
    c, store, syncs, linas = env
    admin = TestClient(c.app)
    admin.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = admin.get("/admin/objektai").text
    assert "Siūlomi sujungimai" in page and "Satrijos 7-38 (Linas-2)" in page and "niekada nepersidengia" in page
    ids = re.findall(r'name="ids" value="(S[AB])"', page)[:2]
    r = admin.post("/admin/objektai/sujungti", data={"ids": ids, "name": "Šatrijos 7-38"}, follow_redirects=False)
    assert "ok=" in r.headers["location"] and syncs == [1]

    assert store.canonical("SB") == store.canonical("SA") and store.meta("quiet_sync") == "1"
    primary = store.canonical("SA")
    assert store.property_cleaner(primary) == linas  # cleaner moved onto the unit
    assert store.property(primary)["access_info"] == "Kodas 1234"
    names = [l["listing_name"] for l in store.listings()]
    assert names.count("Šatrijos 7-38") == 1 and not any("Linas-2" in n for n in names)

    c.post("/prisijungti", data={"pin": "4821"})
    cal = c.get("/kalendorius").text
    grid = cal[cal.index('id="c2"'):]
    assert grid.count('data-row="' + primary + '"') == 1 and "Šatrijos 7-38" in grid
    assert 'id="r-R1-' in cal and 'id="r-R2-' in cal  # stays of both listings on one row

    # rename and split back
    uid = store.units()[0]["id"]
    admin.post(f"/admin/objektai/vienetas/{uid}/pavadinimas", data={"name": "Šatrijos 7 – 38"})
    assert store.display_name("SB") == "Šatrijos 7 – 38"
    admin.post(f"/admin/objektai/vienetas/{uid}/atskirti")
    assert store.units() == [] and store.canonical("SB") == "SB"


def test_cleaning_alerts_on_a_merged_apartment_use_its_name_and_cleaner(env):
    from zkbot.notify import due_pushes
    from zkbot.web.server import Scheduler
    c, store, _, linas = env
    store.merge_listings(["SA", "SB"], "Šatrijos 7-38")
    store.set_property("SA", linas)
    g = FakeGuesty([res("R1", "SA", -1, 3)])
    sched = Scheduler(":memory:", make_fetcher(g), pusher=lambda cid, msg: 1)
    sched.do_sync(store, NOW)                                  # quiet after the merge
    g.reservations.append(res("R3", "SB", 6, 8))              # new booking on the second listing
    sched.do_sync(store, NOW)
    pushes = {job.reservation_id: p for job, p in due_pushes(store, NOW)}
    assert pushes["R3"].cleaner_id == linas
    assert pushes["R3"].title + "\n" + pushes["R3"].body == "Naujas valymas\nŠatrijos 7-38\nGruodžio 9 d., trečiadienis"
    # the earlier cleaning now has guests arriving later: that's an arrival change, said once
    assert pushes["R1"].title + "\n" + pushes["R1"].body == "Pakeistas atvykimo laikas\nŠatrijos 7-38\nGruodžio 4 d., penktadienis"


def test_merge_needs_two_listings_and_a_name(env):
    c, store, *_ = env
    admin = TestClient(c.app)
    admin.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    r = admin.post("/admin/objektai/sujungti", data={"ids": ["SA"], "name": "X"}, follow_redirects=False)
    assert "klaida=" in r.headers["location"] and store.units() == []
    store.merge_listings(["SA", "SB"], "Š")
    r = admin.post("/admin/objektai/sujungti", data={"ids": ["SA", "G1"], "name": "Y"}, follow_redirects=False)
    assert "klaida=" in r.headers["location"]  # SA is already part of a unit


def test_quiet_sync_after_merge_does_not_alert(env):
    from zkbot.notify import due_pushes
    from zkbot.web.server import Scheduler
    c, store, _, linas = env
    store.set_property("SA", linas)
    g = FakeGuesty([res("R1", "SA", -1, 3), res("R2", "SB", 3, 5), res("R0", "G1", -2, 1)])
    sched = Scheduler(":memory:", make_fetcher(g), pusher=lambda cid, msg: 1)
    sched.do_sync(store, NOW)  # first import: silent anyway
    store.merge_listings(["SA", "SB"], "Šatrijos 7-38")
    assert store.meta("quiet_sync") == "1"
    sched.do_sync(store, NOW)  # R1 now pairs with R2 across the two listings
    j = store.get("R1")
    assert j.listing_id == "SA" and j.next_reservation_id == "R2" and j.listing_name == "Šatrijos 7-38"
    assert due_pushes(store, NOW) == [] and store.meta("quiet_sync") == ""
