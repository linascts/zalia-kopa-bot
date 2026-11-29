from datetime import date

from zkbot.format_lt import jobs_by_day
from zkbot.turnovers import build_turnovers

LISTINGS = [
    {"_id": "L1", "nickname": "Paupys Suite", "address": {"city": "Vilnius"},
     "timezone": "Europe/Vilnius", "defaultCheckInTime": "15:00", "defaultCheckOutTime": "11:00"},
    {"_id": "L2", "nickname": "Dune Apartment 3", "address": {"city": "Palanga"}},
]


def res(_id, listing, cin, cout, status="confirmed", **kw):
    return {"_id": _id, "listingId": listing, "status": status,
            "checkInDateLocalized": cin, "checkOutDateLocalized": cout, **kw}


def build(rs, frm="2026-12-01", to="2026-12-07"):
    return build_turnovers(rs, LISTINGS, from_day=date.fromisoformat(frm), to_day=date.fromisoformat(to))


def test_same_day_turnover_is_flagged():
    # Both check-outs fall in the week: one job each
    jobs = build([res("A", "L1", "2026-11-28", "2026-12-01"), res("B", "L1", "2026-12-01", "2026-12-03", guestsCount=4)])
    assert [j.reservation_id for j in jobs] == ["A", "B"]
    jobs = build([res("A", "L1", "2026-11-28", "2026-12-01"), res("B", "L1", "2026-12-01", "2026-12-03", guestsCount=4)], to="2026-12-01")
    [a] = jobs
    assert a.reservation_id == "A"
    assert a.next_reservation_id == "B"
    assert a.next_guests == 4
    assert (a.window_start.hour, a.window_end.hour) == (11, 15)
    assert a.priority == "atvyksta_siandien"


def test_short_window_is_urgent():
    jobs = build([
        res("A", "L1", "2026-11-28", "2026-12-01", plannedDeparture="13:00"),
        res("B", "L1", "2026-12-01", "2026-12-03", plannedArrival="14:00"),
    ], to="2026-12-01")
    assert jobs[0].priority == "skubu"
    assert jobs[0].window_hours == 1


def test_no_next_arrival_runs_to_end_of_day():
    [j] = build([res("A", "L2", "2026-11-28", "2026-12-02")])
    assert j.next_reservation_id is None
    assert j.priority == "iprastas"
    assert j.window_end.hour == 23
    assert str(j.window_start.tzinfo) == "Europe/Vilnius"  # default timezone


def test_arrival_days_later_is_normal_priority():
    [a, _] = build([res("A", "L1", "2026-11-28", "2026-12-01"), res("B", "L1", "2026-12-04", "2026-12-06")])
    assert a.next_reservation_id == "B"
    assert a.priority == "iprastas"


def test_cancelled_and_inquiries_are_ignored():
    jobs = build([
        res("A", "L1", "2026-11-28", "2026-12-01", status="canceled"),
        res("B", "L1", "2026-11-28", "2026-12-02", status="inquiry"),
    ])
    assert jobs == []


def test_cancelled_next_booking_does_not_count_as_arrival():
    [a] = build([res("A", "L1", "2026-11-28", "2026-12-01"), res("B", "L1", "2026-12-01", "2026-12-09", status="canceled")])
    assert a.next_reservation_id is None


def test_duplicates_from_overlapping_queries_collapse():
    r = res("A", "L1", "2026-11-28", "2026-12-01")
    assert len(build([r, dict(r)])) == 1


def test_out_of_range_and_unknown_listing_skipped():
    jobs = build([res("A", "L1", "2026-11-20", "2026-11-25"), res("B", "LX", "2026-11-28", "2026-12-01")])
    assert jobs == []


def test_lithuanian_listing():
    jobs = build([res("A", "L1", "2026-11-28", "2026-12-05"), res("B", "L1", "2026-12-05", "2026-12-08", guestsCount=2)])
    text = jobs_by_day(jobs)
    assert "2026-12-05, šeštadienis" in text
    assert "Paupys Suite (Vilnius) 11:00–15:00, atvyksta 2 sv." in text


def test_guesty_times_are_local_wall_clock():
    # Guesty sends the local time with a "Z" suffix: 11:00Z means 11:00 in Vilnius
    [j] = build([{"_id": "A", "listingId": "L1", "status": "confirmed",
                  "checkOutDateLocalized": "2026-12-02", "checkOut": "2026-12-02T11:00:00.000Z"},
                 {"_id": "B", "listingId": "L1", "status": "confirmed",
                  "checkInDateLocalized": "2026-12-02", "checkIn": "2026-12-02T13:00:00.000Z",
                  "checkOutDateLocalized": "2026-12-09", "checkOut": "2026-12-09T11:00:00.000Z"}],
                to="2026-12-02")
    assert j.window_start.strftime("%H:%M") == "11:00"
    assert j.window_end.strftime("%H:%M") == "13:00"  # early check-in upsell
    assert j.priority == "skubu"
    assert str(j.window_start.tzinfo) == "Europe/Vilnius"


def test_later_arrival_shows_its_date_not_just_a_time():
    jobs = build([res("A", "L1", "2026-11-28", "2026-12-01"), res("B", "L1", "2026-12-03", "2026-12-06", guestsCount=5)],
                 to="2026-12-01")
    text = jobs_by_day(jobs)
    assert "11:00–dienos pabaigos, kiti 5 sv. atvyksta 12-03 (ketvirtadienis)" in text
