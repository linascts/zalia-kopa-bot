"""Find Guesty listings that are the same physical apartment.

Owners often list one apartment twice (e.g. "Satrijos 7-38 (Linas)" and
"Satrijos 7-38 (Linas-2)", one per channel). Guesty doesn't link them, so we
suggest groups and the admin confirms each one: two listings at one address
can also be two different apartments.

Signals:
* the same name once the owner tag in brackets is removed (and accents, case),
* the same full address,
* and as a check, their reservations never overlap (one apartment can't host
  two bookings at once). Overlaps are reported, and such groups aren't offered.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .turnovers import Stay


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.lower().split())


def name_key(name: str) -> str:
    """'Satrijos 7-38 (Linas-2)' -> 'satrijos 7-38'."""
    return fold(re.sub(r"\s*\([^)]*\)", "", name or ""))


def overlaps(a: list[Stay], b: list[Stay]) -> int:
    return sum(1 for x in a for y in b if x.check_in < y.check_out and y.check_in < x.check_out)


def suggest(listings: Iterable, stays: Iterable[Stay]) -> list[dict]:
    """Groups of unmerged listings that look like one apartment.

    `listings` rows need listing_id, name, city, address, unit_id.
    Returns [{"ids", "names", "name", "city", "reasons", "overlaps", "stays"}], best first.
    """
    free = [l for l in listings if not l["unit_id"]]
    by_listing: dict[str, list[Stay]] = {}
    for st in stays:
        if st.status != "canceled":
            by_listing.setdefault(st.listing_id, []).append(st)

    groups: dict[tuple, list] = {}
    for l in free:
        groups.setdefault(("name", fold(l["city"]), name_key(l["name"])), []).append(l)
    out, seen = [], set()
    for (kind, _, key), members in groups.items():
        if len(members) < 2 or not key:
            continue
        ids = tuple(sorted(m["listing_id"] for m in members))
        seen.add(ids)
        addrs = {fold(m["address"]) for m in members}
        reasons = ["vienodas pavadinimas"]
        if all(m["address"] for m in members):
            reasons.append("vienodas adresas" if len(addrs) == 1 else "adresai Guesty įvesti skirtingai")
        ov = sum(overlaps(by_listing.get(a["listing_id"], []), by_listing.get(b["listing_id"], []))
                 for i, a in enumerate(members) for b in members[i + 1:])
        # Primary listing: the one with the most reservations (usually the main channel listing).
        members = sorted(members, key=lambda m: -len(by_listing.get(m["listing_id"], [])))
        out.append({
            "ids": [m["listing_id"] for m in members],
            "names": [m["name"] for m in members],
            "name": re.sub(r"\s*\([^)]*\)", "", members[0]["name"]).strip(),
            "city": members[0]["city"],
            "reasons": reasons,
            "overlaps": ov,
            "stays": [len(by_listing.get(m["listing_id"], [])) for m in members],
        })
    out.sort(key=lambda g: (g["overlaps"] > 0, g["city"], g["name"]))
    return out


# ---- names and regions, as people know them ----

COAST = {"palanga", "kunigiskes", "kunigiskiai", "sventoji", "nida", "klaipeda", "juodkrante", "monciskes", "karkle",
         "giruliai", "neringa"}   # as `fold` writes them, so "Klaipeda" is found too
REGIONS = ["Pajūris", "Kaunas", "Vilnius"]   # the order in the owners' sheets and pages; other cities come after


def short_name(n: str) -> str:
    """Property name as cleaners know it: "Krokuvos 60 (Linas)" -> "Krokuvos 60"."""
    return " ".join(re.sub(r"\s*\([^)]*\)", "", n or "").split()) or (n or "")


def region_of(city: str) -> str:
    c = fold(city).strip()
    if c == "vilnius":
        return "Vilnius"
    if c == "kaunas":
        return "Kaunas"
    if c in COAST:
        return "Pajūris"
    return city or "Kita"


def by_region(region: str) -> tuple[int, str]:
    """Sorts regions in the order of `REGIONS`."""
    return (REGIONS.index(region) if region in REGIONS else len(REGIONS), region)
