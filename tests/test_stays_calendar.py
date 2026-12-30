"""Reservations (stays), grouped notifications, any-day view and the calendars."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from zkbot.guesty import normalise_v3
from zkbot.notify import collect
from zkbot.store import Store
from zkbot.sync import sync, sync_stays
from zkbot.turnovers import Stay, build_stays, channel_of, guests_text
from zkbot.web import calendar as cal
from zkbot.web.app import Ctx, create_app

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
D0 = NOW.date()
LISTINGS = [{"_id": "L1", "nickname": "Dovydaitis 94-1B (Aiste)", "address": {"city": "Kaunas"}},
            {"_id": "L2", "nickname": "Kontininku 5A Vila", "address": {"city": "Kunigiškės"}}]


def stay(sid, listing="L1", ci=0, co=2, adults=2, children=0, infants=0, pets=0, channel="booking"):
    d = datetime.combine(D0, datetime.min.time(), tzinfo=TZ)
    return Stay(sid, listing, "Dovydaitis 94-1B" if listing == "L1" else "Kontininku 5A Vila",
                "Kaunas" if listing == "L1" else "Kunigiškės",
                d + timedelta(days=ci, hours=15), d + timedelta(days=co, hours=11), "confirmed", channel,
                adults, children, infants, pets, adults + children + infants)


def window(store, stays):
    return sync_stays(store, stays, checkout_from=D0, checkout_to=D0 + timedelta(days=45),
                      checkin_from=D0, checkin_to=D0 + timedelta(days=45))


# ---- Guesty parsing ---------------------------------------------------------------

def test_v3_guest_breakdown_and_channel_are_kept():
    raw = {"reservationId": "R1", "status": "confirmed", "source": "Booking.com", "channel": "bookingCom",
           "stay": [{"listingId": "L1", "checkIn": "2026-12-03T15:00:00.000Z", "checkOut": "2026-12-05T11:00:00.000Z",
                     "checkInDateLocalized": "2026-12-03", "checkOutDateLocalized": "2026-12-05", "guestsCount": 4,
                     "numberOfGuests": {"numberOfAdults": 2, "numberOfChildren": 1, "numberOfInfants": 1}}]}
    [rec] = normalise_v3(raw)
    assert (rec["adults"], rec["children"], rec["infants"], rec["pets"]) == (2, 1, 1, 0)
    [st] = build_stays([rec], LISTINGS)
    assert st.channel == "booking" and st.nights == 2 and st.guests == 4
    assert st.check_in.hour == 15 and st.check_out.hour == 11  # local wall-clock time
    assert st.listing_name == "Dovydaitis 94-1B (Aiste)" and st.city == "Kaunas"


def test_cancelled_and_unknown_listing_stays_are_skipped():
    base = {"listingId": "L1", "checkIn": "2026-12-03T15:00:00Z", "checkOut": "2026-12-05T11:00:00Z",
            "checkInDateLocalized": "2026-12-03", "checkOutDateLocalized": "2026-12-05"}
    assert build_stays([{**base, "_id": "A", "status": "canceled"},
                        {**base, "_id": "B", "status": "confirmed", "listingId": "NOPE"}], LISTINGS) == []


def test_channels_and_lithuanian_counts():
    assert channel_of({"channel": "airbnb2"}) == "airbnb"
    assert channel_of({"source": "Booking.com"}) == "booking"
    assert channel_of({"source": "manual"}) == "direct"
    assert channel_of({"source": "Something"}) == "other"
    assert guests_text(2, 1, 0) == "2 suaugę, 1 vaikas"
    assert guests_text(1, 2, 1, 1) == "1 suaugęs, 2 vaikai, 1 kūdikis, 1 gyvūnas"
    assert guests_text(11, 0, 0) == "11 suaugusių"
    assert guests_text(2, 1, 1, short=True) == "2+1 vaik.+1 kūd."
    assert cal.nights_text(1) == "1 naktis" and cal.nights_text(3) == "3 naktys" and cal.nights_text(12) == "12 naktų"


# ---- stays sync and notifications -------------------------------------------------------

def setup_store():
    s = Store(":memory:")
    cid = s.add_cleaner("Asta", "h", "Kaunas")
    s.set_property("L1", cid)
    return s, cid


def test_stays_sync_tracks_new_changed_cancelled_but_sends_no_booking_alerts():
    """Cleaners hear about cleanings, not bookings: the stays table stays silent."""
    s, cid = setup_store()
    r = window(s, [stay("A"), stay("X", listing="L2")])
    assert r.initial and s.pending() == []
    r = window(s, [stay("A", children=1), stay("B", ci=3, co=6), stay("X", listing="L2")])
    assert [x.id for x in r.new] == ["B"] and [n.id for _, n in r.changed] == ["A"]
    r = window(s, [stay("A", children=1), stay("X", listing="L2")])
    assert [x.id for x in r.cancelled] == ["B"] and s.get_stay("B").status == "canceled"
    assert s.pending() == []


def test_stay_outside_the_fetched_window_is_not_cancelled():
    s, _ = setup_store()
    window(s, [stay("LONG", ci=-20, co=60)])  # neither check-in nor check-out in range
    r = window(s, [])
    assert r.cancelled == [] and s.get_stay("LONG").status == "confirmed"


def test_morning_sends_each_cleaning_separately_in_date_order():
    from zkbot.turnovers import Turnover
    s, cid = setup_store()
    d = datetime.combine(D0, datetime.min.time(), tzinfo=TZ)
    def tv(rid, day):
        return Turnover(rid, "L1", "Dovydaitis 94-1B (Aiste)", "Kaunas", d + timedelta(days=day, hours=11),
                        d + timedelta(days=day, hours=15), None, None, "iprastas")
    night = NOW.replace(hour=23)
    sync(s, [tv("A", 1)], start=d, end=d + timedelta(days=14), now=night)                # first import
    sync(s, [tv("A", 1), tv("C", 6), tv("B", 3)], start=d, end=d + timedelta(days=14), now=night)
    assert collect(s, night) == []                                                      # quiet hours: wait
    items = collect(s, NOW.replace(day=2, hour=7))
    assert [[p.title] + p.body.split("\n") for p, _ in items] == [
        ["Naujas valymas", "Dovydaitis 94-1B", "Gruodžio 4 d., penktadienis"],
        ["Naujas valymas", "Dovydaitis 94-1B", "Gruodžio 7 d., pirmadienis"]]
    assert len({p.tag for p, _ in items}) == 2                                         # nothing collapses
    for _, done in items:
        done()
    assert collect(s, NOW.replace(day=2, hour=7, minute=5)) == []


def test_cancelled_cleaning_she_was_told_about_is_announced():
    s, cid = setup_store()
    d = datetime.combine(D0, datetime.min.time(), tzinfo=TZ)
    from zkbot.turnovers import Turnover
    t = Turnover("A", "L1", "Dovydaitis 94-1B", "Kaunas", d.replace(hour=11), d.replace(hour=15), None, None, "iprastas")
    sync(s, [t], start=d, end=d + timedelta(days=14), now=NOW)   # first import: she sees it in the app
    sync(s, [], start=d, end=d + timedelta(days=14), now=NOW)
    [(push, done)] = collect(s, NOW)
    assert (push.title + "\n" + push.body).startswith("Atšauktas valymas\nDovydaitis 94-1B\n") and push.cleaner_id == cid
    done()


# ---- calendar layout ---------------------------------------------------------------------

def rows_for(stays, jobs=(), start=D0):
    listings = [{"listing_id": "L1", "listing_name": "Dovydaitis 94-1B (Aiste)", "city": "Kaunas"},
                {"listing_id": "L2", "listing_name": "Kontininku 5A Vila", "city": "Kunigiškės"}]
    return cal.build(listings, stays, jobs, start, today=D0, region_of=lambda c: "Pajūris" if c == "Kunigiškės" else c,
                     job_url=lambda j: f"/darbas/{j.reservation_id}")


def test_bars_follow_the_check_in_and_out_hours_and_are_clipped():
    cols, rows = rows_for([stay("A", ci=1, co=3), stay("P", ci=-2, co=1), stay("F", ci=13, co=20)])
    assert len(cols) == 14 and cols[0].today and cols[0].month
    row = {r.listing_id: r for r in rows}["L1"]
    bars = {b.stay.id: b for b in row.bars}
    # 15:00 check-in starts 15/24 into its day; 11:00 check-out ends 11/24 into its day
    assert bars["A"].left == 1 + 15 / 24 and abs(bars["A"].width - (2 + 11 / 24 - 15 / 24)) < 1e-9
    assert bars["P"].left == 0 and bars["P"].cut_left and abs(bars["P"].width - (1 + 11 / 24)) < 1e-9
    assert bars["F"].cut_right and bars["F"].left + bars["F"].width == 14
    assert bars["A"].label == "2" and bars["A"].channel_label == "Booking.com"
    assert [r.region for r in rows] == ["Kaunas", "Pajūris"]


def test_stays_outside_the_two_weeks_are_not_drawn():
    _, rows = rows_for([stay("OLD", ci=-5, co=-1), stay("LATER", ci=20, co=22)])
    assert all(not r.bars for r in rows)


# ---- web pages -------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB", lambda cid, msg: 1, lambda: None,
              now=lambda: NOW, secure_cookies=False)
    asta = store.add_cleaner("Asta", ctx.pin_hash("4821"), "Kaunas")
    store.set_property("L1", asta)
    store.save_listings([("L1", "Dovydaitis 94-1B (Aiste)", "Kaunas"), ("L2", "Kontininku 5A Vila", "Kunigiškės")])
    from zkbot.turnovers import Turnover
    d = datetime.combine(D0, datetime.min.time(), tzinfo=TZ)
    # Departing stay A (checks out 12-03 11:00), next stay B arrives 12-03 15:00 with a baby
    window(store, [stay("A", ci=-1, co=2, adults=3), stay("B", ci=2, co=5, adults=2, children=1, infants=1),
                   stay("Z", listing="L2", ci=0, co=4)])
    t = Turnover("A", "L1", "Dovydaitis 94-1B", "Kaunas", d + timedelta(days=2, hours=11),
                 d + timedelta(days=2, hours=15), "B", 4, "atvyksta_siandien")
    sync(store, [t], start=d, end=d + timedelta(days=14), now=NOW)
    return TestClient(create_app(ctx)), store


def test_cleaner_can_open_any_day_with_arrows_and_date(env):
    c, _ = env
    c.post("/prisijungti", data={"pin": "4821"})
    today = c.get("/").text
    assert 'id="daypane" data-day="2026-12-01"' in today and "Valymų nėra" in today
    assert 'href="/?d=2026-12-02" data-day="2026-12-02" data-dir="next"' in today and 'type="date"' in today
    assert "KITAS" not in today and "Labas," not in today  # compact header, no "next" block
    day = c.get("/?d=2026-12-03").text
    assert "Dovydaitis 94-1B" in day and "2 suaugę, 1 vaikas, 1 kūdikis" in day and "3 naktys" in day
    assert "Kalendorius" in day
    assert "Rytoj" in c.get("/?d=2026-12-02").text
    assert 'data-day="2026-12-01"' in c.get("/?d=not-a-date").text  # bad input -> today


def test_job_page_shows_departing_and_arriving_stays(env):
    c, _ = env
    c.post("/prisijungti", data={"pin": "4821"})
    page = c.get("/darbas/A").text
    assert "Išvyksta" in page and "Atvyksta" in page
    assert "3 suaugę" in page and "11-30 → 12-03" in page
    assert "2 suaugę, 1 vaikas, 1 kūdikis" in page
    assert "kūdikio lovytę" not in page  # an infant doesn't always need a cot: that comes from the note
    assert "Booking.com" not in page and "Užsakė per" not in page  # channel is not cleaners' business


def test_cleaner_calendar_shows_only_her_properties(env):
    c, _ = env
    c.post("/prisijungti", data={"pin": "4821"})
    page = c.get("/kalendorius").text
    assert "Dovydaitis 94-1B" in page and "(Aiste)" not in page and "Kontininku" not in page
    assert 'id="r-B-2026-12-01"' in page and "2+1 vaik.+1 kūd." in page
    assert 'href="/darbas/A"' in page  # the cleaning chip links to her job
    assert "ch-booking" not in page and "Booking.com" not in page


def test_admin_calendar_shows_all_grouped_and_filters_by_region(env):
    c, _ = env
    assert c.get("/admin/kalendorius", follow_redirects=False).headers["location"] == "/admin/prisijungti"
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get("/admin/kalendorius").text
    assert "Dovydaitis" in page and "Kontininku 5A Vila" in page and "Pajūris" in page
    assert 'href="/admin/darbas/A"' in page
    only = c.get("/admin/kalendorius?regionas=Pajūris").text
    assert "Kontininku 5A Vila" in only and "Dovydaitis 94-1B" not in only
    assert "ch-booking" in page  # the admin still sees channels
    job = c.get("/admin/darbas/A").text
    assert "2 suaugę, 1 vaikas, 1 kūdikis" in job and "Booking.com" in job


def test_no_guest_names_or_contacts_reach_the_pages(env):
    c, store = env
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(stays)")}
    assert not cols & {"guest", "name", "email", "phone"}  # only guest_name, for admin pages (see test_admin_phone)


def test_owner_tag_is_kept_when_names_would_clash():
    listings = [{"listing_id": "A", "listing_name": "Lazunai 4-8 (Aiste)", "city": "Kaunas"},
                {"listing_id": "B", "listing_name": "Lazunai 4-8 (Aiste-2)", "city": "Kaunas"},
                {"listing_id": "C", "listing_name": "Genio 9E-2 (Aiste)", "city": "Kunigiškės"}]
    _, rows = cal.build(listings, [], [], D0, today=D0, region_of=lambda c: c, job_url=lambda j: None)
    assert sorted(r.name for r in rows) == ["Genio 9E-2", "Lazunai 4-8 (Aiste)", "Lazunai 4-8 (Aiste-2)"]


def test_wide_sync_stores_old_and_far_bookings_for_the_calendar():
    s, cid = setup_store()
    window(s, [stay("A")])  # first import
    far, old, near = stay("FAR", ci=90, co=93), stay("OLD", ci=-30, co=-27), stay("NEAR", ci=10, co=12)
    sync_stays(s, [stay("A"), far, old, near], checkout_from=D0 - timedelta(days=60),
               checkout_to=D0 + timedelta(days=180), checkin_from=D0 - timedelta(days=60),
               checkin_to=D0 + timedelta(days=180), notify_from=D0, notify_to=D0 + timedelta(days=45))
    assert s.pending() == []
    assert s.get_stay("FAR") and s.get_stay("OLD") and s.get_stay("NEAR")



def test_cleaner_notes_show_on_the_calendar(env):
    c, store = env
    store.db.execute("UPDATE stays SET cleaner_note='Paruošti kūdikio lovytę' WHERE id='B'")
    store.db.execute("UPDATE stays SET cleaner_note='Paliko daiktų spintoje' WHERE id='A'")
    store.db.commit()
    c.post("/prisijungti", data={"pin": "4821"})
    page = c.get("/kalendorius").text
    assert 'class="bnote"' in page                      # the stays carry a note sign
    assert 'class="mnote"' in page                      # so does the cleaning between them
    assert 'Išvykstantys: Paliko daiktų spintoje&#10;Atvykstantys: Paruošti kūdikio lovytę' in page
    assert '<b>Paruošti kūdikio lovytę</b>' in page     # and the reservation card spells it out
    _, rows = cal.build([{"listing_id": "L1", "listing_name": "Dovydaitis 94-1B", "city": "Kaunas"}],
                        [stay("Q", ci=1, co=3)], [], D0, today=D0, region_of=lambda c: c, job_url=lambda j: None)
    assert rows[0].bars[0].note == ""                   # no note, no sign


def test_cleaner_notes_show_on_the_admin_board(env):
    c, store = env
    store.db.execute("UPDATE stays SET cleaner_note='Paruošti kūdikio lovytę' WHERE id='B'")
    store.db.commit()
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    phone = c.get("/admin?d=2026-12-03", headers={"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148"}).text
    assert 'class="jc-note"' in phone and "Atvykstantys</b>Paruošti kūdikio lovytę" in phone
    desk = c.get("/admin?diena=2026-12-03").text
    assert 'class="cnote"' in desk and "Atvykstantys:</b> Paruošti kūdikio lovytę" in desk
