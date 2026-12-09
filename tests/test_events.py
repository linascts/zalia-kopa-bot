from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from tests.test_web import env  # noqa: F401
from zkbot import events
from zkbot.store import Store
from zkbot.turnovers import Stay

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 9, 9, 5, tzinfo=TZ)

BILIETAI = """<html><body><nav><a href="/en/tickets/events-in-vilnius">Vilnius</a></nav>
<div class="list">
<a class="event" href="/en/tickets/A1/sel"><div class="event-title">SEL 50 | Kaunas</div><div class="date">Fr 2026-12-18 • 19:00</div></a>
<a class="event" href="/en/tickets/A2/x"><div class="event-title">(Atšauktas) Vagelis</div><div class="date">Fr 2026-12-11 • 20:00</div></a>
<a class="event" href="/en/tickets/A3/y"><div class="event-title">LIETUVOS BALSAS finalas</div><div class="date">Sa 2027-05-14 • 19:00</div></a>
</div></body></html>"""

ARENA = """<div class="w-dyn-items">
<div class="w-dyn-item"><div class="card"><div><div>2026-12-10</div><div>19:44</div></div><h3>Zalgiris Kaunas - Baskonia Vitoria</h3>
<div>EuroLeague</div><a href="#">Information</a><a href="https://zalgiris.koobin.com/z">Tickets</a></div></div>
<div class="w-dyn-item"><div class="card"><div><div>2026-12-20</div><div>18:00</div></div><h3>LKL: Zalgiris - Nevezis</h3>
<a href="https://zalgiris.koobin.com/n">Tickets</a></div></div></div>"""

LITEXPO = """<div class="events">
<article><a href="/en/events/comic-con-baltics-2027/"><img src="x.jpg"><h4>Comic Con Baltics 2027</h4><p>2027 September 3-5</p></a></article>
<article><a href="/en/events/pelene-2028/"><h4>PELENĖ 2028</h4><p>7-9 April, 2028</p></a></article>
<article><a href="/en/events/book/"><h4>Vilnius Book Fair 2027</h4><p>September 16–19, 2027</p></a></article>
<article><a href="/en/events/old/"><h4>Senas</h4><p>2026 m. Spalio 29 d.</p></a></article></div>"""


def test_dates_in_many_spellings():
    cases = {
        "Th 2026-12-10 • 19:00": (date(2026, 12, 10), date(2026, 12, 10)),
        "2027 September 3-5": (date(2027, 9, 3), date(2027, 9, 5)),
        "September 16–19, 2027": (date(2027, 9, 16), date(2027, 9, 19)),
        "2027 m. October 22–23 d.": (date(2027, 10, 22), date(2027, 10, 23)),
        "PELENĖ 2028 7-9 April, 2028": (date(2028, 4, 7), date(2028, 4, 9)),
        "21 November, 2026": (date(2026, 11, 21), date(2026, 11, 21)),
        "2026 m. Spalio 29 d.": (date(2026, 10, 29), date(2026, 10, 29)),
        "2027 gegužės 14 d.": (date(2027, 5, 14), date(2027, 5, 14)),
        "2027-05-14T19:00:00+03:00": (date(2027, 5, 14), date(2027, 5, 14)),
        "14.05.2027": (date(2027, 5, 14), date(2027, 5, 14)),
        "Pn 2026-10-09 - Sk 2026-10-11": (date(2026, 10, 9), date(2026, 10, 11)),
    }
    for text, want in cases.items():
        assert events.find_dates(text)[:2] == want, text
    assert events.find_dates("Marijonas Mikutavičius 360") is None


def test_pages_become_events():
    b = events.parse(BILIETAI, "https://www.bilietai.lt/en/venues/1/x")
    assert [(f.title, f.start, f.cancelled) for f in b] == [
        ("SEL 50 | Kaunas", date(2026, 12, 18), False), ("(Atšauktas) Vagelis", date(2026, 12, 11), True),
        ("LIETUVOS BALSAS finalas", date(2027, 5, 14), False)]
    assert b[0].url == "https://www.bilietai.lt/en/tickets/A1/sel"
    a = events.parse(ARENA, "https://zalgirioarena.lt/en/x")
    assert a[0].title == "Zalgiris Kaunas - Baskonia Vitoria" and a[0].url == "https://zalgiris.koobin.com/z"
    lit = {f.title: (f.start, f.end) for f in events.parse(LITEXPO, "https://www.litexpo.lt/en/events/")}
    assert lit["Comic Con Baltics 2027"] == (date(2027, 9, 3), date(2027, 9, 5))
    assert lit["PELENĖ 2028"] == (date(2028, 4, 7), date(2028, 4, 9))
    ld = '<script type="application/ld+json">{"@type":"MusicEvent","name":"SEL 50","startDate":"2027-05-14T19:00"}</script>'
    assert [(f.title, f.start) for f in events.parse(ld)] == [("SEL 50", date(2027, 5, 14))]


def _store():
    s = Store(":memory:")
    s.db.execute("DELETE FROM event_sources")
    events.add_source(s.db, "Žalgirio arena", "Kaunas", "https://arena")
    events.add_source(s.db, "Švyturio arena", "Klaipėda", "https://bilietai")
    s.save_listings([("K1", "Laisvės 1", "Kaunas"), ("K2", "Laisvės 2", "Kaunas"), ("K3", "Laisvės 3", "Kaunas"),
                     ("P1", "Jūros 1", "Palanga")])
    ci = datetime(2026, 12, 18, 15, 0, tzinfo=TZ)
    s.upsert_stay(Stay("S1", "K1", "Laisvės 1", "Kaunas", ci, ci + timedelta(hours=20), "confirmed", "airbnb"))
    return s


def test_first_read_is_quiet_then_new_events_are_told():
    s = _store()
    pages = {"https://arena": ARENA, "https://bilietai": BILIETAI}
    events.run(s, pages.__getitem__, NOW, pause=0)
    out = s.pending()
    # first read: one line per source, not a notification per event already on sale
    assert [p["title"] for p in out] == ["Stebimi renginiai: Žalgirio arena, Kaunas",
                                       "Stebimi renginiai: Švyturio arena, Klaipėda"]
    titles = [e["title"] for e in events.upcoming(s.db, NOW.date())]
    assert "(Atšauktas) Vagelis" not in titles               # cancelled
    s.mark_queued_sent([p["id"] for p in out])

    pages["https://arena"] = ARENA.replace("</div></div></div>", "</div></div>" + """
      <div class="w-dyn-item"><div class="card"><div>2026-12-18</div><h3>Marijonas Mikutavičius 360</h3>
      <a href="https://kakava.lt/m">Tickets</a></div></div></div>""")
    events.run(s, pages.__getitem__, NOW + timedelta(days=1), pause=0)
    out = s.pending()
    assert len(out) == 1 and out[0]["title"] == "Naujas renginys: Marijonas Mikutavičius 360"
    assert "Žalgirio arena, 2026-12-18, penktadienis" in out[0]["body"]
    assert "Kaune tą naktį laisvi 2 iš 3 butų" in out[0]["body"]
    assert out[0]["url"].startswith("/admin/renginiai#e")


def test_reminders_30_and_7_days_before():
    s = _store()
    f = events.Found("Didelis koncertas", date(2027, 1, 20), date(2027, 1, 20))
    eid = events.save(s.db, f, "Kaunas", "Žalgirio arena", None, NOW)   # 42 days ahead
    assert events.remind(s, NOW.date()) == 0
    assert events.remind(s, date(2026, 12, 21)) == 1                    # 30 days before
    assert s.pending()[-1]["title"] == "Po 30 d.: Didelis koncertas"
    assert events.remind(s, date(2026, 12, 22)) == 0                    # once
    events.set_flag(s.db, eid, "prices_done", True)
    assert events.remind(s, date(2027, 1, 13)) == 0                     # prices done: quiet
    # an event found only 10 days ahead doesn't get a "30 days" reminder on top of the news
    events.save(s.db, events.Found("Vėlyvas", date(2026, 12, 19), date(2026, 12, 19)), "Kaunas", "", None, NOW)
    assert events.remind(s, NOW.date()) == 0
    assert events.remind(s, date(2026, 12, 12)) == 1                    # 7 days before


def test_daily_check_time():
    s = Store(":memory:")
    assert not events.due(s, NOW.replace(hour=8))
    assert events.due(s, NOW)
    s.set_meta("events_date", NOW.date().isoformat())
    assert not events.due(s, NOW.replace(hour=15))


def test_admin_page(env):
    c, store, _ = env
    events.save(store.db, events.Found("SEL 50", date(2026, 12, 18), date(2026, 12, 18), "https://b.lt/sel"),
                "Kaunas", "Žalgirio arena", None, NOW)
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get("/admin/renginiai").text
    assert "SEL 50" in page and "Žalgirio arena" in page and "Šaltiniai (6)" in page
    assert "Renginiai" in c.get("/admin/daugiau").text
    eid = store.db.execute("SELECT id FROM events").fetchone()[0]
    c.post(f"/admin/renginiai/{eid}/kainos", data={"r": "Kaunas"})
    assert events.get(store.db, eid)["prices_done"] == 1
    c.post(f"/admin/renginiai/{eid}/slepti")
    assert "Paslėpti renginiai (1)" in c.get("/admin/renginiai").text
    c.post("/admin/renginiai", data={"title": "Dainų šventė", "start": "2027-07-01", "end": "2027-07-03",
                                     "city": "Vilnius", "venue": "Vingio parkas"})
    assert "Dainų šventė" in c.get("/admin/renginiai?r=Vilnius").text
    assert "Dainų šventė" not in c.get("/admin/renginiai?r=Kaunas").text
    c.post("/admin/renginiai-saltiniai", data={"act": "prideti", "name": "Vasaros estrada", "city": "Palanga",
                                               "url": "https://www.bilietai.lt/vietos/x"})
    assert "Vasaros estrada" in c.get("/admin/renginiai").text
    c.get("/atsijungti")
    assert c.get("/admin/renginiai", follow_redirects=False).status_code == 303


CITY_P1 = """<div class="grid">
<div class="card"><span class="badge">Popular</span><a href="/en/tickets/F1/sel"><h3>SEL 50 | Kaunas 2026</h3>
  <div>Sa 2026-12-12 • 20:00</div><div>Kauno Žalgirio arena</div></a></div>
<div class="card"><a href="/en/tickets/F2/man-go"><h3>Man-go. Kalėdų belaukiant</h3><div>Fr 2026-12-18 • 20:00</div>
  <div>Kauno kultūros centras</div></a></div>
</div>"""
CITY_P2 = """<div class="grid">
<div class="card"><a href="/en/series/F3/jessica"><span>Populiarus</span><h3>Jessica Shy</h3>
  <div>Fr 2027-07-23 - Sa 2027-07-24</div><div>Dariaus ir Girėno stadionas</div></a></div>
<div class="card"><a href="/en/tickets/F4/ekskursija"><h3>Ekskursija Pažaislyje</h3><div>Sa 2026-12-19 • 10:30</div></a></div>
</div>"""


def test_city_pages_keep_only_popular_across_pages():
    s = _store()
    s.db.execute("DELETE FROM event_sources")
    url = "https://www.bilietai.lt/en/tickets/events-in-kaunas"
    events.add_source(s.db, "bilietai.lt populiarūs", "Kaunas", url, only_popular=True)
    pages = {url: CITY_P1, url + "?page=2": CITY_P2, url + "?page=3": CITY_P2}
    asked = []
    events.run(s, lambda u: asked.append(u) or pages[u], NOW, pause=0)
    assert asked == [url, url + "?page=2", url + "?page=3"]   # stops when a page brings nothing new
    rows = {e["title"]: e for e in events.upcoming(s.db, NOW.date())}
    assert set(rows) == {"SEL 50 | Kaunas 2026", "Jessica Shy"}
    assert rows["SEL 50 | Kaunas 2026"]["venue"] == "Kauno Žalgirio arena"
    assert (rows["Jessica Shy"]["start_date"], rows["Jessica Shy"]["end_date"]) == ("2027-07-23", "2027-07-24")
    assert rows["Jessica Shy"]["venue"] == "Dariaus ir Girėno stadionas"


def test_venue_sources_become_city_pages():
    s = Store(":memory:")
    s.db.execute("DELETE FROM event_sources")
    events.add_source(s.db, "Žalgirio arena", "Kaunas", "https://www.bilietai.lt/vietos/21-61-2709/kauno-zalgirio-arena")
    events.add_source(s.db, "Mano", "Nida", "https://example.lt/nida")
    events.setup(s.db)
    rows = {r["url"]: r for r in events.sources(s.db)}
    assert "https://www.bilietai.lt/vietos/21-61-2709/kauno-zalgirio-arena" not in rows
    assert "https://example.lt/nida" in rows                  # an admin's own source stays
    assert rows["https://www.bilietai.lt/en/tickets/events-in-vilnius"]["only_popular"] == 1
    assert rows["https://www.bilietai.lt/en/tickets/events-by-the-sea"]["city"] == "Pajūris"
    events.setup(s.db)
    assert len(events.sources(s.db)) == 7                      # runs once


VISI = """<div class="grid">
<div class="card"><a href="/en/series/7V/jessica-shy"><h3>Jessica Shy</h3><div>Fr 2027-07-23 - Sa 2027-07-24</div>
  <div>Dariaus ir Girėno stadionas</div></a></div>
<div class="card"><span>Popular</span><a href="/en/tickets/X/kitas"><h3>Kažkas Šiauliuose</h3><div>Sa 2027-01-09 • 19:00</div>
  <div>Šiaulių arena</div></a></div>
<div class="card"><a href="/en/tickets/Y/maza"><h3>Maža ekskursija</h3><div>Sa 2027-01-09 • 10:00</div>
  <div>Pažaislio vienuolynas</div></a></div>
</div>"""


def test_big_venues_count_without_the_badge():
    s = _store()
    s.db.execute("DELETE FROM event_sources")
    url = "https://www.bilietai.lt/en/tickets/visi"
    events.add_source(s.db, "bilietai.lt visi", "", url, only_popular=True)
    events.run(s, lambda u: VISI if u == url else "<p>2026-01-01</p>", NOW, pause=0)
    rows = {e["title"]: e for e in events.upcoming(s.db, NOW.date())}
    assert set(rows) == {"Jessica Shy"}                       # popular but city unknown: skipped
    assert rows["Jessica Shy"]["city"] == "Kaunas" and rows["Jessica Shy"]["venue"] == "Dariaus ir Girėno stadionas"
    s.set_meta("events_venues", "Šiaulių arena = Šiauliai")
    s.db.execute("DELETE FROM events")
    events.run(s, lambda u: VISI if u == url else "<p>2026-01-01</p>", NOW, pause=0)
    assert {e["title"] for e in events.upcoming(s.db, NOW.date())} == {"Kažkas Šiauliuose"}
