from datetime import timedelta

from tests.test_web import NOW, env, login  # noqa: F401

from zkbot import notifs, tasks as tk
from zkbot.turnovers import Stay


def make_handyman(c, store, cid):
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    c.post(f"/admin/valytojos/{cid}", data={"name": "Jurga", "region": "Vilnius", "roles": ["meistras"]})


def test_roles_task_flow_and_privacy(env):
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    make_handyman(c, store, jurga)
    assert tk.roles_of(store.cleaner(jurga)) == {"meistras"}
    # admin creates a task from a cleaner's report on job A, for nobody in particular
    r = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Pakeisti lemputę vonioje", "details": "Neveikia",
                                        "kind": "elektra", "saltinis": "Valytoja Asta", "is_rid": "A"},
               follow_redirects=False)
    tid = int(r.headers["location"].split("/")[-1].split("?")[0])
    assert any(cid == jurga and m["title"] == "Nauja užduotis" for cid, m in pushes)  # all handymen told
    assert "Pakeisti lemputę" in c.get("/admin/uzduotys").text
    c.get("/atsijungti")

    login(c, "1937")                                   # Jurga, now only a handyman
    assert c.get("/", follow_redirects=False).headers["location"] == "/uzduotys"
    page = c.get("/uzduotys").text
    assert "Laisvos" in page and "Pakeisti lemputę vonioje" in page and "Užduotys" in page
    assert "/inventorius" not in page.split('class="tabs')[1].split('</nav>')[0]           # no cleaner tabs
    tp = c.get(f"/uzduotys/{tid}").text
    assert "Imu šią užduotį" in tp and "Kada butas laisvas" in tp and "Kodas 4821#" not in tp  # no door code yet
    c.post(f"/uzduotys/{tid}/imu")
    assert tk.get(store.db, tid).assignee_id == jurga
    tp = c.get(f"/uzduotys/{tid}").text
    assert "Kodas 4821#" in tp and "Pradedu" in tp     # now hers: access info like cleaners get
    assert c.get("/butas/L1").status_code == 200
    c.post(f"/uzduotys/{tid}/pradejau")
    r = c.post(f"/uzduotys/{tid}/atlikta", data={"note": "Pakeista", "minutes": "20", "cost": "3,5"})
    x = tk.get(store.db, tid)
    assert x.status == "atlikta" and x.minutes == 20 and x.cost == 3.5
    assert any(cid is None and m["title"].startswith("Užduotis atlikta") for cid, m in pushes)
    c.get("/atsijungti")
    login(c, "4821")                                   # Asta: cleaner, not a handyman
    assert c.get(f"/uzduotys/{tid}").status_code == 404
    assert 'href="/uzduotys"' not in c.get("/").text


def test_free_windows():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Vilnius")
    now = datetime(2026, 12, 2, 9, 0, tzinfo=tz)
    def st(ci, co):
        return Stay("x", "L", "n", "c", ci, co, "confirmed", "airbnb")
    stays = [st(now - timedelta(days=1), now.replace(hour=11)), st(now.replace(hour=15), now + timedelta(days=2))]
    w = tk.free_windows(stays, now)
    assert w[0] == (now.replace(hour=11), now.replace(hour=15)) and w[1][1] is None


def test_handyman_cannot_take_cleanings_and_plans_a_visit_with_the_cleaner(env):
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    asta = store.get("A").cleaner_id
    make_handyman(c, store, jurga)
    store.update_cleaner(jurga, see_team=1, region="Kaunas")
    r = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Pakeisti lemputę", "kind": "elektra",
                                        "assignee": str(jurga)}, follow_redirects=False)
    tid = int(r.headers["location"].split("/")[-1].split("?")[0])
    c.get("/atsijungti")

    login(c, "1937")
    assert c.post("/perimti/A", data={"confirm": "taip"}).status_code == 403
    day = store.get("A").window_start.date().isoformat()
    c.post(f"/uzduotys/{tid}/planas", data={"diena": day, "nuo": "12:00", "iki": "13:00"})
    x = tk.get(store.db, tid)
    assert tk.plan_text(x).endswith("12:00–13:00")
    assert any(cid is None and m["title"].startswith("Jurga atvyks") for cid, m in pushes)
    assert any(cid == asta and m["title"].startswith("Meistras atvyks") for cid, m in pushes)   # same-day cleaner told
    c.post(f"/uzduotys/{tid}/pokalbis", data={"text": "Būsiu 12:00"}, headers={"x-fetch": "1"})
    c.get("/atsijungti")

    login(c, "4821")                                    # Asta, cleaning that apartment that day
    job = c.get("/darbas/A").text
    assert "Atvyks meistras" in job and f'/uzduotys/{tid}#pokalbis' in job
    tp = c.get(f"/uzduotys/{tid}").text
    assert "Pokalbis su meistru" in tp and "Imu šią užduotį" not in tp and "Pradedu" not in tp
    feed = c.get(f"/uzduotys/{tid}/pokalbis").json()["messages"]
    assert feed[0]["text"] == "Būsiu 12:00" and feed[0]["cid"] == jurga
    c.post(f"/uzduotys/{tid}/pokalbis", data={"text": "Jau baigiau, galite ateiti"}, headers={"x-fetch": "1"})
    assert any(cid == jurga and m["body"] == "Jau baigiau, galite ateiti" for cid, m in pushes)
    assert c.post(f"/uzduotys/{tid}/imu").status_code == 403


def test_external_specialist_admin_plans_visit_and_calendars(env):
    c, store, pushes = env
    asta = store.get("A").cleaner_id
    jurga = store.get("B").cleaner_id
    make_handyman(c, store, jurga)
    before = len(pushes)
    r = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Patikrinti katilą", "assignee": "ext",
                                        "ext_name": "UAB Šiluma", "ext_phone": "+37060000000"}, follow_redirects=False)
    tid = int(r.headers["location"].split("/")[-1].split("?")[0])
    x = tk.get(store.db, tid)
    assert x.who == "UAB Šiluma" and x.assignee_id is None
    assert len(pushes) == before                          # outside specialist: nobody is pushed
    page = c.get(f"/admin/uzduotys/{tid}").text
    assert "tel:+37060000000" in page
    day = store.get("A").window_start.date().isoformat()
    c.post(f"/admin/uzduotys/{tid}/planas", data={"diena": day, "nuo": "12:00", "iki": "13:00"})
    assert any(cid == asta and "UAB Šiluma" in m["title"] for cid, m in pushes)   # cleaner that day is told
    cal = c.get(f"/admin/kalendorius?nuo={day}&rodyti=uzduotys").text
    assert "Užduotis: Patikrinti katilą" in cal and "Valymas 11:00" not in cal
    assert "Valymas" in c.get(f"/admin/kalendorius?nuo={day}&rodyti=valymai").text
    c.get("/atsijungti")
    login(c, "4821")
    job = c.get("/darbas/A").text
    assert "Atvyks meistras" in job and "UAB Šiluma" in job and "Rašyti meistrui" not in job
    c.get("/atsijungti")
    login(c, "1937")                                      # handyman calendar: occupancy, no cleanings
    cal = c.get("/kalendorius").text
    assert 'href="/darbas/' not in cal and "Svečiai:" not in cal


def test_day_marks_for_visit_picker():
    from datetime import date, datetime
    from types import SimpleNamespace as NS
    from zkbot.tasks import day_marks
    st = [NS(check_in=datetime(2026, 12, 1, 15), check_out=datetime(2026, 12, 4, 11)),
          NS(check_in=datetime(2026, 12, 4, 15), check_out=datetime(2026, 12, 6, 11))]
    m = day_marks(st, date(2026, 12, 1), days=10)
    assert m["2026-12-01"] == {"k": "turn", "t": "iki 15:00"}
    assert m["2026-12-02"] == {"k": "busy"} and m["2026-12-03"] == {"k": "busy"}
    assert m["2026-12-04"] == {"k": "turn", "t": "11:00–15:00"}
    assert m["2026-12-06"] == {"k": "turn", "t": "nuo 11:00"}
    assert "2026-12-07" not in m  # free


IPHONE = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148 Safari/604.1"}


def test_several_handymen_on_one_task(env):
    c, store, pushes = env
    jurga, asta = store.get("B").cleaner_id, store.get("A").cleaner_id
    make_handyman(c, store, jurga)
    c.post(f"/admin/valytojos/{asta}", data={"name": "Asta", "region": "Kaunas", "roles": ["valytoja", "meistras"]})
    # created for two people at once: both get a push, both are on it
    r = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Surinkti spintą", "assignee": [str(jurga), str(asta)]},
               follow_redirects=False)
    tid = int(r.headers["location"].split("/")[-1].split("?")[0])
    x = tk.get(store.db, tid)
    assert x.ids == [jurga, asta] and x.assignee_id == jurga and x.who == "Jurga, Asta" and x.who_short == "Jurga +1"
    told = {cid for cid, m in pushes if m["title"] == "Nauja užduotis"}
    assert {jurga, asta} <= told
    assert tk.open_count(store.db, asta) == 1 and [t.id for t in tk.listing(store.db, assignee_id=asta)] == [tid]
    page = c.get("/admin/uzduotys", headers=IPHONE).text
    assert "Jurga +1" in page and f'data-who="{jurga},{asta}"' in page and 'type="checkbox" name="assignee"' in page
    assert "Atlieka kartu" in c.get(f"/admin/uzduotys/{tid}", headers=IPHONE).text
    c.get("/atsijungti")

    login(c, "4821")                                   # Asta: both see it as theirs, with the door code
    tp = c.get(f"/uzduotys/{tid}").text
    assert "Kodas 4821#" in tp and "Atliekate kartu su" in tp and "Jurga" in tp
    assert "Surinkti spintą" in c.get("/uzduotys").text
    pushes.clear()
    c.post(f"/uzduotys/{tid}/atlikta", data={"note": "Surinkta"})
    assert tk.get(store.db, tid).status == "atlikta"
    assert any(cid == jurga and m["title"].startswith("Užduotis atlikta") for cid, m in pushes)  # the other one knows
    c.get("/atsijungti")

    # the admin changes the group: only the newcomer is told, the one taken off loses access
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    c.post(f"/admin/uzduotys/{tid}/busena", data={"status": "nauja"})
    pushes.clear()
    c.post(f"/admin/uzduotys/{tid}/priskirti", data={"assignee": [str(asta)]})
    assert tk.get(store.db, tid).ids == [asta] and not pushes
    c.post(f"/admin/uzduotys/{tid}/priskirti", data={"assignee": [str(asta), str(jurga)]})
    assert tk.get(store.db, tid).ids == [asta, jurga]
    assert [cid for cid, m in pushes if m["title"].startswith("Jums užduotis")] == [jurga]
    c.post(f"/admin/uzduotys/{tid}/priskirti", data={"assignee": [str(asta)]})
    c.get("/atsijungti")
    login(c, "1937")
    assert c.get(f"/uzduotys/{tid}").status_code == 404


def test_old_single_assignee_tasks_are_migrated(env):
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    store.db.execute("INSERT INTO tasks (listing_id, title, assignee_id, created_at) VALUES ('L1', 'Sena', ?, ?)",
                     (jurga, NOW.isoformat()))
    store.db.execute("DELETE FROM task_people")
    tk.setup(store.db)
    x = tk.listing(store.db, assignee_id=jurga)[0]
    assert x.title == "Sena" and x.ids == [jurga] and x.assignee == "Jurga"


def test_task_chat_names_every_writer(env):
    c, store, pushes = env
    jurga, asta = store.get("B").cleaner_id, store.get("A").cleaner_id
    make_handyman(c, store, jurga)
    c.post(f"/admin/valytojos/{asta}", data={"name": "Asta", "region": "Kaunas", "roles": ["valytoja", "meistras"]})
    r = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Surinkti spintą", "assignee": [str(jurga), str(asta)]},
               follow_redirects=False)
    tid = int(r.headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/uzduotys/{tid}/pokalbis", data={"text": "Detalės sandėlyje"})
    c.get("/atsijungti")
    login(c, "1937")
    pushes.clear()
    c.post(f"/uzduotys/{tid}/pokalbis", data={"text": "Būsiu 14 val."})
    assert any(cid == asta for cid, m in pushes)               # the other handyman hears it
    c.get("/atsijungti")
    login(c, "4821")
    feed = c.get(f"/uzduotys/{tid}/pokalbis").json()["messages"]
    assert [(m["who"], m["cid"]) for m in feed] == [("Administratorius", None), ("Jurga", jurga)]


def test_handyman_apartments_limit_what_he_sees(env):
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    make_handyman(c, store, jurga)
    page = c.get(f"/admin/valytojos/{jurga}").text
    assert 'id="meistro-butai"' in page and 'id="ikainiai"' not in page     # no cleaning pay for a handyman
    c.post(f"/admin/valytojos/{jurga}/meistro-butai", data={"listing": ["L2"]})
    assert store.handyman_listings(jurga) == {"L2"}
    pushes.clear()
    r1 = c.post("/admin/uzduotys", data={"objektas": "L1", "title": "Kaune"}, follow_redirects=False)
    t1 = int(r1.headers["location"].split("/")[-1].split("?")[0])
    c.post("/admin/uzduotys", data={"objektas": "L2", "title": "Vilniuje"})
    told = [m["body"] for cid, m in pushes if cid == jurga]
    assert any("Vilniuje" in b for b in told) and not any("Kaune" in b for b in told)
    c.get("/atsijungti")
    login(c, "1937")
    lst = c.get("/uzduotys").text
    assert "Vilniuje" in lst and "Kaune" not in lst
    assert c.get(f"/uzduotys/{t1}").status_code == 404
    cal = c.get("/kalendorius", cookies={"zk_cal": "visi"}).text
    assert "Krokuvos" in cal and "Dovydaitis" not in cal and "Kiti objektai" not in cal
    assert "who-filter" not in cal                                         # "Visi" is not for handymen
    prof = c.get("/profilis").text
    assert "Mano mėnuo" not in prof                                       # no cleaning pay for a handyman


def test_owner_can_be_a_handyman_too(env):
    c, store, pushes = env
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    pin = c.get(f"/admin/savininkai/{pid}?issaugota=naujas").text.split('class="pin">')[1].split("<")[0]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1"], "fee-L1": "20", "valymas-L1": ""})
    c.post(f"/admin/valytojos/{pid}", data={"name": "Petras", "region": "Kaunas", "roles": ["savininkas", "meistras"]})
    assert tk.roles_of(store.cleaner(pid)) == {"savininkas", "meistras"}
    c.get("/atsijungti")
    login(c, pin)
    assert c.get("/", follow_redirects=False).headers["location"] == "/uzduotys"   # works as a handyman
    assert 'href="/savininkas"' in c.get("/profilis").text                      # one tap to his apartments
    own = c.get("/savininkas")
    assert own.status_code == 200 and "Mano darbai" in own.text


def test_handyman_calendar_says_when_the_apartment_is_free(env):
    c, store, pushes = env
    jurga = store.get("B").cleaner_id
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    make_handyman(c, store, jurga)
    c.post(f"/admin/valytojos/{jurga}/meistro-butai", data={"listing": ["L2"]})
    c.get("/atsijungti")
    login(c, "1937")
    cal = c.get("/kalendorius").text
    assert 'class="occ-legend"' in cal and "Užimta – gyvena svečiai" in cal and "Laisva – galima atvykti" in cal
    assert 'data-info="free"' in cal                                     # tap: exact times, no guest data
    assert "Svečiai:" not in cal.split('id="c2"')[1].split("</main>")[0]
