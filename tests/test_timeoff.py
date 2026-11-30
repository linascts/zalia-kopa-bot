from tests.test_web import env, login  # noqa: F401

from zkbot import timeoff


def test_time_off_flow(env):
    c, store, _ = env
    # a Kaunas teammate who may take cleanings over
    rasa = store.add_cleaner("Rasa", "x" * 64, "Kaunas")
    login(c, "4821")
    r = c.post("/profilis/nedirbsiu", data={"nuo": "2026-12-01", "iki": "2026-12-02", "reason": "Liga", "note": "gripas"},
               follow_redirects=False)
    assert r.headers["location"].endswith("nedirba=ok#nedirbsiu")
    asta = store.get("A").cleaner_id
    assert timeoff.is_off(store.db, asta, store.get("A").window_start.date())
    out = store.pending()
    admin = [p for p in out if p["cleaner_id"] is None and p["title"] == "Nedirbs: Asta"]
    assert admin and "1 valym. reikia perduoti" in admin[0]["body"]
    help_ = [p for p in out if p["cleaner_id"] == rasa]
    assert help_ and help_[0]["title"] == "Reikia pagalbos" and "Dovydaitis 94-1B" in help_[0]["body"]
    assert not [p for p in out if p["title"].startswith("Reikia pagalbos") and p["cleaner_id"] not in (rasa,)]

    prof = c.get("/profilis").text
    assert "Liga" in prof and "gripas" in prof
    day = c.get("/").text
    assert "Šią dieną pažymėjote, kad nedirbate" in day and "wday" in day and " off" in day

    c.get("/atsijungti")
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get("/admin/nedirba").text
    assert "Asta" in page and "Dovydaitis 94-1B" in page and "Perduoti" in page
    assert "Asta nedirba" in c.get("/admin").text
    c.post("/admin/darbas/A/valytoja", data={"cleaner_id": str(rasa), "back": "/admin/nedirba"})
    assert store.get("A").cleaner_id == rasa
    assert "jau perduoti" in c.get("/admin/nedirba").text


def test_cancel_own_only_and_past_rejected(env):
    c, store, _ = env
    login(c, "4821")
    assert "klaida" in c.post("/profilis/nedirbsiu", data={"nuo": "2026-11-01", "iki": "2026-11-02"},
                              follow_redirects=False).headers["location"]
    c.post("/profilis/nedirbsiu", data={"nuo": "2026-12-05"})
    tid = store.db.execute("SELECT id FROM time_off").fetchone()[0]
    c.get("/atsijungti")
    login(c, "1937")
    assert c.post(f"/profilis/nedirbsiu/{tid}/atsaukti").status_code == 404
    c.get("/atsijungti")
    login(c, "4821")
    c.post(f"/profilis/nedirbsiu/{tid}/atsaukti")
    assert timeoff.get(store.db, tid) is None
