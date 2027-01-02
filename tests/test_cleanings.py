"""What a cleaning costs: charged when cleaned, extras, another cleaner's price, settling with cleaners."""
from datetime import date, datetime, timedelta

import pytest

from tests.test_owners import rec
from tests.test_sheets import FakeGoogle
from tests.test_web import NOW, TZ, env, login  # noqa: F401

from zkbot import cleanings as cl
from zkbot import overrides, owners as ow, report
from zkbot import sheets as sh
from zkbot.sync import sync
from zkbot.turnovers import Turnover


@pytest.fixture
def jan(env, monkeypatch):
    """L1 is Petras's: 40 € a cleaning. Three stays: cleaned by Asta, not yet cleaned, and one still to come."""
    c, store, pushes = env
    monkeypatch.setattr(cl, "FROM", date(2026, 12, 1))
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "10", "valymas-L1": "40"})
    ow.save_money(store.db, [rec("A", "L1", "2026-11-28", "2026-12-01", 300), rec("F", "L1", "2026-12-25", "2026-12-28", 200)],
                  date(2026, 11, 1), date(2026, 12, 31), NOW)
    return c, store, pushes, pid


def charge(store, rid="A"):
    rows = store.db.execute("SELECT * FROM owner_money").fetchall()
    return cl.charges(store.db, rows, lambda r: 40.0)[rid]


def sheet_row(store, pid, rid="A"):
    g = FakeGoogle()
    sh.sync(store, g, NOW)
    return next(r for r in g.files[f"F{pid}-2026"]["L1"] if r[26] == f"g:{rid}")


def admin(c):
    c.get("/atsijungti")
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})


def test_the_owner_pays_only_once_it_is_cleaned(jan):
    c, store, _, pid = jan
    assert charge(store).state == charge(store, "F").state == "laukia"
    assert sheet_row(store, pid)[8] == ""
    page = c.get(f"/savininkas/rezervacijos?kaip={pid}&men=2026-11").text
    assert "(dar neišvalyta)" in page
    store.set_status("A", "baigta")
    assert charge(store) == cl.Charge(40, "", "") and sheet_row(store, pid)[8] == 40
    m = ow.months(store.db, {"L1": {"L1"}}, date(2026, 11, 1), 2)
    assert [(x.cleanings, x.cleaning) for x in m] == [(1, 40), (0, 0)]


def test_before_the_start_nothing_changes(jan, monkeypatch):
    _, store, _, _ = jan
    monkeypatch.setattr(cl, "FROM", date(2027, 1, 1))
    assert charge(store).amount == charge(store, "F").amount == 40
    store.update_cleaner(store.get("A").cleaner_id, rate_job=90)
    store.set_status("A", "baigta")
    assert charge(store).amount == 40


def test_cleaner_enters_an_extra_and_the_sheet_shows_it(jan):
    c, store, pushes, pid = jan
    c.get("/atsijungti"); login(c, "4821")
    c.post("/darbas/A/pradedu"); c.post("/darbas/A/baigiau")
    c.post("/darbas/A/priedas", data={"reason": "laukimas", "amount": "12,50", "note": "1 val."})
    assert pushes[-1][0] is None and "12,50 €" in pushes[-1][1]["title"]
    for bad in ("", "abc", "0", "-5", "99999"):
        c.post("/darbas/A/priedas", data={"reason": "kita", "amount": bad})
    assert c.post("/darbas/B/priedas", data={"reason": "kita", "amount": "5"}).status_code == 404   # not hers
    job = cl.get(store.db, "A")
    assert (job.base, job.extra, job.pay, job.due) == (40, 12.5, 52.5, 52.5)
    assert "52,50 €" in c.get("/darbas/A").text
    r = sheet_row(store, pid)
    assert r[8] == 52.5 and r[13] == "Valymas: 40 € + 12,50 € Teko laukti svečių (1 val.)"
    xid = job.extras[0]["id"]
    c.post(f"/darbas/A/priedas/{xid}/istrinti")
    assert not cl.get(store.db, "A").extras


def test_another_cleaner_who_costs_more(jan):
    c, store, _, pid = jan
    asta, jurga = store.get("A").cleaner_id, store.get("B").cleaner_id
    store.update_cleaner(asta, rate_job=30)
    store.update_cleaner(jurga, rate_job=55)
    store.set_status("A", "baigta")
    assert cl.get(store.db, "A").pay == 30 and charge(store).amount == 40     # cheaper: the owner pays what was agreed
    c.post("/admin/darbas/A/valytoja", data={"cleaner_id": jurga})
    assert cl.get(store.db, "A").pay == 55
    assert charge(store) == cl.Charge(55, "", "Valymas: 55 € (įprastai 40 €)")
    c.post("/admin/darbas/A/kaina", data={"price": "25"})                      # just this one
    assert cl.get(store.db, "A").pay == 25 and charge(store).amount == 25
    c.post("/admin/darbas/A/kaina", data={"price": "oi"})
    assert cl.get(store.db, "A").pay == 25
    c.post("/admin/darbas/A/kaina", data={"price": ""})
    assert cl.get(store.db, "A").pay == 55


def test_settling_marks_exactly_these_cleanings(jan):
    c, store, pushes, _ = jan
    asta = store.get("A").cleaner_id
    d = NOW.replace(hour=0)
    for rid, day in (("C", 2), ("D", 3)):
        at = d.replace(day=day)
        sync(store, [Turnover(rid, "L1", "Dovydaitis 94-1B", "Kaunas", at.replace(hour=11), at.replace(hour=15), None, None, "iprastas")],
             start=at, end=at + timedelta(days=1), now=NOW)
    for rid in "ACD":
        store.set_status(rid, "baigta")
    url = f"/admin/ataskaitos/{asta}"
    page = c.get(url + "?men=2026-12").text
    assert 'value="A|40.00"' in page and "120 €" in page
    post = lambda *v: c.post(url + "/atsiskaityta", data={"men": "2026-12", "day": "2026-12-05", "note": "pavedimu", "v": list(v)},
                             follow_redirects=False).headers["location"]
    assert post("A|40.00", "C|35.00").endswith("m=pasikeite") and not cl.payments(store.db, asta)
    assert post().endswith("m=nieko")
    assert post("A|40.00", "C|40.00").endswith("m=ok")
    assert post("A|40.00").endswith("m=pasikeite")                              # a second tap pays nothing twice
    assert pushes[-1][0] == asta and "80 €" in pushes[-1][1]["title"]
    rows = {r.reservation_id: r for r in cl.finished(store.db)}
    assert rows["A"].settled and rows["C"].settled and not rows["D"].settled
    assert report.totals(list(rows.values()))["due"] == 40
    # a new rate later does not change what is settled; an extra added later is owed
    store.update_cleaner(asta, rate_job=60)
    assert cl.get(store.db, "A").settled and cl.get(store.db, "D").due == 60
    c.post("/admin/darbas/A/priedas", data={"reason": "lovyte", "amount": "5"})
    assert cl.get(store.db, "A").due == 5
    # settled: it can't be taken from her, reopened or called off by mistake
    c.post("/admin/darbas/A/valytoja", data={"cleaner_id": store.get("B").cleaner_id})
    c.post("/admin/darbas/A/busena", data={"status": "naujas"})
    c.post("/admin/darbas/A/nereikia", data={"priezastis": "lieka"})
    assert store.get("A").status == "baigta" and store.get("A").cleaner_id == asta
    assert "jau atsiskaityta" in c.get("/admin/darbas/A?uzrakinta=1").text
    c.get("/atsijungti"); login(c, "4821")
    prof = c.get("/profilis?men=2026-12").text
    assert "Sumokėta 2026-12-05 · pavedimu" in prof and "dar gausite" in prof and "65 €" in prof
    assert c.get(url, follow_redirects=False).status_code != 200                # not for cleaners
    admin(c)
    pay = cl.payments(store.db, asta)[0]["id"]
    c.post(f"{url}/atsaukti/{pay}", data={"men": "2026-12"})
    assert not cl.get(store.db, "C").settled and not cl.payments(store.db, asta)


def test_months_go_by_the_check_out_day(jan):
    _, store, _, _ = jan
    a = store.get("A")
    overrides.save(store.db, "A", "move", orig_start=a.window_start, orig_end=a.window_end, now=NOW,
                   start=datetime(2027, 1, 1, 10, tzinfo=TZ), end=datetime(2027, 1, 1, 15, tzinfo=TZ))
    a.window_start = datetime(2027, 1, 1, 10, tzinfo=TZ)
    store.upsert(a)
    store.set_status("A", "baigta")
    rows = cl.finished(store.db, date(2026, 12, 1), date(2027, 1, 1))
    assert [(r.day, r.cleaned) for r in rows] == [(date(2026, 12, 1), date(2027, 1, 1))]
    assert not cl.finished(store.db, date(2027, 1, 1))


def test_guest_who_stays_on_needs_no_cleaning(jan):
    c, store, pushes, pid = jan
    add = """INSERT INTO stays (id, listing_id, listing_name, city, check_in, check_out, status, channel, updated_at, guest_name)
             VALUES (?,'L1','Dovydaitis 94-1B','Kaunas',?,?,'confirmed','x','',?)"""
    store.db.execute(add, ("A", "2026-11-28T15:00:00+02:00", "2026-12-01T11:00:00+02:00", "Jonas Šimkus"))
    store.db.execute(add, ("N", "2026-12-01T15:00:00+02:00", "2026-12-03T11:00:00+02:00", "SIMKUS  jonas"))
    store.db.commit()
    assert cl.guest_stays(store, store.get("A")) == date(2026, 12, 3)
    assert cl.tell_about_staying_guests(store, NOW) == 1 and cl.tell_about_staying_guests(store, NOW) == 0
    assert "tas pats svečias lieka" in c.get("/admin/darbas/A").text
    c.get("/atsijungti"); login(c, "4821")
    assert "tas pats svečias lieka" in c.get("/darbas/A").text
    assert "Valyti nereikėjo" in c.post("/darbas/A/nereikejo").text
    assert store.get("A").status == "atsaukta" and pushes[-1][0] is None
    assert charge(store).state == "nereikia"
    r = sheet_row(store, pid)
    assert r[8] == 0 and r[13] == "Valymo nereikėjo: svečias lieka pagal kitą rezervaciją"
    admin(c)
    c.post("/admin/darbas/A/grazinti")
    assert store.get("A").status == "naujas" and charge(store).state == "laukia"
    store.db.execute("UPDATE stays SET guest_name='Kitas Žmogus' WHERE id='N'")
    assert cl.guest_stays(store, store.get("A")) is None


def test_unmarked_cleanings_are_listed_and_can_be_marked(jan, monkeypatch):
    c, store, _, _ = jan
    assert not cl.unmarked(store.db, date(2026, 12, 1))
    assert {r.reservation_id for r in cl.unmarked(store.db, date(2026, 12, 2))} == {"A", "B"}
    assert "Nepažymėti" not in c.get("/admin/ataskaitos?men=2026-12").text
    r = c.post("/admin/darbas/A/busena", data={"status": "baigta", "back": "/admin/ataskaitos?men=2026-12"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/ataskaitos?men=2026-12"
    c.post("/admin/darbas/B/nereikia", data={"priezastis": "nereikia"})
    assert not cl.unmarked(store.db, date(2026, 12, 2))


def test_pages_open_on_phone_and_computer(jan):
    c, store, _, _ = jan
    store.set_status("A", "baigta")
    asta = store.get("A").cleaner_id
    for view in ("telefonas", "pilnas"):
        c.get(f"/admin/vaizdas?v={view}")
        for url in ("/admin/darbas/A", "/admin/darbas/B", "/admin/ataskaitos?men=2026-12", f"/admin/ataskaitos/{asta}?men=2026-12",
                    f"/admin/ataskaitos/{asta}?men=2026-10", f"/admin/valytojos/{asta}"):
            assert c.get(url).status_code == 200, url
        assert "Priedai" in c.get("/admin/darbas/A").text or "priedai" in c.get("/admin/darbas/A").text
        assert "Skolingi iš viso" in c.get("/admin/ataskaitos?men=2026-12").text
