"""Owners' Google Sheets: what is written, what people wrote is kept, and the pages around it."""
from datetime import date

import httpx
import pytest

from tests.test_owners import rec
from tests.test_web import NOW, env, login  # noqa: F401

from zkbot import owners as ow
from zkbot import sheets as sh
from zkbot.guesty import money_record


class FakeGoogle:
    """Plays the Apps Script: files are {id: {tab key: rows}}."""

    def __init__(self):
        self.titles = {}
        self.files, self.calls, self.typing, self.version = {}, [], 0, sh.SCRIPT_VERSION

    def __call__(self, op, **q):
        self.calls.append((op, q))
        if op == "ping":
            return {"version": self.version}
        if op == "share":
            return {"ok": True}
        if op == "open":
            fid = q["file"] or f"F{q['owner']}-{q['year']}"
            f = self.files.setdefault(fid, {})
            self.titles[fid] = [t["title"] for t in q["tabs"]]
            self.tab_colors = [t["color"] for t in q["tabs"]]
            for t in q["tabs"]:
                rows = f.setdefault(t["key"], [])
                for m in q["migrate"]:
                    if rows and len(rows[0]) >= m["col"] and rows[0][m["col"] - 1] == m["value"]:
                        for r in rows:
                            r.insert(m["before"] - 1, "")
            return {"root": "ROOT", "folder": f"D{q['owner']}", "file": fid,
                    "tabs": {t["key"]: {"rows": [list(r) for r in f[t["key"]]], "digest": str(f[t["key"]])} for t in q["tabs"]}}
        if self.typing:
            self.typing -= 1
            return {"changed": True}
        for t in q["tabs"]:
            assert t["digest"] == str(self.files[q["file"]][t["key"]])
            assert len(t["values"]) == len(t["bold"])
            assert all(len(r) == q["cols"] for k in ("values", "formats", "colors") for r in t[k])
            self.files[q["file"]][t["key"]] = [list(r) for r in t["values"]]
            self.last = t
        return {"ok": True}

    @staticmethod
    def kinds(rows):
        """h header, r stay, x expense, m by hand, n the month's expenses, t total, '' blank."""
        return "".join({"I": "h", "g": "r", "e": "x", "m": "n", "t": "t"}.get(str(r[26])[:1]) or ("m" if any(r) else "-") for r in rows)

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def filled(env):
    c, store, _ = env
    store.save_listings([("L1", "Dovydaitis 94-1B", "Kaunas"), ("L2", "Krokuvos 60", "Vilnius")])
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    r = c.post("/admin/savininkai", data={"name": "Petras"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[-1].split("?")[0])
    c.post(f"/admin/savininkai/{pid}", data={"butai": ["L1", "L2"], "fee-L1": "15", "valymas-L1": "50", "fee-L2": "15"})
    stay = dict(rec("R1", "L1", "2027-01-14", "2027-01-16", 209, channel_fee=23, channel="Booking.com"), guests=6, pay="platforma")
    late = rec("R2", "L1", "2027-01-30", "2027-02-02", 300, channel="manual")
    late["details"] = {"payments": [{"kind": "pavedimas", "amount": 300, "date": "2026-12-20"}]}
    ow.save_money(store.db, [stay, late, rec("R3", "L1", "2026-12-28", "2027-01-02", 400), rec("R4", "L1", "2027-03-05", "2027-03-06", 100)],
                  date(2026, 1, 1), date(2027, 12, 31), NOW)
    ow.add_expense(store.db, "L1", date(2027, 1, 20), "priemones", "=kempinėlės", 3, None, NOW)
    return c, store, pid, FakeGoogle()


def test_a_file_per_year_and_a_tab_per_apartment(filled):
    c, store, pid, g = filled
    assert sh.sync(store, g, NOW) == 2
    assert set(g.files) == {f"F{pid}-2026", f"F{pid}-2027"}
    assert set(g.files[f"F{pid}-2027"]) == {"L1", "L2"}
    rows = g.files[f"F{pid}-2027"]["L1"]
    assert g.kinds(rows) == "hrxrnt-rnt"
    assert rows[0][3:11] == ["Užsakymo pajamos", "Papildomos pajamos", "Visos pajamos", "Sumokėta platformai", "Administravimas (15 %)", "Valymo kaina",
                             "Išlaidos", "Liko"]
    # 209 paid by the guest, 23 of it the commission (Booking.com adds its payment fee and VAT): 15 % of 209, the fixed cleaning
    assert rows[1][:11] == [sh.serial(date(2027, 1, 14)), sh.serial(date(2027, 1, 16)), 6, 209, "", "=D2+E2", 31.38, 31.35, 50,
                            "=SUM(Q2:Y2)", "=F2-G2-H2-I2-J2"]
    assert rows[1][11:13] == ["Platforma: 177,62\xa0€", "Booking.com"] and rows[1][26] == "g:R1"
    assert rows[2][9] == "=SUM(Q3:Y3)" and rows[2][22] == 3 and rows[2][13] == " =kempinėlės"          # never a formula
    assert rows[3][11].startswith("Bankiniu pavedimu 12-20: 300")       # January's, though it ends in February
    assert rows[4][0] == "Sausio išlaidos" and rows[4][9:11] == ["=SUM(Q5:Y5)", "=F5-G5-H5-I5-J5"]
    assert rows[5][0] == "Sausis iš viso" and rows[5][3:11] == [f"=SUM({x}2:{x}5)" for x in "DEFGHIJK"]
    assert rows[5][16:25] == [f"=SUM({x}2:{x}5)" for x in "QRSTUVWXY"]
    assert rows[9][3] == "=SUM(D8:D9)"
    # the same total as the owner's statement in the app
    m = ow.months(store.db, {"L1": {"L1"}}, date(2027, 1, 1), 1)[0]
    d, e, f, k, x = (sum(r[i] for r in rows[1:4] if r[i] != "") for i in (3, 6, 7, 8, 22))
    assert round(d - e - f - k - x, 2) == round(m.net, 2)


def test_only_changes_are_written_and_what_people_wrote_stays(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    n = len(g.calls)
    assert sh.sync(store, g, NOW) == 0 and g.names()[n:] == ["ping"]
    rows = g.files[f"F{pid}-2027"]["L1"]
    rows[1][13], rows[5][13] = "atsivežė šunį", "Atsiskaityta 02-03"
    rows.insert(2, ["Sausio 18", "2027-01-19", 2, 80, "", "", "", 12, 50, "", 18, "grynais", "", "pažįstami", "", ""] + [""] * 11)
    ow.save_money(store.db, [dict(rec("R1", "L1", "2027-01-14", "2027-01-17", 280, channel="Booking.com"))],
                  date(2027, 1, 1), date(2027, 1, 31), NOW)
    assert sh.sync(store, g, NOW) == 1                     # only 2027 changed
    rows = g.files[f"F{pid}-2027"]["L1"]
    assert rows[1][3] == 280 and rows[1][13] == "atsivežė šunį"
    assert g.kinds(rows)[:5] == "hrmxr"   # the row typed by hand, in its place
    assert rows[2][:5] == [sh.serial(date(2027, 1, 18)), sh.serial(date(2027, 1, 19)), 2, 80, ""] and rows[2][13] == "pažįstami"
    assert rows[2][10] == "=F3-G3-H3-I3-J3" and rows[2][5] == "=D3+E3"
    total = next(r for r in rows if r[26] == "t:1")
    assert total[13] == "Atsiskaityta 02-03" and total[3] == "=SUM(D2:D6)"
    # a cancelled booking disappears
    ow.save_money(store.db, [], date(2027, 1, 1), date(2027, 1, 31), NOW)
    sh.sync(store, g, NOW)
    assert not any(r[26] == "g:R1" for r in g.files[f"F{pid}-2027"]["L1"])


def test_a_file_being_typed_in_is_read_again_and_one_failure_does_not_stop_the_rest(filled):
    c, store, pid, g = filled
    g.typing = 1
    assert sh.sync(store, g, NOW) == 2 and g.names().count("open") == 3
    assert not store.meta("sheets_error")
    g.typing = 3   # the first file stays busy all three times; the second is still written
    assert sh.sync(store, g, NOW, force=True) == 1
    assert "2026" in store.meta("sheets_error")


def test_owner_sees_links_only_when_allowed(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    page = c.get(f"/admin/savininkai/{pid}").text
    pin = page.split('class="pin-sm">')[1].split("<")[0]
    assert "docs.google.com" in c.get(f"/savininkas/rezervacijos?kaip={pid}").text      # an administrator previews
    c.get("/atsijungti")
    login(c, pin)
    assert "docs.google.com" not in c.get("/savininkas/rezervacijos").text
    assert c.get("/admin/savininkai/lenteles", follow_redirects=False).status_code in (303, 401, 404)
    sh.set_access(store.db, pid, "link")
    sh.sync(store, g, NOW)
    assert g.calls[-1] == ("share", {"folder": f"D{pid}", "link": True})
    page = c.get("/savininkas/rezervacijos").text
    assert f"spreadsheets/d/F{pid}-2027/edit" in page and "2027 m." in page and "Visos lentelės" in page
    sh.set_access(store.db, pid, "")
    sh.sync(store, g, NOW)
    assert g.calls[-1] == ("share", {"folder": f"D{pid}", "link": False})
    n = len(g.calls)
    sh.sync(store, g, NOW)
    assert g.names()[n:] == ["ping"]


def test_connecting(env):
    c, store, _ = env
    assert "lenteles" not in c.get("/admin/savininkai/lenteles", follow_redirects=False).text
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get("/admin/savininkai/lenteles").text
    key = store.meta("sheets_secret")
    assert len(key) > 30 and f"const KEY = &#39;{key}&#39;" in page and "__KEY__" not in page
    for bad in ("http://localhost/exec", "https://script.google.com.evil.lt/macros/s/A/exec",
                "https://script.google.com/macros/s/A/dev"):
        r = c.post("/admin/savininkai/lenteles", data={"url": bad}, follow_redirects=False)
        assert r.headers["location"].endswith("klaida=adresas")
    assert not store.meta("sheets_url")


def test_script_errors_are_explained():
    def client(resp):
        return httpx.Client(transport=httpx.MockTransport(lambda req: resp), follow_redirects=True)
    url = "https://script.google.com/macros/s/A/exec"
    with pytest.raises(sh.SheetsError, match="Anyone"):
        sh.Script(url, "K", client(httpx.Response(200, text="<html>login</html>")))("ping")
    with pytest.raises(sh.SheetsError, match="raktas"):
        sh.Script(url, "K", client(httpx.Response(200, json={"error": "Neteisingas raktas"})))("ping")
    assert sh.Script(url, "K", client(httpx.Response(200, json={"version": 1})))("ping") == {"version": 1}


def test_guests_come_with_the_money():
    base = {"_id": "R", "listingId": "L", "checkInDateLocalized": "2027-01-01", "checkOutDateLocalized": "2027-01-02"}
    assert money_record({**base, "guestsCount": 4})["guests"] == 4
    assert money_record({**base, "numberOfGuests": {"numberOfAdults": 2, "numberOfChildren": 1}})["guests"] == 3
    assert money_record(base)["guests"] == 0


def test_dates_read_like_people_write_them(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    t = sh.layout(sh.apartment_rows(store.db, {"L1"}, 2026, ow.Terms()), 2026, ow.Terms(), [])
    assert t["formats"][1][:2] == ['"Gruodžio" d', '"Sausio" d']   # 28 December to 2 January
    assert t["formats"][0][0] == t["formats"][2][0] == "@"         # the heading and "Gruodis iš viso"
    d = lambda v, y=2026: sh.date_cell(v, y)
    assert d("Gruodžio 5") == d("gruodžio 5 d.") == d("2026-12-05") == sh.serial(date(2026, 12, 5))
    assert d("Vasario 31") == "Vasario 31" and d("Jonas 5") == "Jonas 5"
    # typed by hand over the new year
    rows = sh.layout([], 2026, ow.Terms(), [["Gruodžio 30", "Sausio 2", 2, 100] + [""] * 23])["values"]
    assert rows[1][:2] == [sh.serial(date(2026, 12, 30)), sh.serial(date(2027, 1, 2))]


def test_the_first_sheets_get_the_new_column_and_keep_what_people_wrote(filled):
    c, store, pid, g = filled
    day = "2027-01-14"
    old = [[""] * 12 + ["ID"],
           [day, "2027-01-16", 6, 209, 31.35, 50, 23, 104.65, "Per platformą", "Booking.com", "šuo", "", "g:R1"],
           ["2027-01-18", "", "", "", "", "", 5, -5, "", "", "ranka", "", ""],
           ["Sausis iš viso", "", "", 209, 31.35, 50, 28, 99.65, "", "", "Atsiskaityta", "", "t:1"]]
    g.files[f"F{pid}-2027"] = {"L1": old, "L2": []}
    sh.sync(store, g, NOW)
    rows = g.files[f"F{pid}-2027"]["L1"]
    assert g.kinds(rows)[:7] == "hrmxrnt"
    assert rows[1][6] == 31.38 and rows[1][9] == "=SUM(Q2:Y2)" and rows[1][13] == "šuo"
    assert rows[2][9] == 5 and rows[2][13] == "ranka" and rows[6][13] == "Atsiskaityta"
    # columns somebody moved are never overwritten
    with pytest.raises(sh.SheetsError):
        sh.layout([], 2027, ow.Terms(), [["g:R1", "", ""]])


def test_an_old_script_is_never_asked_to_write(filled):
    c, store, pid, g = filled
    store.set_meta("sheets_url", "https://script.google.com/macros/s/A/exec")
    g.version = 1
    assert sh.sync(store, g, NOW) == 0 and set(g.names()) == {"ping"}
    assert "Atnaujinkite scenarijų" in c.get("/admin/savininkai/lenteles").text
    g.version = sh.SCRIPT_VERSION
    assert sh.sync(store, g, NOW) == 2
    assert "Atnaujinkite scenarijų" not in c.get("/admin/savininkai/lenteles").text


def test_comments_come_from_guestys_reservation_notes(filled):
    c, store, pid, g = filled

    def guesty_says(note):
        r = dict(rec("R1", "L1", "2027-01-14", "2027-01-16", 209, channel="Booking.com"), notes=note)
        ow.save_money(store.db, [r], date(2027, 1, 16), date(2027, 1, 16), NOW)
        sh.sync(store, g, NOW)
        return g.files[f"F{pid}-2027"]["L1"][1][13]

    assert guesty_says("Atvyks vėlai") == "Atvyks vėlai"
    assert guesty_says("Atvyks 22 val.\nReikia sąskaitos") == "Atvyks 22 val.\nReikia sąskaitos"   # replaced
    g.files[f"F{pid}-2027"]["L1"][1][13] += "\natsivežė šunį"                    # somebody adds to it
    assert guesty_says("Atvyks 23 val.") == "Atvyks 23 val.\natsivežė šunį"
    assert guesty_says(None) == "Atvyks 23 val.\natsivežė šunį"                  # Guesty could not be asked
    assert guesty_says("=1+1") == " =1+1\natsivežė šunį"                         # never a formula
    assert guesty_says("") == "atsivežė šunį"                                    # removed in Guesty
    # a comment from before there were notes stays, and is not doubled if it says the same
    assert sh.comment("Vėlai", "", "Vėlai, su šunimi") == "Vėlai, su šunimi"
    assert sh.comment("Vėlai", "", "sumokėta") == "Vėlai\nsumokėta"
    assert sh.comment("", "", 5) == 5 and sh.comment("Vėlai", "", 5) == "Vėlai\n5"


def test_free_notes_move_with_their_row_and_are_never_filled(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    rows = g.files[f"F{pid}-2027"]["L1"]
    assert rows[0][15] == "Laisvos pastabos" and not any(r[15] for r in rows[1:])
    late, total = next(r for r in rows if r[26] == "g:R2"), next(r for r in rows if r[26] == "t:1")
    late[15], total[15] = "=gerai", 7
    rows[rows.index(total) + 1][15] = "ačiū"                     # on the empty line under January
    # an earlier stay comes in and the rows move down
    ow.save_money(store.db, [rec("R9", "L1", "2027-01-03", "2027-01-05", 90)], date(2027, 1, 5), date(2027, 1, 5), NOW)
    n = len(rows)
    sh.sync(store, g, NOW)
    rows = g.files[f"F{pid}-2027"]["L1"]
    assert len(rows) == n + 1 and rows[1][26] == "g:R9" and rows[1][15] == ""
    assert {r[26]: r[15] for r in rows[1:] if r[15]} == {"g:R2": " =gerai", "t:1": "7\načiū"}


def test_expenses_by_kind_are_peoples_and_add_up(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    tab = lambda: {r[26]: r for r in g.files[f"F{pid}-2027"]["L1"]}
    assert tab()["ID"][16:26] == [*sh.SPLIT, "Kitų išlaidų komentarai"]
    stay, month = tab()["g:R1"], tab()["m:1"]
    month[16], month[18], month[24], month[25] = 45.5, "12,30 €", "apie 40", "remontas"
    stay[16], stay[25], stay[15] = 5, "raktas", "ačiū"
    rows = g.files[f"F{pid}-2027"]["L1"]
    rows[rows.index(tab()["t:1"]) + 1][19] = 8                   # typed on the empty line under January
    # the reservation is cancelled: what was typed in its row moves to the month's
    ow.save_money(store.db, [], date(2027, 1, 16), date(2027, 1, 16), NOW)
    sh.sync(store, g, NOW)
    assert "g:R1" not in tab()
    month = tab()["m:1"]
    assert month[16:26] == [50.5, "", 12.3, 8, "", "", "", "", "apie 40", "raktas\nremontas"] and month[15] == "ačiū"
    sh.sync(store, g, NOW, force=True)
    assert tab()["m:1"] == month                                  # and only once
    # what is not a number is shown in red, it does not add up
    t = sh.layout([], 2027, ow.Terms(), g.files[f"F{pid}-2027"]["L1"])
    at = [r[26] for r in t["values"]].index("m:1")
    assert t["colors"][at][24] == sh.WRONG and t["colors"][at][16] != sh.WRONG


def test_months_without_stays_still_have_a_row_for_bills():
    rows = [{"day": date(2026, 9, 3)}, {"day": date(2026, 11, 3)}]
    assert sh.months_shown(rows, 2026, date(2026, 12, 23)) == [9, 10, 11, 12]
    assert sh.months_shown(rows, 2026, date(2025, 12, 23)) == [9, 11]            # not in the future
    assert sh.months_shown([], 2026, date(2026, 12, 23)) == []
    t = sh.layout([], 2026, ow.Terms(), [], shown=[9])["values"]
    assert [r[0] for r in t[1:]] == ["Rugsėjo išlaidos", "Rugsėjis iš viso"]


def test_a_platforms_payment_says_what_it_had_to_pass_on():
    def text(channel, payout, fee, *payments):
        r = dict(rec("R", "L1", "2026-12-20", "2026-12-22", payout, channel_fee=fee, channel=channel), pay="",
                 details=sh.json.dumps({"payments": [dict(kind=k, amount=a, date=d) for k, a, d in payments]}))
        return sh.payments_text(r).replace("\xa0", " ")

    assert text("airbnb2", 161.82, 35.91, ("kortele", 161.82, "2026-12-21")) == "Platforma 12-21: 161,82 €"
    assert text("airbnb2", 93.37, 20.73, ("kortele", 89.77, "2026-12-20")) == "Platforma: 93,37 €\nGauta 12-20: 89,77 €"
    assert text("Booking.com", 3056.20, 366.74) == "Platforma: 2 560,67 €"
    r = dict(rec("R", "L1", "2026-12-12", "2026-12-21", 987, taxes=36, channel_fee=114.12, channel="Booking.com"), pay="", details="")
    assert sh.payments_text(r).replace("\xa0", " ") == "Platforma: 832,19 €"
    r = {**r, "payout": 200, "taxes": 0, "channel_fee": 0, "guess_pct": 12}
    assert sh.payments_text(r).replace("\xa0", " ") == "Platforma: 167,57 €"
    # an extra service paid to us, with the note from Guesty: a line of its own
    extra = [{"kind": "pavedimas", "amount": 35, "date": "2026-12-22", "note": "vėlyvas išvykimas"},
             {"kind": "grynais", "amount": 10, "date": "", "note": ""}]
    r = {**r, "payout": 245, "channel_fee": 24, "details": sh.json.dumps({"payments": extra})}
    assert sh.payments_text(r).replace("\xa0", " ").split("\n") == [
        "Platforma: 167,57 €", "Bankiniu pavedimu 12-22: 35,00 € – vėlyvas išvykimas", "Grynaisiais: 10,00 €"]
    # a guest who paid us, not the platform
    assert text("Booking.com", 100, 12, ("grynais", 100, "2026-12-20")) == "Grynaisiais 12-20: 100,00 €"
    assert text("manual", 100, 0, ("kortele", 100, "2026-12-20")) == "Kortele 12-20: 100,00 €"
    assert text("manual", 100, 0) == "Guesty neįrašyta"


def test_tabs_by_region_and_without_the_persons_name(filled):
    c, store, pid, g = filled
    store.save_listings([("L1", "Dovydaitis 94-1B (Aiste)", "Kaunas"), ("L2", "Krokuvos 60 (Linas)", "Vilnius"),
                         ("L3", "Satrijos 7-38 (Linas)", "Vilnius"), ("L4", "Genio 56C (Aiste)", "Palanga"),
                         ("L5", "Genio 56C (Linas)", "Klaipeda"), ("L6", "Ežero 1", "Trakai")])
    ids = ["L1", "L2", "L3", "L4", "L5", "L6"]
    c.post(f"/admin/savininkai/{pid}", data={"butai": ids})
    sh.sync(store, g, NOW)
    want = ["Genio 56C", "Genio 56C (2)", "Dovydaitis 94-1B", "Krokuvos 60", "Satrijos 7-38", "Ežero 1"]
    assert g.titles[f"F{pid}-2027"] == want
    sea, kaunas, vilnius = sh.TAB_COLORS.values()
    assert g.tab_colors == [sea, sea, kaunas, vilnius, vilnius, sh.OTHER_COLOR]


def test_the_previous_script_still_fills_and_the_new_one_writes_again(filled):
    c, store, pid, g = filled
    g.version = 3
    assert sh.sync(store, g, NOW) == 2 and store.meta("sheets_old_script") == "1"
    assert sh.sync(store, g, NOW) == 0
    g.version = sh.SCRIPT_VERSION   # pasted: the names and the order are put right
    assert sh.sync(store, g, NOW) == 2 and store.meta("sheets_old_script") == ""


def test_a_guessed_commission_is_grey(filled):
    c, store, pid, g = filled
    store.db.execute("UPDATE owner_money SET channel_fee=0, guess_pct=12 WHERE id='R1'")
    sh.sync(store, g, NOW)
    rows = sh.apartment_rows(store.db, {"L1"}, 2027, ow.Terms())
    got = sh.layout(rows, 2027, ow.Terms(), [])
    grey = [v[sh.ROW_ID] for v, look in zip(got["values"], got["colors"]) if look[sh.CUT] == sh.GUESS]
    assert grey == ["g:R1"]


def test_extra_income_has_its_own_column_and_no_platform_fee_when_paid_to_us(filled):
    c, store, pid, g = filled
    # a real case: 450.90 through Booking.com at 15 %, and 35 for a late check-out by bank transfer
    r = dict(rec("R1", "L1", "2027-01-14", "2027-01-16", 485.9, channel_fee=67.64, channel="Booking.com"), details={
        "items": [{"title": "Accommodation fare", "type": "AF", "amount": 420.9, "tax": False},
                  {"title": "Cleaning fee", "type": "CF", "amount": 30, "tax": False},
                  {"title": "Late Check-out", "type": "AFE", "amount": 35, "tax": False}],
        "payments": [{"kind": "pavedimas", "amount": 35, "date": "2027-01-15"}]})
    ow.save_money(store.db, [r], date(2027, 1, 16), date(2027, 1, 16), NOW)
    sh.sync(store, g, NOW)
    row = next(x for x in g.files[f"F{pid}-2027"]["L1"] if x[26] == "g:R1")
    fee = round((67.64 + 6.31) * 1.21, 2)     # 1.4 % of 450.90 only
    assert row[3:9] == [450.9, 35, row[5], fee, round(485.9 * 0.15, 2), 50]
    m = ow.months(store.db, {"L1": {"L1"}}, date(2027, 1, 1), 1)[0]
    assert m.extra == 35 and m.gross > 485.9
    page = c.get(f"/savininkas/rezervacijos?kaip={pid}&men=2027-01&butas=L1").text
    assert "Papildomos pajamos" in page and "450,90" in page and "485,90" in page


def test_the_apps_year_is_what_the_sheet_adds_up_to(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    total = 0.0
    for tab in g.files[f"F{pid}-2027"].values():
        for r in tab[1:]:
            if str(r[26])[:2] in ("g:", "e:"):
                total += sum(x or 0 for x in r[3:5]) - sum(x or 0 for x in r[6:9]) - sum(x or 0 for x in r[16:25])
    ms = ow.months(store.db, {"L1": {"L1"}, "L2": {"L2"}}, date(2027, 1, 1), 12, person_id=pid)
    assert round(ow.Summary(ms).net, 2) == round(total, 2) != 0
    page = c.get(f"/savininkas?kaip={pid}&men=2027-01&butas=").text
    assert ow.eur0(total) in page


def test_a_tab_from_before_extra_income_gets_its_columns(filled):
    c, store, pid, g = filled
    old = [["x"] * 24 + ["ID"],
           [46401, 46403, 6, 209, 31, 31, 50, 5, 92, "P", "B", "šuo", "", "pastaba", 5, *[""] * 8, "raktas", "g:R1"]]
    old[1] += [""] * (25 - len(old[1]))
    g.files[f"F{pid}-2027"] = {"L1": old, "L2": []}
    sh.sync(store, g, NOW)
    row = next(r for r in g.files[f"F{pid}-2027"]["L1"] if r[26] == "g:R1")
    assert (row[13], row[15], row[16], row[25]) == ("šuo", "pastaba", 5, "raktas")


def test_what_is_extra_income():
    def extra(*items, payout=500):
        details = {"items": [dict(zip(("title", "type", "amount", "tax"), i)) for i in items]}
        return ow.extra_income(dict(rec("R", "L", "2027-01-01", "2027-01-02", payout), details=sh.json.dumps(details)))
    assert extra(("Nakvynė", "AF", 400, False), ("Early check-in", "AFE", 20, False), ("Pet", "PF", 15, False)) == 35
    assert extra(("City tax", "CT", 9, True), ("Discount", "LOSD", -20, False), ("Cleaning", "AFE", 30, False)) == 0
    assert extra(("Vėlyvas išvykimas", "", 25, False), ("Accommodation fare", "", 90, False)) == 25
    assert ow.extra_income(rec("R", "L", "2027-01-01", "2027-01-02", 100)) == 0


def test_expenses_typed_in_the_sheet_reach_that_owners_pages(filled):
    c, store, pid, g = filled
    sh.sync(store, g, NOW)
    rows = {r[26]: r for r in g.files[f"F{pid}-2027"]["L1"]}
    rows["m:1"][16], rows["g:R1"][24], rows["g:R1"][25], rows["g:R1"][17] = 45.5, 7, "raktas", "apie 3"
    sh.sync(store, g, NOW, force=True)
    one = lambda who: ow.months(store.db, {"L1": {"L1"}}, date(2027, 1, 1), 1, person_id=who)[0]
    assert round(one(pid).net, 2) == round(one(None).net - 52.5, 2) and one(pid + 1).net == one(None).net
    home = c.get(f"/savininkas?kaip={pid}&men=2027-01&butas=L1").text
    assert "raktas" in home and "Elektra" in home and ow.eur(one(pid).net) in home
    assert ow.eur(-7) in c.get(f"/savininkas/rezervacijos?kaip={pid}&men=2027-01&butas=L1").text
    rows = {r[26]: r for r in g.files[f"F{pid}-2027"]["L1"]}
    rows["m:1"][16] = ""          # taken out again
    sh.sync(store, g, NOW, force=True)
    assert round(one(pid).net, 2) == round(one(None).net - 7, 2)
