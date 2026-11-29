"""Telegram dashboard: one message, edited in place, for a day's cleanings.

Pure functions only (no network): they turn jobs into (text, inline buttons).

Callback data (Telegram allows at most 64 bytes):
  d|YYMMDD|R|P        day view, region code R, page P
  o|RID|YYMMDD|R      open one job inside the dashboard
  j|ACTION|RID|YYMMDD|R  status button pressed inside the dashboard
  w|R                 week overview
The older "ACTION|RID" callbacks of alert cards are handled by the bot as before.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .format_lt import WEEKDAYS
from .store import Job

MAX_CALLBACK_BYTES = 64
PAGE_SIZE = 10

REGIONS = {"a": "Visi", "v": "Vilnius", "k": "Kaunas", "p": "Pajūris"}
COAST = {
    "palanga", "kunigiškės", "kunigiskes", "šventoji", "sventoji", "nida", "klaipėda", "klaipeda",
    "juodkrantė", "juodkrante", "neringa", "preila", "pervalka", "giruliai", "melnragė", "melnrage",
    "karklė", "karkle", "būtingė", "butinge", "monciškės", "monciskes", "smiltynė", "smiltyne",
}

STATUS_ICON = {"naujas": "⏳", "priimta": "👍", "vyksta": "🧽", "baigta": "✅", "problema": "⚠️", "atsaukta": "❌"}
PRIO_ICON = {"skubu": "🔴", "atvyksta_siandien": "🟠", "iprastas": "🟢"}
WEEKDAYS_SHORT = ["Pr", "An", "Tr", "Kt", "Pn", "Št", "Sk"]


# ---- helpers ------------------------------------------------------------

def region_of(city: str) -> str:
    c = (city or "").strip().lower()
    if c.startswith("vilni"):
        return "v"
    if c.startswith("kaun"):
        return "k"
    if c in COAST:
        return "p"
    return ""


def in_region(jobs: list[Job], region: str) -> list[Job]:
    if region not in REGIONS or region == "a":
        return jobs
    return [j for j in jobs if region_of(j.city) == region]


def ymd(d: date) -> str:
    return d.strftime("%y%m%d")


def parse_ymd(s: str) -> date:
    return datetime.strptime(s, "%y%m%d").date()


def short_name(name: str, limit: int = 24) -> str:
    """'Dovydaitis 94-0B (Rustenis)' -> 'Dovydaitis 94-0B'."""
    s = " ".join(re.sub(r"\s*\([^)]*\)", "", name).split()) or " ".join(name.split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "░" * width
    filled = round(width * done / total)
    return "▓" * filled + "░" * (width - filled)


def cb(*parts: str) -> str:
    data = "|".join(parts)
    if len(data.encode()) > MAX_CALLBACK_BYTES:
        raise ValueError(f"callback data too long: {data!r}")
    return data


def _day_label(day: date, today: date) -> str:
    rel = {0: "Šiandien", 1: "Rytoj", -1: "Vakar"}.get((day - today).days)
    base = f"{day:%m-%d}, {WEEKDAYS[day.weekday()]}"
    return f"{base} · {rel}" if rel else base


def _region_row(make_cb, region: str) -> list[dict]:
    return [{"text": ("• " if code == region else "") + label, "callback_data": make_cb(code)}
            for code, label in REGIONS.items()]


# ---- day view -------------------------------------------------------------

def day_view(jobs: list[Job], day: date, today: date, region: str = "a", page: int = 0,
             updated: datetime | None = None) -> tuple[str, list[list[dict]]]:
    """Dashboard for one day. `jobs` are that day's jobs (any region)."""
    region = region if region in REGIONS else "a"
    shown = in_region(jobs, region)
    n = len(shown)
    count = {s: sum(1 for j in shown if j.status == s) for s in STATUS_ICON}
    urgent = sum(1 for j in shown if j.priority == "skubu")
    same_day = sum(1 for j in shown if j.priority == "atvyksta_siandien")

    lines = ["🏠 <b>Žalia Kopa · Valymai</b>", f"📅 <b>{_day_label(day, today)}</b>"]
    if region != "a":
        lines.append(f"📍 {REGIONS[region]}")
    lines.append("")
    if n == 0:
        lines.append("Valymų nėra 🎉")
    else:
        lines.append(f"Iš viso: <b>{n}</b>")
        lines.append(f"<code>{progress_bar(count['baigta'], n)}</code> {count['baigta']}/{n} baigta")
        lines.append(f"✅ {count['baigta']} baigta · 🧽 {count['vyksta']} valoma · 👍 {count['priimta']} priimta")
        lines.append(f"⏳ {count['naujas']} laukia · ⚠️ {count['problema']} problema")
        lines.append(f"🔴 {urgent} skubu · 🟠 {same_day} atvyksta šiandien")
        pages = (n + PAGE_SIZE - 1) // PAGE_SIZE
        page = max(0, min(page, pages - 1))
        if pages > 1:
            lines.append(f"Puslapis {page + 1}/{pages}")
    if updated:
        lines.append("")
        lines.append(f"<i>Atnaujinta {updated:%H:%M}</i>")

    d = ymd(day)
    rows: list[list[dict]] = []
    if n:
        pages = (n + PAGE_SIZE - 1) // PAGE_SIZE
        page = max(0, min(page, pages - 1))
        for j in shown[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            label = (f"{PRIO_ICON.get(j.priority, '')}{STATUS_ICON[j.status]} "
                     f"{j.window_start:%H:%M} {short_name(j.listing_name)}")
            rows.append([{"text": label, "callback_data": cb("o", j.reservation_id, d, region)}])
        if pages > 1:
            nav = []
            if page > 0:
                nav.append({"text": "◀ Ankstesni", "callback_data": cb("d", d, region, str(page - 1))})
            if page < pages - 1:
                nav.append({"text": "Kiti ▶", "callback_data": cb("d", d, region, str(page + 1))})
            rows.append(nav)

    prev_d, next_d = day - timedelta(days=1), day + timedelta(days=1)
    rows.append([
        {"text": f"◀ {prev_d:%m-%d}", "callback_data": cb("d", ymd(prev_d), region, "0")},
        {"text": "Šiandien", "callback_data": cb("d", ymd(today), region, "0")},
        {"text": f"{next_d:%m-%d} ▶", "callback_data": cb("d", ymd(next_d), region, "0")},
    ])
    rows.append(_region_row(lambda code: cb("d", d, code, "0"), region))
    rows.append([
        {"text": "🗓 Savaitė", "callback_data": cb("w", region)},
        {"text": "🔄 Atnaujinti", "callback_data": cb("d", d, region, str(page))},
    ])
    return "\n".join(lines), rows


# ---- job view inside the dashboard -----------------------------------------

def job_buttons(job: Job, next_actions: list[str], button_text: dict[str, str],
                day: date, region: str) -> list[list[dict]]:
    d = ymd(day)
    rows = []
    if next_actions:
        rows.append([{"text": button_text[a], "callback_data": cb("j", a, job.reservation_id, d, region)}
                     for a in next_actions])
    rows.append([{"text": "◀ Atgal", "callback_data": cb("d", d, region, "0")}])
    return rows


# ---- week view -----------------------------------------------------------

def week_view(jobs: list[Job], today: date, region: str = "a", days: int = 7) -> tuple[str, list[list[dict]]]:
    region = region if region in REGIONS else "a"
    shown = in_region(jobs, region)
    lines = ["🏠 <b>Žalia Kopa · Valymai</b>", f"🗓 <b>Savaitė nuo {today:%m-%d}</b>"]
    if region != "a":
        lines.append(f"📍 {REGIONS[region]}")
    lines.append("")
    rows: list[list[dict]] = []
    for i in range(days):
        day = today + timedelta(days=i)
        dj = [j for j in shown if j.window_start.date() == day]
        done = sum(1 for j in dj if j.status == "baigta")
        prob = sum(1 for j in dj if j.status == "problema")
        hot = sum(1 for j in dj if j.priority in ("skubu", "atvyksta_siandien"))
        extra = (f" · 🟠 {hot}" if hot else "") + (f" · ⚠️ {prob}" if prob else "")
        name = f"{WEEKDAYS_SHORT[day.weekday()]} {day:%m-%d}"
        if dj:
            lines.append(f"<b>{name}</b>  {len(dj)} valym. · ✅ {done}/{len(dj)}{extra}")
        else:
            lines.append(f"<b>{name}</b>  —")
        rows.append([{"text": f"{name} · {len(dj)}", "callback_data": cb("d", ymd(day), region, "0")}])
    lines.append("")
    lines.append(f"Iš viso: <b>{len(shown)}</b>")
    # Two days per row keeps the keyboard compact.
    rows = [sum(rows[i:i + 2], []) for i in range(0, len(rows), 2)]
    rows.append(_region_row(lambda code: cb("w", code), region))
    rows.append([{"text": "🏠 Šiandien", "callback_data": cb("d", ymd(today), region, "0")}])
    return "\n".join(lines), rows
