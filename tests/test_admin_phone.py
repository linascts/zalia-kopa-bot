"""Admin on a phone: the cleaners' app look (day strip, cards, sheets, smooth calendar)."""
from tests.test_overrides import admin, guesty
from tests.test_web import NOW, env  # noqa: F401

def pin_of(pin):
    import hashlib, hmac
    return hmac.new(b"k" * 32, pin.encode(), hashlib.sha256).hexdigest()   # the test Ctx secret


IPHONE = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148 Safari/604.1"}


def test_phone_board_is_the_app_style_day_view(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    page = c.get("/admin", headers=IPHONE).text
    assert 'id="wstrip"' in page and 'data-base="/admin?d="' in page and 'id="daypane"' in page
    assert "Krokuvos 60" in page and "Liko 2 iš 2" in page and 'class="tabs five"' in page
    # another day swaps in place through the same URL
    nxt = c.get("/admin?d=2026-12-02", headers=IPHONE).text
    assert 'data-day="2026-12-02"' in nxt
    # a desktop still gets the table board
    assert 'id="wstrip"' not in c.get("/admin").text


def test_view_switch_cookie(env):
    c, store, _ = env
    admin(c)
    c.get("/admin/vaizdas?v=pilnas")
    assert 'id="wstrip"' not in c.get("/admin", headers=IPHONE).text
    c.get("/admin/vaizdas?v=telefonas")
    assert 'id="wstrip"' in c.get("/admin").text


def test_phone_job_page_has_sheets_and_quick_days(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    page = c.get("/admin/darbas/A", headers=IPHONE).text
    for part in ('id="sh-who"', 'id="sh-move"', 'id="sh-skip"', 'id="sh-status"', "data-set-date", "Kas valo?"):
        assert part in page
    # the sheets post to the same routes as the desktop page
    r = c.post("/admin/darbas/A/nereikia", data={"priezastis": "neatvyko"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Svečias neatvyko" in c.get("/admin/darbas/A", headers=IPHONE).text


def test_phone_calendar_loads_in_chunks(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    page = c.get("/admin/kalendorius", headers=IPHONE).text
    assert 'class="c2"' in page and "data-src=\"/admin/kalendorius/dalis?" in page and "Krokuvos 60" in page
    part = c.get("/admin/kalendorius/dalis?nuo=2026-12-15")
    assert part.status_code == 200 and 'data-row="hdr"' in part.text
    assert c.get("/admin/daugiau").status_code == 200


def test_cleaner_cannot_open_admin_phone_pages(env):
    c, store, _ = env
    for url in ("/admin/daugiau", "/admin/kalendorius/dalis?nuo=2026-12-15", "/admin/vaizdas"):
        r = c.get(url, follow_redirects=False)
        assert r.status_code in (303, 401, 404)


def test_guest_names_only_on_admin_pages(env):
    from datetime import timedelta
    from zkbot.guesty import guest_name
    from zkbot.turnovers import Stay
    c, store, _ = env
    guesty(store)
    assert guest_name({"guest": {"fullName": "Jonas Petraitis"}}) == "Jonas Petraitis"
    assert guest_name({"guests": [{"firstName": "Ona", "lastName": "Ona"}, {"isMainGuest": True, "fullName": "Rasa K"}]}) == "Rasa K"
    j = store.get("B")  # Krokuvos 60, Jurga, next guests "N"
    d = j.window_end
    store.upsert_stay(Stay("N", "L2", "Krokuvos 60", "Vilnius", d, d + timedelta(days=2), "confirmed", "airbnb",
                           adults=2, guest_name="Jonas Petraitis"))
    # the cleaner never sees it
    c.post("/prisijungti", data={"pin": "1937"})
    for url in ("/", "/?d=2026-12-01", "/darbas/B", "/kalendorius", "/kalendorius/dalis?nuo=2026-12-15"):
        assert "Petraitis" not in c.get(url).text, url
    c.get("/atsijungti")
    # the admin does, in the calendar (phone and desktop), on the board and on the cleaning
    admin(c)
    assert "Jonas Petraitis" in c.get("/admin/kalendorius", headers=IPHONE).text
    assert "Jonas Petraitis" in c.get("/admin/kalendorius").text
    assert "Jonas Petraitis" in c.get("/admin", headers=IPHONE).text
    assert "Jonas Petraitis" in c.get("/admin/darbas/B", headers=IPHONE).text


def test_guest_names_are_looked_up_by_id_a_few_at_a_time():
    from datetime import date
    from zkbot.__main__ import with_guest_names

    class G:
        calls = []
        def guest_full_name(self, gid):
            self.calls.append(gid)
            if gid == "bad":
                raise RuntimeError("guesty down")
            return {"g1": "Jonas Petraitis", "g2": "Laura Kim"}[gid]

    g, cache = G(), {}
    rs = [{"guestId": "g1", "checkIn": "2026-12-04", "checkOut": "2026-12-06"},
          {"guestId": "g2", "checkIn": "2026-12-05", "checkOut": "2026-12-07"},
          {"guestId": "bad", "checkIn": "2026-12-05", "checkOut": "2026-12-07"},
          {"guestId": "g1", "checkIn": "2027-06-01", "checkOut": "2027-06-03"}]  # far off: cache only
    with_guest_names(g, rs, cache, date(2026, 12, 3), limit=2)
    assert [r.get("guestName") for r in rs] == ["Jonas Petraitis", "Laura Kim", None, "Jonas Petraitis"]
    with_guest_names(g, rs, cache, date(2026, 12, 3), limit=2)  # the failure is not retried every sync
    assert g.calls == ["g1", "g2", "bad"]


def test_sync_keeps_a_known_guest_name():
    from datetime import date, datetime, timedelta
    from zoneinfo import ZoneInfo
    from zkbot.store import Store
    from zkbot.sync import sync_stays
    from zkbot.turnovers import Stay
    s = Store(":memory:")
    t = datetime(2026, 12, 4, 15, tzinfo=ZoneInfo("Europe/Vilnius"))
    st = Stay("R", "L", "Krokuvos 60", "Vilnius", t, t + timedelta(days=2), "confirmed", "booking", adults=2)
    kw = dict(checkout_from=date(2026, 12, 1), checkout_to=date(2026, 12, 30), checkin_from=date(2026, 12, 1),
              checkin_to=date(2026, 12, 30))
    from dataclasses import replace
    sync_stays(s, [replace(st, guest_name="Jonas")], **kw)
    sync_stays(s, [st], **kw)  # the next sync did not look the name up again
    assert s.get_stay("R").guest_name == "Jonas"


def test_phone_chat_inbox_and_conversation(env):
    c, store, _ = env
    guesty(store)
    from zkbot import chat
    chat.add(store.db, "B", store.get("B").cleaner_id, "Raktų nėra", None, NOW)
    admin(c)
    inbox = c.get("/admin/pokalbiai", headers=IPHONE).text
    assert "Raktų nėra" in inbox and 'href="/admin/pokalbiai/B"' in inbox and "conv unread" in inbox
    page = c.get("/admin/pokalbiai/B", headers=IPHONE).text
    assert 'class="chat full"' in page and 'data-url="/admin/darbas/B/pokalbis"' in page
    feed = c.get("/admin/darbas/B/pokalbis").json()
    assert feed["messages"][0]["text"] == "Raktų nėra" and "seen" in feed
    assert c.get("/admin/pokalbiai/nera").status_code == 404


def test_phone_tasks_board_assign_and_office_todos(env):
    from zkbot import tasks as tk
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    asta = store.get("A").cleaner_id
    admin(c)
    c.post(f"/admin/valytojos/{jurga}", data={"name": "Jurga", "region": "Vilnius", "roles": ["meistras"]})
    c.post(f"/admin/valytojos/{asta}", data={"name": "Asta", "region": "Kaunas", "roles": ["valytoja", "admin"]})
    # an apartment task for Jurga, and an administration to-do with a day and no apartment
    c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Pakeisti lemputę", "assignee": str(jurga)})
    r = c.post("/admin/uzduotys", data={"vieta": "admin", "title": "Suderinti fotografą", "diena": "2026-12-05"},
               follow_redirects=False)
    office = int(r.headers["location"].split("/")[-1].split("?")[0])
    x = tk.get(store.db, office)
    assert x.listing_id == "" and x.office and tk.plan_text(x) == "Št 12-05"
    page = c.get("/admin/uzduotys", headers=IPHONE).text
    assert 'id="sh-assign"' in page and 'id="sh-new"' in page and "Suderinti fotografą" in page
    assert "Jurga" in page and "Administravimas" in page and "data-q-input" in page
    assert '>Nepriskirtos' in page and 'data-f-who' in page   # filter chips and a person picker
    # one tap: give the office to-do to Asta (an administrator)
    r = c.post(f"/admin/uzduotys/{office}/priskirti", data={"assignee": str(asta), "back": "/admin/uzduotys?kas=visi"},
               follow_redirects=False)
    assert r.headers["location"] == "/admin/uzduotys?kas=visi"
    assert tk.get(store.db, office).assignee_id == asta
    assert any(cid == asta and m["title"].startswith("Jums užduotis") for cid, m in pushes)
    # status from the sheet
    c.post(f"/admin/uzduotys/{office}/busena", data={"status": "atlikta"})
    assert tk.get(store.db, office).status == "atlikta" and tk.get(store.db, office).done_at
    assert "Suderinti fotografą" in c.get("/admin/uzduotys?busena=atliktos", headers=IPHONE).text
    # the phone task page
    tpage = c.get(f"/admin/uzduotys/{office}", headers=IPHONE).text
    for part in ('id="sh-who"', 'id="sh-plan"', 'id="sh-status"', 'id="sh-edit"', "Administravimas"):
        assert part in tpage
    # an office to-do nobody has is not offered to handymen as a free job
    c.post(f"/admin/uzduotys/{office}/busena", data={"status": "nauja"})
    c.post(f"/admin/uzduotys/{office}/priskirti", data={"assignee": ""})
    c.get("/atsijungti")
    c.post("/prisijungti", data={"pin": "1937"})
    assert "Suderinti fotografą" not in c.get("/uzduotys").text
    assert c.get(f"/uzduotys/{office}").status_code == 404


def test_pin_admin_sees_mano(env):
    c, store, _ = env
    asta = store.get("A").cleaner_id
    admin(c)
    c.post(f"/admin/valytojos/{asta}", data={"name": "Asta", "region": "Kaunas", "roles": ["valytoja", "admin"]})
    c.post("/admin/uzduotys", data={"vieta": "admin", "title": "Užsakyti medžiagas", "assignee": str(asta)})
    c.get("/atsijungti")
    c.post("/prisijungti", data={"pin": "4821", "admin": "1"})
    page = c.get("/admin/uzduotys?kas=mano", headers=IPHONE).text
    assert ">Mano" in page and "Užsakyti medžiagas" in page


def test_phone_tasks_mine_first_red_only_mine_and_search(env):
    from zkbot import tasks as tk
    c, store, _ = env
    jurga = store.get("B").cleaner_id
    admin(c)
    c.post(f"/admin/valytojos/{jurga}", data={"name": "Jurga", "region": "Vilnius", "roles": ["meistras"]})
    linas = store.add_cleaner("Linas", "x", "Vilnius")
    store.db.execute("UPDATE cleaners SET roles='admin' WHERE id=?", (linas,)); store.db.commit()
    # an old task of mine, a new urgent one of Jurga's, a new urgent one of mine
    old = tk.create(store.db, "L1", "Senas darbas", "", "kita", False, linas, "x", NOW.replace(day=1))
    c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Jurgos skubus", "assignee": str(jurga), "urgent": "1"})
    c.post("/admin/uzduotys", data={"objektas": "L2", "title": "Mano skubus", "assignee": str(linas), "urgent": "1"})
    page = c.get("/admin/uzduotys", headers=IPHONE).text   # password login, the one admin-only person is me
    mano, naujos, kitos = (page.index(f'data-sec="{k}"') for k in ("mano", "naujos", "kitos"))
    assert mano < page.index("Mano skubus") < page.index("Senas darbas") < naujos < page.index("Jurgos skubus") < kitos
    row = lambda t: page[page.rindex('<div class="tk3', 0, page.index(t)):page.index(t)]
    assert " urgent" in row("Mano skubus") and " urgent" not in row("Jurgos skubus") and "urg-other" in row("Jurgos skubus")
    assert 'data-mine' in row("Senas darbas") and f'data-who="{jurga}"' in row("Jurgos skubus")
    assert 'data-q="jurgos skubus' in page
    assert 'Užduotys</span><i class="tab-badge" aria-label="2">' in page   # the badge counts mine, not all 3
    # who I am comes from the login, there is no picker
    assert c.post("/admin/as", data={"person_id": str(jurga)}).status_code in (404, 405)
    assert "Aš esu" not in c.get("/admin/daugiau", headers=IPHONE).text
    assert old


def test_phone_inbox_has_search_and_person_filter(env):
    c, store, _ = env
    guesty(store)
    from zkbot import chat
    chat.add(store.db, "B", store.get("B").cleaner_id, "Raktų nėra", None, NOW)
    chat.add(store.db, "A", store.get("A").cleaner_id, "Viskas gerai", None, NOW)
    admin(c)
    inbox = c.get("/admin/pokalbiai", headers=IPHONE).text
    assert "data-q-input" in inbox and "data-f-who" in inbox and "raktų nėra" in inbox
    chat.add(store.db, "B", None, "Pažiūrėsiu", None, NOW)   # older messages stay searchable
    assert "raktų nėra pažiūrėsiu" in c.get("/admin/pokalbiai", headers=IPHONE).text
    assert "data-empty" in inbox


def test_phone_team_apartments_and_notifications(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    team = c.get("/admin/valytojos", headers=IPHONE).text
    assert "Komanda" in team and 'id="sh-add"' in team and "Asta" in team and 'class="tabs five"' in team
    props = c.get("/admin/objektai", headers=IPHONE).text
    assert 'id="sh-pcl"' in props and 'id="sh-acc"' in props and "Krokuvos 60" in props
    assert 'id="sujungimai"' in c.get("/admin/objektai?pilnas=1", headers=IPHONE).text  # merging stays on the full page
    notes = c.get("/admin/pranesimai", headers=IPHONE).text
    assert "Pranešimai" in notes and 'class="tabs five"' in notes
    assert 'class="tabs five"' not in c.get("/admin/pranesimai").text   # a computer keeps the table page


def test_phone_reports_time_off_and_inventory(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    rep = c.get("/admin/ataskaitos", headers=IPHONE).text
    assert "Ataskaitos" in rep and 'class="tiles"' in rep and "Atsisiųsti Excel" in rep
    off = c.get("/admin/nedirba", headers=IPHONE).text
    assert "Kas nedirba" in off and 'class="tabs five"' in off
    inv = c.get("/admin/inventorius", headers=IPHONE).text
    assert "Inventorius" in inv and "Likučiai" in inv and 'class="tabs five"' in inv
    assert 'class="tabs five"' not in c.get("/admin/ataskaitos").text   # a computer keeps the table pages


def test_admins_switch_between_my_apartments_and_all(env):
    from zkbot import chat, tasks as tk
    c, store, _ = env
    guesty(store)
    linas = store.add_cleaner("Linas", pin_of("5555"), "Vilnius")
    aiste = store.add_cleaner("Aistė", pin_of("6666"), "Kaunas")
    store.db.execute("UPDATE cleaners SET roles='admin' WHERE id IN (?,?)", (linas, aiste)); store.db.commit()
    admin(c)
    c.post("/admin/as-pin", data={"pin": "5555", "back": "/admin"})   # the shared password, then Linas's own PIN
    # each apartment gets the administrator who looks after it
    assert c.post("/admin/objektai/L2/admin", data={"admin_id": str(linas)}, follow_redirects=False).status_code == 303
    c.post("/admin/objektai/L1/admin", data={"admin_id": str(aiste)})
    assert store.property_admins() == {"L2": [linas], "L1": [aiste]}
    assert 'id="sh-adm"' in c.get("/admin/objektai", headers=IPHONE).text
    tk.create(store.db, "L1", "Aistės bute", "", "kita", False, None, "x", NOW)
    tk.create(store.db, "L2", "Lino bute", "", "kita", False, None, "x", NOW)
    chat.add(store.db, "A", store.get("A").cleaner_id, "Žinutė iš Kauno", None, NOW)
    chat.add(store.db, "B", store.get("B").cleaner_id, "Žinutė iš Vilniaus", None, NOW)
    page = c.get("/admin/uzduotys", headers=IPHONE).text
    assert "Aistės bute" in page and "Lino bute" in page and "scope-hint" not in page   # everything by default
    more = c.get("/admin/daugiau", headers=IPHONE).text   # the switch lives in Daugiau
    assert "Rodyti butus" in more and "/admin/apimtis?v=mano" in more
    # one tap: only mine
    r = c.get("/admin/apimtis?v=mano&back=/admin/uzduotys", follow_redirects=False)
    assert r.headers["location"] == "/admin/uzduotys"
    page = c.get("/admin/uzduotys", headers=IPHONE).text
    assert "Lino bute" in page and "Aistės bute" not in page and "scope-tg" not in page
    assert 'class="scope-hint"' in page and "Kitų administratorių: <b>1</b>" in page   # it says something is hidden
    assert 'Užduotys</span><i class="tab-badge" aria-label="1">' in page and 'aria-label="1">1</i>' in page
    inbox = c.get("/admin/pokalbiai", headers=IPHONE).text
    assert "Žinutė iš Vilniaus" in inbox and "Žinutė iš Kauno" not in inbox
    board = c.get("/admin?d=2026-12-01", headers=IPHONE).text
    assert "Krokuvos 60" in board and "Dovydaitis" not in board
    cal = c.get("/admin/kalendorius", headers=IPHONE).text
    assert "Krokuvos 60" in cal and "Dovydaitis" not in cal
    # and back to everything
    c.get("/admin/apimtis?v=visi&back=/admin/uzduotys")
    assert "Aistės bute" in c.get("/admin/uzduotys", headers=IPHONE).text
    # an apartment can have several administrators; both of them see it under "Mano"
    c.post("/admin/objektai/L1/admin", data={"admin_id": [str(aiste), str(linas)]})
    assert store.property_admins()["L1"] == sorted([aiste, linas], key=lambda i: store.cleaner(i)["name"])
    c.get("/admin/apimtis?v=mano&back=/admin/uzduotys")
    assert "Aistės bute" in c.get("/admin/uzduotys", headers=IPHONE).text
    c.post("/admin/objektai/L1/admin", data={})   # nobody: everyone sees it
    assert "L1" not in store.property_admins()
    c.get("/admin/apimtis?v=visi&back=/admin")
    # an outside address is never a redirect target
    assert c.get("/admin/apimtis?v=mano&back=https://kitur.lt", follow_redirects=False).headers["location"] == "/admin"


def test_cancelled_cleaning_stays_faintly_in_admin_calendar(env):
    c, store, _ = env
    guesty(store)
    admin(c)
    store.db.execute("UPDATE jobs SET status='atsaukta' WHERE reservation_id='B'"); store.db.commit()
    page = c.get("/admin/kalendorius", headers=IPHONE).text
    assert "c2-mk st-atsaukta" in page and "Atšauktas valymas" in page
    assert 'href="/admin/darbas/B"' in page
    # the cleaners' own calendar doesn't show it
    c.get("/atsijungti")
    c.post("/prisijungti", data={"pin": "1937"})
    assert "st-atsaukta" not in c.get("/kalendorius").text


def test_office_todos_are_shared_by_all_admins_in_tik_mano(env):
    from zkbot import tasks as tk
    c, store, _ = env
    guesty(store)
    linas = store.add_cleaner("Linas", pin_of("5555"), "Vilnius")
    aiste = store.add_cleaner("Aistė", pin_of("6666"), "Kaunas")
    store.db.execute("UPDATE cleaners SET roles='admin' WHERE id IN (?,?)", (linas, aiste)); store.db.commit()
    admin(c)
    c.post("/admin/as-pin", data={"pin": "5555", "back": "/admin"})   # the shared password: say who you are
    c.post("/admin/objektai/L1/admin", data={"admin_id": str(aiste)})
    tk.create(store.db, "", "Užsakyti popierių", "", "kita", False, aiste, "x", NOW)
    tk.create(store.db, "L1", "Aistės bute", "", "kita", False, aiste, "x", NOW)
    c.get("/admin/apimtis?v=mano&back=/admin/uzduotys")
    page = c.get("/admin/uzduotys", headers=IPHONE).text
    assert "Užsakyti popierių" in page and "Aistės bute" not in page
