"""Owners' Google Sheets: a folder per owner, a file per year, a tab per apartment.

The app fills them from the same numbers the owners' pages use (see `owners`):

  A arrival | B departure | C guests | D income before the channel's commission | E that commission |
  F administration | G cleaning | H expenses (things bought) | I what is left | J payments |
  K channel | L comments | M when Guesty was last read | N free notes | O (hidden) row ID

A stay belongs to the month (and year) of its check-in, like the owner's statement. Under each
month there is a row with its totals. Column L starts with Guesty's reservation notes; what people
write there is kept. So are whole rows added by hand (they have no ID in column O). Everything else
is overwritten.

Column N belongs to people alone, the owner too: the app never fills it, only moves it along with its
row. Everything else is locked, so somebody the file is shared with as an editor can write only there.
The file's owner (the administrator) can always write anywhere.

Google is reached through a small script the administrator installs in their own Google account
(`web/apps_script.gs`): it runs as them, so the files are theirs, and there are no Google Cloud
keys to manage. The script only does what this module tells it, and only with the shared secret.
Columns, colours and formats all come from here, so a new layout needs no new script.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
from datetime import date, datetime

import httpx

from . import owners as ow

log = logging.getLogger("zkbot.sheets")

SCRIPT_VERSION = 3      # must match VERSION in web/apps_script.gs
LAYOUT = 3              # raise it to have every file written again after a change of layout
ROOT_NAME = "Žalia Kopa – savininkų lentelės"
URL_RE = re.compile(r"https://script\.google\.com/(a/macros/[\w.-]+|macros)/s/[\w-]+/exec")
MONTHS = ["Sausis", "Vasaris", "Kovas", "Balandis", "Gegužė", "Birželis", "Liepa", "Rugpjūtis", "Rugsėjis",
          "Spalis", "Lapkritis", "Gruodis"]
MONTHS_OF = ["Sausio", "Vasario", "Kovo", "Balandžio", "Gegužės", "Birželio", "Liepos", "Rugpjūčio", "Rugsėjo",
             "Spalio", "Lapkričio", "Gruodžio"]
COLS = 15
LEFT, COMMENT, FREE, ROW_ID = 8, 11, 13, 14     # columns I, L, N and O
OPEN = "N2:N"           # where editors may write
LOCK = "Pildo programėlė (3)"   # change it to have the locks, widths and hidden column set again
EUR = '#,##0.00 "€"'
FORMATS = ["", "", "0", *[EUR] * 6, "@", "@", "@", "yyyy-mm-dd hh:mm", "@", "@"]   # A and B: see `date_format`
WIDTHS = [150, 120, 80, 110, 110, 130, 100, 90, 100, 230, 120, 260, 140, 260, 60]
WRAP = [10, 11, 12, 14]          # long text goes on a new line
WHITE = "#ffffff"
LOOK = {   # background colours by kind of row, see `layout`
    "h": ["#d9d9d9"] * 4 + ["#ea9999", "#93c47d", "#ffe599", "#f6b26b", "#9fc5e8", "#b6d7a8"] + ["#d9d9d9"] * 3 + ["#fff2cc", "#d9d9d9"],
    "r": [WHITE] * 4 + ["#f4cccc", "#d9ead3", "#fff2cc", "#fce5cd", WHITE, "#eef6ea"] + [WHITE] * 5,
    "x": [WHITE] * 7 + ["#fce5cd"] + [WHITE] * 7,
    "m": ["#f3f3f3"] * COLS,
    "t": ["#cfe2f3"] * COLS,
    "": [WHITE] * COLS,
}
# Tabs made before a column was added: where such a tab has its "ID" heading in column `col`, the
# script inserts a column, so comments and everything people added move along with their columns.
MIGRATE = [{"col": 13, "value": "ID", "before": 5}, {"col": 14, "value": "ID", "before": 14}]
ACCESS = {"": "Nerodyti savininkui",
          "link": "Rodyti: atidaro kiekvienas, kas turi nuorodą (tik peržiūra)",
          "drive": "Rodyti: prieigą savininkui suteikiu pats Google Drive (Editor gali rašyti tik pastabas)"}


class SheetsError(RuntimeError):
    pass


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sheet_folders (     -- an owner's folder in Google Drive
            person_id INTEGER PRIMARY KEY,
            folder_id TEXT NOT NULL DEFAULT '',
            access TEXT NOT NULL DEFAULT '',           -- see ACCESS
            shared TEXT NOT NULL DEFAULT ''            -- the access last applied in Google Drive
        );
        CREATE TABLE IF NOT EXISTS sheet_files (       -- an owner's file for one year
            person_id INTEGER NOT NULL,
            year INTEGER NOT NULL,
            file_id TEXT NOT NULL,
            hash TEXT NOT NULL DEFAULT '',             -- of what was last written
            synced_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (person_id, year)
        );
        CREATE TABLE IF NOT EXISTS sheet_notes (       -- the Guesty note last written in a row's comment:
            file_id TEXT NOT NULL,                     -- the rest of that cell is what people wrote
            row_id TEXT NOT NULL,
            note TEXT NOT NULL,
            PRIMARY KEY (file_id, row_id)
        );""")
    db.commit()


# ---- the connection -----------------------------------------------------------------------

def secret(store) -> str:
    s = store.meta("sheets_secret")
    if not s:
        s = secrets.token_urlsafe(32)
        store.set_meta("sheets_secret", s)
    return s


def script_url(store) -> str:
    return store.meta("sheets_url") or ""


class Script:
    """The Apps Script web app. Each call is one POST; Google answers with a redirect to the result."""

    def __init__(self, url: str, key: str, http: httpx.Client | None = None):
        self.url, self.key = url, key
        self.http = http or httpx.Client(timeout=180, follow_redirects=True)

    def __call__(self, op: str, **data) -> dict:
        try:
            r = self.http.post(self.url, json={"key": self.key, "op": op, **data})
        except httpx.HTTPError as e:
            raise SheetsError(f"Google neatsako ({e.__class__.__name__})") from None
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise SheetsError("Google scenarijus neatsakė kaip tikėtasi. Patikrinkite, ar diegiant pasirinkta "
                              "„Who has access: Anyone“ ir ar suteikti leidimai.")
        if body.get("error"):
            raise SheetsError(str(body["error"])[:300])
        return body


# ---- the contents -------------------------------------------------------------------------

def serial(d: date | datetime) -> float:
    """A date the way Sheets stores it: days since 1899-12-30."""
    n = (date(d.year, d.month, d.day) - date(1899, 12, 30)).days
    return round(n + (d.hour * 60 + d.minute) / 1440, 6) if isinstance(d, datetime) else n


def plain(s: str) -> str:
    """Text that Sheets must not take for a formula."""
    s = str(s).strip()
    return " " + s if s[:1] in ("=", "+", "-", "@") else s


def payments_text(r) -> str:
    try:
        payments = json.loads(r["details"] or "{}").get("payments") or []
    except (ValueError, AttributeError):
        payments = []
    parts = []
    for p in payments:
        if isinstance(p, dict):
            day = f" {p['date'][5:]}" if p.get("date") else ""
            parts.append(f"{ow.PAY_KINDS.get(p.get('kind') or '', 'Kita')}{day}: {ow.eur(p.get('amount') or 0)}")
    return "; ".join(parts) or (ow.PAY_KINDS["platforma"] if r["pay"] == "platforma" else "Guesty neįrašyta")


def date_format(day: float) -> str:
    """Shows a date as "Gruodžio 5" (it stays a real date, so sorting and filtering work)."""
    d = date.fromordinal(date(1899, 12, 30).toordinal() + int(day))
    return f'"{MONTHS_OF[d.month - 1]}" d'


def date_cell(v, year: int):
    """A date cell read back, as a serial number: '2027-01-14' (the script's way) or typed as text
    'Sausio 14'. Anything else is returned as it is."""
    if isinstance(v, str):
        try:
            return serial(date.fromisoformat(v.strip()))
        except ValueError:
            pass
        m = re.fullmatch(r"(\w+)\s+(\d{1,2})(?:\s*d\.?)?", v.strip())
        names = [x.lower() for x in MONTHS_OF]
        if m and m[1].lower() in names:
            try:
                return serial(date(year, names.index(m[1].lower()) + 1, int(m[2])))
            except ValueError:
                pass
    return v


def is_date(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 36526 <= v < 73051   # years 2000 to 2099


def apartment_rows(db: sqlite3.Connection, ids: set[str], year: int, t: ow.Terms) -> list[dict]:
    """The year's rows of one apartment: {id, day, cells A..N, with None for I (a formula)}."""
    marks = ",".join("?" * len(ids))
    span = (f"{year}-01-01", f"{year + 1}-01-01")
    out = []
    stays = db.execute(f"""SELECT m.*, s.guests AS stay_guests FROM owner_money m LEFT JOIN stays s ON s.id = m.id
                           WHERE m.listing_id IN ({marks}) AND m.check_in >= ? AND m.check_in < ?""",
                       (*ids, *span)).fetchall()
    skipped = ow.cancelled_cleanings(db, (r["id"] for r in stays))
    for r in stays:
        f = ow.stay_figures(r, t, r["id"] in skipped)
        ci = date.fromisoformat(r["check_in"])
        out.append({"id": f"g:{r['id']}", "day": ci, "cells": [
            serial(ci), serial(date.fromisoformat(r["check_out"])), r["guests"] or r["stay_guests"] or "",
            round(f["gross"], 2), round(f["channel_fee"], 2), round(f["fee"], 2), round(f["cleaning"], 2), "", None,
            payments_text(r), ow.channel_name(r["channel"]), plain(r["notes"] or ""),
            serial(datetime.fromisoformat(r["updated_at"])), ""]})
    for r in db.execute(f"""SELECT * FROM owner_expenses WHERE listing_id IN ({marks}) AND day >= ? AND day < ?""",
                        (*ids, *span)):
        day = date.fromisoformat(r["day"])
        out.append({"id": f"e:{r['id']}", "day": day, "cells": [
            serial(day), "", "", "", "", "", "", round(r["amount"], 2), None, "", "",
            plain(r["description"] or ow.CATEGORIES.get(r["category"], "Kita")), "", ""]})
    return sorted(out, key=lambda x: (x["day"], x["id"]))


def header(t: ow.Terms) -> list[str]:
    return ["Atvykimo data", "Išvykimo data", "Žmonių skaičius", "Pajamos (prieš OTA)", "Sumokėta platformai",
            f"Administravimas ({t.fee_pct:g} %)".replace(".", ","), "Valymo kaina", "Išlaidos", "Liko", "Apmokėjimai",
            "Užsakymo kanalas", "Komentarai", "Atnaujinta (iš Guesty)", "Laisvos pastabos",
            "ID"]


def kept(cell) -> object:
    """What people wrote, given back as it was."""
    return plain(cell) if isinstance(cell, str) else cell


def comment(note: str, before: str, cell) -> object:
    """A stay's comment cell: Guesty's note, then what people wrote. `before` is the note that was
    written there last time, `cell` what the cell holds now."""
    if not isinstance(cell, str) and not note:
        return cell
    own, before = str(cell).strip(), before.strip()
    if before and (own == before or own.startswith(before + "\n")):
        own = own[len(before):].strip()
    if note.strip() in own:   # nothing in Guesty, or a person already copied it here
        return plain(own)
    return f"{note}\n{own}" if own else note


def layout(rows: list[dict], year: int, t: ow.Terms, existing: list[list], notes: dict[str, str] | None = None) -> dict:
    """The whole tab: {values, formats, colors, bold}. `existing` is what the tab holds now: comments
    and rows written by people are carried over. `notes`: see `sheet_notes`."""
    if (not any(len(r) > ROW_ID and r[ROW_ID] for r in existing)
            and any(re.match(r"[get]:", str(c)) for r in existing for c in r)):
        raise SheetsError("neatpažinti stulpeliai: grąžinkite juos, kaip buvo, arba ištrinkite skirtuką")
    comments: dict[str, object] = {}
    free: dict[str, object] = {}
    months: dict[int, list[tuple]] = {}
    for r in rows:
        months.setdefault(r["day"].month, []).append((r["cells"][0], r))
    month, above = 1, ""
    for raw in existing:
        cells = (list(raw) + [""] * COLS)[:COLS]
        rid = str(cells[ROW_ID] or "")
        if rid and rid not in comments:
            comments[rid], free[rid] = cells[COMMENT], cells[FREE]
            above = rid
            if rid.startswith("t:"):
                month = min(int(rid[2:]) + 1, 12)   # what stands below a total belongs to the next month
            continue
        cells[LEFT] = None
        if above[1:2] == ":" and all(c in ("", None) for i, c in enumerate(cells[:ROW_ID]) if i != FREE):
            if cells[FREE] not in ("", None):   # a note on an empty line belongs to the row above it
                free[above] = f"{free[above]}\n{cells[FREE]}".strip()
            continue
        if any(c not in ("", None) for c in cells[:ROW_ID]):
            at = cells[0] = date_cell(cells[0], year)
            out = cells[1] = date_cell(cells[1], year)
            if is_date(at) and is_date(out) and out < at:   # "Gruodžio 30", "Sausio 2"
                cells[1] = date_cell(raw[1], year + 1)
            m = month
            if is_date(at):
                d = date.fromordinal(date(1899, 12, 30).toordinal() + int(at))
                m = d.month if d.year == year else month
            months.setdefault(m, []).append((at if is_date(at) else 1e9, {"id": "", "cells": cells[:ROW_ID]}))
    values: list[list] = [header(t)]
    kinds = ["h"]   # h header, r stay, x expense, m by hand, t total, '' blank
    for m in sorted(months):
        first = len(values) + 1
        for _, r in sorted(months[m], key=lambda x: x[0]):
            n = len(values) + 1
            c = [plain(v) if isinstance(v, str) else "" if v is None else v for v in r["cells"]]
            c[LEFT] = f"=D{n}-E{n}-F{n}-G{n}-H{n}"
            if r["id"] in comments:
                k = comments[r["id"]]
                if r["id"].startswith("g:"):
                    k = comment(c[COMMENT], (notes or {}).get(r["id"], ""), k)
                c[COMMENT] = plain(k) if isinstance(k, str) else k
                c[FREE] = kept(free[r["id"]])
            values.append(c + [r["id"]])
            kinds.append({"g": "r", "e": "x"}.get(r["id"][:1], "m"))
        last, tid = len(values), f"t:{m}"
        k = comments.get(tid, "")
        values.append([f"{MONTHS[m - 1]} iš viso", "", "", *(f"=SUM({c}{first}:{c}{last})" for c in "DEFGHI"), "", "",
                       plain(k) if isinstance(k, str) else k, "", kept(free.get(tid, "")), tid])
        kinds.append("t")
        values.append([""] * COLS)
        kinds.append("")
    if kinds[-1] == "":
        values.pop()
        kinds.pop()
    formats = [["@"] * COLS if k == "h" else [date_format(v) if is_date(v) else "@" for v in row[:2]] + FORMATS[2:]
               for k, row in zip(kinds, values)]
    return {"values": values, "formats": formats, "colors": [LOOK[k] for k in kinds],
            "bold": [k in ("h", "t") for k in kinds]}


# ---- filling them -------------------------------------------------------------------------

def owners_years(store, today: date) -> list[tuple[sqlite3.Row, int, dict[str, set[str]]]]:
    """(owner, year, {apartment: all its listing IDs}) for each year with something to show."""
    out = []
    for p in store.cleaners(include_inactive=True):
        units = {lid: store.expand({lid}) for lid in ow.owner_listings(store.db, p["id"])}
        if not units or p["deleted"] or "savininkas" not in (p["roles"] or ""):
            continue
        years: dict[int, set[str]] = {}
        for lid, ids in units.items():
            marks = ",".join("?" * len(ids))
            for sql in (f"SELECT DISTINCT substr(check_in, 1, 4) FROM owner_money WHERE listing_id IN ({marks})",
                        f"SELECT DISTINCT substr(day, 1, 4) FROM owner_expenses WHERE listing_id IN ({marks})"):
                for (y,) in store.db.execute(sql, tuple(ids)):
                    years.setdefault(int(y), set()).add(lid)
        for y in sorted(years):   # this year and later: every apartment has its tab, even if still empty
            out.append((p, y, {lid: ids for lid, ids in units.items() if y >= today.year or lid in years[y]}))
    return out


_running = threading.Lock()


def sync(store, call: Script, now: datetime, force: bool = False) -> int:
    """Bring every file up to date; returns how many were written. One run at a time."""
    if not _running.acquire(blocking=False):
        return 0
    try:
        return _sync(store, call, now, force)
    finally:
        _running.release()


def _sync(store, call: Script, now: datetime, force: bool) -> int:
    db, written, errors = store.db, 0, []
    try:
        old = call("ping").get("version") != SCRIPT_VERSION
    except SheetsError as e:
        store.set_meta("sheets_error", str(e)[:500])
        return 0
    store.set_meta("sheets_old_script", "1" if old else "")
    if old:   # it would write the columns wrong: wait until the administrator pastes the new one
        return 0
    all_terms = ow.terms(db)
    for p, year, units in owners_years(store, now.date()):
        tabs = []
        for lid in sorted(units, key=lambda x: store.display_name(x) or x):
            t = all_terms.get(lid, ow.Terms())
            tabs.append({"key": lid, "title": (store.display_name(lid) or lid)[:90], "t": t,
                         "rows": apartment_rows(db, units[lid], year, t)})
        digest = hashlib.sha256(json.dumps([LAYOUT, p["name"], tabs], default=str).encode()).hexdigest()
        row = db.execute("SELECT * FROM sheet_files WHERE person_id=? AND year=?", (p["id"], year)).fetchone()
        if row and row["hash"] == digest and not force:
            continue
        try:
            _write(store, call, p, year, tabs, row["file_id"] if row else "", digest, now)
            written += 1
        except SheetsError as e:   # one owner's problem must not hold up the others
            log.warning("Sheet for person %s, %s: %s", p["id"], year, e)
            errors.append(f"{p['name']}, {year} m.: {e}")
    for r in db.execute("SELECT person_id FROM sheet_folders WHERE folder_id != '' AND shared != access").fetchall():
        try:
            apply_access(store, call, r[0])
        except SheetsError as e:
            errors.append(str(e))
    store.set_meta("sheets_error", "; ".join(errors)[:500])
    store.set_meta("sheets_sync", now.strftime("%Y-%m-%d %H:%M"))
    return written


def _write(store, call: Script, p, year: int, tabs: list[dict], file_id: str, digest: str, now: datetime) -> None:
    db = store.db
    f = db.execute("SELECT folder_id FROM sheet_folders WHERE person_id=?", (p["id"],)).fetchone()
    for attempt in range(3):
        got = call("open", root=store.meta("sheets_root") or "", rootName=ROOT_NAME, folder=f[0] if f else "",
                   folderName=p["name"], owner=p["id"], file=file_id, fileName=f"{year} {p['name']}", year=year,
                   tabs=[{"key": x["key"], "title": x["title"]} for x in tabs], cols=COLS, widths=WIDTHS,
                   lock=LOCK, open=OPEN, migrate=MIGRATE)
        file_id = got["file"]
        store.set_meta("sheets_root", got["root"])
        if not f or f[0] != got["folder"]:   # a new folder (or the old one was thrown away): share it afresh
            db.execute("""INSERT INTO sheet_folders (person_id, folder_id) VALUES (?,?)
                          ON CONFLICT(person_id) DO UPDATE SET folder_id=excluded.folder_id, shared=''""",
                       (p["id"], got["folder"]))
            f = (got["folder"],)
        db.execute("""INSERT INTO sheet_files (person_id, year, file_id) VALUES (?,?,?)
                      ON CONFLICT(person_id, year) DO UPDATE SET file_id=excluded.file_id""", (p["id"], year, file_id))
        db.commit()
        notes = dict(db.execute("SELECT row_id, note FROM sheet_notes WHERE file_id=?", (file_id,)).fetchall())
        out = [{"key": x["key"], "digest": got["tabs"][x["key"]]["digest"],
                **layout(x["rows"], year, x["t"], got["tabs"][x["key"]]["rows"], notes)} for x in tabs]
        # The script refuses if somebody typed in the file since it was read: then read it again.
        if not call("write", file=file_id, tabs=out, cols=COLS, wrap=WRAP).get("changed"):
            db.execute("UPDATE sheet_files SET hash=?, synced_at=? WHERE person_id=? AND year=?",
                       (digest, now.strftime("%Y-%m-%d %H:%M"), p["id"], year))
            db.execute("DELETE FROM sheet_notes WHERE file_id=?", (file_id,))
            db.executemany("INSERT INTO sheet_notes VALUES (?,?,?)",
                           [(file_id, r["id"], r["cells"][COMMENT]) for x in tabs for r in x["rows"]
                            if r["id"].startswith("g:") and r["cells"][COMMENT]])
            db.commit()
            return
    raise SheetsError("lentelė tuo metu buvo pildoma ranka, bandysiu vėliau")


# ---- who can open them --------------------------------------------------------------------

def set_access(db: sqlite3.Connection, person_id: int, access: str) -> None:
    db.execute("""INSERT INTO sheet_folders (person_id, access) VALUES (?,?)
                  ON CONFLICT(person_id) DO UPDATE SET access=excluded.access""",
               (person_id, access if access in ACCESS else ""))
    db.commit()


def apply_access(store, call: Script, person_id: int) -> None:
    r = store.db.execute("SELECT * FROM sheet_folders WHERE person_id=?", (person_id,)).fetchone()
    if r and r["folder_id"] and r["shared"] != r["access"]:
        # The folder is private to begin with, and only 'link' ever opens it to others.
        if "link" in (r["shared"], r["access"]) or not r["shared"]:
            call("share", folder=r["folder_id"], link=r["access"] == "link")
        store.db.execute("UPDATE sheet_folders SET shared=? WHERE person_id=?", (r["access"], person_id))
        store.db.commit()


def links(db: sqlite3.Connection, person_id: int, any_access: bool = False) -> dict | None:
    """What the owner's page shows: {folder, files: [(year, url)]}, newest year first."""
    f = db.execute("SELECT * FROM sheet_folders WHERE person_id=?", (person_id,)).fetchone()
    if not f or not f["folder_id"] or not (f["access"] or any_access):
        return None
    files = [(r["year"], f"https://docs.google.com/spreadsheets/d/{r['file_id']}/edit") for r in
             db.execute("SELECT * FROM sheet_files WHERE person_id=? AND hash != '' ORDER BY year DESC", (person_id,))]
    return {"folder": f"https://drive.google.com/drive/folders/{f['folder_id']}", "files": files} if files else None
