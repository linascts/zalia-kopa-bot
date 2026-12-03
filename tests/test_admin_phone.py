"""Admin on a phone: the cleaners' app look (day strip, cards, sheets, smooth calendar)."""
from tests.test_overrides import admin, guesty
from tests.test_web import NOW, env  # noqa: F401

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
