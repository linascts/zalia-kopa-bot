"""Owners' app: money from Guesty, the owner's numbers, and what an owner may see and do."""
import json
from datetime import date, timedelta

import httpx

from tests.test_web import NOW, env, login  # noqa: F401
from tests.test_guesty import Clock, make

from zkbot import owners as ow
from zkbot import tasks as tk
from zkbot.guesty import money_record


def rec(rid, lid, ci, co, payout, cleaning=40.0, channel_fee=0.0, taxes=0.0, channel="airbnb2", acc=None):
    nights = (date.fromisoformat(co) - date.fromisoformat(ci)).days
    return {"id": rid, "listing_id": lid, "check_in": ci, "check_out": co, "nights": nights, "status": "confirmed",
            "channel": channel, "currency": "EUR", "accommodation": acc if acc is not None else payout - cleaning,
            "cleaning_fee": cleaning, "payout": payout, "channel_fee": channel_fee, "taxes": taxes}


def test_money_record_reads_guesty_report_fields():
    r = money_record({"_id": "R1", "listing": {"_id": "L1"}, "checkInDateLocalized": "2026-11-29",
                      "checkOutDateLocalized": "2026-12-02", "nightsCount": 3, "status": "confirmed", "source": "Booking.com",
                      "money": {"hostPayout": 300, "fareCleaning": 40, "hostServiceFee": 45.5, "totalTaxes": "6",
                                "fareAccommodationAdjusted": 270, "currency": "EUR"}})
    assert r["listing_id"] == "L1" and r["payout"] == 300 and r["channel_fee"] == 45.5 and r["taxes"] == 6
    assert r["accommodation"] == 270 and r["check_in"] == "2026-11-29"
    assert money_record({"_id": "R2"}) is None


def test_reservation_money_pages_through_reports_search(tmp_path):
    seen = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": 86400})
        assert req.method == "GET" and req.url.path == "/v1/reservations-reports/reservations/search"
        seen.append(dict(req.url.params))
        skip = int(req.url.params["skip"])
        n = 100 if skip == 0 else 3
        return httpx.Response(200, json={"results": [
            {"_id": f"R{skip + i}", "listingId": "L1", "checkInDateLocalized": "2026-12-01",
             "checkOutDateLocalized": "2026-12-03", "money": {"hostPayout": 100}} for i in range(n)]})

    g = make(tmp_path, handler, Clock())
    out = g.reservation_money("2026-12-01", "2026-12-31")
    assert len(out) == 103 and len(seen) == 2
    assert seen[0]["filter[checkOutDate][gte]"] == "2026-12-01" and "checked_out" in seen[0]["filter[status][in]"]


def test_month_math_spreads_income_over_nights_and_takes_fee():
    from zkbot.store import Store
    S = Store(":memory:")
    now = NOW
    # 3 nights 11-29 -> 12-02: the nights of 11-29 and 11-30 are November's, 12-01 is December's
    ow.save_money(S.db, [rec("R1", "L1", "2026-11-29", "2026-12-02", 330, cleaning=30, channel_fee=60),
                         rec("R2", "L1", "2026-12-10", "2026-12-12", 200, cleaning=40)], date(2026, 11, 1), date(2026, 12, 31), now)
    ow.set_terms(S.db, "L1", 20, None)
    ow.add_expense(S.db, "L1", date(2026, 12, 5), "priemones", "Tualetinis popierius", 12.5, None, now)
    nov, dec = ow.months(S.db, {"L1": {"L1"}}, date(2026, 11, 1), 2, by_check_in=False)
    assert nov.nights == 2 and round(nov.income, 2) == 220 and nov.cleanings == 0
    assert dec.nights == 3 and round(dec.income, 2) == 310 and dec.cleanings == 2 and dec.cleaning == 70
    assert round(dec.gross, 2) == 330          # 110 + 200 + a third of the channel fee (20)
    # fee: 20 % of everything guests paid (before the channel's commission)
    assert round(nov.admin_fee, 2) == 52 and round(dec.admin_fee, 2) == 66
    assert dec.expenses == 12.5
    assert round(dec.net, 2) == round(310 - 70 - 66 - 12.5, 2)
    assert round(dec.occupancy, 3) == round(3 / 31, 3)
    # per stay, the same rule
    r = dict(S.db.execute("SELECT * FROM owner_money WHERE id='R1'").fetchone())
    f = ow.stay_figures(r, ow.Terms(20, None))
    assert round(f["fee"], 2) == round(0.2 * 390, 2) and round(f["gross"], 2) == 390
    # a fixed cleaning price replaces the guest's cleaning fee
    ow.set_terms(S.db, "L1", 15, 25)
    dec = ow.months(S.db, {"L1": {"L1"}}, date(2026, 12, 1), 1, by_check_in=False)[0]
    assert dec.cleaning == 50
    # Guesty no longer returns R2 (cancelled): it disappears
    ow.save_money(S.db, [rec("R1", "L1", "2026-11-29", "2026-12-02", 330)], date(2026, 12, 1), date(2026, 12, 31), now)
    assert ow.months(S.db, {"L1": {"L1"}}, date(2026, 12, 1), 1, by_check_in=False)[0].stays == 1


def test_money_goes_to_the_check_in_month_and_later_months_say_so():
    from zkbot.store import Store
    S = Store(":memory:")
    # 61 nights from 11-20 to 01-20, paid 2440 (cleaning 40); the fee is taken in November, once
    ow.save_money(S.db, [rec("R1", "L1", "2026-11-20", "2027-01-20", 2440, cleaning=40, acc=2400)],
                  date(2026, 11, 1), date(2027, 1, 31), NOW)
    ow.set_terms(S.db, "L1", 20, None)
    nov, dec, jan = ow.months(S.db, {"L1": {"L1"}}, date(2026, 11, 1), 3)
    assert nov.income == 2440 and nov.stays == 1 and nov.cleaning == 40
    assert round(nov.admin_fee, 2) == 488
    assert nov.nights == 11 and nov.forward_nights == 50 and round(nov.adr, 2) == round(2400 / 61, 2)
    assert dec.income == 0 and dec.admin_fee == 0 and dec.nights == 31 and dec.occupancy == 1
    assert dec.prior_nights == 31 and round(dec.prior_income) == round(2440 * 31 / 61)
    assert jan.prior_nights == 19 and jan.forward_nights == 0
    # spread over the nights instead, the same stay pays a part every month
    n2, d2, j2 = ow.months(S.db, {"L1": {"L1"}}, date(2026, 11, 1), 3, by_check_in=False)
    assert round(n2.income + d2.income + j2.income, 2) == 2440 and d2.prior_nights == 0


def test_plural_and_money_format():
    from zkbot.web.owner_views import plural
    assert [plural(n, "valymas", "valymai", "valymų") for n in (1, 2, 10, 11, 21, 25)] == \
        ["valymas", "valymai", "valymų", "valymų", "valymas", "valymai"]
    assert ow.eur(1234.5) == "1\u00a0234,50\u00a0€" and ow.eur(-3) == "−3,00\u00a0€"


def test_owner_sees_only_own_apartment_and_admin_can_preview(env):
    c, store, pushes = env
    ow.save_money(store.db, [rec("R1", "L1", "2026-11-28", "2026-12-03", 500, cleaning=50, channel="bookingcom"),
                             rec("R9", "L2", "2026-12-04", "2026-12-06", 900)], date(2026, 11, 1), date(2027, 1, 31), NOW)
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    page = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text
    pin = page.split('class="pin">')[1].split("<")[0]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20", "valymas-L1": ""})
    c.post("/admin/islaidos", data={"butas": "L1", "diena": "2026-12-05", "kategorija": "priemones",
                                    "aprasas": "Tualetinis popierius", "suma": "12,40"})
    assert "Tualetinis popierius" in c.get("/admin/islaidos?men=2026-12").text
    assert "Petras" in c.get("/admin/savininkai").text
    # the administrator sees exactly the owner's page
    prev = c.get(f"/savininkas?kaip={pid}").text
    assert "Taip mato savininkas" in prev and "Jums lieka" in prev and "Tualetinis popierius" in prev
    c.get("/atsijungti")

    assert login(c, pin).headers["location"] == "/"
    assert c.get("/", follow_redirects=False).headers["location"] == "/savininkas"
    home = c.get("/savininkas?men=2026-12").text
    assert "Jums lieka" in home and "Tualetinis popierius" in home and "Booking.com" in home
    assert "Krokuvos" not in home and "Taip mato savininkas" not in home
    # someone else's apartment can't be picked, and admin pages stay closed
    assert "Krokuvos" not in c.get("/savininkas?butas=L2").text
    assert c.get("/savininkas?kaip=1", follow_redirects=False).status_code == 200  # own session wins, own data
    assert c.get("/admin/savininkai", follow_redirects=False).status_code in (303, 401, 404)
    assert c.get("/admin/islaidos", follow_redirects=False).status_code in (303, 401, 404)
    stays = c.get("/savininkas/rezervacijos?men=2026-11").text   # listed by check-in month
    assert "11-28 – 12-03" in stays and "Booking.com" in stays
    assert "11-28 – 12-03" not in c.get("/savininkas/rezervacijos?men=2026-12").text
    cal = c.get("/savininkas/kalendorius").text
    assert 'id="owncal"' in cal and "Gruodis 2026" in cal and "r-guest" in cal and "Krokuvos" not in cal
    assert c.get("/darbas/A").status_code == 404     # not a cleaner


def test_task_for_owner(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    pin = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text.split('class="pin">')[1].split("<")[0]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20"})
    tid = tk.create(store.db, "L1", "Nupirkti naują virdulį", "Senasis sugedo", "technika", False, None, "", NOW)
    c.post(f"/admin/uzduotys/{tid}", data={"title": "Nupirkti naują virdulį", "assignee": str(pid), "status": "nauja",
                                           "kind": "technika"})
    assert tk.get(store.db, tid).assignee_id == pid
    assert any(cid == pid and m["url"] == f"/savininkas/uzduotys/{tid}" for cid, m in pushes)
    other = tk.create(store.db, "L1", "Pakeisti lemputę", "", "elektra", False, None, "", NOW)
    c.get("/atsijungti")
    login(c, pin)
    lst = c.get("/savininkas/uzduotys").text
    assert "Nupirkti naują virdulį" in lst and "Pakeisti lemputę" not in lst
    assert c.get(f"/savininkas/uzduotys/{other}").status_code == 404
    assert c.get(f"/uzduotys/{tid}", follow_redirects=False).headers["location"] == f"/savininkas/uzduotys/{tid}"
    c.post(f"/savininkas/uzduotys/{tid}/atlikta", data={"note": "Nupirkau"})
    assert tk.get(store.db, tid).status == "atlikta"


def test_scheduler_backfills_money_once_then_keeps_a_short_window(tmp_path):
    from zkbot.store import Store
    from zkbot.web.server import Scheduler
    asked = []

    def fetch(*a, **k):
        raise AssertionError("not used here")
    fetch.money = lambda a, b: asked.append((a, b)) or [rec(f"R{a}", "L1", a, b, 100)]
    s = Scheduler(tmp_path / "db.sqlite", fetch, pusher=None)
    store = Store(tmp_path / "db.sqlite")
    s.sync_owner_money(store, NOW)
    first = date.fromisoformat(asked[0][0])
    assert (NOW.date() - first).days == ow.MONEY_BACKFILL_DAYS and store.meta("owner_money_backfill") == ow.BACKFILL
    assert asked[-1][1] == (NOW.date() + timedelta(days=ow.MONEY_FUTURE_DAYS)).isoformat()
    n = len(asked)
    s.sync_owner_money(store, NOW)          # not due yet
    assert len(asked) == n
    s.next_money = 0
    s.sync_owner_money(store, NOW)
    assert (NOW.date() - date.fromisoformat(asked[n][0])).days == ow.MONEY_PAST_DAYS
    # a failing Guesty call is recorded, not raised
    fetch.money = lambda a, b: (_ for _ in ()).throw(RuntimeError("429"))
    s.next_money = 0
    s.sync_owner_money(store, NOW)
    assert "429" in store.meta("owner_money_error")


def test_no_comparison_without_last_years_data_and_revpar_over_all_apartments(env):
    c, store, _ = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1", "L2"], "fee-L1": "20", "fee-L2": "20"})
    # data only from mid-December 2025: December 2026 must not be compared with it
    ow.save_money(store.db, [rec("O1", "L1", "2025-12-20", "2025-12-22", 50),
                             rec("N1", "L1", "2026-12-02", "2026-12-12", 1000), rec("N2", "L2", "2026-12-02", "2026-12-12", 1000)],
                  date(2025, 1, 1), date(2027, 12, 31), NOW)
    page = c.get(f"/savininkas?kaip={pid}&men=2026-12&butas=visi").text
    assert "lyginant su 2025" not in page and "Metai palyginus" in page
    m = ow.months(store.db, {"L1": {"L1"}, "L2": {"L2"}}, date(2026, 12, 1), 1)[0]
    assert round(m.revpar, 2) == round(2000 / 31, 2) and round(m.occupancy, 3) == round(20 / 62, 3)
    # future months with nothing booked are not listed under "Jau užsakyta"
    assert "Kovas 2027" not in page


def test_owner_asks_for_own_stay_and_admin_confirms(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    pin = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text.split('class="pin">')[1].split("<")[0]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20"})
    ow.save_money(store.db, [rec("G1", "L1", "2026-12-20", "2026-12-24", 400)], date(2026, 12, 1), date(2027, 1, 31), NOW)
    c.get("/atsijungti")
    login(c, pin)
    # taken nights are refused, free ones are asked for
    r = c.post("/savininkas/kalendorius", data={"butas": "L1", "nuo": "2026-12-22", "iki": "2026-12-26"}, follow_redirects=False)
    assert "klaida=uzimta" in r.headers["location"]
    r = c.post("/savininkas/kalendorius", data={"butas": "L1", "nuo": "2026-11-20", "iki": "2026-11-22"}, follow_redirects=False)
    assert "klaida=datos" in r.headers["location"]
    r = c.post("/savininkas/kalendorius", data={"butas": "L1", "nuo": "2026-12-24", "iki": "2026-12-27", "svieciai": "2",
                                                "pastaba": "Kalėdos"}, follow_redirects=False)
    assert "ok=1" in r.headers["location"]
    assert any(cid is None and "Savininko rezervacija" in m["title"] for cid, m in pushes)
    cal = c.get("/savininkas/kalendorius?butas=L1").text
    assert "Laukia patvirtinimo" in cal and "r-pend" in cal
    assert c.post("/savininkas/kalendorius", data={"butas": "L2", "nuo": "2026-12-28", "iki": "2026-12-29"}).status_code == 404
    bid = ow.bookings(store.db, {"L1"}, date(2026, 12, 1), date(2027, 1, 1))[0]["id"]
    c.get("/atsijungti")
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    assert "Kalėdos" in c.get("/admin/savininkai/rezervacijos").text
    c.post(f"/admin/savininkai/rezervacijos/{bid}", data={"veiksmas": "patvirtinti", "pastaba": "Gero poilsio"})
    assert ow.booking(store.db, bid)["status"] == "patvirtinta"
    assert any(cid == pid and m["title"] == "Jūsų rezervacija patvirtinta" for cid, m in pushes)
    cal = c.get(f"/savininkas/kalendorius?kaip={pid}&butas=L1").text
    assert "r-own" in cal and "Patvirtinta" in cal


def test_owner_reservation_is_written_to_guesty(tmp_path):
    calls = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": 86400})
        calls.append((req.method, req.url.path, req.content and __import__("json").loads(req.content)))
        if req.url.path == "/v1/owners/listings/L1/ownerships":
            return httpx.Response(200, json={"ownerships": [{"ownerId": "O-small", "share": 20},
                                                            {"ownerId": "O-big", "share": 80}]})
        if req.url.path == "/v1/reservations-v3/owner/confirmed":
            return httpx.Response(200, json={"reservationId": "GR1", "status": "confirmed"})
        if req.url.path == "/v1/reservations-v3/GR1/status":
            return httpx.Response(200, json={})
        return httpx.Response(422, json={"error": {"message": "nope"}})

    g = make(tmp_path, handler, Clock())
    assert g.create_owner_reservation("L1", "2026-12-24", "2026-12-27", 2, "Kalėdos") == "GR1"
    method, path, body = calls[-1]
    assert method == "POST" and body["listingId"] == "L1" and body["source"] == "owner"
    assert body["checkInDateLocalized"] == "2026-12-24" and body["checkOutDateLocalized"] == "2026-12-27"
    assert body["creationInfo"] == {"owner": {"_id": "O-big"}} and body["guestsCount"] == 2
    assert body["notes"] == {"other": "Kalėdos"}
    g.cancel_reservation("GR1")
    assert calls[-1] == ("PUT", "/v1/reservations-v3/GR1/status", {"status": "canceled", "canceledBy": "OWNER"})
    import pytest
    from zkbot.guesty import GuestyWriteError
    with pytest.raises(GuestyWriteError, match="nope"):
        g.send("POST", "/kita", {})
    # the owner's own stays earn nothing and stay out of the money
    assert money_record({"_id": "R9", "listingId": "L1", "checkInDateLocalized": "2026-12-24",
                         "checkOutDateLocalized": "2026-12-27", "source": "owner"}) is None


def test_admin_approval_creates_and_cancel_cancels_owner_reservation_in_guesty(tmp_path):
    from fastapi.testclient import TestClient
    from zkbot.store import Store
    from zkbot.web.app import Ctx, create_app

    class Writer:
        def __init__(self):
            self.made, self.canceled, self.fail = [], [], False

        def create_owner_reservation(self, lid, a, b, guests, note=""):
            if self.fail:
                raise RuntimeError("422: dates not available")
            self.made.append((lid, a, b, guests, note))
            return f"GR{len(self.made)}"

        def cancel_reservation(self, gid, by="OWNER"):
            self.canceled.append((gid, by))

    store = Store(":memory:", check_same_thread=False)
    pushes, syncs = [], []
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB", lambda cid, m: pushes.append((cid, m)) or 1,
              lambda: syncs.append(1), now=lambda: NOW, secure_cookies=False)
    w = ctx.guesty_writer = Writer()
    c = TestClient(create_app(ctx))
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"]})
    b1 = ow.add_booking(store.db, "L1", pid, date(2026, 12, 24), date(2026, 12, 27), 2, "Kalėdos", NOW)
    b2 = ow.add_booking(store.db, "L1", pid, date(2027, 1, 10), date(2027, 1, 12), 1, "", NOW)

    assert "Patvirtinti ir įvesti į Guesty" in c.get("/admin/savininkai/rezervacijos").text
    c.post(f"/admin/savininkai/rezervacijos/{b1}", data={"veiksmas": "patvirtinti"})
    assert w.made == [("L1", "2026-12-24", "2026-12-27", 2, "Kalėdos")] and syncs
    assert ow.booking(store.db, b1)["status"] == "patvirtinta" and ow.booking(store.db, b1)["guesty_id"] == "GR1"

    # Guesty refuses: the stay keeps waiting, the admin sees why and may approve without Guesty
    w.fail = True
    r = c.post(f"/admin/savininkai/rezervacijos/{b2}", data={"veiksmas": "patvirtinti"}, follow_redirects=False)
    assert r.headers["location"].endswith(f"klaida={b2}")
    assert ow.booking(store.db, b2)["status"] == "laukia"
    page = c.get(r.headers["location"]).text
    assert "dates not available" in page and "Patvirtinti be Guesty" in page
    c.post(f"/admin/savininkai/rezervacijos/{b2}", data={"veiksmas": "be_guesty"})
    assert ow.booking(store.db, b2)["status"] == "patvirtinta" and ow.booking(store.db, b2)["guesty_id"] == ""

    # the owner cancels: Guesty is canceled too
    pin = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text.split('class="pin">')[1].split("<")[0]
    c.get("/atsijungti")
    login(c, pin)
    c.post(f"/savininkas/kalendorius/{b1}/atsaukti")
    assert w.canceled == [("GR1", "OWNER")] and ow.booking(store.db, b1)["status"] == "atsaukta"
    c.post(f"/savininkas/kalendorius/{b2}/atsaukti")
    assert w.canceled == [("GR1", "OWNER")]   # never made in Guesty, nothing to cancel


def test_home_shows_statement_by_check_in_and_analytics_by_nights(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20"})
    ow.save_money(store.db, [rec("R1", "L1", "2026-11-20", "2027-01-20", 2440, cleaning=40, acc=2400)],
                  date(2026, 11, 1), date(2027, 1, 31), NOW)
    dec = c.get(f"/savininkas?kaip={pid}&men=2026-12").text
    assert "apskaita pagal atvykimą" in dec and "Uždirbta per šio mėnesio naktis" in dec
    assert "31 naktis" in dec and "1 240 €" in dec      # carried from November
    assert "Uždirbta kas mėnesį · pagal naktis" in dec
    assert "Pagal naktis" in dec and dec.count("class=\"om") >= 24   # both statements, one shown at a time


def test_administrator_who_owns_apartments_switches_sides_in_one_tap(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Linas"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    pin = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text.split('class="pin">')[1].split("<")[0]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20"})
    store.db.execute("UPDATE cleaners SET roles='admin,savininkas' WHERE id=?", (pid,))
    store.db.commit()
    ow.save_money(store.db, [rec("R1", "L1", "2026-12-01", "2026-12-04", 300)], date(2026, 11, 1), date(2027, 1, 31), NOW)
    c.get("/atsijungti")

    # the PIN opens the administration, with a way to the own apartments on every screen
    assert login(c, pin).headers["location"] == "/admin"
    assert "/perjungti/savininkas" in c.get("/admin").text
    more = c.get("/admin/daugiau").text
    assert "<b>Savininkas</b>" in more and "/perjungti/savininkas" in more
    r = c.get("/perjungti/savininkas", follow_redirects=False)
    assert r.headers["location"] == "/savininkas"
    home = c.get("/savininkas?men=2026-12").text
    assert "Jums lieka" in home and "Taip mato savininkas" not in home and "/perjungti/valdymas" in home
    # they can ask for their own stay like any owner
    r = c.post("/savininkas/kalendorius", data={"butas": "L1", "nuo": "2026-12-20", "iki": "2026-12-22"},
               follow_redirects=False)
    assert "ok=1" in r.headers["location"]
    # next time they land where they were
    c.get("/atsijungti")
    assert login(c, pin).headers["location"] == "/savininkas"
    assert c.get("/", follow_redirects=False).headers["location"] == "/savininkas"
    assert c.get("/perjungti/valdymas", follow_redirects=False).headers["location"] == "/admin"
    assert c.get("/", follow_redirects=False).headers["location"] == "/admin"
    c.get("/atsijungti")
    assert login(c, pin).headers["location"] == "/admin"
    # an owner without admin rights has no switch
    store.db.execute("UPDATE cleaners SET roles='savininkas' WHERE id=?", (pid,))
    store.db.commit()
    c.get("/atsijungti")
    login(c, pin)
    assert "/perjungti/valdymas" not in c.get("/savininkas").text
    assert c.get("/perjungti/valdymas", follow_redirects=False).status_code == 404


def test_owner_with_apartments_in_two_cities_picks_a_city_and_compares_them(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius"),
                         ("L3", "Savanorių 5", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1", "L2", "L3"]})
    ow.save_money(store.db, [rec("K1", "L1", "2026-12-01", "2026-12-04", 300), rec("K2", "L3", "2026-12-05", "2026-12-07", 200),
                             rec("V1", "L2", "2026-12-02", "2026-12-03", 150)], date(2026, 11, 1), date(2027, 1, 31), NOW)
    home = c.get(f"/savininkas?kaip={pid}&men=2026-12&butas=visi").text
    assert "Pagal miestą" in home and "Visi: Kaunas" in home and "m%3AVilnius" in home
    kaunas = c.get(f"/savininkas?kaip={pid}&men=2026-12&butas=m:Kaunas").text
    assert "Kaunas · 2" in kaunas and "Pagal miestą" not in kaunas
    # only Kaunas' money: 300 + 200 paid, Vilnius' 150 left out
    assert "500,00" in kaunas.split("Užsakymo pajamos")[1][:200]
    # the calendar opens the city's first apartment
    cal = c.get(f"/savininkas/kalendorius?kaip={pid}&butas=m:Vilnius").text
    assert 'name="butas" value="L2"' in cal


def test_how_the_guest_paid():
    from zkbot.guesty import payment_kind
    pay = lambda method, amount=100, status="SUCCEEDED": {"status": status, "amount": amount,
                                                          "paymentMethod": {"method": method}}
    assert payment_kind({"source": "manual", "money": {"payments": [pay("CASH")]}}) == "grynais"
    assert payment_kind({"source": "manual", "money": {"payments": [pay("BANK_TRANSFER", 300), pay("CASH", 50)]}}) == "pavedimas"
    assert payment_kind({"source": "manual", "money": {"payments": [pay("CASH", 500, "FAILED")]}}) == ""
    assert payment_kind({"source": "website", "money": {"payments": [pay("STRIPE")]}}) == "kortele"
    assert payment_kind({"source": "airbnb2", "money": {}}) == "platforma"
    assert payment_kind({"source": "Booking.com", "money": {"payments": []}}) == "platforma"
    assert payment_kind({"source": "Booking.com", "money": {"payments": [pay("CASH")]}}) == "grynais"   # paid at the door
    assert payment_kind({"source": "manual", "money": {}}) == ""


def test_owner_sees_how_guests_paid(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"]})
    ow.save_money(store.db, [dict(rec("A", "L1", "2026-11-01", "2026-11-04", 300), pay="platforma"),
                             dict(rec("B", "L1", "2026-11-10", "2026-11-12", 100, channel="manual"), pay="grynais"),
                             rec("C", "L1", "2026-11-20", "2026-11-21", 100, channel="manual")],
                  date(2026, 11, 1), date(2026, 12, 31), NOW)
    home = c.get(f"/savininkas?kaip={pid}&men=2026-11").text
    assert "Kaip sumokėta" in home and "Per platformą" in home and "Grynaisiais" in home and "Nenurodyta" in home
    assert "60 %" in home.split("Kaip sumokėta")[1]           # 300 of 500
    assert "Mokėjimo būdai per 12 mėn." in c.get("/admin/savininkai").text


def test_stay_invoice_lines_and_payments():
    from zkbot.guesty import money_details
    r = {"money": {"invoiceItems": [{"title": "Accommodation fare", "amount": 300, "type": "ACCOMMODATION_FARE"},
                                    {"title": "Late check-out", "amount": 20, "type": "ADDITIONAL"},
                                    {"title": "Pet fee", "amount": 15},
                                    {"title": "City tax", "amount": 6, "isTax": True}],
                   "payments": [{"status": "SUCCEEDED", "amount": 321, "paidAt": "2026-11-02T10:00:00Z",
                                 "paymentMethod": {"method": "BANK_TRANSFER"}},
                                {"status": "FAILED", "amount": 5, "paymentMethod": {"method": "CASH"}}]}}
    d = money_details(r)
    assert [i["title"] for i in d["items"]] == ["Accommodation fare", "Late check-out", "Pet fee", "City tax"]
    assert d["items"][3]["tax"] and not d["items"][1]["tax"]
    assert d["payments"] == [{"kind": "pavedimas", "amount": 321.0, "date": "2026-11-02"}]


def test_owner_stays_show_payment_and_extras(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"]})
    details = {"items": [{"title": "Accommodation fare", "amount": 300, "tax": False},
                         {"title": "Late check-out", "amount": 20, "tax": False},
                         {"title": "City tax", "amount": 6, "tax": True}],
               "payments": [{"kind": "grynais", "amount": 326, "date": "2026-11-10"}]}
    ow.save_money(store.db, [dict(rec("B", "L1", "2026-11-10", "2026-11-12", 320, channel="manual"),
                                  pay="grynais", details=details)],
                  date(2026, 11, 1), date(2026, 12, 31), NOW)
    page = c.get(f"/savininkas/rezervacijos?kaip={pid}&men=2026-11").text
    assert "grynaisiais" in page and "Sąskaita ir mokėjimai" in page
    assert "Late check-out" in page and "City tax" in page and "(mokestis)" in page


def test_cancelled_cleaning_is_not_charged_to_the_owner(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas")])
    pid = int(c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
              .headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20", "valymas-L1": "35"})
    ow.save_money(store.db, [rec("X1", "L1", "2026-11-03", "2026-11-06", 300),
                             rec("X2", "L1", "2026-11-10", "2026-11-12", 200)], date(2026, 11, 1), date(2026, 12, 31), NOW)
    m = ow.months(store.db, {"L1": {"L1"}}, date(2026, 11, 1), 1)[0]
    assert m.cleanings == 2 and m.cleaning == 70
    # the guest stayed on under a new direct booking: the admin called off X1's cleaning
    store.db.execute("""INSERT INTO jobs (reservation_id, listing_id, listing_name, city, window_start, window_end,
                        priority, status, updated_at) VALUES ('X1','L1','D','Kaunas','2026-11-06T11:00','2026-11-06T15:00',
                        'iprastas','atsaukta','2026-11-05')""")
    store.db.commit()
    m = ow.months(store.db, {"L1": {"L1"}}, date(2026, 11, 1), 1)[0]
    assert m.cleanings == 1 and m.cleaning == 35 and m.stays == 2
    page = c.get(f"/savininkas/rezervacijos?kaip={pid}&men=2026-11").text
    assert page.count("(nebuvo, atšauktas)") == 1


def test_booking_payout_still_holds_the_commission():
    # price and 12 % commission of a real stay; the city tax is an example
    f = ow.stay_figures(rec("R", "L1", "2026-12-20", "2027-01-31", 3098.20, channel_fee=366.74, taxes=42,
                            channel="Booking.com"), ow.Terms(15, 30))
    assert [round(f[k], 2) for k in ("gross", "channel_fee", "fee", "net")] == [3056.20, 496.23, 458.43, 2071.54]
    # Airbnb pays out what is left after its commission
    f = ow.stay_figures(rec("R", "L1", "2026-12-20", "2026-12-22", 161.82, channel_fee=35.91), ow.Terms(15, 30))
    assert round(f["gross"], 2) == 197.73 and round(f["income"], 2) == 161.82


def test_reservation_notes_come_with_the_money_and_never_hold_it_up(tmp_path):
    broken = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": 86400})
        if req.url.path == "/v1/reservations-v3/search":
            if broken:
                return httpx.Response(400, json={})
            assert req.url.params["filter[checkOut][gte]"] == "2026-11-30"
            return httpx.Response(200, json={"results": [{"reservationId": "R1", "notes": {
                "other": " Reikia sąskaitos ", "keyCode": "1234", "specialRequests": "late", "cleaning": "lovelė"}}]})
        return httpx.Response(200, json={"results": [
            {"_id": i, "listingId": "L1", "checkInDateLocalized": "2026-12-01", "checkOutDateLocalized": "2026-12-03",
             "money": {"hostPayout": 100}} for i in ("R1", "R2")]})

    g = make(tmp_path, handler, Clock())
    assert [r["notes"] for r in g.money_and_notes("2026-12-01", "2026-12-31")] == ["Reikia sąskaitos", None]
    broken.append(1)
    out = g.money_and_notes("2026-12-01", "2026-12-31")
    assert [r["payout"] for r in out] == [100, 100] and out[0]["notes"] is None


def test_vat_in_the_price_is_income_and_the_city_tax_is_not():
    # a real Booking.com stay: 290 for four nights with 21 % VAT inside, and 16 of city tax
    def stay(*items):
        r = money_record({"_id": "R", "listingId": "L1", "checkInDateLocalized": "2026-10-13",
                          "checkOutDateLocalized": "2026-10-17", "source": "Booking.com", "money": {
                              "hostPayout": 306, "totalTaxes": 66.33, "hostServiceFee": 34.8, "invoiceItems": [
                                  {"title": "Accommodation fare", "amount": 239.67}, *items]}})
        return ow.stay_figures(r, ow.Terms(15, 40))

    city = {"title": "City tax", "type": "CITY_TAX", "amount": 16, "isTax": True}
    f = stay({"title": "VAT", "type": "TAX", "amount": 50.33, "isTax": True}, city)
    assert [round(f[k], 2) for k in ("gross", "channel_fee", "fee", "net")] == [290, 47.29, 43.5, 159.21]
    assert round(stay({"title": "Taxes", "normalType": "VAT", "amount": 50.33, "isTax": True}, city)["gross"], 2) == 290
    assert round(stay({"title": "PVM 21 %", "amount": 50.33, "isTax": True}, city)["gross"], 2) == 290
    assert round(stay({"title": "Private transfer", "amount": 0}, city)["gross"], 2) == 239.67


def test_commission_of_an_older_reservation_without_its_tax_breakdown():
    def fee(**money):
        return money_record({"_id": "R", "listingId": "L1", "checkInDateLocalized": "2026-11-29",
                             "checkOutDateLocalized": "2026-12-01", "source": "Booking.com",
                             "money": {"hostPayout": 200, **money}})["channel_fee"]
    assert fee(hostServiceFeeIncTax=0, hostServiceFee=24) == 24
    assert fee(hostServiceFeeIncTax=29.04, hostServiceFee=24) == 24
    assert fee(hostServiceFeeIncTax=29.04) == 29.04
    assert fee(hostServiceFee=24) == 24
    assert fee(hostServiceFeeIncTax=0, hostServiceFee=0) == 0


def test_booking_keeps_its_payment_fee_and_vat_too():
    # two real payouts: 258.71 and 832.19 reached the bank, the city tax among them
    for payout, taxes, commission, came in ((306, 16, 34.8, 258.71), (987, 36, 114.12, 832.19)):
        r = rec("R", "L1", "2026-12-12", "2026-12-21", payout, taxes=taxes, channel_fee=commission, channel="Booking.com")
        assert round(payout - ow.channel_fee(r), 2) == came
    assert ow.channel_fee(rec("R", "L1", "2026-12-12", "2026-12-21", 100, channel_fee=18, channel="airbnb2")) == 18


def test_a_missing_booking_commission_is_guessed_from_the_apartments_other_stays(env):
    c, store, _ = env
    def b(rid, lid, day, fee):
        return rec(rid, lid, f"2026-11-{day:02}", f"2026-11-{day + 1:02}", 200, channel_fee=fee, channel="Booking.com")
    stays = [b("A1", "L1", 1, 24), b("A2", "L1", 3, 24), b("A3", "L1", 5, 30), b("A0", "L1", 7, 0),
             b("B1", "L2", 1, 0), rec("C", "L1", "2026-11-09", "2026-11-10", 200, channel="airbnb2")]
    ow.sync_money(store, lambda lo, hi: [r for r in stays if lo <= r["check_out"] <= hi], NOW.date(), NOW)
    got = {r["id"]: r for r in store.db.execute("SELECT * FROM owner_money")}
    assert {k: ow.guessed(r) for k, r in got.items()} == {"A1": 0, "A2": 0, "A3": 0, "A0": 12, "B1": 12, "C": 0}
    assert ow.channel_fee(got["A0"]) == ow.channel_fee(got["A1"]) == 32.43 and ow.channel_fee(got["C"]) == 0
    # once Guesty has it, the guess is gone
    stays[3]["channel_fee"] = 30
    ow.sync_money(store, lambda lo, hi: [r for r in stays if lo <= r["check_out"] <= hi], NOW.date(), NOW)
    assert ow.guessed(store.db.execute("SELECT * FROM owner_money WHERE id='A0'").fetchone()) == 0


def test_notes_on_payments_are_read_one_stay_at_a_time(env, tmp_path):
    c, store, _ = env
    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": 86400})
        assert req.url.path == "/v1/payments" and req.url.params["reservationId"] == "R1"
        return httpx.Response(200, json={"payments": [
            {"amount": 50, "status": "SUCCEEDED", "paidAt": "2026-10-20T10:00:00Z", "note": " antra\n dalis "},
            {"amount": 50, "status": "SUCCEEDED", "paidAt": "2026-10-10T10:00:00Z", "note": "avansas"},
            {"amount": 9, "status": "CANCELLED", "note": "ne"}, {"amount": 7, "status": "SUCCEEDED"}]})
    got = make(tmp_path, handler, Clock()).payment_notes("R1")
    assert [(n["date"], n["note"]) for n in got] == [("2026-10-20", "antra dalis"), ("2026-10-10", "avansas")]

    def stay(rid, *kinds):
        return dict(rec(rid, "L1", "2026-10-20", "2026-10-22", 100, channel="manual"), details={"items": [], "payments": [
            {"kind": k, "amount": 50, "date": d} for k, d in zip(kinds, ("2026-10-10", "2026-10-20"))]})
    stays, asked = [stay("R1", "pavedimas", "grynais"), stay("R2", "kortele")], []
    def ask(rid):
        asked.append(rid)
        return got
    run = lambda ask: ow.sync_money(store, lambda lo, hi: [r for r in stays if lo <= r["check_out"] <= hi], date(2026, 12, 1), NOW, ask)
    notes = lambda: [p["note"] for p in ow.payments(store.db.execute("SELECT * FROM owner_money WHERE id='R1'").fetchone())]
    run(ask)
    assert asked == ["R1"] and notes() == ["avansas", "antra dalis"]
    run(ask)      # an old stay whose payments are the same is not asked again, and keeps its notes
    assert asked == ["R1"] and notes() == ["avansas", "antra dalis"]
    stays[0]["details"]["payments"].pop()
    def broken(rid):
        raise RuntimeError("404")
    run(broken)   # Guesty's refusal holds nothing up
    assert notes() == ["avansas"] and store.meta("payment_notes_error") == "404"
    run(ask)
    assert asked == ["R1", "R1"] and store.meta("payment_notes_error") == ""


def test_booking_takes_nothing_from_what_the_guest_paid_us():
    r = dict(rec("R", "L1", "2026-12-03", "2026-12-09", 235, channel_fee=24, channel="Booking.com"),
             details=ow.json.dumps({"payments": [{"kind": "pavedimas", "amount": 35, "date": "2026-12-09"}]}))
    assert ow.channel_fee(r) == 32.43 and round(ow.stay_income(r)[1], 2) == 202.57


def test_vat_and_city_tax_that_booking_sent_as_fees_are_not_income():
    from zkbot.guesty import money_record
    def record(*lines, payout=92, taxes=0):
        return money_record({"_id": "R", "listingId": "L", "checkInDateLocalized": "2026-10-02", "checkOutDateLocalized": "2026-10-04",
                             "source": "Booking.com", "money": {"hostPayout": payout, "totalTaxes": taxes, "hostServiceFee": 10, "invoiceItems": [
                                 {"title": t, "normalType": k, "amount": a, "isTax": x} for t, k, a, x in lines]}})
    extra = lambda m: ow.extra_income({**m, "details": json.dumps(m["details"])})
    # 84 for the stay and 8 of city tax, both with VAT taken out into its own line
    m = record(("Accommodation", "AF", 69.42, False), ("City tax", "AFE", 6.61, False), ("VAT", "AFE", 15.97, False))
    assert (m["taxes"], extra(m)) == (8, 0)
    # the tax stands whole
    m = record(("Accommodation", "AF", 134, False), ("City tax", "AFE", 8, False), payout=142)
    assert (m["taxes"], extra(m)) == (8, 0)
    # already among the taxes: not taken off twice
    m = record(("Accommodation", "AF", 84, False), ("City tax", "AFE", 8, False), taxes=8)
    assert (m["taxes"], extra(m)) == (8, 0)
    m = record(("Accommodation", "AF", 84, False), ("City tax", "CT", 8, True), ("Late check-out", "AFE", 20, False), payout=112, taxes=8)
    assert (m["taxes"], extra(m)) == (8, 20)
    # a word that only looks like it
    m = record(("Accommodation", "AF", 80, False), ("Electricity", "AFE", 12, False))
    assert (m["taxes"], extra(m)) == (0, 12)
    # Guesty's tax total has both, and 23.97 - 15.97 is a hair under 8 for a computer
    m = record(("Accommodation", "AF", 68.03, False), ("City tax", "AFE", 8, False), ("VAT", "VAT", 15.97, True), taxes=23.97)
    assert 23.97 - 15.97 < 8 and (m["taxes"], extra(m)) == (8, 0)
