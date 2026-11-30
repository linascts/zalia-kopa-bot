"""'Pastabos valytojai': a Guesty reservation custom field shown to cleaners (and nothing else)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from zkbot.__main__ import make_fetcher, note_field_ids, with_cleaner_notes
from zkbot.guesty import normalise_v3
from zkbot.notify import due_pushes
from zkbot.store import Store
from zkbot.web.app import Ctx, create_app
from zkbot.web.server import Scheduler

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
DEFS = [{"_id": "F_NOTE", "key": "Pastabos valytojai", "displayName": "pastabos_valytojai", "type": "longtext"},
        {"_id": "F_CASH", "key": "Cash Amount", "displayName": "cash_amount", "type": "number"},
        {"_id": "F_ARR", "key": "Atvykimo instrukcijos", "displayName": "atvykimo_instrukcijos", "type": "longtext"}]
LISTINGS = [{"_id": "L1", "nickname": "Genio 9E-2 (Aiste)", "address": {"city": "Kunigiškės", "full": "Genio g. 9"}}]


def res(rid, ci, co, note=None, extra=None):
    ci_d, co_d = (NOW.date() + timedelta(days=ci)).isoformat(), (NOW.date() + timedelta(days=co)).isoformat()
    cfs = ([{"fieldId": "F_NOTE", "value": note}] if note is not None else []) + (extra or [])
    raw = {"reservationId": rid, "status": "confirmed", "channel": "airbnb", "customFields": cfs,
           "stay": [{"listingId": "L1", "checkIn": f"{ci_d}T15:00:00Z", "checkOut": f"{co_d}T11:00:00Z",
                     "checkInDateLocalized": ci_d, "checkOutDateLocalized": co_d, "guestsCount": 2,
                     "numberOfGuests": {"numberOfAdults": 2}}]}
    return normalise_v3(raw)[0]


class FakeGuesty:
    def __init__(self, reservations):
        self.reservations = reservations

    def listings(self):
        return LISTINGS

    def custom_fields(self):
        return DEFS

    def reservations_between(self, field, a, b):
        key = "checkInDateLocalized" if field == "checkIn" else "checkOutDateLocalized"
        return [dict(r) for r in self.reservations if a <= r[key] <= b]


def test_the_field_is_found_by_name_ignoring_accents_case_and_underscores():
    assert note_field_ids(DEFS, "Pastabos valytojai") == {"F_NOTE"}
    assert note_field_ids(DEFS, "pastabos_valytojai") == {"F_NOTE"}
    assert note_field_ids(DEFS, "Neegzistuoja") == set()


def test_only_the_cleaner_field_is_copied_never_other_custom_fields():
    r = res("R1", 0, 2, note="Paimti 50 € grynais",
            extra=[{"fieldId": "F_CASH", "value": 50}, {"fieldId": "F_ARR", "value": "Kodas 1234"}])
    [out] = with_cleaner_notes([r], {"F_NOTE"})
    assert out["cleaner_note"] == "Paimti 50 € grynais"
    assert "Kodas 1234" not in out["cleaner_note"]


def test_note_reaches_card_and_job_page_and_a_change_is_silent(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB", lambda cid, msg: 1, lambda: None,
              now=lambda: NOW, secure_cookies=False)
    asta = store.add_cleaner("Asta", ctx.pin_hash("4821"), "Pajūris", ctx.encrypt_pin("4821"))
    store.set_property("L1", asta)
    g = FakeGuesty([res("R1", -1, 2), res("R2", 2, 4, note="Reikia kūdikio lovelės")])
    sched = Scheduler(":memory:", make_fetcher(g), pusher=lambda cid, msg: 1)
    sched.do_sync(store, NOW)                                   # first import (silent)

    c = TestClient(create_app(ctx))
    c.post("/prisijungti", data={"pin": "4821"})
    day = c.get("/?d=2026-12-03").text
    assert "Reikia kūdikio lovelės" in day and 'class="jc-note"' in day and ">Atvykstantys<" in day
    assert "Genio 9E-2" in day and "(Aiste)" not in day
    job = c.get("/darbas/R1").text
    assert "Reikia kūdikio lovelės" in job and "maps.google.com" in job

    # the note is edited in Guesty: saved quietly, no alert
    g.reservations[1] = res("R2", 2, 4, note="Paimti 50 € grynais")
    sched.do_sync(store, NOW)
    assert store.get_stay("R2").cleaner_note == "Paimti 50 € grynais"
    assert due_pushes(store, NOW) == [] and store.pending() == []
    assert "Paimti 50 € grynais" in c.get("/?d=2026-12-03").text


def test_without_the_field_in_guesty_nothing_breaks():
    class NoFields(FakeGuesty):
        def custom_fields(self):
            raise RuntimeError("403")
    snap = make_fetcher(NoFields([res("R1", 0, 2, note="x")]))(NOW.date(), NOW.date() + timedelta(days=13))
    assert snap.stays[0].cleaner_note == ""


def test_guestys_own_notes_for_cleaner_is_used_and_general_notes_are_not():
    raw = {"reservationId": "R9", "status": "confirmed",
           "notes": {"other": "Aistė pasiims grynus", "specialRequests": "late check-in", "cleaning": "Reikia lovelės"},
           "stay": [{"listingId": "L1", "checkIn": "2026-12-03T15:00:00Z", "checkOut": "2026-12-05T11:00:00Z",
                     "checkInDateLocalized": "2026-12-03", "checkOutDateLocalized": "2026-12-05"}]}
    [rec] = normalise_v3(raw)
    [out] = with_cleaner_notes([rec], set())
    assert out["cleaner_note"] == "Reikia lovelės"
    assert "grynus" not in out["cleaner_note"] and "late" not in out["cleaner_note"]
