from tests.test_web import env, login  # noqa: F401


def test_chat_between_cleaner_and_admin(env):
    c, store, pushes = env
    login(c, "4821")
    assert 'id="pokalbis"' in c.get("/darbas/A").text and "Vėluoju 15 min" in c.get("/darbas/A").text
    r = c.post("/darbas/A/pokalbis", data={"text": "Raktų nėra"}, headers={"x-fetch": "1"}).json()
    assert r["messages"][-1]["text"] == "Raktų nėra" and not r["messages"][-1]["admin"]
    # NOW is 09:00: daytime, so the admin is pushed at once
    assert any(cid is None and m["title"].startswith("Žinutė: Asta") and m["body"] == "Raktų nėra" for cid, m in pushes)
    assert c.post("/darbas/B/pokalbis", data={"text": "x"}).status_code == 404  # not her job
    r = c.post("/darbas/A/pokalbis", files={"photo": ("a.jpg", b"\xff\xd8jpeg", "image/jpeg")}, data={"text": ""},
               headers={"x-fetch": "1"}).json()
    photo = r["messages"][-1]["photo"]
    assert photo and c.get(photo).content == b"\xff\xd8jpeg"
    c.get("/atsijungti")

    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    assert '<span class="badge">2</span>' in c.get("/admin").text
    inbox = c.get("/admin/pokalbiai").text
    assert "Dovydaitis 94-1B" in inbox and "Asta" in inbox
    feed = c.get("/admin/darbas/A/pokalbis").json()["messages"]
    assert [m["text"] for m in feed] == ["Raktų nėra", ""]
    assert '<span class="badge">' not in c.get("/admin").text.split("</header>")[0]  # read now
    c.post("/admin/darbas/A/pokalbis", data={"text": "Raktai pas kaimyną"}, headers={"x-fetch": "1"})
    asta = store.get("A").cleaner_id
    assert any(cid == asta and m["title"] == "Žinutė · Dovydaitis 94-1B" for cid, m in pushes)
    c.get("/atsijungti")

    login(c, "4821")
    home = c.get("/").text
    assert "class=\"pill p-chat\"" in home and 'class="tab-badge"' in home
    feed = c.get("/darbas/A/pokalbis?after=0").json()["messages"]
    assert feed[-1]["text"] == "Raktai pas kaimyną" and feed[-1]["admin"] and feed[-1]["who"] == "Linas"
    assert "class=\"pill p-chat\"" not in c.get("/").text
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get(photo).status_code == 404
    assert c.get("/darbas/A/pokalbis").status_code == 404
