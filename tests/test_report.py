import io
import zipfile

from tests.test_web import env, login  # noqa: F401

from zkbot import report


def finish(store, rid, start, end):
    store.set_status(rid, "baigta")
    store.db.execute("UPDATE jobs SET started_at=?, finished_at=? WHERE reservation_id=?", (start, end, rid))
    store.db.commit()


def test_status_changes_record_times(env):
    _, store, _ = env
    store.set_status("A", "vyksta")
    store.set_status("A", "baigta")
    r = store.db.execute("SELECT started_at, finished_at FROM jobs WHERE reservation_id='A'").fetchone()
    assert r[0] and r[1] and r[0] <= r[1]


def test_month_pay_rates_and_excel(env):
    c, store, _ = env
    finish(store, "A", "2026-12-01T11:00:00+02:00", "2026-12-01T13:30:00+02:00")
    asta = store.get("A").cleaner_id
    c.post("/admin/prisijungti", data={"password": "slaptas-admin"})
    page = c.get(f"/admin/valytojos/{asta}").text
    assert "Įkainiai" in page and 'name="r_L1"' in page
    c.post(f"/admin/valytojos/{asta}/ikainiai", data={"rate_job": "25", "rate_hour": "4,5", "r_L1": ""})
    rows = report.month_rows(store.db, *report.month_bounds("2026-12", None))
    assert len(rows) == 1 and rows[0].hours == 2.5 and rows[0].pay == 25 + 4.5 * 2.5
    c.post(f"/admin/valytojos/{asta}/ikainiai", data={"rate_job": "25", "rate_hour": "", "r_L1": "40"})
    assert report.month_rows(store.db, *report.month_bounds("2026-12", None))[0].pay == 40

    rep = c.get("/admin/ataskaitos?men=2026-12").text
    assert "Asta" in rep and "40.00 €" in rep and "2.5" in rep
    x = c.get("/admin/ataskaitos.xlsx?men=2026-12")
    assert x.headers["content-type"].startswith("application/vnd.openxmlformats")
    sheet = zipfile.ZipFile(io.BytesIO(x.content)).read("xl/worksheets/sheet1.xml").decode()
    assert "Dovydaitis 94-1B" in sheet and "<v>40.0</v>" in sheet

    c.get("/atsijungti")
    login(c, "4821")
    prof = c.get("/profilis?men=2026-12").text
    assert "Mano mėnuo" in prof and "40 €" in prof and "11:00–13:30" in prof
    before = c.get("/profilis?men=2026-11").text
    assert "uždirbta" not in before and "Neatsiskaityta: gruodis 2026" in before
