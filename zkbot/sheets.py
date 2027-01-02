"""Owners' Google Sheets: a folder per owner, a file per year, a tab per apartment.

The app fills them from the same numbers the owners' pages use (see `owners`):

  A arrival | B departure | C guests | D the order's income | E extra income (late check-out, pet...) |
  F all income (D + E) | G what the channel keeps | H administration | I cleaning | J expenses (the sum of
  Q to Y) | K what is left | L payments | M channel | N comments | O when Guesty was last read |
  P free notes | Q to Y expenses by kind, see `SPLIT` | Z what the other expenses were | AA (hidden) row ID

A stay belongs to the month (and year) of its check-in, like the owner's statement. Under each
month there is a row with its totals. Column N starts with Guesty's reservation notes; what people
write there is kept. So are whole rows added by hand (they have no ID in column AA). Everything else
is overwritten.

Columns P to Z belong to people, the owner too: the app only moves what is there along with its row.
Each month has a row for what is paid by the month (electricity, internet...). When a reservation is
cancelled, what people wrote in its row moves to that one. The expenses entered in the app have rows
of their own, which the app fills whole. Everything else is locked, so somebody the file is shared with as an editor can write only there.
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

from . import cleanings as cl
from . import owners as ow
from . import units as un
from .guesty import PLATFORM_CHANNELS

log = logging.getLogger("zkbot.sheets")

SCRIPT_VERSION = 6      # must match VERSION in web/apps_script.gs
OLDEST_SCRIPT = 3       # still fills the sheets there are (before 6 it cannot make a new tab); an older one would write the columns wrong
LAYOUT = 7              # raise it to have every file written again after a change of layout
ROOT_NAME = "Žalia Kopa – savininkų lentelės"
URL_RE = re.compile(r"https://script\.google\.com/(a/macros/[\w.-]+|macros)/s/[\w-]+/exec")
MONTHS = ["Sausis", "Vasaris", "Kovas", "Balandis", "Gegužė", "Birželis", "Liepa", "Rugpjūtis", "Rugsėjis",
          "Spalis", "Lapkritis", "Gruodis"]
MONTHS_OF = ["Sausio", "Vasario", "Kovo", "Balandžio", "Gegužės", "Birželio", "Liepos", "Rugpjūčio", "Rugsėjo",
             "Spalio", "Lapkričio", "Gruodžio"]
# The kinds of expenses people enter (columns Q to Y); what the last one was goes in column Z.
SPLIT = ["Elektra", "Dujos", "Vanduo", "Šiukšlės", "Internetas + TV", "Administravimo", "Papildymai ir priemonės",
         "Guesty", "Kitos išlaidos"]
COLS = 27
ALL, CUT, SPENT, LEFT, COMMENT, FREE, ROW_ID = 5, 6, 9, 10, 13, 15, 26     # columns F, G, J, K, N, P and AA
KIND, WHAT = 16, 25             # columns Q (the first kind of expenses) and Z
OPEN = "P2:Z"           # where editors may write
LOCK = "Pildo programėlė (7)"   # change it to have the locks, widths and hidden column set again
EUR = '#,##0.00 "€"'
FORMATS = ["", "", "0", *[EUR] * 8, "@", "@", "@", "yyyy-mm-dd hh:mm", "@", *[EUR] * 9, "@", "@"]   # A and B: see `date_format`
WIDTHS = [130, 90, 65, 85, 90, 85, 85, 118, 70, 75, 85, 270, 90, 200, 118, 180, 70, 70, 70, 70, 85, 112, 88, 70, 75, 170, 60]
WRAP = [12, 13, 14, 16, 26]          # long text goes on a new line
WHITE, ASK, WRONG = "#ffffff", "#fffbea", "#ea9999"   # ASK: people write here; WRONG: not a number
GUESS = "#d9d9d9"       # the channel's cut, where its commission had to be guessed
LOOK = {   # background colours by kind of row, see `layout`
    "h": ["#d9d9d9"] * 6 + ["#ea9999", "#93c47d", "#ffe599", "#f6b26b", "#9fc5e8", "#b6d7a8"] + ["#d9d9d9"] * 3 + ["#fff2cc"] + ["#f6b26b"] * 10 + ["#d9d9d9"],
    "r": [WHITE] * 6 + ["#f4cccc", "#d9ead3", "#fff2cc", "#fce5cd", WHITE, "#eef6ea"] + [WHITE] * 3 + [ASK] * 11 + [WHITE],
    "x": [WHITE] * 9 + ["#fce5cd"] + [WHITE] * 17,
    "n": ["#f3f3f3"] * 9 + ["#fce5cd", "#f3f3f3"] + ["#f3f3f3"] * 4 + ["#fff2cc"] * 11 + [WHITE],
    "m": ["#f3f3f3"] * COLS,
    "t": ["#cfe2f3"] * COLS,
    "": [WHITE] * COLS,
}
# Tabs made before a column was added: where such a tab has its "ID" heading in column `col`, the
# script inserts a column, so comments and everything people added move along with their columns.
MIGRATE = [{"col": 13, "value": "ID", "before": 5}, {"col": 14, "value": "ID", "before": 14},
           *({"col": c, "value": "ID", "before": c} for c in range(15, 25)),
           {"col": 25, "value": "ID", "before": 5}, {"col": 26, "value": "ID", "before": 5}]
ACCESS = {"": "Nerodyti savininkui",
          "link": "Rodyti: atidaro kiekvienas, kas turi nuorodą (tik peržiūra)",
          "drive": "Rodyti: prieigą savininkui suteikiu pats Google Drive (Editor gali rašyti tik išlaidas ir pastabas)"}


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
    """How the stay was paid, a line for each payment with its note from Guesty. Money that came through a
    channel: what the channel had to pass on (the price less what it keeps; Booking.com passes on the city
    tax too), and under it what Guesty says came, if that is something else."""
    def line(what: str, p: dict, amount: float) -> str:
        day = f" {p['date'][5:]}" if p.get("date") else ""
        return f"{what}{day}: {ow.eur(amount)}" + (f" – {p['note']}" if p.get("note") else "")

    paid, lines = ow.payments(r), []
    channel = (r["channel"] or "").lower().replace(".", "").replace(" ", "")
    if channel.startswith(PLATFORM_CHANNELS):
        ours = [p for p in paid if p.get("kind") in ("pavedimas", "grynais")]
        theirs = [p for p in paid if p not in ours]
        due = ow.stay_income(r)[1] - ow.paid_to_us(r) + (r["taxes"] if ow.channel_name(r["channel"]) == "Booking.com" else 0)
        if theirs and abs(sum(p.get("amount") or 0 for p in theirs) - due) < 0.01:
            lines = [line("Platforma", p, p.get("amount") or 0) for p in theirs]
        elif theirs or due >= 0.01:
            lines = [line("Platforma", {}, due), *(line("Gauta", p, p.get("amount") or 0) for p in theirs)]
        paid = ours
    lines += [line(ow.PAY_KINDS.get(p.get("kind") or "", "Kita"), p, p.get("amount") or 0) for p in paid]
    return "\n".join(lines) or (ow.PAY_KINDS["platforma"] if r["pay"] == "platforma" else "Guesty neįrašyta")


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
    """The year's rows of one apartment: {id, day, cells A..Z, with None for F, J and K (formulas)}."""
    marks = ",".join("?" * len(ids))
    span = (f"{year}-01-01", f"{year + 1}-01-01")
    out = []
    stays = db.execute(f"""SELECT m.*, s.guests AS stay_guests FROM owner_money m LEFT JOIN stays s ON s.id = m.id
                           WHERE m.listing_id IN ({marks}) AND m.check_in >= ? AND m.check_in < ?""",
                       (*ids, *span)).fetchall()
    charged = cl.charges(db, stays, lambda r: ow.agreed_cleaning(r, t))
    for r in stays:
        ch = charged[r["id"]]
        f = ow.stay_figures(r, t, ch.amount)
        ci = date.fromisoformat(r["check_in"])
        out.append({"id": f"g:{r['id']}", "day": ci, "guess": bool(f["channel_fee"] and ow.guessed(r)), "cells": [
            serial(ci), serial(date.fromisoformat(r["check_out"])), r["guests"] or r["stay_guests"] or "",
            round(f["gross"] - f["extra"], 2), f["extra"] or "", None, round(f["channel_fee"], 2), round(f["fee"], 2), "" if ch.state == "laukia" else round(f["cleaning"], 2), None, None,
            payments_text(r), ow.channel_name(r["channel"]), plain("\n".join(x for x in ((r["notes"] or "").strip(), ch.note) if x)),
            serial(datetime.fromisoformat(r["updated_at"])), "", *[""] * 10]})
    for r in db.execute(f"""SELECT * FROM owner_expenses WHERE listing_id IN ({marks}) AND day >= ? AND day < ?""",
                        (*ids, *span)):
        day = date.fromisoformat(r["day"])
        split: list = [""] * 10
        split[SPLIT.index("Papildymai ir priemonės" if r["category"] == "priemones" else "Kitos išlaidos")] = round(r["amount"], 2)
        out.append({"id": f"e:{r['id']}", "day": day, "cells": [
            serial(day), *[""] * 8, None, None, "", "",
            plain(r["description"] or ow.CATEGORIES.get(r["category"], "Kita")), "", "", *split]})
    return sorted(out, key=lambda x: (x["day"], x["id"]))


def header(t: ow.Terms) -> list[str]:
    return ["Atvykimo data", "Išvykimo data", "Žmonių skaičius", "Užsakymo pajamos", "Papildomos pajamos",
            "Visos pajamos", "Sumokėta platformai",
            f"Administravimas ({t.fee_pct:g} %)".replace(".", ","), "Valymo kaina", "Išlaidos", "Liko", "Apmokėjimai",
            "Užsakymo kanalas", "Komentarai", "Atnaujinta (iš Guesty)", "Laisvos pastabos", *SPLIT,
            "Kitų išlaidų komentarai", "ID"]


def months_shown(rows: list[dict], year: int, today: date) -> list[int]:
    """Months with rows, and those between the first one and today: bills come in empty months too."""
    ms = {r["day"].month for r in rows}
    if ms and year <= today.year:
        ms |= set(range(min(ms), (today.month if year == today.year else 12) + 1))
    return sorted(ms)


def amount(v) -> object:
    """An expense typed as text ("45,50 €", "45.5") as a number; anything else as it is."""
    if isinstance(v, str) and (m := re.fullmatch(r"(-?\d+)(?:[.,](\d{1,2}))?\s*(?:€|eur)?", v.strip().lower())):
        return float(f"{m[1]}.{m[2] or 0}")
    return kept(v)


def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def joined(a, b) -> object:
    """Two cells people filled, made one: numbers are added, texts follow each other."""
    if a in ("", None) or b in ("", None):
        return b if a in ("", None) else a
    return round(a + b, 2) if is_number(a) and is_number(b) else f"{a}\n{b}"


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


def layout(rows: list[dict], year: int, t: ow.Terms, existing: list[list], notes: dict[str, str] | None = None,
           shown: list[int] | None = None) -> dict:
    """The whole tab: {values, formats, colors, bold}, and `typed`, the expenses people entered:
    [(row ID, month, kind, what it was, amount)]. `existing` is what the tab holds now: comments
    and rows written by people are carried over. `notes`: see `sheet_notes`; `shown`: see `months_shown`."""
    if (not any(len(r) > ROW_ID and r[ROW_ID] for r in existing)
            and any(re.match(r"[getm]:", str(c)) for r in existing for c in r)):
        raise SheetsError("neatpažinti stulpeliai: grąžinkite juos, kaip buvo, arba ištrinkite skirtuką")
    comments: dict[str, object] = {}
    free: dict[str, object] = {}
    months: dict[int, list[tuple]] = {}
    split: dict[str, list] = {}       # row ID: what people entered in columns Q to Z
    for m in shown or []:
        months.setdefault(m, [])
    for r in rows:
        months.setdefault(r["day"].month, []).append((r["cells"][0], r))
    known = {r["id"] for r in rows}

    def to_month(m: int, note, spent: list) -> None:
        """Into the month's own row: from a row that is gone, or from an empty line."""
        if any(c not in ("", None) for c in (note, *spent)):
            months.setdefault(m, [])
            free[f"m:{m}"] = joined(free.get(f"m:{m}", ""), note)
            split[f"m:{m}"] = [joined(a, b) for a, b in zip(split.get(f"m:{m}", [""] * 10), spent)]

    def month_of(v, otherwise: int) -> int:
        if is_date(v):
            d = date.fromordinal(date(1899, 12, 30).toordinal() + int(v))
            return d.month if d.year == year else otherwise
        return otherwise

    month, above = 1, ""
    for raw in existing:
        cells = (list(raw) + [""] * COLS)[:COLS]
        rid = str(cells[ROW_ID] or "")
        if rid and rid not in comments:
            above = rid
            comments[rid] = cells[COMMENT]
            typed = [*map(amount, cells[KIND:WHAT]), kept(cells[WHAT])]
            if rid.startswith("m:"):
                to_month(int(rid[2:]), cells[FREE], typed)
                continue
            if rid.startswith("g:") and rid not in known:
                to_month(month_of(date_cell(cells[0], year), month), cells[FREE], typed)
                continue
            free[rid], split[rid] = cells[FREE], typed
            if rid.startswith("t:"):
                month = min(int(rid[2:]) + 1, 12)   # what stands below a total belongs to the next month
            continue
        cells[LEFT] = None
        if is_number(cells[ALL]) and cells[ALL] and cells[3] in ("", None) and cells[4] in ("", None):
            cells[3] = cells[ALL]                # a person gave only the sum
        cells[KIND:WHAT] = map(amount, cells[KIND:WHAT])
        if above.startswith("t:") and all(c in ("", None) for c in cells[:FREE]):   # on an empty line
            free[above] = joined(free[above], cells[FREE])
            to_month(int(above[2:]), "", cells[KIND:ROW_ID])
            continue
        if any(c not in ("", None) for c in cells[:ROW_ID]):
            at = cells[0] = date_cell(cells[0], year)
            out = cells[1] = date_cell(cells[1], year)
            if is_date(at) and is_date(out) and out < at:   # "Gruodžio 30", "Sausio 2"
                cells[1] = date_cell(raw[1], year + 1)
            if any(is_number(c) for c in cells[KIND:WHAT]):
                cells[SPENT] = None
            months.setdefault(month_of(at, month), []).append((at if is_date(at) else 1e9, {"id": "", "cells": cells[:ROW_ID]}))
    values: list[list] = [header(t)]
    typed: list[tuple] = []
    kinds = ["h"]   # h header, r stay, x expense, m by hand, n the month's expenses, t total, '' blank
    for m in sorted(months):
        first = len(values) + 1
        own = {"id": f"m:{m}", "cells": [f"{MONTHS_OF[m - 1]} išlaidos", *[""] * 8, None, None, *[""] * 15]}
        for _, r in [*sorted(months[m], key=lambda x: x[0]), (0, own)]:
            n = len(values) + 1
            spent = r["cells"][SPENT] is None
            c = [plain(v) if isinstance(v, str) else "" if v is None else v for v in r["cells"]]
            c[LEFT] = f"=F{n}-G{n}-H{n}-I{n}-J{n}"
            if r["id"][:1] in ("g", ""):
                c[ALL] = f"=D{n}+E{n}"
            if spent:
                c[SPENT] = f"=SUM(Q{n}:Y{n})"
            if r["id"] in split and not r["id"].startswith("e:"):
                c[KIND:ROW_ID] = split[r["id"]]
            if r["id"] in free:
                c[FREE] = kept(free[r["id"]])
            if r["id"] in comments:
                k = comments[r["id"]]
                if r["id"].startswith("g:"):
                    k = comment(c[COMMENT], (notes or {}).get(r["id"], ""), k)
                c[COMMENT] = plain(k) if isinstance(k, str) else k
            if not r["id"].startswith("e:"):     # those are the app's own
                typed += [(r["id"], m, SPLIT[i], str(c[WHAT]).strip() if i == len(SPLIT) - 1 else "", v)
                          for i, v in enumerate(c[KIND:WHAT]) if is_number(v) and v]
                if is_number(c[SPENT]) and c[SPENT]:
                    typed.append((r["id"], m, SPLIT[-1], str(c[COMMENT]).strip(), c[SPENT]))
            values.append(c + [r["id"]])
            kinds.append({"g": "r", "e": "x", "m": "n"}.get(r["id"][:1], "m"))
        last, tid = len(values), f"t:{m}"
        k = comments.get(tid, "")
        values.append([f"{MONTHS[m - 1]} iš viso", "", "", *(f"=SUM({c}{first}:{c}{last})" for c in "DEFGHIJK"), "", "",
                       plain(k) if isinstance(k, str) else k, "", kept(free.get(tid, "")),
                       *(f"=SUM({c}{first}:{c}{last})" for c in "QRSTUVWXY"), "", tid])
        kinds.append("t")
        values.append([""] * COLS)
        kinds.append("")
    if kinds[-1] == "":
        values.pop()
        kinds.pop()
    formats = [["@"] * COLS if k == "h" else [date_format(v) if is_date(v) else "@" for v in row[:2]] + FORMATS[2:]
               for k, row in zip(kinds, values)]
    colors = [[WRONG if k in ("r", "m", "n") and KIND <= i < WHAT and v != "" and not is_number(v) else color
               for i, (v, color) in enumerate(zip(row, LOOK[k]))] for k, row in zip(kinds, values)]
    guesses = {r["id"] for r in rows if r.get("guess")}
    for row, look in zip(values, colors):
        if row[ROW_ID] in guesses:
            look[CUT] = GUESS
    return {"values": values, "formats": formats, "colors": colors,
            "bold": [k in ("h", "t") for k in kinds], "typed": typed}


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


# the tabs' colours, to tell the regions apart at a glance; other cities are grey
TAB_COLORS = {"Pajūris": "#1a73e8", "Kaunas": "#f9ab00", "Vilnius": "#9334e6"}
OTHER_COLOR = "#9aa0a6"


def tab_titles(store, units) -> list[tuple[str, str, str]]:
    """(apartment, its tab's name, its colour) in the order of the tabs: by region, then by name. The name is
    without the "(Aistė)" the team adds to it; two that are then the same get a number."""
    def region(lid: str) -> str:
        r = store.db.execute("SELECT city FROM listings WHERE listing_id=?", (lid,)).fetchone()
        return un.region_of(r[0] if r else "")

    names = {lid: un.short_name(store.display_name(lid) or lid)[:90] for lid in units}
    out, taken = [], set()
    for lid in sorted(units, key=lambda x: (un.by_region(region(x)), un.fold(names[x]))):
        title, i = names[lid], 2
        while title.lower() in taken:
            title, i = f"{names[lid]} ({i})", i + 1
        taken.add(title.lower())
        out.append((lid, title, TAB_COLORS.get(region(lid), OTHER_COLOR)))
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
        version = call("ping").get("version") or 0
    except SheetsError as e:
        store.set_meta("sheets_error", str(e)[:500])
        return 0
    store.set_meta("sheets_old_script", "1" if version != SCRIPT_VERSION else "")
    if version < OLDEST_SCRIPT:   # wait until the administrator pastes the new one
        return 0
    all_terms = ow.terms(db)
    for p, year, units in owners_years(store, now.date()):
        tabs = []
        for lid, title, color in tab_titles(store, units):
            t = all_terms.get(lid, ow.Terms())
            rows = apartment_rows(db, units[lid], year, t)
            tabs.append({"key": lid, "title": title, "color": color, "t": t,
                         "rows": rows, "months": months_shown(rows, year, now.date())})
        digest = hashlib.sha256(json.dumps([LAYOUT, version, p["name"], tabs], default=str).encode()).hexdigest()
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
                   tabs=[{"key": x["key"], "title": x["title"], "color": x["color"]} for x in tabs], cols=COLS, widths=WIDTHS,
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
                **layout(x["rows"], year, x["t"], got["tabs"][x["key"]]["rows"], notes, x["months"])} for x in tabs]
        typed = [(x["key"], *e) for x in out for e in x.pop("typed")]
        # The script refuses if somebody typed in the file since it was read: then read it again.
        if not call("write", file=file_id, tabs=out, cols=COLS, wrap=WRAP).get("changed"):
            db.execute("UPDATE sheet_files SET hash=?, synced_at=? WHERE person_id=? AND year=?",
                       (digest, now.strftime("%Y-%m-%d %H:%M"), p["id"], year))
            db.execute("DELETE FROM sheet_expenses WHERE person_id=? AND month LIKE ?", (p["id"], f"{year}-%"))
            db.executemany("INSERT INTO sheet_expenses VALUES (?,?,?,?,?,?,?)",
                           [(p["id"], lid, f"{year}-{m:02}-01", rid, kind, what, v) for lid, rid, m, kind, what, v in typed])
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
