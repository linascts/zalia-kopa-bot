"""Owners' app (like Owners by Guesty): an owner logs in with a PIN and sees only their apartments.

* Apžvalga: what the apartment earned and what is left for the owner, month by month.
* Rezervacijos: the stays and the money of each (no guest names).
* Valymai: cleanings, read-only.
* Užduotys: tasks the team gave the owner (only those).

The admin side: owners and their terms (/admin/savininkai) and other expenses (/admin/islaidos).
An administrator can open any owner's pages to see exactly what the owner sees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import owners as ow
from .. import tasks as tk

OWNER = "savininkas"
MONTHS_NOM = ["Sausis", "Vasaris", "Kovas", "Balandis", "Gegužė", "Birželis", "Liepa", "Rugpjūtis", "Rugsėjis",
              "Spalis", "Lapkritis", "Gruodis"]
CH_W, CH_H, CH_TOP, CH_BOTTOM = 336, 150, 18, 20   # bar chart canvas (viewBox units)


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


def bar_chart(values: list[float], labels: list[str], titles: list[str], *, muted: list[bool] | None = None,
              on: int | None = None, links: list[str] | None = None) -> dict:
    """Geometry for a small single-series bar chart (zero line, negative bars go below it)."""
    n = len(values)
    hi = max([v for v in values if v > 0] + [0.0])
    lo = min([v for v in values if v < 0] + [0.0])
    span = (hi - lo) or 1.0
    plot_h = CH_H - CH_TOP - CH_BOTTOM
    zero = CH_TOP + plot_h * hi / span
    slot = CH_W / max(n, 1)
    w = max(min(slot * 0.62, 28), 6)
    bars = []
    for i, v in enumerate(values):
        h = abs(v) / span * plot_h
        if 0 < h < 2:
            h = 2
        y = zero - h if v >= 0 else zero
        bars.append({"x": round(i * slot + (slot - w) / 2, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1),
                     "cx": round(i * slot + slot / 2, 1), "label": labels[i], "title": titles[i], "neg": v < 0,
                     "muted": bool(muted and muted[i]), "on": on == i, "slot_x": round(i * slot, 1),
                     "slot_w": round(slot, 1), "href": links[i] if links else None})
    peak = max(range(n), key=lambda i: values[i]) if n and hi > 0 else None
    return {"bars": bars, "zero": round(zero, 1), "w": CH_W, "h": CH_H, "peak": peak, "label_y": CH_H - 4,
            "has_neg": lo < 0}


def register(app: FastAPI, h: SimpleNamespace) -> None:
    S, ctx, render = h.S, h.ctx, h.render

    # ---- who is looking -------------------------------------------------------------------
    def viewer(request: Request, kaip: int | None):
        """(owner row, preview) for an owner's own session, or an administrator previewing an owner."""
        c = h.cleaner_or_redirect(request)
        if is_owner(c):
            return c, False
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
        names = {}
        for lid in ow.owner_listings(S.db, pid):
            names[lid] = h.prop_name(lid)
        return [{"id": lid, "name": n} for lid, n in sorted(names.items(), key=lambda x: x[1])]

    def units_for(aps: list[dict], butas: str) -> dict[str, set[str]]:
        chosen = [a["id"] for a in aps if not butas or a["id"] == butas]
        return {lid: S.expand({lid}) for lid in chosen}

    def page(name: str, request: Request, p, preview: bool, tab: str, **kw):
        aps = kw.pop("aps", None) or apartments(p["id"])
        return render(name, c=p, owner=p, preview=preview, otab=tab, aps=aps, u=url_maker(preview, p["id"]),
                      eur=ow.eur, eur0=ow.eur0, n0=lambda v: ow.eur0(v)[:-2], pct=ow.pct, month_title=month_title,
                      MONTHS_NOM=MONTHS_NOM, request_path=request.url.path, WD=tk.WD,
                      task_n=sum(1 for x in tk.listing(S.db, assignee_id=p["id"], open_only=True)), **kw)

    # ---- Apžvalga -------------------------------------------------------------------------
    @app.get("/savininkas")
    def owner_home(request: Request, men: str = "", butas: str = "", kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas = butas if any(a["id"] == butas for a in aps) else ""
        units = units_for(aps, butas)
        today = ctx.now().date()
        sel = parse_month(men, today)
        all_terms = ow.terms(S.db)
        year = ow.months(S.db, units, date(sel.year, 1, 1), 12, all_terms)
        last_year = ow.months(S.db, units, date(sel.year - 1, 1, 1), 12, all_terms)
        m = year[sel.month - 1]
        m_ly = last_year[sel.month - 1]
        cur = today.replace(day=1)
        upto = [x for x in year if x.first <= cur] if sel.year == today.year else year
        ytd = ow.Summary(upto or year[:1])
        ytd_ly = ow.Summary(last_year[:len(upto)] if sel.year == today.year else last_year)
        ahead = ow.months(S.db, units, ow.next_month(cur), 3, all_terms)
        fees = sorted({all_terms.get(lid, ow.Terms()).fee_pct for lid in units}) or [ow.DEFAULT_FEE_PCT]
        fee_text = (f"{fees[0]:g} %" if len(fees) == 1 else "pagal butą")

        # where the month's money goes (gross at the top, what is left at the bottom)
        flow = [("Svečiai sumokėjo", m.gross, "in"),
                ("Kanalų komisiniai (Airbnb, Booking.com)", -m.channel_fees, "out"),
                (f"Valymas ({m.cleanings} {plural(m.cleanings, 'valymas', 'valymai', 'valymų')})", -m.cleaning, "out"),
                (f"Administravimas ({fee_text})", -m.admin_fee, "out"),
                ("Kitos išlaidos", -m.expenses, "out")]
        scale = max(m.gross, abs(m.net), 1.0)
        flow_rows = [{"label": l, "v": v, "kind": k, "w": round(abs(v) / scale * 100, 1)} for l, v, k in flow
                     if k == "in" or abs(v) >= 0.005]

        future = [x.first > cur for x in year]
        net_chart = bar_chart([x.net for x in year], [ow.MONTHS_SHORT[i][:1] for i in range(12)],
                              [f"{MONTHS_NOM[x.first.month - 1]}: jums lieka {ow.eur(x.net)}"
                               + (" (jau užsakyta)" if future[i] else "") for i, x in enumerate(year)],
                              muted=future, on=sel.month - 1,
                              links=[url_maker(preview, p["id"])("/savininkas", men=x.first.strftime("%Y-%m"), butas=butas)
                                     for x in year])
        occ_chart = bar_chart([x.occupancy * 100 for x in year], [ow.MONTHS_SHORT[i][:1] for i in range(12)],
                              [f"{MONTHS_NOM[x.first.month - 1]}: užimtumas {ow.pct(x.occupancy)}, {x.nights} nakv."
                               for x in year], muted=future, on=sel.month - 1)
        ch_total = sum(ytd.channels.values()) or 1.0
        channels = [{"name": k, "v": v, "share": v / ch_total, "w": round(v / ch_total * 100, 1)}
                    for k, v in sorted(ytd.channels.items(), key=lambda kv: -kv[1]) if v > 0.5]
        return page("owner_home.html", request, p, preview, "apzvalga", aps=aps, butas=butas, sel=sel, m=m, m_ly=m_ly,
                    d_net=ow.change(m.net, m_ly.net), d_occ=(m.occupancy - m_ly.occupancy) if m_ly.nights else None,
                    year=year, ytd=ytd, ytd_ly=ytd_ly, d_ytd=ow.change(ytd.net, ytd_ly.net), flow=flow_rows,
                    net_chart=net_chart, occ_chart=occ_chart, channels=channels, ahead=ahead, fee_text=fee_text,
                    expenses=ow.expenses(S.db, set(units), sel, ow.next_month(sel)), CATEGORIES=ow.CATEGORIES,
                    prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), today=today, cur=cur,
                    ytd_label=("Šie metai iki šiol" if sel.year == today.year else f"{sel.year} m."),
                    synced=S.meta("owner_money_sync"))

    # ---- Rezervacijos ---------------------------------------------------------------------
    @app.get("/savininkas/rezervacijos")
    def owner_stays(request: Request, men: str = "", butas: str = "", kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas = butas if any(a["id"] == butas for a in aps) else ""
        units = units_for(aps, butas)
        today = ctx.now().date()
        sel = parse_month(men, today)
        canon = {lid: c for c, ids in units.items() for lid in ids | {c}}
        all_terms = ow.terms(S.db)
        rows = []
        if canon:
            marks = ",".join("?" * len(canon))
            for r in S.db.execute(f"""SELECT * FROM owner_money WHERE listing_id IN ({marks}) AND check_out >= ?
                                       AND check_out < ? ORDER BY check_in""",
                                  (*canon, sel.isoformat(), ow.next_month(sel).isoformat())):
                t = all_terms.get(canon[r["listing_id"]], ow.Terms())
                income = r["payout"] - r["taxes"]
                cleaning = t.cleaning_price if t.cleaning_price is not None else r["cleaning_fee"]
                fee = max(t.fee_pct / 100 * (income - cleaning), 0.0)
                ci, co = date.fromisoformat(r["check_in"]), date.fromisoformat(r["check_out"])
                rows.append({"ci": ci, "co": co, "nights": max((co - ci).days, 1), "channel": ow.channel_name(r["channel"]),
                             "apt": h.prop_name(canon[r["listing_id"]]), "gross": income + r["channel_fee"],
                             "income": income, "cleaning": cleaning, "fee": fee, "net": income - cleaning - fee,
                             "future": co > today})
        tot = {k: sum(x[k] for x in rows) for k in ("gross", "income", "cleaning", "fee", "net", "nights")}
        return page("owner_stays.html", request, p, preview, "rezervacijos", aps=aps, butas=butas, sel=sel, rows=rows,
                    tot=tot, prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), today=today)

    # ---- Valymai (read-only) --------------------------------------------------------------
    @app.get("/savininkas/valymai")
    def owner_cleanings(request: Request, men: str = "", butas: str = "", kaip: int | None = None):
        p, preview = guard(request, kaip)
        aps = apartments(p["id"])
        butas = butas if any(a["id"] == butas for a in aps) else ""
        units = units_for(aps, butas)
        today = ctx.now().date()
        sel = parse_month(men, today)
        ids = {lid for c, x in units.items() for lid in x | {c}}
        canon = {lid: c for c, x in units.items() for lid in x | {c}}
        lo = datetime.combine(sel, datetime.min.time(), tzinfo=h.TZ)
        hi = datetime.combine(ow.next_month(sel), datetime.min.time(), tzinfo=h.TZ)
        items, seen = [], set()
        for j in S.jobs_between(lo, hi, include_cancelled=True):
            if j.listing_id not in ids:
                continue
            seen.add(j.reservation_id)
            if j.status == "atsaukta":
                continue
            row = S.db.execute("SELECT started_at, finished_at FROM jobs WHERE reservation_id=?", (j.reservation_id,)).fetchone()
            fin = datetime.fromisoformat(row["finished_at"]) if row and row["finished_at"] else None
            items.append({"day": j.window_start, "apt": h.prop_name(canon.get(j.listing_id, j.listing_id)),
                          "status": j.status, "done": fin, "window": (j.window_start, j.window_end),
                          "label": CLEAN_STATUS.get(j.status, "Suplanuota")})
        # further ahead than the cleaning jobs: every check-out is a planned cleaning
        for st in S.stays_overlapping(lo, hi + timedelta(days=1), listing_ids=ids):
            if st.status == "canceled" or st.id in seen or not (lo <= st.check_out < hi):
                continue
            items.append({"day": st.check_out, "apt": h.prop_name(canon.get(st.listing_id, st.listing_id)),
                          "status": "planas", "done": None, "window": None, "label": "Suplanuota"})
        items.sort(key=lambda x: x["day"])
        done = sum(1 for x in items if x["status"] == "baigta")
        return page("owner_cleanings.html", request, p, preview, "valymai", aps=aps, butas=butas, sel=sel, items=items,
                    done=done, prev=ow.add_months(sel, -1), next=ow.add_months(sel, 1), today=today)

    # ---- Užduotys -------------------------------------------------------------------------
    @app.get("/savininkas/uzduotys")
    def owner_tasks(request: Request, kaip: int | None = None):
        p, preview = guard(request, kaip)
        rows = tk.listing(S.db, assignee_id=p["id"], limit=60)
        return page("owner_tasks.html", request, p, preview, "uzduotys",
                    open_=[x for x in rows if x.open], done=[x for x in rows if not x.open][:15], pname=h.prop_name)

    @app.get("/savininkas/uzduotys/{tid}")
    def owner_task(request: Request, tid: int, kaip: int | None = None):
        p, preview = guard(request, kaip)
        x = tk.get(S.db, tid)
        if not x or x.assignee_id != p["id"]:
            raise HTTPException(404)
        if not preview:
            h.notifs.mark_read(S.db, p["id"], ctx.now(), url_prefix=f"/savininkas/uzduotys/{tid}")
        return page("owner_task.html", request, p, preview, "uzduotys", x=x, pname=h.prop_name(x.listing_id),
                    photos=h.task_photos(tid))

    @app.post("/savininkas/uzduotys/{tid}/atlikta")
    async def owner_task_done(request: Request, tid: int):
        c = h.cleaner_or_redirect(request)
        x = tk.get(S.db, tid)
        if not is_owner(c) or not x or x.assignee_id != c["id"] or not x.open:
            raise HTTPException(404)
        form = await request.form()
        now = ctx.now().isoformat(timespec="seconds")
        tk.update(S.db, tid, status="atlikta", done_at=now, done_note=str(form.get("note") or "").strip()[:1000],
                  started_at=x.started_at.isoformat(timespec="seconds") if x.started_at else now)
        await h.save_photos(f"task-{tid}", form.getlist("photo"), "after")
        h.notify_now(None, f"Savininkas atliko užduotį ({c['name']})", x.title, f"/admin/uzduotys/{tid}", f"task-{tid}")
        return RedirectResponse(f"/savininkas/uzduotys/{tid}", status_code=303)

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
            m = ow.months(S.db, units, cur, 1, all_terms)[0]
            rows.append({"o": o, "aps": aps, "m": m, "pin": ctx.decrypt_pin(o["pin_enc"])})
        owned = ow.owners_of(S.db)
        free = [l for l in S.listings() if l["listing_id"] not in owned]
        return render("admin_owners.html", page="owners", rows=rows, free=free, today=today, cur=cur, saved=issaugota,
                      eur=ow.eur, eur0=ow.eur0, pct=ow.pct, month_title=month_title,
                      synced=S.meta("owner_money_sync"), sync_error=S.meta("owner_money_error"))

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


CLEAN_STATUS = {"naujas": "Suplanuota", "priimta": "Suplanuota", "vyksta": "Valoma dabar", "baigta": "Išvalyta",
                "problema": "Išvalyta, pranešta apie problemą"}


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
