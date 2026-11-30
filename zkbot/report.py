"""Month reports: each cleaner's finished cleanings, hours (Pradedu → Baigiau) and pay.

Pay per cleaning = the cleaner's rate for that apartment, else her general per-cleaning
rate; plus hours × her hourly rate. Either rate may be empty (then it adds nothing).
"""

from __future__ import annotations

import io
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from xml.sax.saxutils import escape

MAX_HOURS = 12  # longer than this is a forgotten "Baigiau", not real work


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cleaner_rates (   -- per-apartment pay for one cleaning
            cleaner_id INTEGER NOT NULL,
            listing_id TEXT NOT NULL,
            rate REAL NOT NULL,
            PRIMARY KEY (cleaner_id, listing_id)
        );""")


@dataclass
class Row:
    reservation_id: str
    cleaner_id: int
    cleaner: str
    day: date
    listing_id: str
    listing_name: str
    started: datetime | None
    finished: datetime | None
    pay: float | None

    @property
    def hours(self) -> float | None:
        if not (self.started and self.finished):
            return None
        h = (self.finished - self.started).total_seconds() / 3600
        return round(h, 2) if 0 < h <= MAX_HOURS else None


def month_bounds(ym: str | None, today: date) -> tuple[date, date]:
    try:
        y, m = (int(x) for x in (ym or "").split("-"))
        first = date(y, m, 1)
    except ValueError:
        first = today.replace(day=1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, nxt


def rates(db: sqlite3.Connection, cleaner_id: int) -> dict[str, float]:
    return {r[0]: r[1] for r in db.execute("SELECT listing_id, rate FROM cleaner_rates WHERE cleaner_id=?", (cleaner_id,))}


def set_rates(db: sqlite3.Connection, cleaner_id: int, per_listing: dict[str, float | None]) -> None:
    for lid, rate in per_listing.items():
        if rate is None:
            db.execute("DELETE FROM cleaner_rates WHERE cleaner_id=? AND listing_id=?", (cleaner_id, lid))
        else:
            db.execute("INSERT OR REPLACE INTO cleaner_rates VALUES (?,?,?)", (cleaner_id, lid, rate))
    db.commit()


def month_rows(db: sqlite3.Connection, first: date, nxt: date, cleaner_id: int | None = None,
               canonical=lambda l: l) -> list[Row]:
    q = """SELECT j.reservation_id, j.cleaner_id, c.name, c.rate_job, c.rate_hour, j.listing_id, j.listing_name,
                  j.window_start, j.started_at, j.finished_at
           FROM jobs j JOIN cleaners c ON c.id = j.cleaner_id
           WHERE j.status='baigta' AND j.window_start >= ? AND j.window_start < ?"""
    args: list = [first.isoformat(), nxt.isoformat()]
    if cleaner_id is not None:
        q += " AND j.cleaner_id=?"
        args.append(cleaner_id)
    out, cache = [], {}
    for r in db.execute(q + " ORDER BY c.name, j.window_start", args):
        cid = r["cleaner_id"]
        if cid not in cache:
            cache[cid] = rates(db, cid)
        row = Row(r["reservation_id"], cid, r["name"], datetime.fromisoformat(r["window_start"]).date(),
                  r["listing_id"], r["listing_name"],
                  datetime.fromisoformat(r["started_at"]) if r["started_at"] else None,
                  datetime.fromisoformat(r["finished_at"]) if r["finished_at"] else None, None)
        per = cache[cid].get(canonical(r["listing_id"]), r["rate_job"])
        pay = None
        if per is not None:
            pay = per
        if r["rate_hour"] is not None and row.hours is not None:
            pay = (pay or 0) + r["rate_hour"] * row.hours
        row.pay = round(pay, 2) if pay is not None else None
        out.append(row)
    return out


def totals(rows: list[Row]) -> dict:
    pays = [r.pay for r in rows if r.pay is not None]
    return {"n": len(rows), "hours": round(sum(r.hours or 0 for r in rows), 1),
            "pay": round(sum(pays), 2) if pays else None}


def xlsx(rows: list[Row], short=lambda n: n) -> bytes:
    """A minimal one-sheet .xlsx (no extra dependency)."""
    head = ["Valytoja", "Data", "Objektas", "Pradėjo", "Baigė", "Valandos", "Suma €"]
    data = [[r.cleaner, r.day.isoformat(), short(r.listing_name),
             r.started.strftime("%H:%M") if r.started else "", r.finished.strftime("%H:%M") if r.finished else "",
             r.hours if r.hours is not None else "", r.pay if r.pay is not None else ""] for r in rows]
    t = totals(rows)
    data.append(["Iš viso", "", f"{t['n']} valym.", "", "", t["hours"], t["pay"] if t["pay"] is not None else ""])

    def cell(ref, v, style=0):
        s = f' s="{style}"' if style else ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f'<c r="{ref}"{s}><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'

    cols = "ABCDEFG"
    rows_xml = []
    for i, vals in enumerate([head] + data, start=1):
        bold = 1 if i == 1 or i == len(data) + 1 else 0
        rows_xml.append(f'<row r="{i}">' + "".join(cell(f"{cols[j]}{i}", v, bold) for j, v in enumerate(vals)) + "</row>")
    widths = [18, 12, 28, 9, 9, 10, 10]
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<cols>' + "".join(f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths)) +
             '</cols><sheetData>' + "".join(rows_xml) + '</sheetData></worksheet>')
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Valymai" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="2"><xf fontId="0"/><xf fontId="1" applyFont="1"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": sheet,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()
