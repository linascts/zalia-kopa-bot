"""Month reports: each cleaner's finished cleanings, hours (Pradedu → Baigiau) and pay, by check-out day.

How the pay is worked out: see `cleanings`.
"""

from __future__ import annotations

import io
import sqlite3
import zipfile
from datetime import date
from xml.sax.saxutils import escape

from . import cleanings as cl


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cleaner_rates (   -- per-apartment pay for one cleaning
            cleaner_id INTEGER NOT NULL,
            listing_id TEXT NOT NULL,
            rate REAL NOT NULL,
            PRIMARY KEY (cleaner_id, listing_id)
        );""")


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


def month_rows(db: sqlite3.Connection, first: date, nxt: date, cleaner_id: int | None = None) -> list[cl.Cleaning]:
    return cl.finished(db, first, nxt, cleaner_id)


def totals(rows: list[cl.Cleaning]) -> dict:
    pays = [r.pay for r in rows if r.pay is not None]
    return {"n": len(rows), "hours": round(sum(r.hours or 0 for r in rows), 1),
            "pay": round(sum(pays), 2) if pays else None, "extra": round(sum(r.extra for r in rows), 2),
            "paid": round(sum(r.paid for r in rows), 2), "due": round(sum(r.due for r in rows), 2),
            "unpriced": sum(r.base is None for r in rows)}


def xlsx(rows: list[cl.Cleaning], short=lambda n: n) -> bytes:
    """A minimal one-sheet .xlsx (no extra dependency)."""
    head = ["Valytoja", "Išvykimo data", "Objektas", "Pradėjo", "Baigė", "Valandos", "Kaina €", "Priedai €", "Už ką priedai",
            "Suma €", "Atsiskaityta €", "Liko €"]
    data = [[r.cleaner, r.day.isoformat(), short(r.listing_name),
             r.started.strftime("%H:%M") if r.started else "", r.finished.strftime("%H:%M") if r.finished else "",
             r.hours if r.hours is not None else "", r.base if r.base is not None else "", r.extra or "", r.extra_text,
             r.pay if r.pay is not None else "", r.paid or "", r.due] for r in rows]
    t = totals(rows)
    data.append(["Iš viso", "", f"{t['n']} valym.", "", "", t["hours"], "", t["extra"] or "", "",
                 t["pay"] if t["pay"] is not None else "", t["paid"] or "", t["due"]])

    def cell(ref, v, style=0):
        s = f' s="{style}"' if style else ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f'<c r="{ref}"{s}><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{escape(str(v))}</t></is></c>'

    cols = "ABCDEFGHIJKL"
    rows_xml = []
    for i, vals in enumerate([head] + data, start=1):
        bold = 1 if i == 1 or i == len(data) + 1 else 0
        rows_xml.append(f'<row r="{i}">' + "".join(cell(f"{cols[j]}{i}", v, bold) for j, v in enumerate(vals)) + "</row>")
    widths = [18, 14, 28, 9, 9, 10, 10, 10, 34, 10, 14, 10]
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
