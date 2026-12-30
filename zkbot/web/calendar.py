"""Multi-property calendar (Guesty "multi calendar" style), as plain data for templates.

Rows are properties, columns are days. A stay is drawn as a bar from the middle
of its check-in day to the middle of its check-out day, so back-to-back stays
meet on the changeover day, where the cleaning marker sits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable

from ..format_lt import WEEKDAYS
from ..store import Job
from ..turnovers import Stay, guests_text

DAYS = 14
WD_SHORT = ["Pr", "An", "Tr", "Kt", "Pn", "Št", "Sk"]
MONTHS_SHORT = ["saus.", "vas.", "kov.", "bal.", "geg.", "birž.", "liep.", "rugp.", "rugs.", "spal.", "lapkr.", "gruod."]
MONTHS_GEN = ["sausio", "vasario", "kovo", "balandžio", "gegužės", "birželio", "liepos", "rugpjūčio",
              "rugsėjo", "spalio", "lapkričio", "gruodžio"]
CHANNELS = {"airbnb": "Airbnb", "booking": "Booking.com", "vrbo": "Vrbo", "expedia": "Expedia",
            "direct": "Tiesioginė", "other": "Kita"}


def nights_text(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} naktis"
    if 2 <= n % 10 <= 9 and not 12 <= n % 100 <= 19:
        return f"{n} naktys"
    return f"{n} naktų"


def when_text(dt) -> str:
    return f"{MONTHS_GEN[dt.month - 1]} {dt.day} d. ({WEEKDAYS[dt.weekday()]}) {dt:%H:%M}"


@dataclass
class Bar:
    stay: Stay
    left: float
    width: float
    cut_left: bool
    cut_right: bool
    label: str
    channel_label: str
    guests_long: str
    nights: str
    check_in_text: str
    check_out_text: str
    job_url: str | None
    job_label: str = "Valyti"
    note: str = ""           # the Guesty note for cleaners on this stay


@dataclass
class Marker:
    job: Job | None          # None for a planned cleaning worked out from reservations
    left: float              # middle of the cleaning day, in day units
    url: str | None
    label: str = ""          # who cleans it (shown on other people's properties)
    time: str = ""           # check-out time, when the cleaning can start
    status: str = "naujas"   # job status, or "planuojamas"
    fast: bool = False       # next guests arrive the same day
    notes: list = field(default_factory=list)   # [("Išvykstantys"/"Atvykstantys", note)] for cleaners

    @property
    def day_index(self) -> int:
        return int(self.left - 0.5)


def short_name(name: str) -> str:
    """'Dovydaitis 94-0B (Rustenis)' -> 'Dovydaitis 94-0B': the owner tag means nothing to cleaners."""
    s = " ".join(re.sub(r"\s*\([^)]*\)", "", name or "").split())
    return s or " ".join((name or "").split())


@dataclass
class Row:
    listing_id: str
    name: str
    city: str
    region: str
    mine: bool = True
    bars: list[Bar] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    tasks: list["TaskMark"] = field(default_factory=list)   # planned repair visits in range
    unplanned: int = 0                                      # open tasks without a planned visit
    free: list["FreeBar"] = field(default_factory=list)     # empty gaps (handyman view)


@dataclass
class TaskMark:
    left: float
    url: str | None
    label: str        # who (handyman or external specialist)
    status: str       # nauja | vykdoma | atlikta
    title: str = ""
    time: str = ""

    @property
    def day_index(self) -> int:
        return int(self.left - 0.5)


@dataclass
class FreeBar:
    left: float
    width: float
    text: str         # "Laisva: 12-05 11:00 – 12-08 15:00"
    label: str = ""   # short, on the bar: "Laisva nuo 11:00"
    since: str = ""   # "12-05 11:00" (or "")
    until: str = ""   # "12-08 15:00" (or "")
    from_d: str = ""  # ISO days it covers, for tapping a day
    to_d: str = ""


@dataclass
class Col:
    day: date
    wd: str
    num: int
    month: str  # shown on the first column and on the 1st of a month
    today: bool
    weekend: bool
    count: int = 0  # cleanings on this day in the viewer's own rows


def at(dt: datetime, start: date) -> float:
    """Where a moment sits on the grid, in day units: 11:00 is a little under half into its day."""
    return (dt.date() - start).days + (dt.hour * 60 + dt.minute) / 1440


def _notes(out_stay, in_stay) -> list[tuple[str, str]]:
    return [(who, st.cleaner_note.strip()) for who, st in (("Išvykstantys", out_stay), ("Atvykstantys", in_stay))
            if st is not None and (st.cleaner_note or "").strip()]


def build(listings: Iterable, stays: Iterable[Stay], jobs: Iterable[Job], start: date, *,
          today: date, region_of: Callable[[str], str], job_url: Callable[[Job], str | None],
          days: int = DAYS, mine_ids: set[str] | None = None,
          marker_label: Callable[[Job], str] | None = None,
          planned_from: date | None = None, planned_url: Callable[[Stay], str | None] | None = None,
          clip_right: bool = True, tasks: Iterable[dict] = (), occupancy_only: bool = False,
          label_all: bool = False, show_cancelled: bool = False) -> tuple[list[Col], list[Row]]:
    """`listings` rows need listing_id, listing_name, city. Jobs give the broom markers.

    With `mine_ids`, rows for those listings come first (mine=True) and every other
    row is marked mine=False, so the page can show them as a quieter second section.
    """
    cols = [Col(d, WD_SHORT[d.weekday()], d.day,
                MONTHS_SHORT[d.month - 1] if (i == 0 or d.day == 1) else "",
                d == today, d.weekday() >= 5)
            for i, d in enumerate(start + timedelta(days=k) for k in range(days))]
    listings = list(listings)
    stays = list(stays)
    shorts = [short_name(l["listing_name"]) for l in listings]
    rows: dict[str, Row] = {}
    for l, short in zip(listings, shorts):
        # Drop the owner tag only where the short name still tells the properties apart.
        name = short if shorts.count(short) == 1 else " ".join((l["listing_name"] or "").split())
        rows[l["listing_id"]] = Row(l["listing_id"], name, l["city"] or "", region_of(l["city"] or ""),
                                    mine_ids is None or l["listing_id"] in mine_ids)

    jobs_by_res = {}
    for j in jobs:
        jobs_by_res[j.reservation_id] = j
        row = rows.get(j.listing_id)
        x = (j.window_start.date() - start).days + 0.5
        if row and 0 <= x <= days and j.status != "atsaukta":
            url = job_url(j)
            label = marker_label(j) if (marker_label and (label_all or not row.mine)) else ""
            if url or label:
                fast = bool(j.next_reservation_id and j.window_end.date() == j.window_start.date())
                row.markers.append(Marker(j, x, url, label, f"{j.window_start:%H:%M}", j.status, fast))

    # Cancelled cleanings (admin): a faint mark where one was, unless a live one sits on the same day
    if show_cancelled:
        for j in jobs:
            row = rows.get(j.listing_id)
            x = (j.window_start.date() - start).days + 0.5
            if (j.status != "atsaukta" or not row or not 0 <= x <= days
                    or any(m.day_index == x for m in row.markers)):
                continue
            label = marker_label(j) if (marker_label and j.cleaner_id) else ""
            row.markers.append(Marker(j, x, job_url(j), label, f"{j.window_start:%H:%M}", "atsaukta", False))

    for st in stays:
        row = rows.get(st.listing_id)
        if not row:
            continue
        a = at(st.check_in, start)    # by the hour: a morning check-out only just enters its day
        b = at(st.check_out, start)
        # With clip_right=False a stay is drawn to its real end even past this range, so the
        # chunked calendar shows one continuous bar (the next chunk then skips it).
        lo, hi = max(a, 0.0), (min(b, float(days)) if clip_right else b)
        if hi <= lo or lo >= days:
            continue
        job = jobs_by_res.get(st.id)
        row.bars.append(Bar(
            st, lo, hi - lo, a < 0, clip_right and b > days,
            guests_text(st.adults, st.children, st.infants, st.pets, short=True),
            CHANNELS.get(st.channel, "Kita"),
            guests_text(st.adults, st.children, st.infants, st.pets),
            nights_text(st.nights), when_text(st.check_in), when_text(st.check_out),
            job_url(job) if job and job.status != "atsaukta" else None,
            "Valyti" if row.mine else "Valyti · perimti",
            (st.cleaner_note or "").strip(),
        ))
    # Beyond the job horizon there are no jobs yet: every check-out is a planned cleaning.
    if planned_from is not None:
        by_listing: dict[str, list[Stay]] = {}
        for st in stays:
            by_listing.setdefault(st.listing_id, []).append(st)
        for st in stays:
            row = rows.get(st.listing_id)
            out_day = st.check_out.date()
            x = (out_day - start).days + 0.5
            if not row or out_day < planned_from or not 0 <= x <= days or st.id in jobs_by_res:
                continue
            fast = any(n.id != st.id and n.check_in.date() == out_day for n in by_listing[st.listing_id])
            nxt = min((n for n in by_listing[st.listing_id] if n.id != st.id and n.check_in >= st.check_out),
                      key=lambda n: n.check_in, default=None)
            row.markers.append(Marker(None, x, planned_url(st) if planned_url else None, "",
                                      f"{st.check_out:%H:%M}", "planuojamas", fast,
                                      _notes(st, nxt)))

    # Notes for cleaners on the cleaning itself: the departing and the arriving guests' notes
    by_id = {st.id: st for st in stays}
    for row in rows.values():
        for m in row.markers:
            if m.job is not None:
                m.notes = _notes(by_id.get(m.job.reservation_id), by_id.get(m.job.next_reservation_id or ""))

    # Repair tasks: on the planned visit day, else counted on the row
    for tsk in tasks:
        row = rows.get(tsk["listing_id"])
        if not row:
            continue
        if tsk.get("day") is None:
            if tsk.get("open"):
                row.unplanned += 1
            continue
        x = (tsk["day"] - start).days + 0.5
        if 0 <= x <= days:
            row.tasks.append(TaskMark(x, tsk.get("url"), tsk.get("label", ""), tsk.get("status", "nauja"),
                                      tsk.get("title", ""), tsk.get("time", "")))

    if occupancy_only:
        # A handyman needs when the apartment is EMPTY, not who stays or when cleanings are.
        by_row: dict[str, list[Stay]] = {}
        for st in stays:
            by_row.setdefault(st.listing_id, []).append(st)
        for lid, row in rows.items():
            row.markers = []
            for b in row.bars:   # no guest data, only when it is taken
                b.label = (f"Užimta iki {b.stay.check_out:%H:%M}" if b.width >= 2.2 else
                           f"iki {b.stay.check_out:%H:%M}" if b.width >= 0.9 else "")
            sts = sorted(by_row.get(lid, []), key=lambda s: s.check_in)
            edges = []
            prev_out = None
            for s in sts:
                edges.append((prev_out, s.check_in))
                prev_out = s.check_out if prev_out is None else max(prev_out, s.check_out)
            edges.append((prev_out, None))
            for a_, b_ in edges:
                lo = 0.0 if a_ is None else at(a_, start)
                hi = float(days) if b_ is None else at(b_, start)
                lo, hi = max(lo, 0.0), min(hi, float(days))
                if hi - lo < 0.2:
                    continue
                txt = "Laisva: " + (f"{a_:%m-%d %H:%M}" if a_ else "…") + " – " + (f"{b_:%m-%d %H:%M}" if b_ else "…")
                w_ = hi - lo
                short = ((f"Laisva nuo {a_:%H:%M}" if a_ and lo > 0 and w_ >= 2 else "Laisva") if w_ >= 0.8 else
                         "")
                row.free.append(FreeBar(lo, hi - lo, txt, short, f"{a_:%m-%d %H:%M}" if a_ else "",
                                        f"{b_:%m-%d %H:%M}" if b_ else "",
                                        (a_.date() if a_ else start).isoformat(),
                                        (b_.date() if b_ else start + timedelta(days=days)).isoformat()))

    for row in rows.values():
        if row.mine:
            for m in row.markers:
                if 0 <= m.day_index < days and m.status != "atsaukta":
                    cols[m.day_index].count += 1
    ordered = sorted(rows.values(), key=lambda r: (not r.mine, r.region, r.city, r.name))
    return cols, ordered
