"""Renginiai: big events (arena concerts, fairs, games) that fill the cities' apartments.

Once a day the server reads the public event lists of a few big venues, stores every event it
hasn't seen, and tells the administrators about the new ones ("Naujas renginys: …, Kaune tą
naktį laisvi 3 iš 8 butų"). It reminds them again 30 and 7 days before, while apartments are
still free. Information only: prices are never changed here.

Sources are plain public web pages (one request per page per day, robots.txt allows it). The
page reader is generic: schema.org Event data when a page has it, otherwise event "cards" found
as the smallest block that holds a date and a link. Administrators can add or remove sources
and add events by hand on the Renginiai page.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

log = logging.getLogger("zkbot.events")
TZ = ZoneInfo("Europe/Vilnius")
CHECK_AT = dtime(9, 0)          # the daily check, after the night's quiet hours
REMIND_DAYS = (30, 7)           # reminders this many days before an event
MAX_SINGLE = 5                  # more new events at once than this: one summary notification
HORIZON_YEARS = 3
USER_AGENT = "ZaliaKopaRenginiai/1.0 (+https://zaliakopa.lt; once a day)"
DEFAULT_IGNORE = "Atšaukt, Perkelt, Dovanų kupon"

# bilietai.lt city pages (checked 2026-12-09): every event in the city, ?page=2… for more. Only the
# ones bilietai.lt marks "Popular" are kept: those are the ones that fill apartments.
BILIETAI = "https://www.bilietai.lt/en/tickets/"
DEFAULT_SOURCES = [
    ("bilietai.lt populiarūs", "Vilnius", BILIETAI + "events-in-vilnius", 1),
    ("bilietai.lt populiarūs", "Kaunas", BILIETAI + "events-in-kaunas", 1),
    ("bilietai.lt visi (didelės vietos)", "", BILIETAI + "visi", 1),
    ("bilietai.lt populiarūs", "Klaipėda", BILIETAI + "events-in-klaipeda", 1),
    ("bilietai.lt populiarūs", "Pajūris", BILIETAI + "events-by-the-sea", 1),
    ("Litexpo", "Vilnius", "https://www.litexpo.lt/en/events/", 0),
]
# The first version read single venues; bilietai.lt's city pages cover them.
OLD_VENUE_SOURCES = [
    "https://zalgirioarena.lt/en/gauti-renginiu-kalendoriu",
    "https://www.bilietai.lt/vietos/21-61-2709/kauno-zalgirio-arena",
    "https://www.bilietai.lt/en/venues/21-61-7295/twinsbet-arena",
    "https://www.bilietai.lt/en/venues/21-61-4751/klaipedos-svyturio-arena",
    "https://www.bilietai.lt/vietos/21-61-4755/palangos-koncertu-sale",
]
MAX_PAGES = 40
# Places big enough that any event there fills apartments, popular badge or not. "name = city";
# the administrators can change the list on the page. Matched in the card text, letters only.
DEFAULT_VENUES = """Žalgirio arena = Kaunas
Dariaus ir Girėno stadion = Kaunas
Twinsbet arena = Vilnius
Avia Solutions Group arena = Vilnius
Siemens arena = Vilnius
Litexpo = Vilnius
Vingio park = Vilnius
LFF stadion = Vilnius
Kalnų park = Vilnius
Švyturio arena = Klaipėda
Palangos vasaros estrada = Palanga
Palangos koncertų salė = Palanga"""

WEEKDAYS = ["pirmadienis", "antradienis", "trečiadienis", "ketvirtadienis", "penktadienis", "šeštadienis",
            "sekmadienis"]
LOC = {"Vilnius": "Vilniuje", "Kaunas": "Kaune", "Pajūris": "Pajūryje"}


def setup(db: sqlite3.Connection) -> None:
    fresh = not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_sources'").fetchone()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS event_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,           -- the venue, shown with each event
            city TEXT NOT NULL,
            url TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            baselined INTEGER NOT NULL DEFAULT 0,   -- first read done (its events were stored silently)
            last_ok TEXT, last_error TEXT, last_count INTEGER
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL UNIQUE,     -- date + city + normalised title
            source_id INTEGER,            -- NULL = added by hand
            title TEXT NOT NULL,
            venue TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            url TEXT NOT NULL DEFAULT '',
            first_seen TEXT NOT NULL,
            hidden INTEGER NOT NULL DEFAULT 0,
            prices_done INTEGER NOT NULL DEFAULT 0,  -- "Kainos pakeistos": no more reminders
            reminded TEXT NOT NULL DEFAULT ''        -- reminders sent, e.g. "30,7"
        );
        CREATE INDEX IF NOT EXISTS events_start ON events (start_date);""")
    if "only_popular" not in {r[1] for r in db.execute("PRAGMA table_info(event_sources)")}:
        db.execute("ALTER TABLE event_sources ADD COLUMN only_popular INTEGER NOT NULL DEFAULT 0")
    if fresh or db.execute(f"SELECT 1 FROM event_sources WHERE url IN ({','.join('?' * len(OLD_VENUE_SOURCES))})",
                           OLD_VENUE_SOURCES).fetchone():
        db.execute(f"DELETE FROM event_sources WHERE url IN ({','.join('?' * len(OLD_VENUE_SOURCES))})",
                   OLD_VENUE_SOURCES)
        have = {r[0] for r in db.execute("SELECT url FROM event_sources")}
        db.executemany("INSERT INTO event_sources (name, city, url, only_popular) VALUES (?,?,?,?)",
                       [x for x in DEFAULT_SOURCES if x[2] not in have])
    if (db.execute("SELECT value FROM meta WHERE key='events_rules'").fetchone() or [""])[0] != "2":
        # big venues count too now: add the "all events" page, and read the bilietai.lt pages once
        # more quietly, so events that qualify only now aren't announced as news all at once
        have = {r[0] for r in db.execute("SELECT url FROM event_sources")}
        if BILIETAI + "events-in-kaunas" in have and BILIETAI + "visi" not in have:
            db.execute("INSERT INTO event_sources (name, city, url, only_popular) VALUES (?,?,?,1)",
                       ("bilietai.lt visi (didelės vietos)", "", BILIETAI + "visi"))
        db.execute("UPDATE event_sources SET baselined=0 WHERE only_popular=1")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('events_rules', '2')")
    db.commit()


# ---- reading dates -----------------------------------------------------------------------------
MONTHS = {}
for _i, _words in enumerate([
        "january jan sausis sausio", "february feb vasaris vasario", "march mar kovas kovo",
        "april apr balandis balandžio", "may gegužė gegužės", "june jun birželis birželio",
        "july jul liepa liepos", "august aug rugpjūtis rugpjūčio", "september sep sept rugsėjis rugsėjo",
        "october oct spalis spalio", "november nov lapkritis lapkričio", "december dec gruodis gruodžio"], 1):
    for _w in _words.split():
        MONTHS[_w] = _i

_DASH = r"\s*[-–—]\s*"
_MON = r"([^\W\d_]{3,10})\.?"
_DAYS = r"(\d{1,2})(?:" + _DASH + r"(\d{1,2}))?"
_PATTERNS = [
    # 2026-12-10, 2026.12.10, 2026 12 10 (optionally "– 2026-12-12")
    ("ymd", re.compile(r"\b(20\d\d)([-./])(\d{1,2})\2(\d{1,2})(?!\d)(?:" + _DASH + r"(?:[^\W\d_]{1,3}\.?\s+)?(20\d\d)[-./](\d{1,2})[-./](\d{1,2})(?!\d))?")),
    ("ymd", re.compile(r"\b(20\d\d)( )(\d\d) (\d\d)(?!\d)()()()")),
    # 10.12.2026
    ("dmy", re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b")),
    # 2027 September 3-5, 2027 m. spalio 22–23 d.
    ("y_m_d", re.compile(r"\b(20\d\d)\s*(?:m\.)?\s+" + _MON + r"\s+" + _DAYS + r"\b")),
    # September 16–19, 2027 / November 21, 2026
    ("m_d_y", re.compile(r"\b" + _MON + r"\s+" + _DAYS + r"\s*(?:d\.)?\s*,?\s+(20\d\d)\b")),
    # 7-9 April, 2028 / 21 November 2026
    ("d_m_y", re.compile(r"\b" + _DAYS + r"\s*(?:d\.)?\s+" + _MON + r"\s*,?\s+(20\d\d)\b")),
]


def _mk(y, m, d) -> date | None:
    try:
        return date(int(y), int(m), int(d))
    except (TypeError, ValueError):
        return None


def find_dates(text: str) -> tuple[date, date, tuple[int, int]] | None:
    """The first date (or date range) written in the text: (start, end, (pos, endpos))."""
    best = None
    for kind, rx in _PATTERNS:
        for m in rx.finditer(text):
            g = m.groups()
            if kind == "ymd":
                s = _mk(g[0], g[2], g[3])
                e = _mk(g[4], g[5], g[6]) if g[4] else s
            elif kind == "dmy":
                s = e = _mk(g[2], g[1], g[0])
            else:
                if kind == "y_m_d":
                    y, mon, d1, d2 = g
                elif kind == "m_d_y":
                    mon, d1, d2, y = g
                else:
                    d1, d2, mon, y = g
                mo = MONTHS.get(mon.lower())
                if not mo:
                    continue
                s = _mk(y, mo, d1)
                e = _mk(y, mo, d2) if d2 else s
            if not s:
                continue
            if not e or e < s or (e - s).days > 60:
                e = s
            if best is None or m.start() < best[2][0]:
                best = (s, e, m.span())
            break  # the first match of each kind is enough
    return best


# ---- reading pages -----------------------------------------------------------------------------
@dataclass
class Found:
    title: str
    start: date
    end: date
    url: str = ""
    cancelled: bool = False
    popular: bool = False
    venue: str = ""
    card: str = ""


class _Node:
    __slots__ = ("tag", "attrs", "kids", "parent")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent

    def text(self) -> str:
        out = []
        for k in self.kids:
            out.append(k if isinstance(k, str) else k.text())
        return " ".join(" ".join(out).split())

    def nodes(self):
        for k in self.kids:
            if isinstance(k, _Node):
                yield k
                yield from k.nodes()


VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP = {"script", "style", "noscript", "template", "svg", "head"}


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {}, None)
        self.cur = self.root
        self.skip = 0
        self.ld: list[str] = []
        self._ld = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._ld = []
        if tag in SKIP:
            self.skip += 1
            return
        if self.skip or tag in VOID:
            return
        n = _Node(tag, a, self.cur)
        self.cur.kids.append(n)
        self.cur = n

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            if tag == "script" and self._ld is not None:
                self.ld.append("".join(self._ld))
                self._ld = None
            return
        if self.skip or tag in VOID:
            return
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
        elif not self.skip and data.strip():
            self.cur.kids.append(data)


def _ld_events(blobs: list[str], base: str) -> list[Found]:
    out: list[Found] = []

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            t = o.get("@type")
            types = t if isinstance(t, list) else [t]
            if any(isinstance(x, str) and x.endswith("Event") for x in types) and o.get("name") and o.get("startDate"):
                s = find_dates(str(o["startDate"]))
                e = find_dates(str(o.get("endDate") or ""))
                if s:
                    end = e[0] if e and e[0] >= s[0] else s[0]
                    out.append(Found(" ".join(str(o["name"]).split()), s[0], end,
                                     urljoin(base, str(o.get("url") or "")) if o.get("url") else "",
                                     "Cancel" in str(o.get("eventStatus") or "")))
            for v in o.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    for b in blobs:
        try:
            walk(json.loads(b))
        except ValueError:
            continue
    return out


_TIME = re.compile(r"\b\d{1,2}:\d{2}\b(\s*[-–]\s*\d{1,2}:\d{2})?")
_WDAY = re.compile(r"^(Mo|Tu|We|Th|Fr|Sa|Su|Pr|An|Tr|Kt|Pn|Št|Sk|Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b\.?\s*", re.I)
_TITLEISH = re.compile(r"title|name|pavad|heading|header", re.I)
_CANCEL = re.compile(r"atšaukt|cancel", re.I)
_POPULAR = re.compile(r"\b(popular|populiar\w*)\b", re.I)
_BADGES = re.compile(r"\b(popular|populiar\w*|sold out|išparduota|nauja?s?|new|refund|grąžinimas|tickets?|bilietai|information|informacija|pirkti|buy)\b", re.I)


def _clean_title(t: str) -> str:
    t = " ".join(t.split())
    d = find_dates(t)
    while d:
        t = (t[:d[2][0]] + " " + t[d[2][1]:])
        d = find_dates(t)
    t = _TIME.sub(" ", t)
    t = re.sub(r"[•|·]\s*$|^\s*[•|·]", " ", t)
    t = _WDAY.sub("", " ".join(t.split()))
    return " ".join(t.split()).strip(" •|·-–,")[:160]


def _href(n: _Node, base: str) -> str:
    links = ([n] if n.tag == "a" else []) + [x for x in n.nodes() if x.tag == "a"]
    for a in links:
        h = (a.attrs.get("href") or "").strip()
        if h and not h.startswith(("#", "javascript:", "mailto:", "tel:")):
            return urljoin(base, h)
    return ""


def _title(n: _Node) -> str:
    for x in n.nodes():
        if x.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            t = _clean_title(x.text())
            if len(t) >= 3:
                return t
    for x in n.nodes():
        if _TITLEISH.search(x.attrs.get("class") or ""):
            t = _clean_title(x.text())
            if len(t) >= 3:
                return t
    for x in ([n] if n.tag == "a" else []) + [x for x in n.nodes() if x.tag == "a"]:
        txt = x.text()
        if not find_dates(txt):
            t = _clean_title(txt)
            if len(t) >= 3 and t.lower() not in ("information", "informacija", "bilietai", "tickets", "pirkti", "buy"):
                return t
    return _clean_title(n.text())


def _card_text(n: _Node, cand_ids: set) -> str:
    """The card's text, with badges that sit just outside the link ("Popular" over the picture):
    widen to the parent while the parent holds no other event."""
    best = n.text()
    p = n.parent
    while p is not None and p.tag not in ("root", "html", "body", "main"):
        if any(id(x) in cand_ids for x in p.nodes() if x is not n) or len(p.text()) > 800:
            break
        best = p.text()
        p = p.parent
    return best


def _venue(card: str, title: str) -> str:
    """What's left of a card after the title, date, time and badges: usually the venue."""
    t = card.replace(title, " ")
    d = find_dates(t)
    while d:
        t = t[:d[2][0]] + " " + t[d[2][1]:]
        d = find_dates(t)
    t = _BADGES.sub(" ", _TIME.sub(" ", t))
    t = re.sub(r"\b(Mo|Tu|We|Th|Fr|Sa|Su|Pr|An|Tr|Kt|Pn|Št|Sk)\b\.?", " ", t)
    t = " ".join(t.split()).strip(" •|·-–,()")
    return t if 3 <= len(t) <= 80 else ""


def parse(html: str, base: str = "") -> list[Found]:
    """Every event on a listing page, in page order, each once."""
    tree = _Tree()
    try:
        tree.feed(html)
        tree.close()
    except Exception:  # broken markup: use what was read
        pass
    found = _ld_events(tree.ld, base)
    if not found:
        cands = []
        has = {}
        nodes = list(tree.root.nodes())
        for n in nodes:   # smallest block holding a date and a link = one event card
            if n.tag in ("html", "body", "main"):
                continue
            txt = n.text()
            if len(txt) > 600:
                continue
            d = find_dates(txt)
            if d and _href(n, base):
                has[id(n)] = d
        for n in nodes:
            if id(n) in has and not any(id(x) in has for x in n.nodes()):
                cands.append((n, has[id(n)]))
        cand_ids = {id(n) for n, _ in cands}
        for n, (s, e, _) in cands:
            title = _title(n)
            if len(title) >= 3:
                card = _card_text(n, cand_ids)
                found.append(Found(title, s, e, _href(n, base), bool(_CANCEL.search(card)),
                                   bool(_POPULAR.search(card)), _venue(card, title), card[:600]))
    out, seen = [], set()
    for f in found:
        k = (f.start, norm(f.title))
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return re.sub(r"[^a-z0-9]+", "", "".join(c for c in t if not unicodedata.combining(c)))[:60]


def uid(city: str, start: date, title: str) -> str:
    return hashlib.sha1(f"{start.isoformat()}|{norm(region(city))}|{norm(title)}".encode()).hexdigest()[:20]


# ---- storing and telling --------------------------------------------------------------------------
def region(city: str) -> str:
    from .web.app import region_of
    return region_of(city)


def ignore_words(db) -> list[str]:
    r = db.execute("SELECT value FROM meta WHERE key='events_ignore'").fetchone()
    raw = r[0] if r and r[0] is not None else DEFAULT_IGNORE
    return [w.strip().lower() for w in raw.split(",") if w.strip()]


def sources(db) -> list[sqlite3.Row]:
    return list(db.execute("SELECT * FROM event_sources ORDER BY city, name"))


def add_source(db, name: str, city: str, url: str, only_popular: bool = False) -> None:
    db.execute("INSERT INTO event_sources (name, city, url, only_popular) VALUES (?,?,?,?)",
               (name.strip(), city.strip(), url.strip(), 1 if only_popular else 0))
    db.commit()


def delete_source(db, sid: int) -> None:
    db.execute("DELETE FROM event_sources WHERE id=?", (sid,))
    db.commit()


def save(db, f: Found, city: str, venue: str, source_id: int | None, now: datetime) -> int | None:
    """Store an event unless it's known already. Returns the new row id. Reminders whose time has
    already come count as sent: the "new event" note says it all."""
    days = (f.start - now.astimezone(TZ).date()).days
    past = ",".join(str(d) for d in REMIND_DAYS if days <= d)
    cur = db.execute(
        "INSERT OR IGNORE INTO events (uid, source_id, title, venue, city, start_date, end_date, url, first_seen, reminded) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (uid(city, f.start, f.title), source_id, f.title, venue or f.venue, city, f.start.isoformat(), f.end.isoformat(),
         f.url, now.isoformat(timespec="seconds"), past))
    db.commit()
    return cur.lastrowid if cur.rowcount else None


def venues(db) -> list[tuple[str, str]]:
    """(name, city) of the big venues."""
    r = db.execute("SELECT value FROM meta WHERE key='events_venues'").fetchone()
    raw = r[0] if r and r[0] is not None else DEFAULT_VENUES
    out = []
    for line in raw.splitlines():
        name, _, city = line.partition("=")
        if norm(name) and city.strip():
            out.append((name.strip(), city.strip()))
    return out


def big_venue(f: Found, big: list[tuple[str, str]]) -> tuple[str, str] | None:
    text = norm(" ".join((f.venue, f.card or f.title)))
    for name, city in big:
        if norm(name) in text:
            return name, city
    return None


def keep(f: Found, today: date, ignore: list[str]) -> bool:
    if f.cancelled or f.end < today or f.start > today + timedelta(days=365 * HORIZON_YEARS):
        return False
    t = f.title.lower()
    return not any(w in t for w in ignore)


def get(db, eid: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()


def upcoming(db, today: date, *, include_hidden: bool = False) -> list[sqlite3.Row]:
    q = "SELECT * FROM events WHERE end_date >= ?" + ("" if include_hidden else " AND hidden=0")
    return list(db.execute(q + " ORDER BY start_date, title", (today.isoformat(),)))


def set_flag(db, eid: int, flag: str, on: bool) -> None:
    if flag in ("hidden", "prices_done"):
        db.execute(f"UPDATE events SET {flag}=? WHERE id=?", (1 if on else 0, eid))
        db.commit()


def free_count(store, city: str, night: date, today: date | None = None) -> tuple[int, int] | None:
    """(free, all) apartments in the event's region on that night; None if we don't know the
    bookings that far ahead (reservations are kept up to 180 days ahead)."""
    from .sync import BROWSE_DAYS
    today = today or datetime.now(TZ).date()
    if (night - today).days > BROWSE_DAYS:
        return None
    reg = region(city)
    mine = [r["listing_id"] for r in store.listings() if region(r["city"]) == reg]
    if not mine:
        return None
    lo = datetime.combine(night, dtime(18, 0), tzinfo=TZ)
    hi = datetime.combine(night + timedelta(days=1), dtime(8, 0), tzinfo=TZ)
    busy = {store.canonical(s.listing_id) for s in store.stays_overlapping(lo, hi, listing_ids=store.expand(set(mine)))}
    return len([m for m in mine if m not in busy]), len(mine)


def when_lt(d: date) -> str:
    return f"{d.isoformat()}, {WEEKDAYS[d.weekday()]}"


def free_line(store, city: str, night: date, today: date | None = None) -> str:
    fc = free_count(store, city, night, today)
    if fc is None:
        return ""
    free, total = fc
    where = LOC.get(region(city), city)
    if free == 0:
        return f"{where} tą naktį visi {total} butai užimti"
    return f"{where} tą naktį laisvi {free} iš {total} butų"


def _body(store, e, today: date | None = None) -> str:
    start = date.fromisoformat(e["start_date"])
    end = date.fromisoformat(e["end_date"])
    span = when_lt(start) + (f" – {end.isoformat()}" if end != start else "")
    lines = [f"{e['venue'] or e['city']}, {span}"]
    fl = free_line(store, e["city"], start, today)
    if fl:
        lines.append(fl)
    return "\n".join(lines)


URL = "/admin/renginiai"


def read_source(src, get_page: Callable[[str], str], pause: float) -> list[Found]:
    """A source's events. bilietai.lt city pages come in pages (?page=2…): read on until a page
    brings nothing new."""
    url = src["url"]
    found = parse(get_page(url), url)
    if "bilietai.lt/" not in url:
        return found
    seen = {(f.start, norm(f.title)) for f in found}
    for page in range(2, MAX_PAGES + 1):
        if pause:
            time.sleep(pause)
        more = [f for f in parse(get_page(f"{url}{'&' if '?' in url else '?'}page={page}"), url)
                if (f.start, norm(f.title)) not in seen]
        if not more:
            break
        seen |= {(f.start, norm(f.title)) for f in more}
        found += more
    return found


def run(store, get_page: Callable[[str], str], now: datetime, *, pause: float = 2.0) -> dict:
    """Read every active source once, store new events and queue notifications for them.
    Returns a short summary (for the log and the page)."""
    db = store.db
    today = now.astimezone(TZ).date()
    ignore = ignore_words(db)
    new_rows: list[sqlite3.Row] = []
    srcs = [s for s in sources(db) if s["active"]]
    for i, src in enumerate(srcs):
        if i and pause:
            time.sleep(pause)
        try:
            found = read_source(src, get_page, pause)
            stamp = now.isoformat(timespec="seconds")
            if not found:
                raise ValueError("puslapyje neradau renginių (gal pasikeitė svetainė)")
            big = venues(db)
            picked = []
            for f in found:
                place = big_venue(f, big)
                if src["only_popular"] and not (place or (f.popular and src["city"])):
                    continue  # bilietai.lt lists: only "Popular" ones, or any at a big venue
                picked.append((f, place[1] if place else src["city"]))
            fresh = []
            for f, city in picked:
                if city and keep(f, today, ignore):
                    rid = save(db, f, city, "" if src["only_popular"] else src["name"], src["id"], now)
                    if rid:
                        fresh.append(rid)
            db.execute("UPDATE event_sources SET last_ok=?, last_error=NULL, last_count=? WHERE id=?",
                       (stamp, len(found), src["id"]))
            if not src["baselined"]:
                # first read: everything already on sale is not "news"; one line says the watch started
                db.execute("UPDATE event_sources SET baselined=1 WHERE id=?", (src["id"],))
                if fresh:
                    store.queue(None, f"Stebimi renginiai: {src['name']}" + (f", {src['city']}" if src["city"] else ""),
                                f"Rasta {len(fresh)} būsimų renginių. Toliau pranešiu apie naujus.", URL)
            else:
                new_rows += [get(db, r) for r in fresh]
            db.commit()
        except Exception as e:
            log.warning("Events source %s failed: %s", src["url"], e)
            db.execute("UPDATE event_sources SET last_error=? WHERE id=?", (str(e)[:200], src["id"]))
            db.commit()
    new_rows.sort(key=lambda r: r["start_date"])
    if len(new_rows) > MAX_SINGLE:
        top = "\n".join(f"{r['start_date']} {r['title']}" for r in new_rows[:3])
        store.queue(None, f"Nauji renginiai: {len(new_rows)}", top + "\n…", URL)
    else:
        for r in new_rows:
            store.queue(None, f"Naujas renginys: {r['title']}", _body(store, r, today), f"{URL}#e{r['id']}")
    reminded = remind(store, today)
    return {"new": len(new_rows), "reminded": reminded}


def remind(store, today: date) -> int:
    """30 and 7 days before: a reminder, unless prices are marked done or every apartment there
    is already booked that night. Hidden events get none."""
    db, n = store.db, 0
    for e in upcoming(db, today):
        days = (date.fromisoformat(e["start_date"]) - today).days
        sent = set(filter(None, e["reminded"].split(",")))
        due_ = [d for d in REMIND_DAYS if 0 <= days <= d and str(d) not in sent]
        if not due_:
            continue
        sent |= {str(d) for d in due_}
        db.execute("UPDATE events SET reminded=? WHERE id=?", (",".join(sorted(sent, key=int, reverse=True)), e["id"]))
        db.commit()
        if e["prices_done"]:
            continue
        fc = free_count(store, e["city"], date.fromisoformat(e["start_date"]), today)
        if fc is not None and fc[0] == 0:
            continue
        store.queue(None, f"Po {days} d.: {e['title']}", _body(store, e, today), f"{URL}#e{e['id']}")
        n += 1
    return n


def due(store, now: datetime) -> bool:
    local = now.astimezone(TZ)
    return local.time() >= CHECK_AT and store.meta("events_date") != local.date().isoformat()


def http_getter():
    import httpx
    client = httpx.Client(timeout=25, follow_redirects=True,
                          headers={"User-Agent": USER_AGENT, "Accept-Language": "lt,en;q=0.8"})

    def get_page(url: str) -> str:
        r = client.get(url)
        r.raise_for_status()
        return r.text
    return get_page
