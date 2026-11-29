from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from zkbot.bot import Bot, card_buttons, card_text
from zkbot.store import Store
from zkbot.turnovers import Turnover

TZ = ZoneInfo("Europe/Vilnius")
ADMIN = 111
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=TZ)


class FakeTG:
    def __init__(self):
        self.sent, self.edits, self.answers, self.menus = [], [], [], []
        self._id = 0

    def send(self, chat_id, text, buttons=None):
        self._id += 1
        self.sent.append((chat_id, text, buttons))
        return {"message_id": self._id}

    def send_menu(self, chat_id, text, keyboard):
        self._id += 1
        self.sent.append((chat_id, text, None))
        self.menus.append(keyboard)
        return {"message_id": self._id}

    def edit(self, chat_id, message_id, text, buttons=None):
        self.edits.append((chat_id, message_id, text, buttons))

    def answer_callback(self, cid, text=None):
        self.answers.append(text)


def t(rid, day=1, start=11, end=15, guests=2, prio="atvyksta_siandien", nxt="N"):
    d = datetime(2026, 12, day, tzinfo=TZ)
    return Turnover(rid, "L1", "Paupys Suite", "Vilnius", d.replace(hour=start), d.replace(hour=end),
                    nxt, guests, prio)


def make(turnovers):
    tg = FakeTG()
    data = {"t": turnovers}
    bot = Bot(tg, Store(":memory:"), {ADMIN}, lambda a, b: data["t"], now=lambda: NOW)
    return bot, tg, data


def msg(text, uid=ADMIN):
    return {"message": {"from": {"id": uid}, "chat": {"id": uid}, "text": text}}


def press(data, uid=ADMIN, chat=ADMIN, mid=1):
    return {"callback_query": {"id": "cb", "from": {"id": uid}, "data": data,
                               "message": {"chat": {"id": chat}, "message_id": mid}}}


def test_first_sync_is_silent_summary_then_alerts_on_changes():
    bot, tg, data = make([t("A"), t("B", day=2)])
    r = bot.sync()
    assert r.initial and len(tg.sent) == 1 and "Įkelta" in tg.sent[0][1]

    # New booking, changed time, cancelled booking
    data["t"] = [t("A", end=13), t("C", day=3)]
    bot.sync()
    texts = [s[1] for s in tg.sent[1:]]
    assert any("Naujas valymas" in x for x in texts)
    assert any("Pakeista" in x and "13:00" in x for x in texts)
    assert any("Atšaukta" in x for x in texts)
    assert bot.store.get("B").status == "atsaukta"


def test_no_changes_means_no_messages():
    bot, tg, _ = make([t("A")])
    bot.sync()
    n = len(tg.sent)
    bot.sync()
    assert len(tg.sent) == n


def test_buttons_walk_through_statuses_and_edit_card():
    bot, tg, data = make([t("B", day=5)])
    bot.sync()  # silent first import
    data["t"] = [t("B", day=5), t("A")]
    bot.sync()  # alert card for the new booking
    card = tg.sent[-1]
    assert "Laukia patvirtinimo" in card[1]
    assert [b["text"] for b in card[2][0]] == ["👍 Priimu", "⚠️ Problema"]

    bot.handle_update(press("priimu|A"))
    assert bot.store.get("A").status == "priimta"
    assert "Priimta" in tg.edits[-1][2]
    bot.handle_update(press("pradejau|A"))
    bot.handle_update(press("baigta|A"))
    assert bot.store.get("A").status == "baigta"
    assert tg.edits[-1][3] == []  # no buttons once done


def test_stale_button_is_ignored():
    bot, tg, _ = make([t("A")])
    bot.sync()
    bot.handle_update(press("baigta|A"))  # can't finish before accepting/starting
    assert bot.store.get("A").status == "naujas"
    assert tg.answers[-1] == "Jau atnaujinta"


def test_problem_asks_for_note_and_saves_it():
    bot, tg, data = make([t("B", day=5)])
    bot.sync()  # silent first import
    data["t"] = [t("B", day=5), t("A")]
    bot.sync()
    bot.handle_update(press("problema|A"))
    assert "kas nutiko" in tg.sent[-1][1]
    bot.handle_update(msg("Svečiai dar neišvyko"))
    j = bot.store.get("A")
    assert j.status == "problema" and j.note == "Svečiai dar neišvyko"
    assert "Svečiai dar neišvyko" in tg.edits[-1][2]


def test_strangers_are_refused_and_told_their_id():
    bot, tg, _ = make([t("A")])
    bot.sync()
    bot.handle_update(msg("/siandien", uid=999))
    assert "neturite prieigos" in tg.sent[-1][1] and "999" in tg.sent[-1][1]
    bot.handle_update(press("priimu|A", uid=999))
    assert bot.store.get("A").status == "naujas"


def test_progress_survives_a_time_change():
    bot, tg, data = make([t("A")])
    bot.sync()
    bot.handle_update(press("priimu|A"))
    data["t"] = [t("A", end=14)]
    bot.sync()
    assert bot.store.get("A").status == "priimta"


def test_done_job_is_not_cancelled_when_it_disappears():
    bot, tg, data = make([t("A")])
    bot.sync()
    for a in ("priimu", "pradejau", "baigta"):
        bot.handle_update(press(f"{a}|A"))
    data["t"] = []
    bot.sync()
    assert bot.store.get("A").status == "baigta"


def test_card_text_for_later_arrival():
    from zkbot.store import Job
    j = Job.from_turnover(t("A", end=15, prio="iprastas"))
    j.window_end = j.window_end + timedelta(days=2)
    text = card_text(j)
    assert "nuo 11:00" in text and "Kiti 2 sv. atvyksta 12-03" in text
    assert card_buttons(j)
