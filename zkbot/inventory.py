"""Inventory per apartment: consumables (coffee, toilet paper...) as a level 0-100 %, and
countable things (spoons, towels...) as "have / target", e.g. 8 / 6 = 6 for guests + 2 spare.

Cleaners update it from the job page; the admin sees one shopping list across all apartments
and decides per apartment which items exist there (not every flat has a barbecue).
Everything is keyed by the canonical listing ID (the primary listing of a merged unit).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

LEVEL, COUNT = "level", "count"
DEFAULT_LOW = 25          # a level at or under this % counts as "running low"
LEVEL_STEPS = {0: "Baigėsi", 25: "¼", 50: "½", 75: "¾", 100: "Pilna"}

# One line icon per item (keys of zkbot/web/icons.py). Custom items pick one in admin.
ICONS = {
    "Kava (malta / pupelės)": "beans", "Kavos kapsulės": "capsule", "Arbata": "tea", "Cukrus": "sugar", "Druska": "salt",
    "Pipirai": "grinder", "Aliejus": "oil", "Indų ploviklis": "bottle", "Indaplovės tabletės": "tablets", "Kempinės": "sponge",
    "Popieriniai rankšluosčiai": "towel-roll", "Šiukšlių maišai": "trash-bag", "Servetėlės": "napkin",
    "Tualetinis popierius": "roll", "Rankų muilas": "soap", "Šampūnas": "bottle", "Dušo želė": "shower",
    "Kondicionierius": "bottle", "Vatos diskeliai / ausų krapštukai": "cotton",
    "Skalbimo priemonė": "washer", "Paviršių valiklis": "spray", "Stiklų valiklis": "window", "Grindų ploviklis": "bucket",
    "WC valiklis": "toilet", "Guminės pirštinės": "gloves",
    "Patalynės komplektai": "bed", "Dideli rankšluosčiai": "towel", "Maži rankšluosčiai": "towel-small",
    "Virtuvės rankšluosčiai": "towel-small", "Vonios kilimėliai": "mat", "Pagalvės": "pillow", "Antklodės": "blanket",
    "Šaukštai": "spoon", "Šakutės": "fork", "Peiliai": "knife", "Arbatiniai šaukšteliai": "spoon", "Lėkštės didelės": "plate",
    "Lėkštės mažos": "plate", "Dubenėliai": "bowl", "Puodeliai": "mug", "Taurės vynui": "wine", "Stiklinės": "glass",
    "Keptuvės": "pan", "Puodai": "pot", "Pjaustymo lentelės": "board", "Pakabos": "hanger",
    "Šašlykinės anglys": "flame", "Malkos": "log", "Uždegimo skystis": "flame", "Degtukai": "match", "Lemputės": "bulb",
    "Elementai": "battery", "Vaistinėlė": "first-aid",
}
CATEGORY_ICONS = {"Virtuvė": "pot", "Vonia": "shower", "Valymo priemonės": "spray", "Patalynė ir tekstilė": "bed",
                  "Indai ir įranga": "utensils", "Papildomai": "package"}
ICON_CHOICES = ["package", "bottle", "spray", "sponge", "roll", "soap", "washer", "bucket", "sparkles", "coffee", "tea",
                "mug", "plate", "utensils", "pan", "pot", "glass", "wine", "bed", "pillow", "blanket", "towel", "mat",
                "hanger", "bulb", "battery", "flame", "log", "first-aid", "key"]
_KEYS = set(ICONS.values()) | set(ICON_CHOICES) | set(CATEGORY_ICONS.values())

CATEGORIES = ["Virtuvė", "Vonia", "Valymo priemonės", "Patalynė ir tekstilė", "Indai ir įranga", "Papildomai"]

# (category, kind, default target, on by default, names)
CATALOGUE: list[tuple[str, str, int, bool, list[str]]] = [
    ("Virtuvė", LEVEL, 0, True, [
        "Kava (malta / pupelės)", "Kavos kapsulės", "Arbata", "Cukrus", "Druska", "Pipirai", "Aliejus",
        "Indų ploviklis", "Indaplovės tabletės", "Kempinės", "Popieriniai rankšluosčiai", "Šiukšlių maišai",
        "Servetėlės"]),
    ("Vonia", LEVEL, 0, True, [
        "Tualetinis popierius", "Rankų muilas", "Šampūnas", "Dušo želė", "Kondicionierius",
        "Vatos diskeliai / ausų krapštukai"]),
    ("Valymo priemonės", LEVEL, 0, True, [
        "Skalbimo priemonė", "Paviršių valiklis", "Stiklų valiklis", "Grindų ploviklis", "WC valiklis",
        "Guminės pirštinės"]),
    ("Patalynė ir tekstilė", COUNT, 4, True, [
        "Patalynės komplektai", "Dideli rankšluosčiai", "Maži rankšluosčiai", "Virtuvės rankšluosčiai",
        "Vonios kilimėliai", "Pagalvės", "Antklodės"]),
    ("Indai ir įranga", COUNT, 6, True, [
        "Šaukštai", "Šakutės", "Peiliai", "Arbatiniai šaukšteliai", "Lėkštės didelės", "Lėkštės mažos",
        "Dubenėliai", "Puodeliai", "Taurės vynui", "Stiklinės"]),
    ("Indai ir įranga", COUNT, 2, True, ["Keptuvės", "Puodai", "Pjaustymo lentelės"]),
    ("Indai ir įranga", COUNT, 10, True, ["Pakabos"]),
    ("Papildomai", LEVEL, 0, False, [
        "Šašlykinės anglys", "Malkos", "Uždegimo skystis", "Degtukai", "Lemputės", "Elementai", "Vaistinėlė"]),
]
# Sensible starting targets that differ from the group default
TARGETS = {"Patalynės komplektai": 2, "Vonios kilimėliai": 1, "Virtuvės rankšluosčiai": 2,
           "Pagalvės": 4, "Antklodės": 2}

SCHEMA = """
CREATE TABLE IF NOT EXISTS inv_items (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- level | count
    target INTEGER NOT NULL DEFAULT 0,  -- count items: how many guests should have
    default_on INTEGER NOT NULL DEFAULT 1,
    sort INTEGER NOT NULL DEFAULT 0,
    icon TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS inv_settings (  -- per apartment overrides of the catalogue
    listing_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    enabled INTEGER,
    target INTEGER,
    low INTEGER,
    PRIMARY KEY (listing_id, item_id)
);
CREATE TABLE IF NOT EXISTS inv_stock (
    listing_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    value INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    cleaner_id INTEGER,
    job_id TEXT,
    alerted INTEGER NOT NULL DEFAULT 0,  -- admin was told it ran out; reset once restocked
    PRIMARY KEY (listing_id, item_id)
);
CREATE TABLE IF NOT EXISTS inv_log (
    id INTEGER PRIMARY KEY,
    listing_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    value INTEGER NOT NULL,
    at TEXT NOT NULL,
    cleaner_id INTEGER,
    job_id TEXT
);
"""


def setup(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA)
    if "icon" not in {r[1] for r in db.execute("PRAGMA table_info(inv_items)")}:
        db.execute("ALTER TABLE inv_items ADD COLUMN icon TEXT NOT NULL DEFAULT ''")
    if not db.execute("SELECT 1 FROM inv_items LIMIT 1").fetchone():
        sort = 0
        for cat, kind, target, on, names in CATALOGUE:
            for n in names:
                sort += 10
                db.execute("INSERT INTO inv_items (category, name, kind, target, default_on, sort) VALUES (?,?,?,?,?,?)",
                           (cat, n, kind, TARGETS.get(n, target), int(on), sort))
    # Icons are keys of the line-icon set; anything else (older emoji) is replaced.
    for name, ic in ICONS.items():
        db.execute("UPDATE inv_items SET icon=? WHERE name=?", (ic, name))
    for (iid, ic) in db.execute("SELECT id, icon FROM inv_items").fetchall():
        if ic and ic not in _KEYS:
            db.execute("UPDATE inv_items SET icon='package' WHERE id=?", (iid,))
    db.commit()


@dataclass
class Item:
    id: int
    category: str
    name: str
    kind: str
    enabled: bool
    target: int
    low: int
    value: int | None
    updated_at: datetime | None
    cleaner_id: int | None
    who: str | None = None

    @property
    def state(self) -> str:
        """unknown | out | low | short | ok"""
        if self.value is None:
            return "unknown"
        if self.kind == LEVEL:
            return "out" if self.value <= 0 else "low" if self.value <= self.low else "ok"
        return "out" if self.value <= 0 < self.target else "short" if self.value < self.target else "ok"

    @property
    def needs(self) -> bool:
        return self.state in ("out", "low", "short")

    @property
    def label(self) -> str:
        if self.value is None:
            return "Nepažymėta"
        if self.kind == LEVEL:
            return LEVEL_STEPS.get(self.value, f"{self.value} %")
        return f"{self.value} / {self.target}"

    @property
    def hint(self) -> str:
        if self.kind != COUNT or self.value is None:
            return ""
        d = self.value - self.target
        return f"trūksta {-d}" if d < 0 else f"+{d} rezerve" if d > 0 else "be rezervo"

    @property
    def urgency(self) -> tuple:
        rank = {"out": 0, "short": 1, "low": 1, "unknown": 3, "ok": 4}[self.state]
        frac = (self.value or 0) / (self.target or 100) if self.kind == COUNT else (self.value or 0) / 100
        return (rank, frac, self.sort_key)

    sort_key: int = 0
    icon: str = ""


def items(db: sqlite3.Connection, listing_id: str, *, all_items: bool = False) -> list[Item]:
    rows = db.execute(
        """SELECT i.*, s.enabled AS s_on, s.target AS s_target, s.low AS s_low,
                  k.value, k.updated_at, k.cleaner_id, c.name AS who
           FROM inv_items i
           LEFT JOIN inv_settings s ON s.item_id = i.id AND s.listing_id = ?
           LEFT JOIN inv_stock k ON k.item_id = i.id AND k.listing_id = ?
           LEFT JOIN cleaners c ON c.id = k.cleaner_id
           ORDER BY i.sort, i.id""", (listing_id, listing_id))
    out = []
    # Nothing marked yet = assume it is all there (full / exactly the target), so a new
    # apartment starts as "Viskas gerai" and cleaners only report what runs out.
    for r in rows:
        on = bool(r["default_on"] if r["s_on"] is None else r["s_on"])
        if not on and not all_items:
            continue
        out.append(Item(r["id"], r["category"], r["name"], r["kind"], on,
                        r["target"] if r["s_target"] is None else r["s_target"],
                        DEFAULT_LOW if r["s_low"] is None else r["s_low"],
                        r["value"] if r["value"] is not None else (100 if r["kind"] == LEVEL else
                                                                   (r["target"] if r["s_target"] is None else r["s_target"])),
                        datetime.fromisoformat(r["updated_at"]) if r["updated_at"] else None,
                        r["cleaner_id"], r["who"], r["sort"],
                        r["icon"] or CATEGORY_ICONS.get(r["category"], "package")))
    return out


def grouped(its: list[Item]) -> list[tuple[str, list[Item]]]:
    cats = CATEGORIES + sorted({i.category for i in its} - set(CATEGORIES))
    return [(c, [i for i in its if i.category == c]) for c in cats if any(i.category == c for i in its)]


def item(db: sqlite3.Connection, listing_id: str, item_id: int) -> Item | None:
    return next((i for i in items(db, listing_id, all_items=True) if i.id == item_id), None)


def set_value(db: sqlite3.Connection, listing_id: str, item_id: int, value: int, *, cleaner_id: int | None,
              job_id: str | None, now: datetime) -> tuple[Item, bool] | None:
    """Save a new value. Returns (item, alert): alert is True the first time the item runs
    out (level 0 / count under target) since it was last fine, so the admin is told once."""
    it = item(db, listing_id, item_id)
    if it is None or not it.enabled:
        return None
    value = max(0, min(100, int(round(value / 25) * 25))) if it.kind == LEVEL else max(0, min(999, int(value)))
    prev = db.execute("SELECT alerted FROM inv_stock WHERE listing_id=? AND item_id=?",
                      (listing_id, item_id)).fetchone()
    it.value = value
    bad = it.state in ("out", "short")
    alert = bad and not (prev and prev["alerted"])
    alerted = int(bad and (alert or bool(prev and prev["alerted"])))
    ts = now.isoformat(timespec="seconds")
    db.execute("""INSERT INTO inv_stock (listing_id, item_id, value, updated_at, cleaner_id, job_id, alerted)
                  VALUES (?,?,?,?,?,?,?)
                  ON CONFLICT (listing_id, item_id) DO UPDATE SET value=excluded.value,
                  updated_at=excluded.updated_at, cleaner_id=excluded.cleaner_id, job_id=excluded.job_id,
                  alerted=excluded.alerted""", (listing_id, item_id, value, ts, cleaner_id, job_id, alerted))
    db.execute("INSERT INTO inv_log (listing_id, item_id, value, at, cleaner_id, job_id) VALUES (?,?,?,?,?,?)",
               (listing_id, item_id, value, ts, cleaner_id, job_id))
    db.commit()
    it.updated_at, it.cleaner_id = now, cleaner_id
    return it, alert


def short_counts(db: sqlite3.Connection, listing_ids: set[str]) -> dict[str, int]:
    return {lid: sum(1 for i in items(db, lid) if i.needs) for lid in listing_ids}


def save_settings(db: sqlite3.Connection, listing_id: str, rows: list[tuple[int, bool, int | None, int | None]]) -> None:
    db.executemany("""INSERT INTO inv_settings (listing_id, item_id, enabled, target, low) VALUES (?,?,?,?,?)
                      ON CONFLICT (listing_id, item_id) DO UPDATE SET enabled=excluded.enabled,
                      target=excluded.target, low=excluded.low""",
                   [(listing_id, i, int(on), t, lo) for i, on, t, lo in rows])
    db.commit()


def add_item(db: sqlite3.Connection, listing_id: str, category: str, name: str, kind: str, target: int,
             icon: str = "") -> int:
    """A custom item: added to the catalogue switched off, and switched on for this apartment."""
    sort = (db.execute("SELECT MAX(sort) FROM inv_items WHERE category=?", (category,)).fetchone()[0]
            or db.execute("SELECT COALESCE(MAX(sort), 0) FROM inv_items").fetchone()[0]) + 1
    cur = db.execute("INSERT INTO inv_items (category, name, kind, target, default_on, sort, icon) VALUES (?,?,?,?,0,?,?)",
                     (category, name, kind if kind in (LEVEL, COUNT) else LEVEL, max(0, target), sort,
                      icon if icon in ICON_CHOICES else ""))
    save_settings(db, listing_id, [(cur.lastrowid, True, None, None)])
    return cur.lastrowid


def copy_settings(db: sqlite3.Connection, src: str, dests: list[str]) -> None:
    rows = [(i.id, i.enabled, i.target, i.low) for i in items(db, src, all_items=True)]
    for d in dests:
        if d != src:
            save_settings(db, d, rows)
