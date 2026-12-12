from tests.test_web import env, login  # noqa: F401


def test_chat_between_cleaner_and_admin(env):
    c, store, pushes = env
    login(c, "4821")
    page = c.get("/darbas/A").text
    assert 'id="pokalbis"' in page and "chat-quick" not in page   # no canned replies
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
    assert feed[-1]["text"] == "Raktai pas kaimyną" and feed[-1]["admin"] and feed[-1]["who"] == "Administratorius"
    assert "class=\"pill p-chat\"" not in c.get("/").text
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get(photo).status_code == 404
    assert c.get("/darbas/A/pokalbis").status_code == 404


def test_admins_see_which_admin_wrote(env):
    from tests.test_admin_phone import IPHONE, guesty
    from tests.test_web import NOW
    from zkbot import chat
    c, store, pushes = env
    guesty(store)
    from tests.test_admin_phone import pin_of
    linas = store.add_cleaner("Linas", pin_of("5555"), "Vilnius")
    aiste = store.add_cleaner("Aistė", pin_of("6666"), "Kaunas")
    store.db.execute("UPDATE cleaners SET roles='admin' WHERE id IN (?,?)", (linas, aiste)); store.db.commit()
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    # the shared password can't tell Linas from Aistė: nothing is signed with a guessed name
    c.post("/admin/darbas/A/pokalbis", data={"text": "Kas aš?"}, headers={"x-fetch": "1"})
    assert c.get("/admin/darbas/A/pokalbis").json()["messages"][-1]["who"] == "Administratorius"
    more = c.get("/admin/daugiau", headers=IPHONE).text
    assert "Kas jūs?" in more and "Prisijungęs:" not in more
    r = c.post("/admin/as-pin", data={"pin": "0000", "back": "/admin/daugiau"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/daugiau?pinklaida=1"
    assert "Neteisingas PIN" in c.get(r.headers["location"], headers=IPHONE).text
    assert c.post("/admin/as-pin", data={"pin": "4821", "back": "/admin/daugiau"},   # a cleaner's PIN: no
                  follow_redirects=False).headers["location"].endswith("pinklaida=1")
    c.post("/admin/as-pin", data={"pin": "5555", "back": "/admin/daugiau"})       # Linas's own PIN
    more = c.get("/admin/daugiau", headers=IPHONE).text
    assert "Kas jūs?" not in more and "Prisijungęs kaip administratorius" in more and ">Linas<" in more and "/admin/nuotrauka" in more
    store.db.execute("DELETE FROM messages")
    c.post("/admin/darbas/A/pokalbis", data={"text": "Raktai pas kaimyną"}, headers={"x-fetch": "1"})
    chat.add(store.db, "A", None, "Aš paskambinsiu", None, NOW, admin_id=aiste)  # Aistė, from her phone
    feed = c.get("/admin/darbas/A/pokalbis").json()["messages"]
    assert [(m["who"], m["aid"]) for m in feed] == [("Linas", linas), ("Aistė", aiste)]
    assert f'data-me-admin="{linas}"' in c.get("/admin/pokalbiai/A", headers=IPHONE).text
    assert "Aistė:</span>" in c.get("/admin/pokalbiai", headers=IPHONE).text   # not "Jūs:" for a colleague's message
    chat.add(store.db, "B", None, "Sena žinutė", None, NOW)   # written before names were saved: nobody's own
    inbox = c.get("/admin/pokalbiai", headers=IPHONE).text
    assert "Administratorius:</span> Sena žinutė" in inbox and "Jūs:</span> Sena" not in inbox
    c.get("/atsijungti")
    login(c, "4821")                                                          # the cleaner sees the names too
    feed = c.get("/darbas/A/pokalbis").json()["messages"]
    assert [m["who"] for m in feed] == ["Linas", "Aistė"]


def _jpeg(w=600, h=400):
    from io import BytesIO
    from PIL import Image
    b = BytesIO()
    Image.new("RGB", (w, h), (90, 120, 60)).save(b, "JPEG")
    return b.getvalue()


def test_profile_photo_shows_in_chat(env):
    from io import BytesIO
    from PIL import Image
    c, store, pushes = env
    asta = store.get("A").cleaner_id
    login(c, "4821")
    assert "Pridėti nuotrauką" in c.get("/profilis").text or "pridėkite savo nuotrauką" in c.get("/profilis").text
    r = c.post("/profilis/nuotrauka", files={"photo": ("me.jpg", _jpeg(), "image/jpeg")}, follow_redirects=False)
    assert r.headers["location"] == "/profilis?nuotrauka=ok"
    url = c.get("/profilis").text.split('<img src="')[1].split('"')[0]
    assert url.startswith(f"/zmogus/{asta}/nuotrauka?v=")
    im = Image.open(BytesIO(c.get(url).content))
    assert im.size == (320, 320)                                  # small and square
    assert c.post("/profilis/nuotrauka", files={"photo": ("x.jpg", b"not an image", "image/jpeg")},
                  follow_redirects=False).headers["location"].endswith("nuotrauka=klaida")
    c.post("/darbas/A/pokalbis", data={"text": "Labas"}, headers={"x-fetch": "1"})
    c.get("/atsijungti")
    assert c.get(url).status_code == 404                         # not for strangers
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    feed = c.get("/admin/darbas/A/pokalbis").json()["messages"]
    assert feed[-1]["av"] == url
    # the administrator can add (and remove) one for someone else
    jurga = store.get("B").cleaner_id
    c.post(f"/admin/valytojos/{jurga}/nuotrauka", files={"photo": ("j.jpg", _jpeg(300, 500), "image/jpeg")})
    assert store.cleaner(jurga)["avatar"]
    assert f"/zmogus/{jurga}/nuotrauka" in c.get("/admin/valytojos", headers={"user-agent": "iPhone"}).text
    old = store.cleaner(jurga)["avatar"]
    c.post(f"/admin/valytojos/{jurga}/nuotrauka", data={"istrinti": "1"})
    assert store.cleaner(jurga)["avatar"] is None
