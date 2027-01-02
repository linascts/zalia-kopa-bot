"""Owners' app (like Owners by Guesty): an owner logs in with a PIN and sees only their apartments.

* Apžvalga: what the apartments earned and what is left for the owner: month, year, years compared.
* Kalendorius: when the apartment is booked; the owner asks for their own stay there.
* Rezervacijos: the stays and the money of each (no guest names).
* Užduotys: tasks the team gave the owner (only those).

The admin side: owners and their terms (/admin/savininkai), the owners' own stays
(/admin/savininkai/rezervacijos), other expenses (/admin/islaidos) and the owners' Google Sheets
(/admin/savininkai/lenteles).
An administrator can open any owner's pages to see exactly what the owner sees.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from .. import cleanings as cl
from .. import owners as ow
from .. import sheets
from .. import tasks as tk
from ..units import by_region, short_name

OWNER = "savininkas"
APT_COOKIE = "zk_own_apt"
SIDE_COOKIE = "zk_side"   # an administrator who owns apartments: the side they used last (savininkas | admin)
MONTHS_NOM = ["Sausis", "Vasaris", "Kovas", "Balandis", "Gegužė", "Birželis", "Liepa", "Rugpjūtis", "Rugsėjis",
              "Spalis", "Lapkritis", "Gruodis"]
MONTHS_GEN = ["sausio", "vasario", "kovo", "balandžio", "gegužės", "birželio", "liepos", "rugpjūčio", "rugsėjo",
              "spalio", "lapkričio", "gruodžio"]
CH_W, CH_H, CH_TOP, CH_BOTTOM = 336, 160, 22, 20   # bar chart canvas (viewBox units)
MAX_OWN_NIGHTS = 60


def is_owner(c) -> bool:
    return c is not None and OWNER in tk.roles_of(c)


def owner_only(c) -> bool:
    """An owner who has no work role (they never see the cleaners' or handymen's screens)."""
    return c is not None and tk.roles_of(c) & {"valytoja", "meistras", "admin"} == set() and is_owner(c)


def parse_month(v: str | None, today: date) -> date:
    try:
        y, m = (int(x) for x in (v or "").split("-"))
        d = date(y, m, 1)
        if date(2015, 1, 1) <= d <= ow.add_months(today, 24):
            return d
    except ValueError:
        pass
    return today.replace(day=1)


def month_title(d: date) -> str:
    return f"{MONTHS_NOM[d.month - 1]} {d.year}"


def day_text(d: date) -> str:
    return f"{MONTHS_GEN[d.month - 1]} {d.day} d."


def bar_chart(values: list[float], labels: list[str], titles: list[str], *, muted: list[bool] | None = None,
              on: int | None = None, links: list[str] | None = None, ghost: list[float] | None = None) -> dict:
    """Geometry for a small bar chart: one series, optionally last year's values as outlined bars behind."""
    n = len(values)
    every = values + (ghost or [])
    hi = max([v for v in every if v > 0] + [0.0])
    lo = min([v for v in every if v < 0] + [0.0])
    span = (hi - lo) or 1.0
    plot_h = CH_H - CH_TOP - CH_BOTTOM
    zero = CH_TOP + plot_h * hi / span
    slot = CH_W / max(n, 1)
    w = max(min(slot * 0.56, 26), 6)

    def geo(v):
        h = abs(v) / span * plot_h
        if 0 < h < 2:
            h = 2
        return (zero - h if v >= 0 else zero), h
    bars = []
    for i, v in enumerate(values):
        y, h = geo(v)
        g = None
        if ghost is not None and abs(ghost[i]) > 0.5:
            gy, gh = geo(ghost[i])   # last year: a short line at its height (the bar's top), not a second bar
            top = gy if ghost[i] >= 0 else gy + gh
            g = {"x": round(i * slot + (slot - w) / 2 - 4, 1), "y": round(top - 1.5, 1), "w": round(w + 8, 1), "h": 3}
        bars.append({"x": round(i * slot + (slot - w) / 2, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1),
                     "cx": round(i * slot + slot / 2, 1), "label": labels[i], "title": titles[i], "neg": v < 0,
                     "muted": bool(muted and muted[i]), "on": on == i, "slot_x": round(i * slot, 1),
                     "slot_w": round(slot, 1), "href": links[i] if links else None, "ghost": g, "i": i,
                     "vx": round(min(max(i * slot + slot / 2, 26), CH_W - 26), 1),
                     "vy": round(y + h + 13 if v < 0 else max(min(y, g["y"] if g else y) - 7, 12), 1)})
    return {"bars": bars, "zero": round(zero, 1), "w": CH_W, "h": CH_H, "label_y": CH_H - 4}


def register(app: FastAPI, h: SimpleNamespace) -> None:
    S, ctx, render = h.S, h.ctx, h.render

    # ---- who is looking -------------------------------------------------------------------
    def me(request: Request):
        """The owner using the app themselves: an owner's own login, or an administrator who owns
        apartments too (most often: they look after their own flat), from the admin login."""
        c = h.cleaner_or_redirect(request)
        if is_owner(c):
            return c
        if h.is_admin(request):
            pid = h.admin_person(request)
            p = S.cleaner(pid) if pid else None
            if is_owner(p) and p["active"] and not p["deleted"]:
                return p
        return None

    def side(to: str, request: Request) -> RedirectResponse:
        r = RedirectResponse(to, status_code=303)
        r.set_cookie(SIDE_COOKIE, "savininkas" if to.startswith("/savininkas") else "admin",
                     max_age=365 * 24 * 3600, httponly=True, samesite="lax", secure=ctx.secure_cookies)
        return r

    @app.get("/perjungti/savininkas")
    def to_owner_side(request: Request):
        """Administration -> my own apartments, in one tap."""
        if not h.is_admin(request) or me(request) is None:
            raise HTTPException(404)
        return side("/savininkas", request)

    @app.get("/perjungti/valdymas")
    def to_admin_side(request: Request):
        """My own apartments -> administration."""
        if not h.is_admin(request):
            raise HTTPException(404)
        return side("/admin", request)

    def viewer(request: Request, kaip: int | None):
        """(owner row, preview) for an owner's own session, or an administrator previewing an owner."""
        c = me(request)
        if c is not None and (not kaip or kaip == c["id"] or not h.is_admin(request)):
            return c, False   # an owner's own session always shows their own data
        if kaip and h.is_admin(request):
            p = S.cleaner(kaip)
            if is_owner(p) and not p["deleted"]:
                return p, True
            raise HTTPException(404)
        return None, False

    def guard(request: Request, kaip: int | None):
        p, preview = viewer(request, kaip)
        if p is None:
            to = "/admin/savininkai" if h.is_admin(request) else "/prisijungti"
            raise HTTPException(303, headers={"Location": to})
        return p, preview

    def url_maker(preview: bool, pid: int):
        def u(path: str, **params) -> str:
            q = {k: v for k, v in params.items() if v not in (None, "")}
            if preview:
                q["kaip"] = pid
            return path + ("?" + urlencode(q) if q else "")
        return u

    def apartments(pid: int) -> list[dict]:
        out = []
        for lid in ow.owner_listings(S.db, pid):
            row = S.db.execute("SELECT city FROM listings WHERE listing_id=?", (lid,)).fetchone()
            out.append({"id": lid, "name": short_name(h.prop_name(lid)), "city": h.region(row[0] if row else "")})
        return sorted(out, key=lambda a: (by_region(a["city"]), a["name"]))

    def cities(aps: list[dict]) -> list[str]:
        """The owner's cities (regions, as the team knows them), when there is more than one."""
        cs = sorted({a["city"] for a in aps}, key=by_region)
        return cs if len(cs) > 1 else []

    def pick_apartment(request: Request, aps: list[dict], butas: str | None) -> tuple[str, bool]:
        """The choice: an apartment's ID, 'm:<city>' for all apartments in a city, or '' for all of
        them; and whether it changed (then it is remembered)."""
        ok = {a["id"] for a in aps} | {f"m:{c}" for c in cities(aps)}
        if butas is not None:
            return (butas if butas in ok else ""), True
        b = request.cookies.get(APT_COOKIE, "")
        return (b if b in ok else ""), False

    def chosen(aps: list[dict], butas: str) -> list[dict]:
        if butas.startswith("m:"):
            return [a for a in aps if a["city"] == butas[2:]]
        return [a for a in aps if not butas or a["id"] == butas]

    def units_for(aps: list[dict], butas: str) -> dict[str, set[str]]:
        return {a["id"]: S.expand({a["id"]}) for a in chosen(aps, butas)}

    def page(name: str, request: Request, p, preview: bool, tab: str, *, aps: list[dict], butas: str = "",
             remember: bool = False, **kw):
        resp = render(name, c=p, owner=p, preview=preview, otab=tab,
                      can_admin=not preview and h.is_admin(request), aps=aps, butas=butas,
                      can_work=not preview and not h.is_admin(request) and bool(tk.roles_of(p) & {"meistras", "valytoja"}),
                      apt=next((a for a in aps if a["id"] == butas), None), u=url_maker(preview, p["id"]),
                      cities=cities(aps), city=butas[2:] if butas.startswith("m:") else "",
                      n_sel=len(chosen(aps, butas)),
                      eur=ow.eur, eur0=ow.eur0, n0=lambda v: ow.eur0(v)[:-2], pct=ow.pct, month_title=month_title, plural=plural,
                      MONTHS_NOM=MONTHS_NOM, request_path=request.url.path, WD=tk.WD, day_text=day_text,
                      sheet_links=sheets.links(S.db, p["id"], any_access=preview or h.is_admin(request)),
                      task_n=sum(1 for x in tk.listing(S.db, assignee_id=p["id"], open_only=True)), **kw)
        if remember and not preview:
            resp.set_cookie(APT_COOKIE, butas, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
                            secure=ctx.secure_cookies)
        return resp

    # ---- Apžvalga -------------------------------------------------------------------------
    @app.get("/savininkas")
    def owner_home(request: Request, men: str = "", butas: str | None = None, kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas, remember = pick_apartment(request, aps, butas)
        units = units_for(aps, butas)
        ids = {lid for x in units.values() for lid in x}
        today = ctx.now().date()
        cur = today.replace(day=1)
        sel = parse_month(men, today)
        all_terms = ow.terms(S.db)
        start = ow.data_start(S.db, ids)

        def comparable(first: date) -> bool:
            """We have money from the start of that month (else a % would compare with nothing)."""
            return bool(start) and start <= first + timedelta(days=3)

        # Two views of the same stays. The statement (what the owner is paid, the administration
        # fee) puts a stay's money in its check-in month; the analytics (charts, prices, comparisons)
        # spread it over the nights, so a long stay never leaves a month at 0 €.
        # Sums of a year are the statement's too: they are what the owner's Google Sheet adds up to.
        def booked_in(first: date, units: dict = units) -> list:
            return ow.months(S.db, units, first, 12, all_terms, person_id=p["id"])

        statement = booked_in(date(sel.year, 1, 1))
        m = statement[sel.month - 1]
        year = ow.months(S.db, units, date(sel.year, 1, 1), 12, all_terms, by_check_in=False, person_id=p["id"])
        last_year = ow.months(S.db, units, date(sel.year - 1, 1, 1), 12, all_terms, by_check_in=False, person_id=p["id"])
        e, e_ly = year[sel.month - 1], last_year[sel.month - 1]
        statement_ly = booked_in(date(sel.year - 1, 1, 1))
        cmp_m = comparable(e_ly.first) and e_ly.has_data and e.has_data
        years = sorted(set(ow.years_with_data(S.db, ids)) | {today.year, sel.year})
        years = [y for y in years if y <= today.year + 1]

        # the year: so far (this year) or whole; and the same part of last year
        upto = [x for x in statement if x.first <= cur] if sel.year == today.year else statement
        ytd = ow.Summary(upto or statement[:1])
        ytd_ly = ow.Summary(statement_ly[:len(upto)] if sel.year == today.year else statement_ly)
        cmp_y = comparable(date(sel.year - 1, 1, 1)) and ytd_ly.has_data and ytd.has_data
        booked = ow.Summary([x for x in statement if x.first > cur]) if sel.year >= today.year else None

        # every year side by side
        per_year = []
        for y in years:
            ms = statement if y == sel.year else statement_ly if y == sel.year - 1 else booked_in(date(y, 1, 1))
            done = [x for x in ms if x.first <= cur]
            sm = ow.Summary(ms)
            per_year.append({"y": y, "net": sm.net, "gross": sm.gross, "occ": ow.Summary(done or ms[:1]).occupancy,
                             "nights": sm.nights, "part": y == today.year, "future": y > today.year,
                             "booked": sum(x.net for x in ms if x.first > cur), "full": comparable(date(y, 1, 1))})
        top = max([abs(r["net"]) for r in per_year] + [1.0])
        for r in per_year:
            r["w"] = round(abs(r["net"]) / top * 100, 1)
            r["wb"] = round(max(r["booked"], 0) / top * 100, 1)

        # the cities side by side (all apartments chosen, in more than one city): the same period as the year card
        by_city = []
        if not butas and cities(aps):
            for cname in cities(aps):
                cu = units_for(aps, f"m:{cname}")
                ms = booked_in(date(sel.year, 1, 1), cu)
                sm = ow.Summary([x for x in ms if x.first <= cur] if sel.year == today.year else ms)
                by_city.append({"city": cname, "key": f"m:{cname}", "n": len(cu), "net": sm.net, "occ": sm.occupancy,
                                "adr": sm.adr, "revpar": sm.revpar / max(len(cu), 1), "gross": sm.gross})
            top_c = max([abs(r["net"]) for r in by_city] + [1.0])
            for r in by_city:
                r["w"] = round(abs(r["net"]) / top_c * 100, 1)
        ahead = [x for x in booked_in(ow.next_month(cur))
                 if abs(x.net) >= 0.5 or x.nights]
        fees = sorted({all_terms.get(lid, ow.Terms()).fee_pct for lid in units}) or [ow.DEFAULT_FEE_PCT]
        fee_text = (f"{fees[0]:g} %" if len(fees) == 1 else "pagal butą")

        flow = [("Užsakymo pajamos", m.gross - m.extra, "in"),
                *([("Papildomos pajamos", m.extra, "in"), ("Visos pajamos", m.gross, "in")] if m.extra else []),
                ("Sumokėta platformai (Airbnb, Booking.com)", -m.channel_fees, "out"),
                (f"Valymas · {m.cleanings} {plural(m.cleanings, 'valymas', 'valymai', 'valymų')}", -m.cleaning, "out"),
                (f"Administravimas · {fee_text}", -m.admin_fee, "out"),
                ("Išlaidos", -m.expenses, "out")]
        scale = max(m.gross, abs(m.net), 1.0)
        flow_rows = [{"label": l, "v": v, "kind": k, "w": round(abs(v) / scale * 100, 1)} for l, v, k in flow
                     if k == "in" or abs(v) >= 0.005]

        u = url_maker(preview, p["id"])
        future = [x.first > cur for x in year]
        ly_ok = comparable(date(sel.year - 1, 1, 1)) and any(x.has_data for x in last_year)
        letters = [ow.MONTHS_SHORT[i][:1] for i in range(12)]
        net_chart = bar_chart([x.net for x in year], letters,
                              [f"{MONTHS_NOM[x.first.month - 1]} {x.first.year}: uždirbta per mėnesio naktis {ow.eur(x.net)}"
                               + (" (jau užsakyta)" if future[i] else "")
                               + (f"; {sel.year - 1} m.: {ow.eur(last_year[i].net)}" if ly_ok else "")
                               for i, x in enumerate(year)],
                              muted=future, on=sel.month - 1, ghost=[x.net for x in last_year] if ly_ok else None,
                              links=[u("/savininkas", men=x.first.strftime("%Y-%m")) for x in year])
        occ_chart = bar_chart([x.occupancy * 100 for x in year], letters,
                              [f"{MONTHS_NOM[x.first.month - 1]}: užimtumas {ow.pct(x.occupancy)}, {x.nights} nakv."
                               + (f"; {sel.year - 1} m.: {ow.pct(last_year[i].occupancy)}" if ly_ok else "")
                               for i, x in enumerate(year)], muted=future, on=sel.month - 1,
                              ghost=[x.occupancy * 100 for x in last_year] if ly_ok else None,
                              links=[u("/savininkas", men=x.first.strftime("%Y-%m")) for x in year])
        ch_total = sum(ytd.channels.values()) or 1.0
        channels = [{"name": k, "v": v, "share": v / ch_total, "w": round(v / ch_total * 100, 1)}
                    for k, v in sorted(ytd.channels.items(), key=lambda kv: -kv[1]) if v > 0.5]
        pay_total = sum(ytd.pays.values()) or 1.0
        pays = [{"name": ow.PAY_KINDS.get(k, k), "kind": k or "nezinoma", "v": v, "share": v / pay_total,
                 "w": round(v / pay_total * 100, 1)}
                for k, v in sorted(ytd.pays.items(), key=lambda kv: (kv[0] == "", -kv[1])) if v > 0.5]
        month_rows = [x for x in statement if x.first <= cur or x.has_data]
        month_rows_n = [x for x in year if x.first <= cur or x.has_data]
        best = max((x.net for x in month_rows), default=0) or 1.0
        return page("owner_home.html", request, p, preview, "apzvalga", aps=aps, butas=butas, remember=remember,
                    sel=sel, m=m, e=e, e_ly=e_ly, d_net=ow.change(e.net, e_ly.net) if cmp_m else None,
                    d_occ=(e.occupancy - e_ly.occupancy) if cmp_m else None, split=abs(e.net - m.net) >= 1,
                    year=year, last_year=last_year, ytd=ytd, ytd_ly=ytd_ly, booked=booked,
                    d_ytd=ow.change(ytd.net, ytd_ly.net) if cmp_y else None, cmp_y=cmp_y, flow=flow_rows,
                    net_chart=net_chart, occ_chart=occ_chart, ly_ok=ly_ok, channels=channels, pays=pays, ahead=ahead,
                    fee_text=fee_text, years=years, per_year=per_year, by_city=by_city, month_rows=month_rows, month_rows_n=month_rows_n, best=best,
                    expenses=ow.expenses(S.db, set(units), sel, ow.next_month(sel)), CATEGORIES=ow.CATEGORIES,
                    typed=ow.sheet_expenses(S.db, p["id"], units, sel, ow.next_month(sel)),
                    prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), today=today, cur=cur,
                    ytd_label=("Šie metai iki šiol" if sel.year == today.year else f"{sel.year} metai"),
                    synced=S.meta("owner_money_sync"))

    # ---- Kalendorius + the owner's own stays ----------------------------------------------
    def nights_map(lid: str, lo: date, hi: date, mine: list) -> dict[date, str]:
        """Night of each date -> 'guest' | 'own' (owner's confirmed stay) | 'pend' (asked for)."""
        ids = S.expand({lid})
        out: dict[date, str] = {}
        lo_dt = datetime.combine(lo, datetime.min.time(), tzinfo=h.TZ)
        hi_dt = datetime.combine(hi, datetime.min.time(), tzinfo=h.TZ)

        def mark(a: date, b: date, kind: str, strong: bool = False):
            d = max(a, lo)
            while d < min(b, hi):
                if strong or d not in out:
                    out[d] = kind
                d += timedelta(days=1)
        for st in S.stays_overlapping(lo_dt, hi_dt, listing_ids=ids):
            if st.status != "canceled":
                mark(st.check_in.date(), st.check_out.date(), "guest")
        marks = ",".join("?" * len(ids))
        for r in S.db.execute(f"SELECT check_in, check_out FROM owner_money WHERE listing_id IN ({marks}) "
                              "AND check_out > ? AND check_in < ?", (*ids, lo.isoformat(), hi.isoformat())):
            mark(date.fromisoformat(r[0]), date.fromisoformat(r[1]), "guest")
        for b in mine:
            mark(date.fromisoformat(b["start"]), date.fromisoformat(b["end"]),
                 "own" if b["status"] == "patvirtinta" else "pend", strong=True)
        return out

    def month_grid(first: date, nights: dict[date, str], today: date) -> dict:
        lead = first.weekday()
        days = (ow.next_month(first) - first).days
        cells = [None] * lead
        for i in range(days):
            d = first + timedelta(days=i)
            cells.append({"d": d, "l": nights.get(d - timedelta(days=1), ""), "r": nights.get(d, ""),
                          "past": d < today, "today": d == today})
        while len(cells) % 7:
            cells.append(None)
        booked = sum(1 for i in range(days) if nights.get(first + timedelta(days=i)) in ("guest", "own"))
        return {"first": first, "title": month_title(first), "weeks": [cells[i:i + 7] for i in range(0, len(cells), 7)],
                "occ": booked / days}

    @app.get("/savininkas/kalendorius")
    def owner_calendar(request: Request, butas: str | None = None, nuo: str = "", ok: str = "", klaida: str = "",
                       kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas, remember = pick_apartment(request, aps, butas)
        lid = (butas if butas and not butas.startswith("m:") else
               next((a["id"] for a in chosen(aps, butas)), "") if butas else (aps[0]["id"] if aps else ""))
        today = ctx.now().date()
        first = parse_month(nuo, today)
        if first < ow.add_months(today.replace(day=1), -12):
            first = today.replace(day=1)
        lo, hi = first, ow.add_months(first, 12)
        mine = ow.bookings(S.db, S.expand({lid}) if lid else set(), lo - timedelta(days=60), hi)
        nights = nights_map(lid, lo - timedelta(days=1), hi, mine) if lid else {}
        grids = [month_grid(ow.add_months(first, i), nights, today) for i in range(12)]
        busy = {d.isoformat(): k for d, k in nights.items() if d >= today}
        mine_all = [b for b in ow.bookings(S.db, S.expand({lid}) if lid else set(), today - timedelta(days=1),
                                           today + timedelta(days=800), active_only=False)
                    if b["status"] != "atsaukta"]
        return page("owner_calendar.html", request, p, preview, "kalendorius", aps=aps, butas=lid, remember=remember,
                    lid=lid, lid_name=h.prop_name(lid) if lid else "", grids=grids, busy=json.dumps(busy),
                    first=first, prev=ow.add_months(first, -1), next=ow.add_months(first, 1), today=today,
                    mine=mine_all, BOOKING_STATUS=ow.BOOKING_STATUS, ok=ok, klaida=klaida, max_nights=MAX_OWN_NIGHTS,
                    fdate=lambda s: day_text(date.fromisoformat(s)))

    def free(lid: str, a: date, b: date, except_id: int | None = None) -> bool:
        mine = [x for x in ow.bookings(S.db, S.expand({lid}), a - timedelta(days=1), b + timedelta(days=1))
                if x["id"] != except_id]
        nights = nights_map(lid, a, b, mine)
        return not any(nights.get(a + timedelta(days=i)) for i in range((b - a).days))

    @app.post("/savininkas/kalendorius")
    async def owner_book(request: Request):
        c = me(request)
        if not is_owner(c):
            raise HTTPException(404)
        form = await request.form()
        lid = str(form.get("butas") or "")
        if lid not in {a["id"] for a in apartments(c["id"])}:
            raise HTTPException(404)
        back = f"/savininkas/kalendorius?butas={lid}"
        try:
            a = date.fromisoformat(str(form.get("nuo") or ""))
            b = date.fromisoformat(str(form.get("iki") or ""))
        except ValueError:
            return RedirectResponse(back + "&klaida=datos", status_code=303)
        today = ctx.now().date()
        if a < today or b <= a or (b - a).days > MAX_OWN_NIGHTS:
            return RedirectResponse(back + "&klaida=datos", status_code=303)
        if not free(lid, a, b):
            return RedirectResponse(back + f"&klaida=uzimta&nuo={a:%Y-%m}", status_code=303)
        try:
            guests = int(str(form.get("svieciai") or "1"))
        except ValueError:
            guests = 1
        bid = ow.add_booking(S.db, lid, c["id"], a, b, guests, str(form.get("pastaba") or ""), ctx.now())
        S.log(None, c["id"], f"savininko rezervacija {bid}: {lid} {a}–{b}")
        h.notify_now(None, f"Savininko rezervacija: {c['name']}",
                     f"{h.prop_name(lid)}\n{a:%m-%d} – {b:%m-%d} ({(b - a).days} n.), laukia patvirtinimo",
                     "/admin/savininkai/rezervacijos", f"own-book-{bid}")
        return RedirectResponse(back + f"&ok=1&nuo={a:%Y-%m}", status_code=303)

    @app.post("/savininkas/kalendorius/{bid}/atsaukti")
    def owner_book_cancel(request: Request, bid: int):
        c = me(request)
        b = ow.booking(S.db, bid)
        if not is_owner(c) or not b or b["person_id"] != c["id"] or b["status"] not in ow.ACTIVE_BOOKING:
            raise HTTPException(404)
        ow.set_booking_status(S.db, bid, "atsaukta", ctx.now())
        problem = cancel_in_guesty(b, "OWNER")
        h.notify_now(None, f"Savininkas atšaukė rezervaciją: {c['name']}",
                     f"{h.prop_name(b['listing_id'])}\n{b['start'][5:]} – {b['end'][5:]}"
                     + (f"\nGuesty neatšaukta, atšaukite ten: {problem}" if problem else ""),
                     "/admin/savininkai/rezervacijos", f"own-book-{bid}")
        return RedirectResponse(f"/savininkas/kalendorius?butas={b['listing_id']}", status_code=303)

    # ---- Rezervacijos ---------------------------------------------------------------------
    @app.get("/savininkas/rezervacijos")
    def owner_stays(request: Request, men: str = "", butas: str | None = None, kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas, remember = pick_apartment(request, aps, butas)
        units = units_for(aps, butas)
        today = ctx.now().date()
        sel = parse_month(men, today)
        canon = {lid: c for c, ids in units.items() for lid in ids | {c}}
        all_terms = ow.terms(S.db)
        rows = []
        if canon:
            marks = ",".join("?" * len(canon))
            found = S.db.execute(f"""SELECT * FROM owner_money WHERE listing_id IN ({marks}) AND check_in >= ?
                                     AND check_in < ? ORDER BY check_in""",
                                 (*canon, sel.isoformat(), ow.next_month(sel).isoformat())).fetchall()
            charged = cl.charges(S.db, found, lambda r: ow.agreed_cleaning(r, all_terms.get(canon[r["listing_id"]], ow.Terms())))
            spent: dict[str, float] = defaultdict(float)
            for x in ow.sheet_expenses(S.db, p["id"], units, sel, ow.next_month(sel)):
                spent[x["row_id"]] += x["amount"]
            for r in found:
                f = ow.stay_figures(r, all_terms.get(canon[r["listing_id"]], ow.Terms()), charged[r["id"]].amount)
                ci, co = date.fromisoformat(r["check_in"]), date.fromisoformat(r["check_out"])
                mine = spent[f"g:{r['id']}"]     # typed beside this stay in the Google Sheet
                rows.append({**f, "net": f["net"] - mine, "spent": mine, "ci": ci, "co": co, "nights": max((co - ci).days, 1),
                             "channel": ow.channel_name(r["channel"]), "apt": h.prop_name(canon[r["listing_id"]]),
                             "future": ci > today, "now": ci <= today < co,
                             "pay": r["pay"] if "pay" in r.keys() else "", "clean": charged[r["id"]],
                             **stay_details(r)})
        tot = {k: sum(x[k] for x in rows) for k in ("gross", "extra", "income", "cleaning", "fee", "net", "nights")}
        return page("owner_stays.html", request, p, preview, "rezervacijos", aps=aps, butas=butas, remember=remember,
                    sel=sel, rows=rows, tot=tot, PAY_KINDS=ow.PAY_KINDS, prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), today=today)

    def stay_details(r) -> dict:
        """Invoice lines and payments stored with a stay (see guesty.money_details)."""
        try:
            d = json.loads(r["details"]) if "details" in r.keys() and r["details"] else {}
        except ValueError:
            d = {}
        items = [x for x in d.get("items", []) if isinstance(x, dict)]
        return {"lines": [x for x in items if not x.get("tax")], "taxes": [x for x in items if x.get("tax")],
                "payments": [x for x in d.get("payments", []) if isinstance(x, dict)]}

    @app.get("/savininkas/valymai")
    def owner_cleanings_moved(request: Request):
        return RedirectResponse("/savininkas/kalendorius", status_code=301)

    # ---- Užduotys -------------------------------------------------------------------------
    @app.get("/savininkas/uzduotys")
    def owner_tasks(request: Request, kaip: int | None = None):
        p, preview = guard(request, kaip)
        rows = tk.listing(S.db, assignee_id=p["id"], limit=60)
        return page("owner_tasks.html", request, p, preview, "uzduotys", aps=apartments(p["id"]),
                    open_=[x for x in rows if x.open], done=[x for x in rows if not x.open][:15], pname=h.prop_name)

    @app.get("/savininkas/uzduotys/{tid}")
    def owner_task(request: Request, tid: int, kaip: int | None = None):
        p, preview = guard(request, kaip)
        x = tk.get(S.db, tid)
        if not x or not x.has(p["id"]):
            raise HTTPException(404)
        if not preview:
            h.notifs.mark_read(S.db, p["id"], ctx.now(), url_prefix=f"/savininkas/uzduotys/{tid}")
        return page("owner_task.html", request, p, preview, "uzduotys", aps=apartments(p["id"]), x=x,
                    pname=h.prop_name(x.listing_id), photos=h.task_photos(tid))

    @app.post("/savininkas/uzduotys/{tid}/atlikta")
    async def owner_task_done(request: Request, tid: int):
        c = me(request)
        x = tk.get(S.db, tid)
        if not is_owner(c) or not x or not x.has(c["id"]) or not x.open:
            raise HTTPException(404)
        form = await request.form()
        now = ctx.now().isoformat(timespec="seconds")
        tk.update(S.db, tid, status="atlikta", done_at=now, done_note=str(form.get("note") or "").strip()[:1000],
                  started_at=x.started_at.isoformat(timespec="seconds") if x.started_at else now)
        await h.save_photos(f"task-{tid}", form.getlist("photo"), "after")
        h.notify_now(None, f"Savininkas atliko užduotį ({c['name']})", x.title, f"/admin/uzduotys/{tid}", f"task-{tid}")
        return RedirectResponse(f"/savininkas/uzduotys/{tid}", status_code=303)

    # ---- admin: the owners' own stays -----------------------------------------------------
    def cancel_in_guesty(b, by: str) -> str:
        """Cancel the booking's Guesty owner reservation, if one was made. Returns a problem or ''."""
        gid = b["guesty_id"] if "guesty_id" in b.keys() else ""
        if not gid or not ctx.guesty_writer:
            return ""
        try:
            ctx.guesty_writer.cancel_reservation(gid, by)
        except Exception as e:
            msg = str(e) or e.__class__.__name__
            ow.set_booking_guesty(S.db, b["id"], gid, f"Neatšaukta Guesty: {msg}")
            S.log(None, None, f"savininko rezervacija {b['id']}: Guesty atšaukimo klaida {msg}")
            return msg
        ow.set_booking_guesty(S.db, b["id"], gid, "")
        S.log(None, None, f"savininko rezervacija {b['id']}: atšaukta Guesty {gid}")
        ctx.sync_now()
        return ""

    @app.get("/admin/savininkai/rezervacijos")
    def admin_owner_bookings(request: Request, klaida: int | None = None):
        h.admin_guard(request)
        today = ctx.now().date()
        rows = ow.bookings(S.db, None, today - timedelta(days=1), today + timedelta(days=800), active_only=False)
        people = {r["person_id"]: (S.cleaner(r["person_id"]) or {"name": "?"})["name"] for r in rows}
        return render("admin_owner_bookings.html", page="owners", rows=rows, people=people, pname=h.prop_name,
                      BOOKING_STATUS=ow.BOOKING_STATUS, today=today, klaida=klaida,
                      to_guesty=ctx.guesty_writer is not None)

    @app.post("/admin/savininkai/rezervacijos/{bid}")
    async def admin_owner_booking_decide(request: Request, bid: int):
        h.admin_guard(request)
        b = ow.booking(S.db, bid)
        if not b:
            raise HTTPException(404)
        form = await request.form()
        what = str(form.get("veiksmas") or "")
        note = str(form.get("pastaba") or "")
        status = {"patvirtinti": "patvirtinta", "be_guesty": "patvirtinta", "atmesti": "atmesta"}.get(what)
        if not status or b["status"] not in ow.ACTIVE_BOOKING:
            raise HTTPException(400)
        if status == "patvirtinta" and b["status"] != "patvirtinta":
            writer = ctx.guesty_writer
            if writer and what == "patvirtinti":
                try:
                    gid = await run_in_threadpool(writer.create_owner_reservation, b["listing_id"], b["start"],
                                                  b["end"], int(b["guests"]), b["note"])
                except Exception as e:   # leave it waiting; the admin sees why and can retry
                    S.log(None, None, f"savininko rezervacija {bid}: Guesty klaida {e}")
                    ow.set_booking_guesty(S.db, bid, "", str(e) or e.__class__.__name__)
                    return RedirectResponse(f"/admin/savininkai/rezervacijos?klaida={bid}", status_code=303)
                ow.set_booking_guesty(S.db, bid, gid, "")
                S.log(None, None, f"savininko rezervacija {bid}: sukurta Guesty {gid}")
                ctx.sync_now()
        problem = ""
        if status == "atmesta":
            problem = await run_in_threadpool(cancel_in_guesty, b, "HOST")
        ow.set_booking_status(S.db, bid, status, ctx.now(), note)
        a = date.fromisoformat(b["start"])
        title = "Jūsų rezervacija patvirtinta" if status == "patvirtinta" else "Rezervacija nepatvirtinta"
        h.notify_now(b["person_id"], title, f"{h.prop_name(b['listing_id'])}\n{b['start'][5:]} – {b['end'][5:]}"
                     + (f"\n{note.strip()}" if note.strip() else ""),
                     f"/savininkas/kalendorius?butas={b['listing_id']}&nuo={a:%Y-%m}", f"own-book-{bid}")
        return RedirectResponse("/admin/savininkai/rezervacijos" + (f"?klaida={bid}" if problem else ""),
                                status_code=303)

    # ---- admin: owners and terms ----------------------------------------------------------
    @app.get("/admin/savininkai")
    def admin_owners(request: Request, issaugota: str = ""):
        h.admin_guard(request)
        today = ctx.now().date()
        cur = today.replace(day=1)
        people = [x for x in S.cleaners(include_inactive=True) if is_owner(x)]
        all_terms = ow.terms(S.db)
        rows = []
        for o in people:
            aps = apartments(o["id"])
            units = {a["id"]: S.expand({a["id"]}) for a in aps}
            m = ow.months(S.db, units, cur, 1, all_terms, person_id=o["id"])[0]
            rows.append({"o": o, "aps": aps, "m": m, "pin": ctx.decrypt_pin(o["pin_enc"])})
        owned = ow.owners_of(S.db)
        free = [l for l in S.listings() if l["listing_id"] not in owned]
        pending = S.db.execute("SELECT COUNT(*) FROM owner_bookings WHERE status='laukia'").fetchone()[0]
        return render("admin_owners.html", page="owners", rows=rows, free=free, today=today, cur=cur, saved=issaugota,
                      pending=pending,
                      eur=ow.eur, eur0=ow.eur0, pct=ow.pct, month_title=month_title,
                      synced=S.meta("owner_money_sync"), sync_error=S.meta("owner_money_error"),
                      pay_counts=[(ow.PAY_KINDS.get(k, k), n) for k, n in S.db.execute(
                          "SELECT pay, COUNT(*) FROM owner_money WHERE check_in >= ? GROUP BY pay ORDER BY COUNT(*) DESC",
                          ((today - timedelta(days=365)).isoformat(),))])

    @app.post("/admin/savininkai")
    def admin_owner_add(request: Request, name: str = Form(...)):
        """A new owner: a person with only the owner role and their own PIN."""
        h.admin_guard(request)
        name = name.strip()[:60]
        if not name:
            return RedirectResponse("/admin/savininkai", status_code=303)
        pin = h.unique_pin()
        pid = S.add_cleaner(name, ctx.pin_hash(pin), "", ctx.encrypt_pin(pin))
        S.db.execute("UPDATE cleaners SET roles=?, see_team=0 WHERE id=?", (OWNER, pid))
        S.db.commit()
        return RedirectResponse(f"/admin/savininkai/{pid}?issaugota=naujas", status_code=303)

    # ---- admin: the owners' Google Sheets (before /{pid}, which would catch the address) -------
    @app.get("/admin/savininkai/lenteles")
    def admin_sheets(request: Request, ok: str = "", klaida: str = ""):
        h.admin_guard(request)
        script = (Path(__file__).parent / "apps_script.gs").read_text().replace("__KEY__", sheets.secret(S))
        access = {r["person_id"]: r["access"] for r in S.db.execute("SELECT * FROM sheet_folders")}
        people = [{"o": o, "n": len(ow.owner_listings(S.db, o["id"])), "access": access.get(o["id"], ""),
                   "links": sheets.links(S.db, o["id"], any_access=True)}
                  for o in S.cleaners(include_inactive=True) if is_owner(o)]
        root = S.meta("sheets_root")
        return render("admin_sheets.html", page="owners", url=sheets.script_url(S), script=script, people=people,
                      ACCESS=sheets.ACCESS, synced=S.meta("sheets_sync"), error=S.meta("sheets_error"), notes_error=S.meta("payment_notes_error"),
                      old_script=S.meta("sheets_old_script"), ok=ok,
                      klaida=klaida, root=f"https://drive.google.com/drive/folders/{root}" if root else "")

    @app.post("/admin/savininkai/lenteles")
    def admin_sheets_connect(request: Request, url: str = Form("")):
        """Connect the script (checked with a ping first)."""
        h.admin_guard(request)
        back = "/admin/savininkai/lenteles"
        url = url.strip()
        if not sheets.URL_RE.fullmatch(url):   # nothing else is ever called
            return RedirectResponse(back + "?klaida=adresas", status_code=303)
        try:
            version = ctx.sheets_script(url, sheets.secret(S))("ping").get("version")
        except sheets.SheetsError as e:
            return RedirectResponse(back + "?" + urlencode({"klaida": str(e)}), status_code=303)
        if version != sheets.SCRIPT_VERSION:
            return RedirectResponse(back + "?klaida=versija", status_code=303)
        S.set_meta("sheets_url", url)
        S.set_meta("sheets_old_script", "")
        S.set_meta("sheets_error", "")
        S.log(None, None, "savininkų Google lentelės prijungtos")
        ctx.sheets_now()
        return RedirectResponse(back + "?ok=prijungta", status_code=303)

    @app.post("/admin/savininkai/lenteles/atnaujinti")
    def admin_sheets_now(request: Request):
        h.admin_guard(request)
        ctx.sheets_now()
        return RedirectResponse("/admin/savininkai/lenteles?ok=pildoma", status_code=303)

    @app.post("/admin/savininkai/lenteles/atjungti")
    def admin_sheets_disconnect(request: Request):
        """Stop filling. The files stay in Google Drive as they are; a new key makes the old script useless."""
        h.admin_guard(request)
        S.set_meta("sheets_url", "")
        S.set_meta("sheets_secret", "")
        S.set_meta("sheets_error", "")
        S.log(None, None, "savininkų Google lentelės atjungtos")
        return RedirectResponse("/admin/savininkai/lenteles", status_code=303)

    @app.post("/admin/savininkai/lenteles/prieiga/{pid}")
    def admin_sheets_access(request: Request, pid: int, access: str = Form("")):
        h.admin_guard(request)
        if not is_owner(S.cleaner(pid)) or access not in sheets.ACCESS:
            raise HTTPException(404)
        sheets.set_access(S.db, pid, access)
        S.log(None, None, f"savininko {pid} lentelių prieiga: {access or 'nerodoma'}")
        ctx.sheets_now()
        return RedirectResponse("/admin/savininkai/lenteles?ok=prieiga", status_code=303)

    @app.get("/admin/savininkai/{pid}")
    def admin_owner(request: Request, pid: int, issaugota: str = ""):
        h.admin_guard(request)
        o = S.cleaner(pid)
        if not is_owner(o) or o["deleted"]:
            raise HTTPException(404)
        mine = set(ow.owner_listings(S.db, pid))
        owned = ow.owners_of(S.db)
        all_terms = ow.terms(S.db)
        props = [{"id": l["listing_id"], "name": l["listing_name"], "city": l["city"], "on": l["listing_id"] in mine,
                  "others": [S.cleaner(i)["name"] for i in owned.get(l["listing_id"], []) if i != pid and S.cleaner(i)],
                  "t": all_terms.get(l["listing_id"], ow.Terms())} for l in S.listings()]
        return render("admin_owner.html", page="owners", o=o, props=props, saved=issaugota,
                      pin=ctx.decrypt_pin(o["pin_enc"]))

    @app.post("/admin/savininkai/{pid}")
    async def admin_owner_save(request: Request, pid: int):
        h.admin_guard(request)
        o = S.cleaner(pid)
        if not is_owner(o):
            raise HTTPException(404)
        form = await request.form()
        known = {l["listing_id"] for l in S.listings()}
        chosen = [l for l in form.getlist("butai") if l in known]
        ow.set_owner_listings(S.db, pid, chosen)
        for lid in chosen:
            fee = num(form.get(f"fee-{lid}"))
            price = num(form.get(f"valymas-{lid}"))
            ow.set_terms(S.db, lid, min(max(fee if fee is not None else ow.DEFAULT_FEE_PCT, 0.0), 100.0),
                         price if price is not None and price >= 0 else None)
        S.log(None, None, f"savininko {pid} butai ir sąlygos pakeisti")
        return RedirectResponse(f"/admin/savininkai/{pid}?issaugota=1", status_code=303)

    # ---- admin: other expenses ------------------------------------------------------------
    @app.get("/admin/islaidos")
    def admin_expenses(request: Request, men: str = "", butas: str = "", issaugota: str = ""):
        h.admin_guard(request)
        today = ctx.now().date()
        sel = parse_month(men, today)
        props = list(S.listings())
        ids = {butas} if butas else {l["listing_id"] for l in props}
        rows = ow.expenses(S.db, ids, sel, ow.next_month(sel))
        names = {l["listing_id"]: l["listing_name"] for l in props}
        return render("admin_expenses.html", page="owners", sel=sel, butas=butas, props=props, rows=rows, names=names,
                      total=sum(r["amount"] for r in rows), CATEGORIES=ow.CATEGORIES, today=today, saved=issaugota,
                      prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), eur=ow.eur, month_title=month_title,
                      owned=set(ow.owners_of(S.db)))

    @app.post("/admin/islaidos")
    async def admin_expense_add(request: Request):
        h.admin_guard(request)
        form = await request.form()
        lid = str(form.get("butas") or "")
        amount = num(form.get("suma"))
        try:
            day = date.fromisoformat(str(form.get("diena") or ""))
        except ValueError:
            day = ctx.now().date()
        if lid not in {l["listing_id"] for l in S.listings()} or amount is None or amount == 0:
            return RedirectResponse(f"/admin/islaidos?men={day:%Y-%m}&issaugota=klaida", status_code=303)
        ow.add_expense(S.db, lid, day, str(form.get("kategorija") or "kita"), str(form.get("aprasas") or ""), amount,
                       h.admin_person(request), ctx.now())
        back = str(form.get("atgal") or "")
        if back.startswith("/admin/"):
            return RedirectResponse(back, status_code=303)
        return RedirectResponse(f"/admin/islaidos?men={day:%Y-%m}&issaugota=1", status_code=303)

    @app.post("/admin/islaidos/{eid}/istrinti")
    def admin_expense_delete(request: Request, eid: int):
        h.admin_guard(request)
        r = S.db.execute("SELECT day FROM owner_expenses WHERE id=?", (eid,)).fetchone()
        ow.delete_expense(S.db, eid)
        return RedirectResponse(f"/admin/islaidos?men={(r['day'][:7] if r else '')}", status_code=303)


def plural(n: int, one: str, few: str, many: str) -> str:
    """Lithuanian plural: 1 valymas, 2 valymai, 10 valymų, 21 valymas."""
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 9 and not 12 <= n % 100 <= 19:
        return few
    return many


def num(v) -> float | None:
    try:
        s = str(v or "").replace(",", ".").replace(" ", "").replace("€", "").strip()
        return round(float(s), 2) if s else None
    except ValueError:
        return None
