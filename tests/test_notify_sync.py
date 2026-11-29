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
    assert p.cleaner_id == cid and p.title == "Naujas valymas" and "Paupys Suite" in p.body
    mark_sent(s, job, p, now)
    assert due_pushes(s, now + timedelta(minutes=10)) == []

    later = now + timedelta(minutes=31)
    [(job, p)] = due_pushes(s, later)
    assert p.title.startswith("Primename")
    mark_sent(s, job, p, later)

    later2 = later + timedelta(minutes=31)
    [(job, p)] = due_pushes(s, later2)
    assert p.cleaner_id is None and "Asta" in p.body  # admin alert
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
    assert p.title == "Pakeistas valymas"
    assert s.get("A").status == "priimta"  # progress kept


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
    assert p.cleaner_id == cid and "Rytoj valymų: 2" in p.body
    assert digest_pushes(s, evening + timedelta(minutes=30)) == []
    assert digest_pushes(s, DAY0.replace(hour=18)) == []
