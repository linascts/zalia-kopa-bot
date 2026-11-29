from datetime import date, datetime
from zoneinfo import ZoneInfo

from zkbot import dashboard as dash
from zkbot.bot import Bot
from zkbot.store import Job, Store
from zkbot.turnovers import Turnover

from test_bot import ADMIN, NOW, FakeTG, msg, press

TZ = ZoneInfo("Europe/Vilnius")
TODAY = NOW.date()  # 2026-12-01
RID = "65f0c3a1b2d4e5f6a7b8c9d0"  # Guesty-length reservation ID


def tv(rid, city="Vilnius", day=1, start=11, end=15, prio="atvyksta_siandien", name="Dovydaitis 94-0B (Rustenis)"):
    d = datetime(2026, 12, day, tzinfo=TZ)
    return Turnover(rid, "L-" + rid, name, city, d.replace(hour=start), d.replace(hour=end), "N", 3, prio)


def make(turnovers):
    tg = FakeTG()
    bot = Bot(tg, Store(":memory:"), {ADMIN}, lambda a, b: turnovers, now=lambda: NOW)
    bot.sync()
    return bot, tg


def callbacks(buttons):
    return [b["callback_data"] for row in buttons for b in row]


def texts(buttons):
    return [b["text"] for row in buttons for b in row]


# ---- pure helpers ----------------------------------------------------------

def test_regions():
    assert dash.region_of("Vilnius") == "v"
    assert dash.region_of("Kaunas") == "k"
    assert dash.region_of("Kunigiškės") == "p"
    assert dash.region_of("Palanga") == "p"
    assert dash.region_of("Šventoji") == "p"
    assert dash.region_of("Druskininkai") == ""


def test_short_name_and_progress():
    assert dash.short_name("Dovydaitis 94-0B (Rustenis)") == "Dovydaitis 94-0B"
    assert dash.short_name("Lazunai 4-8 (Aiste-2) ") == "Lazunai 4-8"
    assert len(dash.short_name("A" * 40)) == 24
    assert dash.progress_bar(6, 12) == "▓▓▓▓▓░░░░░"
    assert dash.progress_bar(0, 0) == "░" * 10


def test_day_view_header_counts_and_buttons():
    jobs = [Job.from_turnover(tv("A")), Job.from_turnover(tv("B", city="Kaunas", start=12, prio="skubu"))]
    jobs[0].status = "baigta"
    text, rows = dash.day_view(jobs, TODAY, TODAY)
    assert "Žalia Kopa · Valymai" in text and "12-01, antradienis · Šiandien" in text
    assert "Iš viso: <b>2</b>" in text and "1/2 baigta" in text
    assert "🔴 1 skubu · 🟠 1 atvyksta šiandien" in text
    labels = texts(rows)
    assert "🟠✅ 11:00 Dovydaitis 94-0B" in labels
    assert "◀ 11-30" in labels and "12-02 ▶" in labels and "• Visi" in labels
    assert "o|A|261201|a" in callbacks(rows)


def test_region_filter():
    jobs = [Job.from_turnover(tv("A")), Job.from_turnover(tv("B", city="Palanga"))]
    text, rows = dash.day_view(jobs, TODAY, TODAY, region="p")
    assert "📍 Pajūris" in text and "Iš viso: <b>1</b>" in text
    assert "o|B|261201|p" in callbacks(rows) and "o|A|261201|p" not in callbacks(rows)
    assert "• Pajūris" in texts(rows)


def test_paging():
    jobs = [Job.from_turnover(tv(f"R{i:02d}", start=10)) for i in range(13)]
    _, rows = dash.day_view(jobs, TODAY, TODAY)
    assert sum(1 for c in callbacks(rows) if c.startswith("o|")) == dash.PAGE_SIZE
    assert "d|261201|a|1" in callbacks(rows)
    _, rows2 = dash.day_view(jobs, TODAY, TODAY, page=1)
    assert sum(1 for c in callbacks(rows2) if c.startswith("o|")) == 3


def test_callback_data_fits_telegram_limit():
    long_rid = RID + ":12"
    job = Job.from_turnover(tv(long_rid, city="Kunigiškės"))
    _, rows = dash.day_view([job], TODAY, TODAY, region="p")
    rows += dash.job_buttons(job, ["pradejau", "problema"], {"pradejau": "x", "problema": "y"}, TODAY, "p")
    rows += dash.week_view([job], TODAY, "p")[1]
    assert all(len(c.encode()) <= 64 for c in callbacks(rows))


def test_week_view():
    jobs = [Job.from_turnover(tv("A")), Job.from_turnover(tv("B", day=3))]
    text, rows = dash.week_view(jobs, TODAY)
    assert "Savaitė nuo 12-01" in text and "Iš viso: <b>2</b>" in text
    assert "d|261203|a|0" in callbacks(rows)


# ---- through the bot --------------------------------------------------------

def test_start_shows_menu_keyboard_and_dashboard():
    bot, tg = make([tv("A")])
    bot.handle_update(msg("/start"))
    assert tg.menus[-1] == [["📋 Šiandien", "📅 Rytoj", "🗓 Savaitė"]]
    text, buttons = tg.sent[-1][1], tg.sent[-1][2]
    assert "Žalia Kopa · Valymai" in text and "o|A|261201|a" in callbacks(buttons)


def test_menu_buttons_map_to_views():
    bot, tg = make([tv("A"), tv("B", day=2)])
    bot.handle_update(msg("📅 Rytoj"))
    assert "12-02" in tg.sent[-1][1] and "o|B|261202|a" in callbacks(tg.sent[-1][2])
    bot.handle_update(msg("🗓 Savaitė"))
    assert "Savaitė nuo" in tg.sent[-1][1]


def test_open_job_act_and_go_back_in_same_message():
    bot, tg = make([tv("A")])
    bot.handle_update(msg("/siandien"))
    mid = len(tg.sent)

    bot.handle_update(press("o|A|261201|a", mid=mid))
    _, emid, text, buttons = tg.edits[-1]
    assert emid == mid and "Laukia patvirtinimo" in text
    assert "j|priimu|A|261201|a" in callbacks(buttons) and "◀ Atgal" in texts(buttons)

    bot.handle_update(press("j|priimu|A|261201|a", mid=mid))
    assert bot.store.get("A").status == "priimta"
    assert "Priimta" in tg.edits[-1][2] and "j|pradejau|A|261201|a" in callbacks(tg.edits[-1][3])

    bot.handle_update(press("d|261201|a|0", mid=mid))
    assert "👍 1 priimta" in tg.edits[-1][2]


def test_day_navigation_and_region_via_buttons():
    bot, tg = make([tv("A"), tv("B", day=2, city="Kaunas")])
    bot.handle_update(press("d|261202|k|0"))
    text, buttons = tg.edits[-1][2], tg.edits[-1][3]
    assert "Rytoj" in text and "📍 Kaunas" in text and "o|B|261202|k" in callbacks(buttons)


def test_dashboard_buttons_refuse_strangers():
    bot, tg = make([tv("A")])
    n = len(tg.edits)
    bot.handle_update(press("j|priimu|A|261201|a", uid=999))
    bot.handle_update(press("d|261201|a|0", uid=999))
    assert bot.store.get("A").status == "naujas"
    assert len(tg.edits) == n and tg.answers[-1] == "Neturite prieigos"


def test_bad_dashboard_callback_is_answered_not_crashed():
    bot, tg = make([tv("A")])
    bot.handle_update(press("d|notadate|a|0"))
    assert tg.answers[-1] == "Nežinomas veiksmas"


def test_old_alert_card_callbacks_still_work():
    bot, tg = make([tv("A")])
    bot.handle_update(press("priimu|A"))
    assert bot.store.get("A").status == "priimta"
