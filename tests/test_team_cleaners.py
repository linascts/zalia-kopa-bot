"""Week strip paging, planned cleanings, team overview, and cleaner admin (edit / PIN / delete)."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from zkbot.store import Store
from zkbot.sync import sync, sync_stays
from zkbot.turnovers import Stay, Turnover
from zkbot.web.app import Ctx, create_app, pin_problem

TZ = ZoneInfo("Europe/Vilnius")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
D0 = datetime.combine(NOW.date(), datetime.min.time(), tzinfo=TZ)


def stay(sid, listing, ci, co, adults=2, children=0):
    return Stay(sid, listing, {"L1": "Genio 9E-2", "L2": "Kontininku 5A Vila", "L3": "Krokuvos 60"}[listing],
                {"L1": "Kunigiškės", "L2": "Palanga", "L3": "Vilnius"}[listing],
                D0 + timedelta(days=ci, hours=15), D0 + timedelta(days=co, hours=11), "confirmed", "airbnb",
                adults, children, 0, 0, adults + children)


def job(rid, listing, day, nxt=None):
    s = stay(rid, listing, 0, day)
    return Turnover(rid, listing, s.listing_name, s.city, D0 + timedelta(days=day, hours=11),
                    D0 + timedelta(days=day, hours=15), nxt, 2, "iprastas")


@pytest.fixture
def env(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    ctx = Ctx(store, tmp_path, b"k" * 32, "slaptas-admin", "PUB", lambda cid, msg: 1, lambda: None,
              now=lambda: NOW, secure_cookies=False)
    asta = store.add_cleaner("Asta", ctx.pin_hash("4821"), "Pajūris", ctx.encrypt_pin("4821"))
    rasa = store.add_cleaner("Rasa", ctx.pin_hash("5930"), "Pajūris")  # old-style: PIN not stored
    jurga = store.add_cleaner("Jurga", ctx.pin_hash("1937"), "Vilnius", ctx.encrypt_pin("1937"))
    store.save_listings([("L1", "Genio 9E-2", "Kunigiškės"), ("L2", "Kontininku 5A Vila", "Palanga"),
                         ("L3", "Krokuvos 60", "Vilnius")])
    store.set_property("L1", asta, "Kodas 1111#")
    store.set_property("L2", rasa, "Kodas 2222#")
    store.set_property("L3", jurga)
    sync_stays(store, [stay("A1", "L1", -2, 2), stay("A2", "L1", 2, 5, children=1),
                       stay("F1", "L1", 18, 20), stay("F2", "L1", 20, 23, adults=3, children=2),
                       stay("R1", "L2", -1, 2), stay("V1", "L3", -1, 2)],
               checkout_from=NOW.date(), checkout_to=NOW.date() + timedelta(days=45),
               checkin_from=NOW.date(), checkin_to=NOW.date() + timedelta(days=45))
    sync(store, [job("A1", "L1", 2, "A2"), job("A2", "L1", 5), job("R1", "L2", 2), job("V1", "L3", 2)],
         start=D0, end=D0 + timedelta(days=14), now=NOW)
    return TestClient(create_app(ctx)), store, ctx, {"asta": asta, "rasa": rasa, "jurga": jurga}


def as_cleaner(c, pin):
    c.post("/prisijungti", data={"pin": pin})


def as_admin(c):
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})


# ---- week strip -------------------------------------------------------------------------

def strip_days(page):
    return re.findall(r'data-date="(\d{4}-\d\d-\d\d)"', page)


def test_strip_scrolls_from_last_week_to_six_weeks_ahead_and_marks_the_day(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/").text
    days = strip_days(page)
    assert days[0] == "2026-11-24" and days[-1] == "2027-05-30" and len(days) == 188
    assert re.search(r'class="wday on today[^"]*"[^>]*data-date="2026-12-01"', page)
    assert 'href="/?d=2026-12-02" data-day="2026-12-02" data-dir="next"' in page and 'data-dir="prev"' in page
    page = c.get("/?d=2026-12-10").text
    assert re.search(r'class="wday on[^"]*"[^>]*data-date="2026-12-10"', page)
    assert "Gruodis 2026" in page and 'id="pill-today"' in page and "Šiand." in page


def test_planned_cleanings_beyond_job_horizon_come_from_reservations(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/?d=2026-12-21").text  # day 20: check-out of F1, F2 arrives same day
    assert "Planuojamas" in page and "Genio 9E-2" in page
    assert "3 suaugę, 2 vaikai" in page and "<b>1 planuojamas</b>" in page
    assert "/darbas/F1" not in page  # no job page yet
    # the strip shows the planned count on that day
    assert re.search(r'class="wday on[^"]*plan[^"]*"[^>]*data-date="2026-12-21"[\s\S]*?<i class="cnt">1</i>', page)


def test_browsing_is_limited_to_the_known_window(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/?d=2027-05-30").text  # day 180 = last browsable day
    assert 'aria-label="Kita diena"' not in page
    assert 'id="daypane" data-day="2026-12-01"' in c.get("/?d=2027-06-10").text  # too far: back to today


# ---- team overview -------------------------------------------------------------------------

def test_team_section_lists_other_cleanings_in_her_region_only(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/?d=2026-12-03").text
    team = page[page.index('<section class="team"'):]
    assert "Kiti komandos valymai · Pajūris" in team
    assert "Kontininku 5A Vila" in team and "Rasa" in team and "laukia" in team
    assert "Krokuvos 60" not in team  # Vilnius is another region
    assert "Genio 9E-2" not in team  # her own job is not repeated
    assert "/darbas/R1" not in page and "2222" not in page  # no links or access codes


def test_cleaner_cannot_open_a_team_members_job(env):
    c, *_ = env
    as_cleaner(c, "4821")
    assert c.get("/darbas/R1").status_code == 404


# ---- cleaner admin ------------------------------------------------------------------------------

def test_pin_rules():
    assert pin_problem("0000") and pin_problem("1234") and pin_problem("8765") and pin_problem("12a4")
    assert pin_problem("123") and pin_problem("55555")
    assert pin_problem("4821") is None and pin_problem("7071") is None


def test_list_shows_pins_or_unknown(env):
    c, *_ = env
    as_admin(c)
    page = c.get("/admin/valytojos").text
    assert '<code class="pin-sm">4821</code>' in page and '<code class="pin-sm">1937</code>' in page
    assert "nežinomas" in page  # Rasa's PIN was never stored


def test_edit_name_and_region(env):
    c, store, _, ids = env
    as_admin(c)
    r = c.post(f"/admin/valytojos/{ids['asta']}", data={"name": "Asta K.", "region": "Kaunas"}, follow_redirects=False)
    assert r.status_code == 303
    row = store.cleaner(ids["asta"])
    assert row["name"] == "Asta K." and row["region"] == "Kaunas"
    assert "Įrašykite vardą" in c.post(f"/admin/valytojos/{ids['asta']}", data={"name": "  "}).text


def test_set_pin_manually_with_checks_and_old_sessions_end(env):
    c, store, ctx, ids = env
    phone = TestClient(c.app)
    as_cleaner(phone, "4821")
    assert phone.get("/", follow_redirects=False).status_code == 200

    as_admin(c)
    url = f"/admin/valytojos/{ids['asta']}/pin"
    assert "Per paprastas" in c.post(url, data={"pin": "1234"}).text
    assert "4 skaitmenys" in c.post(url, data={"pin": "12"}).text
    assert "jau priklauso kitai" in c.post(url, data={"pin": "1937"}).text  # Jurga's
    c.post(url, data={"pin": "6402"})
    assert ctx.decrypt_pin(store.cleaner(ids["asta"])["pin_enc"]) == "6402"
    assert '<div class="pin">6402</div>' in c.get(f"/admin/valytojos/{ids['asta']}").text

    assert phone.get("/", follow_redirects=False).headers["location"] == "/prisijungti"  # logged out
    assert TestClient(c.app).post("/prisijungti", data={"pin": "6402"}, follow_redirects=False).headers["location"] == "/"
    assert "klaida" in TestClient(c.app).post("/prisijungti", data={"pin": "4821"}, follow_redirects=False).headers["location"]


def test_generate_pin_for_old_cleaner_makes_it_visible(env):
    c, store, ctx, ids = env
    as_admin(c)
    c.post(f"/admin/valytojos/{ids['rasa']}/pin", data={"pin": ""})
    pin = ctx.decrypt_pin(store.cleaner(ids["rasa"])["pin_enc"])
    assert pin and pin_problem(pin) is None


def test_pin_is_encrypted_not_plain(env):
    _, store, ctx, ids = env
    blob = store.cleaner(ids["asta"])["pin_enc"]
    assert "4821" not in blob and ctx.decrypt_pin(blob) == "4821"
    assert ctx.decrypt_pin("garbage") is None


def test_delete_needs_confirmation_then_unassigns_and_keeps_history(env):
    c, store, _, ids = env
    as_admin(c)
    page = c.get(f"/admin/valytojos/{ids['asta']}/istrinti").text
    assert "Ištrinti valytoją Asta?" in page and "nepriskirti" in page
    c.post(f"/admin/valytojos/{ids['asta']}/istrinti", data={})  # no confirm -> nothing happens
    assert not store.cleaner(ids["asta"])["deleted"]

    store.set_status("A1", "baigta", ids["asta"])  # finished work stays hers
    r = c.post(f"/admin/valytojos/{ids['asta']}/istrinti", data={"confirm": "taip"}, follow_redirects=False)
    assert "istrinta=Asta" in r.headers["location"]
    assert store.cleaner(ids["asta"])["deleted"] == 1
    assert store.property_cleaner("L1") is None
    assert store.get("A2").cleaner_id is None  # future job unassigned
    assert store.get("A1").cleaner_id == ids["asta"]  # history kept
    listing = c.get(r.headers["location"]).text
    assert "<b>Asta</b> ištrinta" in listing  # confirmation banner
    assert f'href="/admin/valytojos/{ids["asta"]}"' not in listing  # no longer in the list
    assert c.get(f"/admin/valytojos/{ids['asta']}").status_code == 404
    assert "klaida" in c.post("/prisijungti", data={"pin": "4821"}, follow_redirects=False).headers["location"]
    # PIN is free again for someone else
    c.post(f"/admin/valytojos/{ids['jurga']}/pin", data={"pin": "4821"})
    assert TestClient(c.app).post("/prisijungti", data={"pin": "4821"}, follow_redirects=False).headers["location"] == "/"
    # admin board still names her on past work
    assert c.get("/admin?diena=2026-12-03").status_code == 200


# ---- take over ("Perimu") ------------------------------------------------------------------

def test_take_over_flow_moves_access_and_notifies(env):
    c, store, _, ids = env
    rasa_phone = TestClient(c.app)
    as_cleaner(rasa_phone, "5930")
    assert rasa_phone.get("/darbas/R1").status_code == 200

    as_cleaner(c, "4821")  # Asta, same region (Pajūris)
    team = c.get("/?d=2026-12-03").text
    assert 'href="/perimti/R1"' in team and "Perimu" in team
    page = c.get("/perimti/R1").text
    assert "Perimti valymą?" in page and "Kontininku 5A Vila" in page and "Rasa" in page
    assert "2222" not in page  # no access code before taking it
    assert c.get("/darbas/R1").status_code == 404

    c.post("/perimti/R1", data={})  # no confirmation -> nothing changes
    assert store.get("R1").cleaner_id == ids["rasa"]

    store.set_status("R1", "priimta", ids["rasa"])
    r = c.post("/perimti/R1", data={"confirm": "taip"}, follow_redirects=False)
    assert r.headers["location"] == "/darbas/R1?perimta=1"
    j = store.get("R1")
    assert j.cleaner_id == ids["asta"] and j.acked_at is not None and j.status == "priimta"  # progress kept
    job_page = c.get(r.headers["location"]).text
    assert "Valymas perimtas" in job_page and "Kodas 2222#" in job_page
    assert rasa_phone.get("/darbas/R1").status_code == 404  # previous cleaner lost access

    msgs = [(m["cleaner_id"], m["title"], m["body"]) for m in store.pending()]
    assert (ids["rasa"], "Valymą perėmė Asta", "Kontininku 5A Vila\nGruodžio 3 d., ketvirtadienis") in msgs
    assert any(cid is None and "Asta perėmė" in title and "buvo: Rasa" in title for cid, title, _ in msgs)
    log = [r["event"] for r in store.db.execute("SELECT event FROM log WHERE reservation_id='R1'")]
    assert "perėmė Asta (buvo: Rasa)" in log


def test_unassigned_job_in_region_can_be_taken(env):
    c, store, _, ids = env
    j = store.get("R1")
    j.cleaner_id = None
    store.upsert(j)
    as_cleaner(c, "4821")
    assert "niekas" in c.get("/perimti/R1").text
    c.post("/perimti/R1", data={"confirm": "taip"})
    assert store.get("R1").cleaner_id == ids["asta"]
    assert all(m["cleaner_id"] is None for m in store.pending())  # only the admin is told


def test_take_over_refused_for_other_region_done_cancelled_and_past(env):
    c, store, _, ids = env
    as_cleaner(c, "4821")
    # Vilnius job: not even the summary
    assert c.get("/perimti/V1").status_code == 404
    c.post("/perimti/V1", data={"confirm": "taip"})
    assert store.get("V1").cleaner_id == ids["jurga"]

    store.set_status("R1", "baigta", ids["rasa"])
    assert "jau baigtas" in c.get("/perimti/R1").text
    c.post("/perimti/R1", data={"confirm": "taip"})
    assert store.get("R1").cleaner_id == ids["rasa"]

    store.set_status("R1", "atsaukta")
    c.post("/perimti/R1", data={"confirm": "taip"})
    assert store.get("R1").cleaner_id == ids["rasa"]

    j = store.get("R1")
    j.status, j.window_start = "naujas", D0 - timedelta(days=1, hours=-11)
    store.upsert(j)
    assert "jau praėjo" in c.get("/perimti/R1").text


def test_inactive_or_deleted_cleaner_cannot_take(env):
    c, store, ctx, ids = env
    as_cleaner(c, "4821")
    store.update_cleaner(ids["asta"], active=0)
    assert c.post("/perimti/R1", data={"confirm": "taip"}, follow_redirects=False).headers["location"] == "/prisijungti"
    assert store.get("R1").cleaner_id == ids["rasa"]


def test_own_job_link_goes_to_job_page(env):
    c, *_ = env
    as_cleaner(c, "4821")
    assert c.get("/perimti/A1", follow_redirects=False).headers["location"] == "/darbas/A1"


def test_calendar_shows_other_region_properties_separately(env):
    c, *_ = env
    as_cleaner(c, "4821")
    c.get("/kalendorius/rodyti?v=visi")
    full = c.get("/kalendorius").text
    page = full[full.index('id="c2"'):]
    mine_at, other_at = page.index("Mano objektai"), page.index("Kiti objektai")
    assert mine_at < page.index("Genio 9E-2") < other_at < page.index("Kontininku 5A Vila")
    assert "Krokuvos 60" not in full  # Vilnius: not her region
    assert 'href="/perimti/R1"' in page and 'title="Valo: Rasa"' in page and '<i class="who" aria-hidden="true">R</i>' in page
    assert 'href="/darbas/A1"' in page
    assert "2222" not in page and "1111" not in page


# ---- app shell, caching, profile -------------------------------------------------------------

def test_profile_page_and_tabs(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/profilis").text
    assert "Asta" in page and "Pajūris" in page and "Genio 9E-2" in page and "Atsijungti" in page
    assert 'href="/profilis" class="on"' in page and "Kalendorius" in page


def test_static_files_are_versioned_and_cached(env):
    c, *_ = env
    page = c.get("/prisijungti").text
    v = re.search(r'/static/app.css\?v=(\w+)', page).group(1)
    r = c.get(f"/static/app.css?v={v}")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert "immutable" not in c.get("/static/app.css").headers["cache-control"]
    sw = c.get("/sw.js")
    assert f"const V = '{v}'" in sw.text and sw.headers["cache-control"] == "no-cache"
    assert "/offline" in sw.text and "Nėra interneto ryšio" in c.get("/offline").text


def test_indexes_exist_and_address_is_shown(env):
    c, store, *_ = env
    names = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"jobs_start", "jobs_cleaner_start", "stays_listing_in", "outbox_pending"} <= names
    store.save_listings([("L1", "Genio 9E-2", "Kunigiškės", "Genio g. 9E-2, Kunigiškės, Palangos m.")])
    as_cleaner(c, "4821")
    assert "Genio g. 9E-2, Kunigiškės" not in c.get("/?d=2026-12-03").text  # cards show notes, not the address
    assert "Genio g. 9E-2, Kunigiškės" in c.get("/darbas/A1").text


# ---- calendar range, chunks, agenda ---------------------------------------------------------

def test_calendar_page_starts_two_weeks_back_with_three_chunks_and_counts(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/kalendorius").text
    starts = re.findall(r'class="c2-chunk c2-hchunk" data-start="([\d-]+)"', page)
    assert starts == ["2026-11-17", "2026-12-01", "2026-12-15"]
    assert 'data-min="2026-10-02"' in page and 'data-max="2027-05-16"' in page
    # her cleaning on 12-03 (A1, guests arrive the same day) is a fast chip with a count in the header
    assert re.search(r'data-date="2026-12-03"[^>]*>\s*<b>3</b><span class="wd">\w+</span><i class="n">1</i>', page)
    # month boundaries: a pill on the 1st (with the year in January) and a divider line in every row
    assert re.search(r'class="c2-day[^"]*mstart"[^>]*data-date="2026-12-01"[^>]*>\s*<span class="mpill">GRUODIS</span>', page)
    assert 'data-month="Gruodis 2026"' in page and '<span id="cal-month" aria-live="polite">Gruodis 2026</span>' in page
    assert page.count('class="c2-mline"') >= 1
    assert re.search(r'class="c2-mk st-naujas fast"\s+href="/darbas/A1"', page)


def test_chunk_endpoint_returns_fragments_per_row_and_respects_bounds(env):
    c, *_ = env
    assert c.get("/kalendorius/dalis?nuo=2026-12-29").status_code == 401
    as_cleaner(c, "4821")
    mano = re.findall(r'<template data-row="([^"]+)">', c.get("/kalendorius/dalis?nuo=2026-12-15").text)
    assert "L1" in mano and "L2" not in mano  # default "Mano": only her own
    c.get("/kalendorius/rodyti?v=visi")
    r = c.get("/kalendorius/dalis?nuo=2026-12-15")
    assert r.status_code == 200
    rows = re.findall(r'<template data-row="([^"]+)">', r.text)
    assert rows[0] == "hdr" and "L1" in rows and "L2" in rows and rows[-1] == "sheets" and "L3" not in rows
    # beyond the 14-day job horizon: planned cleaning from reservations (F1 leaves 12-21, F2 arrives the same day)
    assert re.search(r'class="c2-mk st-planuojamas fast"\s+href="/\?d=2026-12-21"', r.text)
    jan = c.get("/kalendorius/dalis?nuo=2026-12-29").text
    assert '<span class="mpill">SAUSIS 2027</span>' in jan
    assert c.get("/kalendorius/dalis?nuo=2027-08-01").status_code == 204  # past +180 days
    assert c.get("/kalendorius/dalis?nuo=2026-08-01").status_code == 204  # before −60 days
    assert c.get("/kalendorius/dalis?nuo=bad").status_code == 400


def test_hourly_wide_sync_asks_guesty_for_the_full_calendar_range():
    from datetime import date as D
    from zkbot.__main__ import make_fetcher

    class G:
        def __init__(self):
            self.calls = []
        def listings(self):
            return []
        def reservations_between(self, field, a, b):
            self.calls.append((field, a, b))
            return []

    g = G()
    fetch = make_fetcher(g)
    fetch(D(2026, 12, 1), D(2026, 12, 14))
    assert g.calls == [("checkOut", "2026-12-01", "2027-01-15"), ("checkIn", "2026-12-01", "2027-01-15")]
    g.calls.clear()
    snap = fetch(D(2026, 12, 1), D(2026, 12, 14), wide=True)
    assert g.calls == [("checkOut", "2026-10-02", "2027-05-30"), ("checkIn", "2026-10-02", "2027-05-30")]
    assert (snap.checkout_from, snap.checkout_to) == (D(2026, 10, 2), D(2027, 5, 30))


def test_fly_default_host_redirects_to_the_public_address(tmp_path, monkeypatch):
    from zkbot.config import Settings
    from zkbot.web import server
    monkeypatch.setattr(server.Scheduler, "start", lambda self: None)
    app = server.build(Settings("id", "secret", tmp_path), lambda a, b: [], admin_password="x" * 12,
                       vapid_subject="https://zaliakopa.lt", secure_cookies=True,
                       public_url="https://darbai.zaliakopa.lt")
    c = TestClient(app, base_url="https://zalia-kopa-valymai.fly.dev")
    r = c.get("/kalendorius?x=1", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "https://darbai.zaliakopa.lt/kalendorius?x=1"
    ok = TestClient(app, base_url="https://darbai.zaliakopa.lt").get("/prisijungti")
    assert ok.status_code == 200
    internal = TestClient(app, base_url="http://172.19.0.2:8080").get("/manifest.webmanifest")
    assert internal.status_code == 200  # health checks hit the machine directly



# ---- Mano / Visi and the admin's "can see the team" setting ---------------------------------

def test_mano_is_default_and_visi_is_remembered(env):
    c, *_ = env
    as_cleaner(c, "4821")
    page = c.get("/kalendorius").text
    grid = page[page.index('id="c2"'):]
    assert "Genio 9E-2" in grid and "Kontininku 5A Vila" not in grid and "Kiti objektai" not in grid
    assert 'href="/kalendorius/rodyti?v=mano" class="on"' in page
    r = c.get("/kalendorius/rodyti?v=visi", follow_redirects=False)
    assert r.headers["location"] == "/kalendorius" and "zk_cal=visi" in r.headers["set-cookie"]
    page = c.get("/kalendorius").text
    assert "Kontininku 5A Vila" in page and 'href="/kalendorius/rodyti?v=visi" class="on"' in page
    c.get("/kalendorius/rodyti?v=mano")
    assert "Kontininku 5A Vila" not in c.get("/kalendorius").text[page.index('id="c2"'):]


def test_taken_over_property_appears_under_mano(env):
    c, store, _, ids = env
    as_cleaner(c, "4821")
    c.post("/perimti/R1", data={"confirm": "taip"})
    page = c.get("/kalendorius").text
    assert "Kontininku 5A Vila" in page[page.index('id="c2"'):]


def test_admin_can_switch_off_team_visibility(env):
    c, store, _, ids = env
    admin = TestClient(c.app)
    as_admin(admin)
    assert "Gali matyti kitus miesto objektus" in admin.get(f"/admin/valytojos/{ids['asta']}").text
    admin.post(f"/admin/valytojos/{ids['asta']}", data={"name": "Asta", "region": "Pajūris"})  # box unticked
    assert store.cleaner(ids["asta"])["see_team"] == 0

    as_cleaner(c, "4821")
    c.get("/kalendorius/rodyti?v=visi")  # even with the cookie…
    page = c.get("/kalendorius").text
    assert "Kontininku 5A Vila" not in page[page.index('id="c2"'):] and "who-filter" not in page
    assert '<section class="team"' not in c.get("/?d=2026-12-03").text  # no team list in Darbai
    assert "Perimti valymų negalite" in c.get("/perimti/R1").text
    c.post("/perimti/R1", data={"confirm": "taip"})
    assert store.get("R1").cleaner_id == ids["rasa"]

    admin.post(f"/admin/valytojos/{ids['asta']}", data={"name": "Asta", "region": "Pajūris", "see_team": "1"})
    assert store.cleaner(ids["asta"])["see_team"] == 1


# ---- continuous stays, short names, no page transitions ----------------------------------------

def test_a_stay_across_chunk_seams_is_one_bar(env):
    c, store, *_ = env
    # a long stay on her property crossing the today seam (chunks start at 11-17, 12-01, 12-15)
    sync_stays(store, [stay("LONG", "L1", -5, 20)], checkout_from=NOW.date(), checkout_to=NOW.date() + timedelta(days=45),
               checkin_from=NOW.date(), checkin_to=NOW.date() + timedelta(days=45))
    as_cleaner(c, "4821")
    page = c.get("/kalendorius").text
    assert page.count('data-stay="LONG"') == 1           # drawn once, by the first chunk it appears in
    bar = re.search(r'data-stay="LONG"[^>]*style="left:calc\(var\(--w\) \* ([\d.]+)[^;]*;width:calc\(var\(--w\) \* ([\d.]+)', page)
    assert float(bar.group(1)) == 9.5 and float(bar.group(2)) == 25.0   # runs on past its chunk


def test_cleaner_pages_use_short_property_names(env):
    c, store, *_ = env
    store.save_listings([("L1", "Genio 9E-2 (Aiste)", "Kunigiškės", "")])
    j = store.get("A1"); j.listing_name = "Genio 9E-2 (Aiste)"; store.upsert(j)
    as_cleaner(c, "4821")
    day = c.get("/?d=2026-12-03").text
    assert "Genio 9E-2" in day and "(Aiste)" not in day
    assert "(Aiste)" not in c.get("/darbas/A1").text


def test_no_cross_page_view_transitions_left():
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "zkbot" / "web"
    css = (web / "static" / "app.css").read_text()
    base = (web / "templates" / "base.html").read_text()
    assert "@view-transition" not in css and "pagereveal" not in base


def test_day_strip_counts_team_cleanings_too(env):
    """Darbai's day strip shows her own count and, quieter, how many the team has that day."""
    c, store, ctx, ids = env
    as_cleaner(c, "4821")                                      # Asta, Pajūris
    day = (D0 + timedelta(days=2)).date().isoformat()
    page = c.get(f"/?d={day}").text
    chip = page.split(f'data-date="{day}"')[1].split("</a>")[0]
    assert 'class="cnt">1<' in chip and '<span class="tdots" aria-hidden="true"><i></i></span>' in chip  # her A1, Rasa's R1
    assert "jūsų liko 1 iš 1, komandos 1" in chip
    assert "komandos 1" in page                                 # summary line
    store.update_cleaner(ids["asta"], see_team=0)
    assert '<span class="tdots" aria-hidden="true"><i>' not in c.get(f"/?d={day}").text  # not allowed to see the team
    # finishing her cleaning: the chip shows a check instead of a number
    store.set_status("A1", "baigta")
    chip = c.get(f"/?d={day}").text.split(f'data-date="{day}"')[1].split("</a>")[0]
    assert 'class="cnt done"' in chip and "Visi baigti" in c.get(f"/?d={day}").text
