from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from zkbot.notify import digest_pushes, due_pushes, mark_sent
from zkbot.store import Store
from zkbot.sync import sync
from zkbot.turnovers import Turnover

TZ = ZoneInfo("Europe/Vilnius")
DAY0 = datetime(2026, 12, 1, tzinfo=TZ)


def t(rid, day=1, start=11, end=15, listing="L1"):
    d = DAY0.replace(day=day)
    return Turnover(rid, listing, "Paupys Suite", "Vilnius", d.replace(hour=start), d.replace(hour=end), "N", 2,
                    "atvyksta_siandien")


def setup():
    s = Store(":memory:")
    cid = s.add_cleaner("Asta", "h1", "Vilnius")
    s.set_property("L1", cid)
    return s, cid


def run_sync(s, ts, now):
    return sync(s, ts, start=DAY0, end=DAY0 + timedelta(days=14), now=now)


def test_first_import_is_silent_then_new_jobs_notify_and_escalate():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    assert due_pushes(s, now) == []  # initial import counts as seen

    run_sync(s, [t("A"), t("B", day=2)], now)
    [(job, p)] = due_pushes(s, now)
    assert p.cleaner_id == cid
    assert p.title + "\n" + p.body == "Naujas valymas\nPaupys Suite\nGruodžio 2 d., trečiadienis"
    assert p.url == "/darbas/B" and p.tag == "job-B-naujas"
    mark_sent(s, job, p, now)
    assert due_pushes(s, now + timedelta(minutes=10)) == []

    later = now + timedelta(minutes=31)
    [(job, p)] = due_pushes(s, later)
    assert (p.title + "\n" + p.body).startswith("Primename: naujas valymas\n")
    mark_sent(s, job, p, later)

    later2 = later + timedelta(minutes=31)
    [(job, p)] = due_pushes(s, later2)
    assert p.cleaner_id is None and (p.title + "\n" + p.body).startswith("Asta dar neatidarė valymo")  # admin alert
    mark_sent(s, job, p, later2)
    assert due_pushes(s, later2 + timedelta(hours=3)) == []  # admin alerted once


def test_opening_the_job_stops_reminders():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    run_sync(s, [t("A"), t("B", day=2)], now)
    job = s.get("B")
    job.acked_at = now
    s.upsert(job)
    assert due_pushes(s, now + timedelta(hours=2)) == []


def test_changed_job_needs_new_acknowledgement_and_says_changed():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    s.set_status("A", "priimta")
    run_sync(s, [t("A", end=13)], now)
    [(job, p)] = due_pushes(s, now)
    assert (p.title + "\n" + p.body).startswith("Pakeistas atvykimo laikas\n")
    assert s.get("A").status == "priimta"  # progress kept


def test_each_kind_of_change_gets_its_own_wording():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A", day=3)], now)                        # first import (silent)
    cases = [(t("A", day=3, start=10), "Pakeistas išvykimo laikas"),
             (t("A", day=4, start=10), "Pakeista valymo data"),
             (t("A", day=4, start=10, end=17), "Pakeistas atvykimo laikas")]
    for turnover, wording in cases:
        run_sync(s, [turnover], now)
        [(job, p)] = due_pushes(s, now)
        assert p.title == wording
        mark_sent(s, job, p, now)
        job = s.get("A"); job.acked_at = now; s.upsert(job)  # she opened it


def test_guest_count_change_alone_is_not_an_alert():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    tt = t("A")
    from dataclasses import replace
    run_sync(s, [replace(tt, next_guests=5)], now)
    assert due_pushes(s, now) == [] and s.get("A").next_guests == 5


def test_cancelled_after_being_told_says_so_once():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    run_sync(s, [t("A"), t("B", day=2)], now)
    [(job, p)] = due_pushes(s, now)
    mark_sent(s, job, p, now)                                # she was told about B
    run_sync(s, [t("A")], now)                               # B cancelled
    [(job, p)] = due_pushes(s, now)
    assert (p.title + "\n" + p.body).startswith("Atšauktas valymas\nPaupys Suite\n") and p.url == "/?d=2026-12-02"
    mark_sent(s, job, p, now)
    assert due_pushes(s, now + timedelta(hours=2)) == []     # no reminders for a cancellation


def test_new_then_cancelled_overnight_sends_nothing():
    s, cid = setup()
    night = DAY0.replace(hour=23)
    run_sync(s, [t("A")], night)
    run_sync(s, [t("A"), t("B", day=2)], night)              # booked at night (held)
    run_sync(s, [t("A")], night)                             # and cancelled before morning
    assert due_pushes(s, DAY0.replace(day=2, hour=7)) == []


def test_new_then_changed_overnight_is_still_just_new():
    s, cid = setup()
    night = DAY0.replace(hour=23)
    run_sync(s, [t("A")], night)
    run_sync(s, [t("A"), t("B", day=2)], night)
    run_sync(s, [t("A"), t("B", day=2, end=13)], night)
    [(job, p)] = due_pushes(s, DAY0.replace(day=2, hour=7))
    assert (p.title + "\n" + p.body).startswith("Naujas valymas\n")


def test_quiet_hours_hold_notifications_until_morning():
    s, _ = setup()
    run_sync(s, [t("A")], DAY0)
    night = DAY0.replace(hour=23)
    run_sync(s, [t("A"), t("B", day=2)], night)
    assert due_pushes(s, night) == []
    assert len(due_pushes(s, DAY0.replace(day=2, hour=7, minute=1))) == 1


def test_unassigned_property_gets_no_push_and_cancel_is_reported():
    s, _ = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A")], now)
    run_sync(s, [t("A"), t("C", listing="L2")], now)
    assert s.get("C").cleaner_id is None
    assert due_pushes(s, now) == []
    r = run_sync(s, [t("C", listing="L2")], now)
    assert [j.reservation_id for j in r.cancelled] == ["A"]


def test_evening_digest_once_per_day():
    s, cid = setup()
    run_sync(s, [t("A", day=2), t("B", day=2, start=12)], DAY0)
    evening = DAY0.replace(hour=19, minute=5)
    [p] = digest_pushes(s, evening)
    assert p.cleaner_id == cid and p.title == "Rytoj valymų: 2" and p.body.startswith("Paupys Suite ir kiti\n")
    assert digest_pushes(s, evening + timedelta(minutes=30)) == []
    assert digest_pushes(s, DAY0.replace(hour=18)) == []


def later(rid, day, next_day, nxt="N"):
    d = DAY0.replace(day=day)
    return Turnover(rid, "L1", "Paupys Suite", "Vilnius", d.replace(hour=11), DAY0.replace(day=next_day, hour=15), nxt, 2,
                    "iprastas")


def test_next_guests_moving_between_later_days_is_not_an_alert():
    """A booking a few days after the cleaning is cancelled, so the next guests now come
    two weeks later: nothing changes for the cleaner, so no "Pakeistas atvykimo laikas"."""
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [later("A", 6, 8, "B")], now)              # first import (silent)
    run_sync(s, [later("A", 6, 22, "C")], now)
    assert due_pushes(s, now) == []
    assert s.get("A").window_end.day == 22                 # the app still shows the new arrival
    # but guests now arriving on the cleaning day itself is worth an alert
    run_sync(s, [t("A", day=6)], now)
    [(job, p)] = due_pushes(s, now)
    assert p.title == "Pakeistas atvykimo laikas"


def test_changes_are_not_reminded():
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [t("A", day=3)], now)
    run_sync(s, [t("A", day=3, start=10)], now)
    [(job, p)] = due_pushes(s, now)
    mark_sent(s, job, p, now)
    assert due_pushes(s, now + timedelta(hours=2)) == []   # no "Primename: pakeistas …"


def test_new_booking_next_to_an_existing_cleaning_gives_one_push():
    """A new booking arrives on the day of an existing cleaning (A) and leaves two days later
    (new cleaning N). The cleaner gets just "Naujas valymas"; A's new arrival time is in the
    app and in the notification list, without a second push."""
    from zkbot import notifs
    s, cid = setup()
    now = DAY0.replace(hour=9)
    run_sync(s, [later("A", 3, 10, "X")], now)                   # first import (silent)
    run_sync(s, [t("A", day=3), later("N", 5, 10, "X")], now)    # booking N: arrives day 3, leaves day 5
    pushes = due_pushes(s, now)
    assert [(j.reservation_id, p.title) for j, p in pushes] == [("N", "Naujas valymas")]
    assert [r["title"] for r in notifs.listing(s.db, cid)] == ["Pakeistas atvykimo laikas"]
    assert s.get("A").window_end.day == 3                        # the app shows the rush job
