from datetime import datetime

from tests.test_web import NOW, env, login  # noqa: F401

from zkbot import guide
from zkbot.__main__ import guide_of


def test_guide_from_guesty_listing():
    g = guide_of({"_id": "L1", "pictures": [{"original": "https://img/1.jpg", "thumbnail": "https://img/1t.jpg"}, {"caption": "x"}],
                  "checkInInstructions": {"primaryCheckIn": "lockbox", "notes": " Kodas 1234 ", "pictureUrls": ["https://img/k.jpg"]}})
    assert g == {"pictures": [{"src": "https://img/1.jpg", "thumb": "https://img/1t.jpg", "caption": ""}],
                 "checkin_notes": "Kodas 1234", "checkin_type": "lockbox", "checkin_alt": "", "checkin_pics": ["https://img/k.jpg"]}


def test_guide_page_access_and_admin_text(env):
    c, store, _ = env
    guide.save_from_guesty(store.db, {"L1": guide_of({"pictures": [{"original": "https://img/1.jpg"}],
                                                      "checkInInstructions": {"primaryCheckIn": "lockbox", "notes": "Dėžutė prie durų, kodas 7788"}})},
                           NOW)
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    assert "Dėžutė prie durų" in c.get("/admin/atmintine/L1").text
    c.post("/admin/atmintine/L1", data={"text": "Šiukšlės – kieme kairėje"})
    c.get("/atsijungti")

    login(c, "4821")
    page = c.get("/butas/L1").text
    assert "https://img/1.jpg" in page and "Raktų dėžutė" in page and "kodas 7788" in page
    assert "Kodas 4821#" in page and "Šiukšlės – kieme kairėje" in page
    assert 'href="/butas/L1"' in c.get("/darbas/A").text
    assert c.get("/butas/L2").status_code == 404  # not her apartment: no door codes
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get("/butas/L1").status_code == 404


def test_cover_thumbnails_on_cards_and_calendar(env):
    c, store, _ = env
    guide.save_from_guesty(store.db, {"L1": guide_of({"pictures": [
        {"original": "https://assets.guesty.com/image/upload/v1/p/a.jpg"}]})}, NOW)
    login(c, "4821")
    home = c.get("/").text
    assert "/image/upload/c_fill,g_auto,w_128,h_128,q_auto,f_auto/v1/p/a.jpg" in home
    assert 'class="job-cover"' in c.get("/darbas/A").text
    assert "/image/upload/c_fill" in c.get("/kalendorius").text
