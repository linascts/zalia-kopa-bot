from tests.test_web import env, login  # noqa: F401  (fixture)

from zkbot import inventory as inv


def item_id(store, name):
    return store.db.execute("SELECT id FROM inv_items WHERE name=?", (name,)).fetchone()[0]


def test_catalogue_seeded_once_with_extras_off(env):
    _, store, _ = env
    n = store.db.execute("SELECT COUNT(*) FROM inv_items").fetchone()[0]
    inv.setup(store.db)
    assert store.db.execute("SELECT COUNT(*) FROM inv_items").fetchone()[0] == n > 40
    names = {i.name for i in inv.items(store.db, "L1")}
    assert "Kavos kapsulės" in names and "Šaukštai" in names and "Malkos" not in names


def test_job_page_shows_inventory_not_checklist(env):
    c, store, _ = env
    login(c, "4821")
    page = c.get("/darbas/A").text
    assert 'href="/inventorius/L1"' in page and "Kas padaryta" not in page and "Kavos kapsulės" not in page
    lst = c.get("/inventorius").text
    assert 'href="/inventorius/L1"' in lst and "Dovydaitis 94-1B" in lst and "Dar nepažymėta" in lst
    assert "/inventorius/L2" not in lst
    page = c.get("/inventorius/L1").text
    assert "Kavos kapsulės" in page and "6/6" in page and "<svg class=\"ic\"" in page and "☕" not in page and "viskas gerai" in page and 'data-url="/inventorius/L1"' in page
    assert c.get("/inventorius/L2").status_code == 404


def test_level_saves_snaps_and_alerts_admin_once(env):
    c, store, _ = env
    login(c, "4821")
    kap = item_id(store, "Kavos kapsulės")
    r = c.post("/inventorius/L1", data={"item": kap, "value": 40}, headers={"x-fetch": "1"}).json()
    assert r == {"ok": True, "value": 50, "label": "½", "state": "ok", "hint": ""}
    assert not [p for p in store.pending() if p["title"].startswith("Trūksta")]
    r = c.post("/inventorius/L1", data={"item": kap, "value": 0}, headers={"x-fetch": "1"}).json()
    assert r["state"] == "out" and r["label"] == "Baigėsi"
    c.post("/inventorius/L1", data={"item": kap, "value": 0}, headers={"x-fetch": "1"})
    alerts = [p for p in store.pending() if p["title"] == "Trūksta: Kavos kapsulės"]
    assert len(alerts) == 1 and alerts[0]["cleaner_id"] is None and "Dovydaitis 94-1B" in alerts[0]["body"]
    # restocked, then out again -> a new alert
    c.post("/inventorius/L1", data={"item": kap, "value": 100}, headers={"x-fetch": "1"})
    c.post("/inventorius/L1", data={"item": kap, "value": 0}, headers={"x-fetch": "1"})
    assert len([p for p in store.pending() if p["title"] == "Trūksta: Kavos kapsulės"]) == 2
    # Darbai card shows the shortage
    assert "Inventorius: 1 trūksta" in c.get("/").text


def test_count_have_over_target(env):
    c, store, _ = env
    login(c, "4821")
    sp = item_id(store, "Šaukštai")
    r = c.post("/inventorius/L1", data={"item": sp, "value": 8}, headers={"x-fetch": "1"}).json()
    assert r["label"] == "8 / 6" and r["hint"] == "+2 rezerve" and r["state"] == "ok"
    r = c.post("/inventorius/L1", data={"item": sp, "value": 4}, headers={"x-fetch": "1"}).json()
    assert r["state"] == "short" and r["hint"] == "trūksta 2"
    # another cleaner's job: not allowed
    assert c.post("/inventorius/L2", data={"item": sp, "value": 1}).status_code == 404
    lst = c.get("/inventorius").text
    assert "1 trūksta" in lst and "Asta" in lst


def test_admin_list_settings_custom_and_copy(env):
    c, store, _ = env
    login(c, "4821")
    kap = item_id(store, "Kavos kapsulės")
    c.post("/inventorius/L1", data={"item": kap, "value": 0}, headers={"x-fetch": "1"})
    c.get("/atsijungti")
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get("/admin/inventorius").text
    assert "Kavos kapsulės" in page and "Baigėsi" in page and "Asta" in page and "×1" in page
    assert "Kavos kapsulės" not in c.get("/admin/inventorius?objektas=L2").text.split("Trūksta (")[1].split("Objektai")[0]

    # switch coffee capsules off in L1 (and switch the firewood on), set spoons to 8
    its = inv.items(store.db, "L1", all_items=True)
    on = [str(i.id) for i in its if i.enabled and i.name != "Kavos kapsulės"] + [str(item_id(store, "Malkos"))]
    data = {"on": on, f"t{item_id(store, 'Šaukštai')}": "8"}
    assert c.post("/admin/inventorius/L1", data=data, follow_redirects=False).status_code == 303
    names = {i.name: i for i in inv.items(store.db, "L1")}
    assert "Kavos kapsulės" not in names and "Malkos" in names and names["Šaukštai"].target == 8
    assert "Kavos kapsulės" not in c.get("/admin/inventorius").text.split("Objektai")[0]

    c.post("/admin/inventorius/L1/nauja", data={"name": "Kava pupelėms", "category": "Virtuvė", "kind": "level"})
    assert "Kava pupelėms" in {i.name for i in inv.items(store.db, "L1")}
    assert "Kava pupelėms" not in {i.name for i in inv.items(store.db, "L2")}
    c.post("/admin/inventorius/L1/kopijuoti", data={"to": ["L2"]})
    l2 = {i.name: i for i in inv.items(store.db, "L2")}
    assert "Kava pupelėms" in l2 and "Malkos" in l2 and l2["Šaukštai"].target == 8 and "Kavos kapsulės" not in l2
    assert c.get("/admin/inventorius/L1").status_code == 200


def test_admin_edits_stock_too(env):
    c, store, _ = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    sp = item_id(store, "Šaukštai")
    assert "Šaukštai" in c.get("/inventorius/L2").text
    r = c.post("/inventorius/L2", data={"item": sp, "value": 7}, headers={"x-fetch": "1"}).json()
    assert r["label"] == "7 / 6"
    assert "administratorius" in c.get("/admin/inventorius?visi=1").text


def test_unmarked_items_count_as_all_there(env):
    c, store, _ = env
    its = inv.items(store.db, "L1")
    assert its and not any(i.needs for i in its)
    sp = next(i for i in its if i.name == "Šaukštai")
    assert sp.label == "6 / 6" and sp.updated_at is None
    login(c, "4821")
    assert "Viskas gerai" in c.get("/inventorius").text
