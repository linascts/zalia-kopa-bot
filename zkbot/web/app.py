"""Web app: cleaner screens (phone) and admin dashboard (computer).

Cleaners log in once with a 4-digit PIN and stay logged in for a year.
Opening a job counts as "I saw it" and stops the reminders.
"""

from __future__ import annotations

import base64
import json
import re
import hashlib
from dataclasses import replace
import hmac
import os
import secrets
import time
from collections import defaultdict
from contextvars import ContextVar
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from ..format_lt import WEEKDAYS
from .. import inventory as inv
from . import icons
from . import owner_views
from types import SimpleNamespace
from .. import report
from .. import cleanings
from .. import sheets
from .. import timeoff
from .. import guide as guides
from .. import chat
from .. import tasks as tk
from .. import notifs
from .. import events
from .. import overrides
from ..notify import is_quiet
from ..notify import TZ, message


def test_message() -> dict:
    """A test notification in the real format, so cleaners see what a cleaning alert looks like."""
    now = datetime.now(TZ)
    sample = Job("test", "", "Pavyzdys (bandymas)", "", now, now, None, None, "iprastas")
    p = message(None, "Bandomasis pranešimas ✓", sample, url="/", tag=f"test-{now:%H%M%S}")
    return {"title": p.title, "body": p.body, "url": "/", "tag": p.tag}
from ..store import Job, Store
from ..sync import BROWSE_DAYS, CALENDAR_PAST_DAYS, JOB_HORIZON_DAYS
from ..turnovers import guests_text
from . import calendar as cal
from .. import units as units_mod
from ..units import region_of, short_name as _short

HERE = Path(__file__).parent
CHECKLIST = ["Patalynė pakeista", "Rankšluosčiai", "Vonia ir tualetas", "Virtuvė ir indai",
             "Grindys ir dulkės", "Šiukšlės išneštos"]
PROBLEMS = ["Svečiai dar neišvykę", "Kažkas sugedo", "Trūksta patalynės ar priemonių",
            "Labai purvina, reikės daugiau laiko", "Kita"]
MONTHS = ["sausio", "vasario", "kovo", "balandžio", "gegužės", "birželio", "liepos", "rugpjūčio",
          "rugsėjo", "spalio", "lapkričio", "gruodžio"]
MONTHS_NOM = ["Sausis", "Vasaris", "Kovas", "Balandis", "Gegužė", "Birželis", "Liepa", "Rugpjūtis",
              "Rugsėjis", "Spalis", "Lapkritis", "Gruodis"]
COOKIE = "zk"
CAL_COOKIE = "zk_cal"
CALSTYLE_COOKIE = "zk_calstyle"  # admin calendar look: dabar | ramus | juosta
SCOPE_COOKIE = "zk_scope"  # admin: "mano" = only the apartments I look after, else everything
VIEW_COOKIE = "zk_view"  # admin: "pilnas" = desktop pages on a phone, "telefonas" = phone pages anywhere
MAX_PHOTO_BYTES = 15 * 1024 * 1024


def lt_date(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()].capitalize()}, {MONTHS[d.month - 1]} {d.day} d."


def rel_day(d: date, today: date) -> str:
    return {0: "Šiandien", 1: "Rytoj", -1: "Vakar"}.get((d - today).days, "")


def parse_day(value: str | None, today: date, *, lo: int = -60, hi: int = 120) -> date:
    """?d=YYYY-MM-DD within a sane range around today; anything else means today."""
    try:
        d = date.fromisoformat(value) if value else today
    except ValueError:
        return today
    return d if lo <= (d - today).days <= hi else today


class Ctx:
    """Everything the routes need; injected so tests can use fakes."""

    def __init__(self, store: Store, data_dir: Path, secret: bytes, admin_password: str,
                 vapid_public: str, send_push: Callable[[int | None, dict], int],
                 sync_now: Callable[[], object], now: Callable[[], datetime] = lambda: datetime.now(TZ),
                 secure_cookies: bool = True):
        self.store, self.data_dir, self.secret = store, data_dir, secret
        self.admin_password, self.vapid_public = admin_password, vapid_public
        self.send_push, self.sync_now, self.now = send_push, sync_now, now
        self.secure_cookies = secure_cookies
        self.guesty_writer = None   # creates/cancels owner reservations in Guesty (set by server.build)
        self.sheets_now = lambda: None   # fills the owners' Google Sheets now, in the background (set by server.build)
        self.sheets_script = sheets.Script   # how the Google script is called (tests use a fake)
        self.check_events = None    # reads the event sources now, in the background (set by server.build)
        self.photo_dir = data_dir / "photos"
        self.photo_dir.mkdir(parents=True, exist_ok=True)
        self.failures: dict[str, list[float]] = defaultdict(list)

    def pin_hash(self, pin: str) -> str:
        """Lookup key for login (a PIN can't be read back from it)."""
        return hmac.new(self.secret, pin.encode(), hashlib.sha256).hexdigest()

    def _pin_key(self) -> bytes:
        return hashlib.sha256(b"zk-pin-aesgcm-v1" + self.secret).digest()

    def encrypt_pin(self, pin: str) -> str:
        """PIN encrypted with AES-GCM (key derived from data/secret.key), so the admin can see it."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        return base64.urlsafe_b64encode(nonce + AESGCM(self._pin_key()).encrypt(nonce, pin.encode(), b"pin")).decode()

    def decrypt_pin(self, blob: str | None) -> str | None:
        if not blob:
            return None
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            raw = base64.urlsafe_b64decode(blob.encode())
            return AESGCM(self._pin_key()).decrypt(raw[:12], raw[12:], b"pin").decode()
        except Exception:
            return None


def pin_problem(pin: str) -> str | None:
    """Why a hand-picked PIN is not allowed, or None if it's fine."""
    if not (len(pin) == 4 and pin.isdigit()):
        return "PIN turi būti 4 skaitmenys."
    if len(set(pin)) == 1:
        return "Per paprastas PIN (visi skaitmenys vienodi)."
    steps = {int(b) - int(a) for a, b in zip(pin, pin[1:])}
    if steps in ({1}, {-1}):
        return "Per paprastas PIN (skaičiai iš eilės, pvz. 1234)."
    return None


def create_app(ctx: Ctx) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape())
    # Cache-busting: every static URL carries ?v=<hash of the static files>, so browsers can
    # keep them for a year and still get new versions right after a deploy.
    digest = hashlib.sha1()
    for f in sorted((HERE / "static").iterdir()):
        if f.is_file():
            digest.update(f.name.encode() + f.read_bytes())
    asset_v = digest.hexdigest()[:10]
    env.globals["v"] = asset_v
    # Property names as cleaners know them: "Krokuvos 60 (Linas)" -> "Krokuvos 60".
    env.filters["short"] = lambda n: " ".join(re.sub(r"\s*\([^)]*\)", "", n or "").split()) or (n or "")

    _req: ContextVar[Request | None] = ContextVar("zk_request", default=None)   # for menu badges in render()

    @app.middleware("http")
    async def cache_headers(request: Request, call_next):
        _req.set(request)
        resp = await call_next(request)
        if request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.query_params.get("v")
                                             else "public, max-age=3600")
        return resp
    env.globals.update(CHECKLIST=CHECKLIST, PROBLEMS=PROBLEMS, region_of=region_of, lt_date=lt_date,
                       WEEKDAYS=WEEKDAYS, guests_text=guests_text, nights_text=cal.nights_text,
                       when_text=cal.when_text, CHANNELS=cal.CHANNELS, rel_day=rel_day, MONTHS=MONTHS,
                       MONTHS_NOM=MONTHS_NOM, CL_EXTRAS=cleanings.EXTRAS, cl_money=cleanings.money,
                       cl_name=cleanings.extra_name)
    S = ctx.store

    # Apartment cover photos (from Guesty) for cards and the calendar; refreshed every minute.
    _covers = {"at": float("-inf"), "map": {}}  # -inf: a freshly booted machine has a small monotonic clock

    def cover(listing_id: str | None, px: int = 64, h: int | None = None) -> str | None:
        if time.monotonic() - _covers["at"] > 60:
            _covers["map"], _covers["at"] = guides.covers(S.db), time.monotonic()
        return guides.sized(_covers["map"].get(listing_id or ""), px * 2, (h or px) * 2)

    def initials(name: str | None) -> str:
        words = [w for w in re.sub(r"\s*\([^)]*\)", "", name or "").split() if w[:1].isalpha()]
        return (words[0][:1] + (words[1][:1] if len(words) > 1 else "")).upper() if words else "Ž"

    env.globals.update(cover=cover, initials=initials, CAT_ICONS=inv.CATEGORY_ICONS, icon=icons.svg)

    # ---- profile photos ----
    _av: dict = {}

    def avatar_url(pid) -> str | None:
        """The person's profile photo, or None (then their initial is shown)."""
        if "m" not in _av:
            _av["m"] = S.avatars()
        f = _av["m"].get(pid) if pid else None
        return f"/zmogus/{pid}/nuotrauka?v={f.split('-')[-1].split('.')[0]}" if f else None

    def avh(pid, name, cls: str = "") -> Markup:
        """A round person badge: photo if they added one, else the first letter."""
        url = avatar_url(pid)
        if url:
            return Markup('<span class="av ph {}"><img src="{}" alt="" loading="lazy"></span>').format(cls, url)
        return Markup('<span class="av {}">{}</span>').format(cls, (name or "?")[:1])

    env.globals.update(avh=avh, avatar_url=avatar_url)

    def render(name: str, **kw) -> HTMLResponse:
        _r = _req.get()
        kw.setdefault("photo_res", _r.query_params.get("nuotrauka", "") if _r is not None else "")
        if (name.startswith("admin_") and name != "admin_login.html") or kw.get("admin") is True:  # badges in the menu
            req = _req.get()
            me = admin_person(req) if req is not None else None
            mine = my_listings(req) if req is not None else None
            # an administrator who owns apartments too: one tap to their own owner's pages
            kw.setdefault("my_owner", bool(me) and owner_views.is_owner(S.cleaner(me)))
            kw.setdefault("admin_me", me)   # chats: my messages on the right, other administrators' with their name
            kw.setdefault("me_name", (S.cleaner(me) or {"name": ""})["name"] if me else "")
            kw.setdefault("need_id", me is None and len(id_candidates()) > 1)
            kw.setdefault("id_back", (req.url.path + ("?" + req.url.query if req.url.query else "")) if req is not None else "/admin")
            kw.setdefault("id_err", req is not None and req.query_params.get("pinklaida") == "1")
            kw.setdefault("scope", {"on": mine is not None, "can": bool(me) and len(admin_people()) > 1,
                                    "back": (req.url.path + ("?" + req.url.query if req.url.query else "")) if req is not None else "/admin"})
            if "chat_unread" not in kw:
                kw["chat_unread"] = (chat.unread_admin_total(S.db) if mine is None else
                                     sum(n for rid, n in S.db.execute(
                                         "SELECT reservation_id, COUNT(*) FROM messages WHERE cleaner_id IS NOT NULL "
                                         "AND read_at IS NULL GROUP BY reservation_id") if rid_in_scope(rid, mine, me)))
            kw.setdefault("notif_unread", notifs.unread(S.db, None))
            if "tasks_open" not in kw:   # the badge counts my open tasks and the ones nobody has, not everyone's
                rows = [x for x in tk.listing(S.db, open_only=True, limit=1000)
                        if (x.has(me) if me else True) or (not x.assignee_id and not x.ext_name)]
                kw["tasks_open"] = sum(1 for x in rows if task_in_scope(x, mine, me))
        elif kw.get("c") is not None:
            kw.setdefault("roles", tk.roles_of(kw["c"]))
            if "tab" in kw:
                kw.setdefault("chat_unread", chat.unread_cleaner_total(S.db, kw["c"]["id"]))
                kw.setdefault("task_open", tk.open_count(S.db, kw["c"]["id"]))
            kw.setdefault("notif_unread", notifs.unread(S.db, kw["c"]["id"]))
        return HTMLResponse(env.get_template(name).render(vapid_public=ctx.vapid_public, **kw))

    # ---- auth helpers ---------------------------------------------------------------
    def session(request: Request):
        tok = request.cookies.get(COOKIE)
        return S.session(tok) if tok else None

    def cleaner_or_redirect(request: Request):
        s = session(request)
        if not s or s["cleaner_id"] is None:
            return None
        c = S.cleaner(s["cleaner_id"])
        if not c or not c["active"]:
            return None
        S.touch_cleaner(c["id"])
        return c

    def is_admin(request: Request) -> bool:
        s = session(request)
        return bool(s) and s["cleaner_id"] is None

    def admin_person(request: Request) -> int | None:
        """The person behind an admin session: the PIN they logged in with; for the password login, the owner."""
        s = session(request)
        if not s or s["cleaner_id"] is not None:
            return None
        try:
            if s["person_id"]:
                return s["person_id"]
        except (IndexError, KeyError):
            pass
        # A PIN login knows its person. The shared password can't tell who typed it: it stands for the only
        # administrator if there is just one; with several it is nobody until they confirm their own PIN
        # (/admin/as-pin), so a message is never signed with a colleague's name.
        admins = id_candidates()
        return admins[0]["id"] if len(admins) == 1 else None

    def id_candidates():
        """Administrators a password login could be (a cleaner with admin rights uses her PIN)."""
        return [x for x in S.cleaners() if "admin" in tk.roles_of(x) and "valytoja" not in tk.roles_of(x)]

    def admin_people():
        return [x for x in S.cleaners() if "admin" in tk.roles_of(x)]

    def my_listings(request: Request | None) -> set[str] | None:
        """"Mano butai": every listing ID of the apartments I look after and of those nobody looks after;
        None = show everything (the switch is off, or the login isn't a known administrator)."""
        if request is None or request.cookies.get(SCOPE_COOKIE) != "mano":
            return None
        me = admin_person(request)
        if not me:
            return None
        owners = S.property_admins()
        return S.expand({l["listing_id"] for l in S.listings() if me in owners.get(l["listing_id"], [me])})

    def task_in_scope(x, mine: set[str] | None, me: int | None) -> bool:
        if mine is None:
            return True
        if x.listing_id:
            return x.listing_id in mine
        return True   # office to-dos (no apartment) are shared by all administrators

    def rid_in_scope(rid: str, mine: set[str] | None, me: int | None) -> bool:
        if mine is None:
            return True
        if rid.startswith("task-") and rid[5:].isdigit():
            x = tk.get(S.db, int(rid[5:]))
            return bool(x) and task_in_scope(x, mine, me)
        job = S.get(rid)
        return not job or job.listing_id in mine

    def throttled(request: Request) -> bool:
        ip = request.client.host if request.client else "?"
        recent = [t for t in ctx.failures[ip] if time.time() - t < 600]
        ctx.failures[ip] = recent
        return len(recent) >= 8

    def fail(request: Request) -> None:
        ctx.failures[request.client.host if request.client else "?"].append(time.time())

    def login_response(cleaner_id: int | None, to: str, person_id: int | None = None) -> RedirectResponse:
        tok = secrets.token_urlsafe(32)
        S.create_session(tok, cleaner_id, person_id)
        r = RedirectResponse(to, status_code=303)
        r.set_cookie(COOKIE, tok, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
                     secure=ctx.secure_cookies)
        return r

    def own_job(c, rid: str) -> Job:
        job = S.get(rid)
        if not job or job.cleaner_id != c["id"]:
            raise HTTPException(404)
        return job

    def day_bounds(d: date) -> tuple[datetime, datetime]:
        start = datetime.combine(d, dtime(0), tzinfo=TZ)
        return start, start + timedelta(days=1)

    # ---- PWA plumbing -----------------------------------------------------------------
    @app.get("/sw.js")
    def sw():
        code = (HERE / "static" / "sw.js").read_text().replace("__VERSION__", asset_v)
        return Response(code, media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest")
    def manifest():
        return JSONResponse({
            "name": "Žalia Kopa", "short_name": "Žalia Kopa", "lang": "lt",
            "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#f4f3ea", "theme_color": "#3d4224",
            "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
                       "purpose": "maskable"}],
        }, media_type="application/manifest+json")

    # ---- cleaner ----------------------------------------------------------------------------
    @app.get("/prisijungti")
    def login_page(request: Request, klaida: int = 0):
        return render("login.html", error=bool(klaida))

    @app.post("/prisijungti")
    def login(request: Request, pin: str = Form(...), admin: str = Form("")):
        back = "/admin/prisijungti" if admin else "/prisijungti"
        if throttled(request):
            return render("login.html", error=True, locked=True, admin_mode=bool(admin))
        row = S.db.execute("SELECT * FROM cleaners WHERE pin_hash=? AND active=1",
                           (ctx.pin_hash(pin.strip()),)).fetchone()
        roles = tk.roles_of(row) if row else set()
        if not row or (admin and "admin" not in roles):
            fail(request)
            return RedirectResponse(back + "?klaida=1", status_code=303)
        # an administrator (who may also own apartments) gets an admin session, like the password login;
        # one who owns apartments lands on the side they used last
        if "admin" in roles and (admin or roles - {owner_views.OWNER} == {"admin"}):
            S.log(None, row["id"], "prisijungė kaip administratorius")
            side = "/savininkas" if (owner_views.is_owner(row) and not admin
                                     and request.cookies.get(owner_views.SIDE_COOKIE) == "savininkas") else "/admin"
            return login_response(None, side, row["id"])
        return login_response(row["id"], "/")

    @app.post("/admin/perjungti")
    def to_admin(request: Request):
        """A cleaner who is also an administrator opens the admin side from Profilis."""
        c = cleaner_or_redirect(request)
        if not c or "admin" not in tk.roles_of(c):
            raise HTTPException(404)
        return login_response(None, "/admin", c["id"])

    @app.get("/atsijungti")
    def logout(request: Request):
        tok = request.cookies.get(COOKIE)
        if tok:
            S.delete_session(tok)
        r = RedirectResponse("/prisijungti", status_code=303)
        r.delete_cookie(COOKIE)
        return r

    @app.get("/")
    def home(request: Request, d: str | None = None, diena: str = ""):
        if is_admin(request) and not cleaner_or_redirect(request):
            me = admin_person(request)
            if request.cookies.get(owner_views.SIDE_COOKIE) == "savininkas" and owner_views.is_owner(S.cleaner(me) if me else None):
                return RedirectResponse("/savininkas", status_code=303)
            return RedirectResponse("/admin", status_code=303)
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        if owner_views.owner_only(c):
            return RedirectResponse("/savininkas", status_code=303)
        if "valytoja" not in tk.roles_of(c):
            return RedirectResponse("/uzduotys", status_code=303)
        now = ctx.now()
        today = now.date()
        last = today + timedelta(days=BROWSE_DAYS)
        first = today - timedelta(days=7)
        day = today + timedelta(days=1) if diena == "rytoj" and not d else parse_day(d, today, lo=-7, hi=BROWSE_DAYS)
        horizon = today + timedelta(days=JOB_HORIZON_DAYS)

        jobs = S.jobs_for_cleaner(c["id"], *day_bounds(day))
        nxt = {j.reservation_id: S.get_stay(j.next_reservation_id) for j in jobs}
        outs = {j.reservation_id: S.get_stay(j.reservation_id) for j in jobs}
        planned_by_day = planned_in_range(c["id"], horizon, last)
        planned = planned_by_day.get(day, []) if day >= horizon else []

        # Week strip: one bounded query for jobs, one for planned cleanings.
        lo, _ = day_bounds(first)
        _, hi = day_bounds(last)
        counts: dict[date, int] = {}
        left_by: dict[date, int] = {}
        for j in S.jobs_for_cleaner(c["id"], lo, hi):
            counts[j.window_start.date()] = counts.get(j.window_start.date(), 0) + 1
            if j.status != "baigta":
                left_by[j.window_start.date()] = left_by.get(j.window_start.date(), 0) + 1
        # Team cleanings she may see (same rule as "Kiti komandos valymai"): per day, for the strip
        team_counts: dict[date, int] = {}
        # Free cleanings at apartments she shares with others: any of them may take one.
        shared = S.shared_listing_ids(c["id"])
        free_all = [] if not shared else [
            j for j in S.jobs_between(day_bounds(today)[0], hi)
            if j.cleaner_id is None and j.status not in ("baigta", "atsaukta") and S.canonical(j.listing_id) in shared]
        free_ids = {j.reservation_id for j in free_all}
        for j in free_all:
            if not c["see_team"]:
                team_counts[j.window_start.date()] = team_counts.get(j.window_start.date(), 0) + 1
        if c["see_team"]:
            regs = cleaner_regions(c) | {region_of(j.city) for j in S.jobs_for_cleaner(c["id"], lo, hi)}
            for j in S.jobs_between(lo, hi):
                if j.cleaner_id != c["id"] and region_of(j.city) in regs:
                    team_counts[j.window_start.date()] = team_counts.get(j.window_start.date(), 0) + 1
        offs = timeoff.off_days(S.db, c["id"], first, last)
        strip = []
        for i in range((last - first).days + 1):
            d_ = first + timedelta(days=i)
            plan = d_ >= horizon
            strip.append({"day": d_, "n": len(planned_by_day.get(d_, [])) if plan else counts.get(d_, 0),
                          "plan": plan, "today": d_ == today, "on": d_ == day, "off": d_ in offs,
                          "left": left_by.get(d_, 0), "past": d_ < today,
                          "team": team_counts.get(d_, 0)})

        done = sum(1 for j in jobs if j.status == "baigta")
        upcoming = [j for j in jobs if j.status != "baigta" and (day != today or j.window_end >= now)]
        return render("list.html", c=c, jobs=jobs, planned=planned, day=day, today=today, nxt=nxt, outs=outs, strip=strip,
                      prev=day - timedelta(days=1) if day > first else None,
                      next=day + timedelta(days=1) if day < last else None,
                      first=first, last=last, tab="darbai", done=done, left=len(jobs) - done,
                      next_job=upcoming[0] if upcoming else None, addr=S.addresses(),
                      team=(team := [(reg, [t for t in items if t[0].reservation_id not in free_ids])
                                     for reg, items in team_cleanings(c, day, jobs)]),
                      free=[j for j in free_all if j.window_start.date() == day],
                      free_next=next((j for j in sorted(free_all, key=lambda j: j.window_start)
                                      if j.window_start.date() != day), None), free_n=len(free_all),
                      day_off=day in offs,
                      team_n=team_counts.get(day, 0),
                      help_ids={j.reservation_id for _, items in team for j, _, _ in items
                                if timeoff.is_off(S.db, j.cleaner_id, day)},
                      unread=chat.unread_for_cleaner(S.db, [j.reservation_id for j in jobs]),
                      inv_short={j.listing_id: n for j in jobs
                                 if (n := sum(1 for i in inv.items(S.db, S.canonical(j.listing_id)) if i.needs))})

    def planned_in_range(cid: int, start: date, end: date) -> dict[date, list[dict]]:
        """Beyond the job horizon: check-outs at her properties, worked out from stored reservations."""
        mine = S.listing_ids_for_cleaner(cid)
        if not mine or end < start:
            return {}
        lo, _ = day_bounds(start)
        _, hi = day_bounds(end)
        stays = unit_stays(S.stays_overlapping(lo, hi + timedelta(days=45), listing_ids=S.expand(mine)))
        by_listing: dict[str, list] = {}
        for st in stays:
            by_listing.setdefault(st.listing_id, []).append(st)
        out: dict[date, list[dict]] = {}
        for st in stays:
            day_ = st.check_out.date()
            if not start <= day_ <= end:
                continue
            following = [n for n in by_listing[st.listing_id] if n.id != st.id and n.check_in >= st.check_out]
            nxt_stay = min(following, key=lambda n: n.check_in, default=None)
            out.setdefault(day_, []).append({"stay": st, "next": nxt_stay,
                                             "same_day": bool(nxt_stay and nxt_stay.check_in.date() == day_)})
        for v in out.values():
            v.sort(key=lambda p: (p["stay"].check_out, p["stay"].listing_name))
        return out

    @app.get("/profilis")
    def profile(request: Request, men: str = ""):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        props = list(S.db.execute(
            "SELECT l.name, l.city, p.listing_id FROM property_cleaners p JOIN listings l ON l.listing_id=p.listing_id "
            "WHERE p.cleaner_id=? ORDER BY l.city, l.name", (c["id"],)))
        first, nxt = report.month_bounds(men, ctx.now().date())
        rows = report.month_rows(S.db, first, nxt, c["id"])
        prev_m = (first.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        next_m = nxt.strftime("%Y-%m") if nxt <= ctx.now().date() else None
        return render("profile.html", c=c, props=props, devices=len(S.subs_for(c["id"])), tab="profilis",
                      month=first, rows=rows, tot=report.totals(rows), prev_m=prev_m, next_m=next_m,
                      pays=cleanings.payments(S.db, c["id"], [r.reservation_id for r in rows]),
                      other=[(m, v) for m, v in cleanings.owed(cleanings.finished(S.db, cleaner_id=c["id"])) if m != first],
                      offs=timeoff.upcoming(S.db, ctx.now().date(), c["id"]), REASONS=timeoff.REASONS,
                      today=ctx.now().date(), off_saved=request.query_params.get("nedirba", ""))

    def jobs_in(cid: int, start: date, end: date) -> list[Job]:
        lo, _ = day_bounds(start)
        _, hi = day_bounds(end)
        return [j for j in S.jobs_for_cleaner(cid, lo, hi) if j.status not in ("baigta", "atsaukta")]

    def ask_for_help(c, jobs: list[Job]) -> None:
        """Tell same-region teammates (who may take cleanings over) which ones need someone."""
        for o in S.cleaners():
            if o["id"] == c["id"] or not o["see_team"]:
                continue
            regs = cleaner_regions(o)
            mine = [j for j in jobs if region_of(j.city) in regs]
            if not mine:
                continue
            if len(mine) == 1:
                j = mine[0]
                title, body = "Reikia pagalbos", f"{_short(j.listing_name)}, {lt_date(j.window_start.date())}"
            else:
                title = f"Reikia pagalbos: {len(mine)} valymai"
                body = ", ".join(f"{_short(j.listing_name)} {j.window_start:%m-%d}" for j in mine[:4])
            S.queue(o["id"], title, body, f"/?d={mine[0].window_start.date().isoformat()}")

    @app.post("/profilis/nedirbsiu")
    def time_off_add(request: Request, nuo: str = Form(...), iki: str = Form(""), reason: str = Form("Atostogos"),
                     note: str = Form("")):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        today = ctx.now().date()
        try:
            start = date.fromisoformat(nuo)
            end = date.fromisoformat(iki) if iki else start
        except ValueError:
            return RedirectResponse("/profilis?nedirba=klaida#nedirbsiu", status_code=303)
        start, end = min(start, end), max(start, end)
        if end < today or (end - start).days > 366:
            return RedirectResponse("/profilis?nedirba=klaida#nedirbsiu", status_code=303)
        start = max(start, today)
        timeoff.add(S.db, c["id"], start, end, reason, note, ctx.now())
        jobs = jobs_in(c["id"], start, end)
        span = f"{start:%m-%d}" + (f"–{end:%m-%d}" if end != start else "")
        S.log(None, c["id"], f"nedirbs {span} ({reason}): {len(jobs)} valym.")
        S.queue(None, f"Nedirbs: {c['name']}", f"{span} · {reason}" +
                (f"\n{len(jobs)} valym. reikia perduoti" if jobs else ""), "/admin/nedirba")
        if jobs:
            ask_for_help(c, jobs)
        return RedirectResponse("/profilis?nedirba=ok#nedirbsiu", status_code=303)

    @app.post("/profilis/nedirbsiu/{tid}/atsaukti")
    def time_off_cancel(request: Request, tid: int):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        row = timeoff.get(S.db, tid)
        if not row or row["cleaner_id"] != c["id"]:
            raise HTTPException(404)
        timeoff.delete(S.db, tid)
        S.log(None, c["id"], f"atšaukė nedarbą {row['start']}–{row['end']}")
        S.queue(None, f"Vis dėlto dirbs: {c['name']}", f"{row['start'][5:]}–{row['end'][5:]}", "/admin/nedirba")
        return RedirectResponse("/profilis#nedirbsiu", status_code=303)

    # ---- notification list ------------------------------------------------------------------
    def notif_groups(rows) -> list[tuple[str, list]]:
        today = ctx.now().date()
        groups: dict[str, list] = {}
        for r in rows:
            d = datetime.fromisoformat(r["created_at"]).date()
            key = "Šiandien" if d == today else "Vakar" if d == today - timedelta(days=1) else lt_date(d)
            groups.setdefault(key, []).append(r)
        return list(groups.items())

    def notif_who(request: Request):
        """(allowed, cleaner_id or None for admin)"""
        c = cleaner_or_redirect(request)
        if c:
            return True, c["id"], c
        return is_admin(request), None, None

    @app.get("/pranesimai")
    def notif_list(request: Request):
        ok, cid, c = notif_who(request)
        if not ok:
            return RedirectResponse("/prisijungti", status_code=303)
        if c is None:
            return RedirectResponse("/admin/pranesimai", status_code=303)
        return render("notifications.html", c=c, groups=notif_groups(notifs.listing(S.db, cid)), admin=False)

    @app.get("/admin/pranesimai")
    def admin_notif_list(request: Request):
        admin_guard(request)
        groups = notif_groups(notifs.listing(S.db, None))
        if phone(request):
            return render("notifications.html", groups=groups, admin=True, back_url="/admin/daugiau", atab="daugiau")
        return render("admin_notifications.html", page="notif", groups=groups)

    @app.get("/pranesimai/{nid}")
    def notif_open(request: Request, nid: int):
        ok, cid, _ = notif_who(request)
        n = notifs.get(S.db, nid)
        if not ok or not n or n["cleaner_id"] != cid:
            raise HTTPException(404)
        notifs.mark_read(S.db, cid, ctx.now(), nid=nid)
        url = n["url"] if n["url"].startswith("/") and not n["url"].startswith("//") else "/"
        return RedirectResponse(url, status_code=303)

    @app.post("/pranesimai/visi")
    def notif_all_read(request: Request):
        ok, cid, _ = notif_who(request)
        if not ok:
            raise HTTPException(401)
        notifs.mark_read(S.db, cid, ctx.now())
        return RedirectResponse("/admin/pranesimai" if cid is None else "/pranesimai", status_code=303)

    @app.get("/offline")
    def offline():
        return render("offline.html")

    def cleaner_regions(c) -> set[str]:
        """Her region(s): her own setting plus the regions of the properties assigned to her."""
        regions = {c["region"]} if c["region"] else set()
        cities = {r["city"] for r in S.db.execute(
            "SELECT l.city FROM property_cleaners p JOIN listings l ON l.listing_id=p.listing_id WHERE p.cleaner_id=?",
            (c["id"],))}
        return regions | {region_of(x) for x in cities if x}

    def cleaner_names() -> dict[int, str]:
        return {x["id"]: x["name"] for x in S.cleaners(include_inactive=True, include_deleted=True)}

    def take_problem(c, job: Job | None) -> str | None:
        """Why she can't take this cleaning over, or None if she can. Checked on the server."""
        if not job:
            return "Valymas nerastas."
        if "valytoja" not in tk.roles_of(c):
            return "Valymus perima tik valytojos."
        team = in_team(c, job)
        if not c["see_team"] and not team:
            return "Perimti valymų negalite. Paklauskite Lino."
        if job.cleaner_id == c["id"]:
            return "Šis valymas jau jūsų."
        if job.status in ("baigta", "atsaukta"):
            return "Šis valymas jau baigtas arba atšauktas."
        if job.window_start.date() < ctx.now().date():
            return "Šis valymas jau praėjo."
        if not team and region_of(job.city) not in cleaner_regions(c):
            return "Galite perimti tik savo regiono valymus."
        return None

    def in_team(c, job: Job) -> bool:
        """She is one of the cleaners of this apartment (shared apartments: they divide the cleanings)."""
        return c["id"] in S.property_team(S.canonical(job.listing_id))

    def team_cleanings(c, day: date, mine: list[Job]) -> list[tuple[str, list[tuple[Job, str, bool]]]]:
        """Other cleanings that day in her region(s), for a low-key team overview."""
        if not c["see_team"]:
            return []
        regions = cleaner_regions(c) | {region_of(j.city) for j in mine}
        if not regions:
            return []
        names = cleaner_names()
        groups: dict[str, list[tuple[Job, str, bool]]] = {}
        for j in S.jobs_between(*day_bounds(day)):
            reg = region_of(j.city)
            if j.cleaner_id != c["id"] and reg in regions:
                groups.setdefault(reg, []).append(
                    (j, names.get(j.cleaner_id, "nepriskirta"), take_problem(c, j) is None))
        return sorted(groups.items())

    @app.get("/perimti/{rid}")
    def take_page(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = S.get(rid)
        if job and job.cleaner_id == c["id"]:
            return RedirectResponse(f"/darbas/{rid}", status_code=303)
        problem = take_problem(c, job)
        if job and problem and region_of(job.city) not in cleaner_regions(c) and not in_team(c, job):
            raise HTTPException(404)  # other regions: don't even show the summary
        return render("take.html", c=c, job=job, problem=problem, today=ctx.now().date(),
                      who=cleaner_names().get(job.cleaner_id) if job and job.cleaner_id else None,
                      in_stay=S.get_stay(job.next_reservation_id) if job else None)

    @app.post("/perimti/{rid}")
    def take(request: Request, rid: str, confirm: str = Form("")):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = S.get(rid)
        if "valytoja" not in tk.roles_of(c):
            raise HTTPException(403)
        problem = take_problem(c, job)
        if problem or confirm != "taip":
            return RedirectResponse(f"/perimti/{rid}", status_code=303)
        prev = job.cleaner_id
        prev_name = cleaner_names().get(prev, "niekas") if prev else "niekas"
        job.cleaner_id = c["id"]
        job.acked_at = ctx.now()  # she chose it, so she has seen it
        job.notify_count, job.last_notified_at, job.admin_alerted = 0, None, False
        S.upsert(job)  # status, checklist and notes are kept
        S.log(rid, c["id"], f"perėmė {c['name']} (buvo: {prev_name})")
        if prev:
            p = message(prev, f"Valymą perėmė {c['name']}", job)
            S.queue(prev, p.title, p.body, f"/?d={job.window_start.date().isoformat()}")
        if prev or not in_team(c, job):  # a shared apartment's free cleaning taken: that's the normal way
            p = message(None, f"{c['name']} perėmė valymą (buvo: {prev_name})", job)
            S.queue(None, p.title, p.body, f"/admin/darbas/{rid}")
        return RedirectResponse(f"/darbas/{rid}?perimta=1", status_code=303)

    def unit_stays(stays):
        """Stays of a merged apartment's listings count as stays of the apartment itself."""
        alias, names = S.alias_map(), S.unit_names()
        if not alias:
            return list(stays)
        return [replace(s, listing_id=alias[s.listing_id], listing_name=names.get(alias[s.listing_id], s.listing_name))
                if s.listing_id in alias else s for s in stays]

    def task_marks(keep, url) -> list[dict]:
        """Repair tasks for a calendar: open ones, and done ones on their visit day."""
        out = []
        for x in tk.listing(S.db, limit=500):
            if x.status == "atsaukta" or not keep(x):
                continue
            day = x.plan_from.date() if x.plan_from else (x.done_at.date() if x.done_at else None)
            out.append({"listing_id": x.listing_id, "day": day, "url": url(x), "label": x.who or "laisva",
                        "status": "taken" if (x.open and x.who) else x.status, "title": x.title, "open": x.open,
                        "time": x.plan_from.strftime("%H:%M") if x.plan_from else ""})
        return out

    def calendar_view(start: date, listing_ids: set[str] | None, job_url, **kw) -> tuple:
        today = ctx.now().date()
        lo = datetime.combine(start, dtime(0), tzinfo=TZ)
        hi = lo + timedelta(days=cal.DAYS)
        listings = [l for l in S.listings() if listing_ids is None or l["listing_id"] in listing_ids]
        stays = unit_stays(S.stays_overlapping(lo, hi, listing_ids=None if listing_ids is None else S.expand(listing_ids)))
        jobs = S.jobs_between(lo, hi) if kw.pop("jobs_too", True) else []
        cols, rows = cal.build(listings, stays, jobs, start, today=today, region_of=region_of, job_url=job_url, **kw)
        ti = (today - start).days
        return cols, rows, (ti if 0 <= ti < cal.DAYS else None)

    CHUNK = 14  # days per lazily loaded calendar chunk

    def show_all(request: Request, c) -> bool:
        """"Visi" on this device (cookie), and only if the admin lets her see the team."""
        return bool(c["see_team"]) and "valytoja" in tk.roles_of(c) and request.cookies.get(CAL_COOKIE) == "visi"

    def cleaner_cal_scope(c, all_: bool = False):
        """Which properties her calendar shows: her assigned ones plus any where she has a
        cleaning in the calendar's range ("Mano"); with "Visi", also the rest of her region."""
        today = ctx.now().date()
        lo, _ = day_bounds(today)
        mine = S.listing_ids_for_cleaner(c["id"]) | {
            j.listing_id for j in S.jobs_for_cleaner(c["id"], lo - timedelta(days=CALENDAR_PAST_DAYS),
                                                     lo + timedelta(days=BROWSE_DAYS))}
        regions = cleaner_regions(c)
        others = set()
        if "valytoja" not in tk.roles_of(c):
            # A handyman sees only his apartments (ticked by the administrator) and those of his own tasks;
            # nothing else, no "other objects". None ticked yet: his tasks and the free ones in his region.
            area = S.handyman_listings(c["id"])
            tasks_ = tk.listing(S.db, open_only=True)
            mine = {S.canonical(l) for l in area} | {x.listing_id for x in tasks_ if x.listing_id and x.has(c["id"])}
            if not area:
                city = {l["listing_id"]: l["city"] for l in S.listings()}
                mine |= {x.listing_id for x in tasks_ if x.listing_id and x.assignee_id is None
                         and (not regions or region_of(city.get(x.listing_id, "")) in regions)}
            return mine, set(), regions
        if all_ and c["see_team"]:
            others = {l["listing_id"] for l in S.listings() if region_of(l["city"]) in regions} - mine
        return mine, others, regions

    def cleaner_chunk(c, start: date, scope) -> tuple:
        mine, others, regions = scope
        shared = S.shared_listing_ids(c["id"])
        names = cleaner_names()
        today = ctx.now().date()

        def job_url(j: Job) -> str | None:
            if j.cleaner_id == c["id"]:
                return f"/darbas/{j.reservation_id}"
            if "valytoja" not in tk.roles_of(c):
                return None  # handymen see cleanings, they don't take them over
            ok = region_of(j.city) in regions or (j.cleaner_id is None and S.canonical(j.listing_id) in shared)
            return f"/perimti/{j.reservation_id}" if ok and j.window_start.date() >= today else None

        lo = datetime.combine(start, dtime(0), tzinfo=TZ)
        hi = lo + timedelta(days=CHUNK)
        ids = mine | others
        listings = [l for l in S.listings() if l["listing_id"] in ids]
        stays = unit_stays(S.stays_overlapping(lo, hi, listing_ids=S.expand(ids)))
        jobs = S.jobs_between(lo, hi)
        handyman = "valytoja" not in tk.roles_of(c)
        marks = task_marks(lambda x: x.has(c["id"]) or (x.assignee_id is None and bool(x.listing_id) and works_at(c, x.listing_id)),
                           lambda x: f"/uzduotys/{x.id}") if handyman else []
        return cal.build(listings, stays, [] if handyman else jobs, start, today=today, region_of=region_of, job_url=job_url,
                         tasks=marks, occupancy_only=handyman,
                         days=CHUNK, mine_ids=mine, marker_label=lambda j: names.get(j.cleaner_id, "nepriskirta"),
                         planned_from=today + timedelta(days=JOB_HORIZON_DAYS),
                         planned_url=lambda st: f"/?d={st.check_out.date().isoformat()}"
                         if st.listing_id in mine else None, clip_right=False)

    def chunk_bounds(today: date) -> tuple[date, date]:
        """First and last chunk start the calendar may load (−60 … +180 days)."""
        return today - timedelta(days=CALENDAR_PAST_DAYS), today + timedelta(days=BROWSE_DAYS - CHUNK)

    @app.get("/kalendorius")
    def cleaner_calendar(request: Request):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        today = ctx.now().date()
        all_ = show_all(request, c)
        scope = cleaner_cal_scope(c, all_)
        starts = [today - timedelta(days=CHUNK), today, today + timedelta(days=CHUNK)]
        chunks = []
        for st_ in starts:
            cols, rows = cleaner_chunk(c, st_, scope)
            chunks.append({"start": st_, "cols": cols, "rows": rows, "by_id": {r.listing_id: r for r in rows}})
        # One bar per stay: a stay already drawn (to its end) by an earlier chunk isn't drawn again.
        seen: dict[str, set[str]] = {}
        for ch in chunks:
            for r in ch["rows"]:
                ids = seen.setdefault(r.listing_id, set())
                r.bars = [b for b in r.bars if b.stay.id not in ids]
                ids.update(b.stay.id for b in r.bars)
        lo, hi = chunk_bounds(today)
        return render("calendar.html", c=c, chunks=chunks, rows=chunks[0]["rows"], today=today, tab="kalendorius",
                      chunk_days=CHUNK, min_start=lo, max_start=hi, other_regions=", ".join(sorted(scope[2])),
                      show_all=all_, can_see_team=bool(c["see_team"]) and "valytoja" in tk.roles_of(c), occ="valytoja" not in tk.roles_of(c))

    @app.get("/kalendorius/rodyti")
    def calendar_filter(request: Request, v: str = "mano"):
        """Mano / Visi switch: remembered on this device in a cookie (so new chunks follow it)."""
        r = RedirectResponse("/kalendorius", status_code=303)
        r.set_cookie(CAL_COOKIE, "visi" if v == "visi" else "mano", max_age=365 * 24 * 3600,
                     httponly=True, samesite="lax", secure=ctx.secure_cookies)
        return r

    @app.get("/kalendorius/dalis")
    def cleaner_calendar_chunk(request: Request, nuo: str):
        """Two weeks of the calendar as HTML fragments, one <template> per row."""
        c = cleaner_or_redirect(request)
        if not c:
            raise HTTPException(401)
        today = ctx.now().date()
        try:
            start = date.fromisoformat(nuo)
        except ValueError:
            raise HTTPException(400)
        lo, hi = chunk_bounds(today)
        if not lo <= start <= hi:
            return Response(status_code=204)
        cols, rows = cleaner_chunk(c, start, cleaner_cal_scope(c, show_all(request, c)))
        return render("_cal_chunk.html", chunk={"start": start, "cols": cols, "rows": rows}, today=today,
                      chunk_days=CHUNK, fragments=True, occ="valytoja" not in tk.roles_of(c))

    @app.get("/darbas/{rid}")
    def job_page(request: Request, rid: str, perimta: int = 0):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = own_job(c, rid)
        notifs.mark_read(S.db, c["id"], ctx.now(), url_prefix=f"/darbas/{rid}")
        if job.acked_at is None:
            job.acked_at = ctx.now()
            S.upsert(job)
            S.log(rid, c["id"], "matė")
        prop = S.property(job.listing_id)
        lid = S.canonical(job.listing_id)
        return render("job.html", c=c, job=job, inv_lid=lid,
                      visits=[(x, tk.plan_text(x)) for x in tasks_for_job(job)],
                      inv_short=sum(1 for i in inv.items(S.db, lid) if i.needs), checks=S.checks(rid), photos=S.photos(rid), today=ctx.now().date(),
                      clean=cleanings.get(S.db, rid), pay_url=f"/darbas/{rid}", me_admin=False,
                      stays_on=cleanings.guest_stays(S, job),
                      taken=bool(perimta), address=S.addresses().get(job.listing_id),
                      access=prop["access_info"] if prop else None,
                      out_stay=S.get_stay(job.reservation_id), in_stay=S.get_stay(job.next_reservation_id))

    def status_change(request: Request, rid: str, status: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        own_job(c, rid)
        if not cleanings.get(S.db, rid).payments:   # settled: nothing about it changes any more
            S.set_status(rid, status, c["id"])
        return c

    def extra_from_form(rid: str, form, by: int | None) -> tuple[str, float] | None:
        """Save an extra; returns (what it's for, amount), or None when the amount makes no sense."""
        amount = money(str(form.get("amount") or ""))
        if not amount or amount > cleanings.MAX_EXTRA:
            return None
        reason, note = str(form.get("reason") or "kita"), str(form.get("note") or "")
        cleanings.add_extra(S.db, rid, reason, amount, note, by, ctx.now())
        what = cleanings.extra_name(cleanings.get(S.db, rid).extras[-1])
        S.log(rid, by, f"priedas {cleanings.money(amount)}: {what}")
        return what, amount

    @app.post("/darbas/{rid}/priedas")
    async def extra_add(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = own_job(c, rid)
        if job.status == "atsaukta":
            raise HTTPException(404)
        saved = extra_from_form(rid, await request.form(), c["id"])
        if saved:
            notify_now(None, f"Priedas už valymą: {cleanings.money(saved[1])}",
                       f"{_short(job.listing_name)}, {job.window_start:%m-%d} · {c['name']}\n{saved[0]}",
                       f"/admin/darbas/{rid}", f"extra-{rid}")
        return RedirectResponse(f"/darbas/{rid}#atlygis", status_code=303)

    @app.post("/darbas/{rid}/priedas/{xid}/istrinti")
    def extra_delete(request: Request, rid: str, xid: int):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        own_job(c, rid)
        clean = cleanings.get(S.db, rid)
        if not clean.payments and any(x["id"] == xid and x["created_by"] == c["id"] for x in clean.extras):
            cleanings.delete_extra(S.db, rid, xid)
            S.log(rid, c["id"], "priedas ištrintas")
        return RedirectResponse(f"/darbas/{rid}#atlygis", status_code=303)

    @app.post("/darbas/{rid}/nereikejo")
    def not_needed(request: Request, rid: str, priezastis: str = Form("lieka")):
        """The cleaner found out that no cleaning is needed; the administrator hears about it and can undo it."""
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = own_job(c, rid)
        if job.status in ("baigta", "atsaukta"):
            raise HTTPException(404)
        skip_cleaning(job, priezastis, "", c["id"])
        notify_now(None, "Valyti nereikėjo", f"{_short(job.listing_name)}, {job.window_start:%m-%d} · {c['name']}\n{job.note}",
                   f"/admin/darbas/{rid}", f"skip-{rid}")
        return render("done.html", title="Valyti nereikėjo", text="Pažymėta. Administratorius gavo pranešimą.")

    @app.post("/darbas/{rid}/pradedu")
    def start(request: Request, rid: str):
        c = status_change(request, rid, "vyksta")
        return c if isinstance(c, Response) else RedirectResponse(f"/darbas/{rid}", status_code=303)

    @app.post("/darbas/{rid}/baigiau")
    def finish(request: Request, rid: str):
        c = status_change(request, rid, "baigta")
        if isinstance(c, Response):
            return c
        job = S.get(rid)
        ctx.send_push(None, message(None, f"Baigta ✓ ({c['name']})", job, url="/admin", tag=f"done-{rid}").__dict__)
        return render("done.html", title="Valymas baigtas", text="Ačiū! Butas pažymėtas kaip paruoštas.")

    @app.post("/darbas/{rid}/patikra")
    def check(request: Request, rid: str, item: int = Form(...), on: int = Form(0)):
        c = cleaner_or_redirect(request)
        if not c:
            raise HTTPException(401)
        own_job(c, rid)
        if 0 <= item < len(CHECKLIST):
            S.set_check(rid, item, bool(on))
        if request.headers.get("x-fetch"):
            return JSONResponse({"ok": True})
        return RedirectResponse(f"/darbas/{rid}#patikra", status_code=303)

    # ---- inventory (cleaners): one page per apartment ---------------------------------------
    def inv_scope(c) -> list[str]:
        """Her apartments: assigned ones plus any she cleans in the last/next 30 days."""
        now = ctx.now()
        ids = {S.canonical(l) for l in S.listing_ids_for_cleaner(c["id"])}
        ids |= {S.canonical(j.listing_id) for j in S.jobs_for_cleaner(c["id"], now - timedelta(days=30), now + timedelta(days=30))}
        ids |= {S.canonical(x.listing_id) for x in tk.listing(S.db, assignee_id=c["id"], open_only=True)}
        return sorted(ids, key=prop_name)

    def prop_name(lid: str) -> str:
        if not lid:
            return "Administravimas"
        n = S.display_name(lid)
        if not n:
            r = S.db.execute("SELECT listing_name FROM jobs WHERE listing_id=? ORDER BY window_start DESC LIMIT 1",
                             (lid,)).fetchone()
            n = r[0] if r else lid
        return n

    def inv_who(request: Request, lid: str):
        """(cleaner or None for admin) if this person may see the apartment, else raise."""
        c = cleaner_or_redirect(request)
        if c:
            if lid not in inv_scope(c):
                raise HTTPException(404)
            return c
        if is_admin(request):
            return None
        raise HTTPException(303, headers={"Location": "/prisijungti"})

    # ---- apartment guide ------------------------------------------------------------------
    @app.get("/butas/{lid}")
    def guide_page(request: Request, lid: str):
        c = inv_who(request, lid)  # her apartments only (assigned or her cleanings) – door codes inside
        ids = [lid] + sorted(S.expand({lid}) - {lid})
        prop = S.property(lid)
        back = request.headers.get("referer", "")
        back = back if back.startswith(str(request.base_url)) and "/butas/" not in back else (
            "/admin/objektai" if c is None else "/inventorius")
        return render("guide.html", c=c, lid=lid, pname=prop_name(lid), g=guides.get(S.db, ids),
                      access=prop["access_info"] if prop else None, address=S.addresses().get(lid), back=back,
                      is_admin=c is None)

    @app.get("/inventorius")
    def inventory_list(request: Request):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/admin/inventorius" if is_admin(request) else "/prisijungti", status_code=303)
        props = []
        for lid in inv_scope(c):
            its = inv.items(S.db, lid)
            last = max((i for i in its if i.updated_at), key=lambda i: i.updated_at, default=None)
            props.append({"lid": lid, "name": prop_name(lid), "short": sum(1 for i in its if i.needs),
                          "at": last.updated_at if last else None, "who": last.who if last else None})
        props.sort(key=lambda p: (-p["short"], p["name"]))
        return render("inventory_list.html", c=c, props=props, tab="inventorius")

    @app.get("/inventorius/{lid}")
    def inventory_page(request: Request, lid: str):
        c = inv_who(request, lid)
        its = inv.items(S.db, lid)
        back = request.headers.get("referer", "")
        back = "/admin/inventorius" if c is None else ("/inventorius" if "/darbas/" not in back else back)
        return render("inventory_prop.html", c=c, pname=prop_name(lid), inv_groups=inv.grouped(its),
                      inv_url=f"/inventorius/{lid}", lid=lid, nshort=sum(1 for i in its if i.needs), back=back)

    @app.post("/inventorius/{lid}")
    def inventory_set(request: Request, lid: str, item: int = Form(...), value: int = Form(...)):
        c = inv_who(request, lid)
        res = inv.set_value(S.db, lid, item, value, cleaner_id=c["id"] if c else None, job_id=None, now=ctx.now())
        if res is None:
            raise HTTPException(404)
        it, alert = res
        if alert:
            S.queue(None, f"Trūksta: {it.name}", f"{_short(prop_name(lid))}\n{it.label}", "/admin/inventorius")
            S.log(None, c["id"] if c else None, f"inventorius: trūksta {it.name} ({it.label})")
        if request.headers.get("x-fetch"):
            return JSONResponse({"ok": True, "value": it.value, "label": it.label, "state": it.state, "hint": it.hint})
        return RedirectResponse(f"/inventorius/{lid}", status_code=303)

    # ---- chat about a cleaning ---------------------------------------------------------------
    def notify_now(cid: int | None, title: str, body: str, url: str, tag: str) -> None:
        """Chat messages go out at once in the daytime; at night they wait for the morning."""
        if is_quiet(ctx.now()):
            S.queue(cid, title, body, url)
        else:
            ctx.send_push(cid, {"cleaner_id": cid, "title": title, "body": body, "url": url, "tag": tag})

    async def save_chat_photo(rid: str, f) -> str | None:
        if not f or not getattr(f, "filename", None):
            return None
        data = await f.read()
        if not data or len(data) > MAX_PHOTO_BYTES:
            return None
        ext = Path(f.filename).suffix.lower()
        ext = ext if ext in {".jpg", ".jpeg", ".png", ".heic", ".webp"} else ".jpg"
        name = f"chat-{rid.replace(':', '_')}-{secrets.token_hex(6)}{ext}"
        (ctx.photo_dir / name).write_bytes(data)
        return name

    # ---- profile photos -------------------------------------------------------------------
    async def save_avatar(pid: int, f) -> bool:
        """A square, small JPEG from whatever the phone sent (turned upright, centre cut)."""
        from io import BytesIO
        from PIL import Image, ImageOps
        if not f or not getattr(f, "filename", None):
            return False
        data = await f.read()
        if not data or len(data) > MAX_PHOTO_BYTES:
            return False
        try:
            im = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
        except Exception:
            return False
        im = ImageOps.fit(im, (320, 320), Image.LANCZOS)
        name = f"avatar-{pid}-{secrets.token_hex(6)}.jpg"
        im.save(ctx.photo_dir / name, "JPEG", quality=85)
        old = S.set_avatar(pid, name)
        _av.clear()
        if old and old.startswith("avatar-"):
            (ctx.photo_dir / old).unlink(missing_ok=True)
        return True

    def drop_avatar(pid: int) -> None:
        old = S.set_avatar(pid, None)
        _av.clear()
        if old and old.startswith("avatar-"):
            (ctx.photo_dir / old).unlink(missing_ok=True)

    async def avatar_form(pid: int, request: Request) -> str:
        form = await request.form()
        if form.get("istrinti"):
            drop_avatar(pid)
            return "istrinta"
        return "ok" if await save_avatar(pid, form.get("photo")) else "klaida"

    @app.get("/zmogus/{pid}/nuotrauka")
    def avatar_file(request: Request, pid: int):
        if not (is_admin(request) or cleaner_or_redirect(request)):
            raise HTTPException(404)
        p = S.cleaner(pid)
        if not p or not p["avatar"]:
            raise HTTPException(404)
        return FileResponse(ctx.photo_dir / p["avatar"], headers={"Cache-Control": "private, max-age=31536000"})

    @app.post("/profilis/nuotrauka")
    async def my_avatar(request: Request):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        res = await avatar_form(c["id"], request)
        return RedirectResponse(f"/profilis?nuotrauka={res}", status_code=303)

    @app.post("/admin/nuotrauka")
    async def admin_my_avatar(request: Request):
        admin_guard(request)
        me = admin_person(request)
        if not me:
            return RedirectResponse("/admin/daugiau", status_code=303)
        res = await avatar_form(me, request)
        return RedirectResponse(f"/admin/daugiau?nuotrauka={res}", status_code=303)

    @app.post("/admin/valytojos/{cid}/nuotrauka")
    async def admin_person_avatar(request: Request, cid: int):
        """The administrator adds a photo for someone who can't do it themselves."""
        admin_guard(request)
        if not S.cleaner(cid):
            raise HTTPException(404)
        res = await avatar_form(cid, request)
        return RedirectResponse(f"/admin/valytojos/{cid}?nuotrauka={res}", status_code=303)

    def chat_feed(rid: str, after: int, by_admin: bool) -> JSONResponse:
        msgs = chat.thread(S.db, rid, after)
        if msgs:
            chat.mark_read(S.db, rid, by_admin, ctx.now())
        names = cleaner_names()
        out = []
        for m in msgs:
            d = chat.as_json(m, names)
            d["av"] = avatar_url(d["aid"] if d["admin"] else d["cid"])
            out.append(d)
        return JSONResponse({"messages": out,
                             "seen": chat.seen_upto(S.db, rid, by_admin)},
                            headers={"Cache-Control": "no-store"})

    @app.get("/darbas/{rid}/pokalbis")
    def chat_get(request: Request, rid: str, after: int = 0):
        c = cleaner_or_redirect(request)
        if not c:
            raise HTTPException(401)
        own_job(c, rid)
        return chat_feed(rid, after, by_admin=False)

    @app.post("/darbas/{rid}/pokalbis")
    async def chat_post(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            raise HTTPException(401)
        job = own_job(c, rid)
        form = await request.form()
        text = str(form.get("text") or "").strip()
        photo = await save_chat_photo(rid, form.get("photo"))
        if not text and not photo:
            raise HTTPException(400)
        chat.add(S.db, rid, c["id"], text, photo, ctx.now())
        notify_now(None, f"Žinutė: {c['name']} · {_short(job.listing_name)}", text or "Nuotrauka",
                   f"/admin/pokalbiai/{rid}", f"chat-{rid}")
        if request.headers.get("x-fetch"):
            return chat_feed(rid, int(form.get("after") or 0), by_admin=False)
        return RedirectResponse(f"/darbas/{rid}#pokalbis", status_code=303)

    @app.get("/admin/darbas/{rid}/pokalbis")
    def admin_chat_get(request: Request, rid: str, after: int = 0):
        admin_guard(request)
        return chat_feed(rid, after, by_admin=True)

    @app.post("/admin/darbas/{rid}/pokalbis")
    async def admin_chat_post(request: Request, rid: str):
        admin_guard(request)
        job = S.get(rid)
        if not job:
            raise HTTPException(404)
        form = await request.form()
        text = str(form.get("text") or "").strip()
        photo = await save_chat_photo(rid, form.get("photo"))
        if not text and not photo:
            raise HTTPException(400)
        chat.add(S.db, rid, None, text, photo, ctx.now(), admin_id=admin_person(request))
        if job.cleaner_id:
            notify_now(job.cleaner_id, f"Žinutė · {_short(job.listing_name)}", text or "Nuotrauka",
                       f"/darbas/{rid}#pokalbis", f"chat-{rid}")
        if request.headers.get("x-fetch"):
            return chat_feed(rid, int(form.get("after") or 0), by_admin=True)
        return RedirectResponse(f"/admin/darbas/{rid}#pokalbis", status_code=303)

    @app.get("/zinute/{mid}/foto")
    def chat_photo(request: Request, mid: int):
        row = S.db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
        if not row or not row["photo"]:
            raise HTTPException(404)
        if not is_admin(request):
            c = cleaner_or_redirect(request)
            rid = row["reservation_id"]
            if rid.startswith("task-"):
                x = tk.get(S.db, int(rid[5:]))
                ok = c and x and x.has(c["id"])
            else:
                job = S.get(rid)
                ok = c and job and job.cleaner_id == c["id"]
            if not ok:
                raise HTTPException(404)
        return FileResponse(ctx.photo_dir / row["photo"])

    def chat_meta(rid: str) -> dict | None:
        """Title, photo, people and links of one conversation (a cleaning or a task)."""
        if rid.startswith("task-") and rid[5:].isdigit():
            x = tk.get(S.db, int(rid[5:]))
            if not x:
                return None
            return {"rid": rid, "kind": "task", "title": x.title, "lid": x.listing_id,
                    "place": _short(prop_name(x.listing_id)) if x.listing_id else "Administravimas",
                    "who": x.who or "nepriskirta", "open": f"/admin/uzduotys/{x.id}", "open_label": "Užduotis",
                    "url": f"/admin/uzduotys/{x.id}/pokalbis", "when": x.plan_from, "done": not x.open}
        job = S.get(rid)
        if not job:
            return None
        return {"rid": rid, "kind": "job", "title": _short(job.listing_name), "lid": job.listing_id,
                "place": lt_date(job.window_start.date()) + job.window_start.strftime(", %H:%M"),
                "who": cleaner_names().get(job.cleaner_id, "nepriskirta") if job.cleaner_id else "nepriskirta",
                "open": f"/admin/darbas/{rid}", "open_label": "Valymas", "url": f"/admin/darbas/{rid}/pokalbis",
                "when": job.window_start, "done": job.status == "baigta"}

    @app.get("/admin/pokalbiai")
    def admin_inbox(request: Request, rodyti: str = "visi"):
        admin_guard(request)
        rows = chat.inbox(S.db, limit=200)
        if not phone(request):
            return render("admin_inbox.html", page="chat", rows=rows, short=_short)
        items = []
        me_ = admin_person(request)
        names = cleaner_names()
        for r in rows:
            meta = chat_meta(r["reservation_id"])
            if not meta:
                continue
            by_admin = r["last_from"] is None
            own = by_admin and (r["last_admin"] == me_ if me_ else not r["last_admin"])
            items.append({**meta, "unread": r["unread"], "mine": own,
                          "by": (names.get(r["last_admin"]) or "Administratorius") if by_admin and not own else "",
                          "text": r["last_text"] or ("Nuotrauka" if r["last_photo"] else ""), "photo": bool(r["last_photo"]),
                          "at": datetime.fromisoformat(r["last_at"])})
        mine = my_listings(request)
        hidden = 0
        if mine is not None:
            me = admin_person(request)
            n_all = len(items)
            items = [i for i in items if rid_in_scope(i["rid"], mine, me)]
            hidden = n_all - len(items)
        counts = {"visi": len(items), "neskaityti": sum(1 for i in items if i["unread"]),
                  "valymai": sum(1 for i in items if i["kind"] == "job"), "uzduotys": sum(1 for i in items if i["kind"] == "task")}
        if rodyti == "neskaityti":
            items = [i for i in items if i["unread"]]
        elif rodyti in ("valymai", "uzduotys"):
            items = [i for i in items if i["kind"] == ("job" if rodyti == "valymai" else "task")]
        said = dict(S.db.execute("SELECT reservation_id, GROUP_CONCAT(text, ' ') FROM messages WHERE text IS NOT NULL "
                                 "AND text != '' GROUP BY reservation_id"))   # search finds any message, not just the last
        for i in items:
            i["q"] = " ".join([*(str(i.get(k) or "") for k in ("title", "who", "place")), (said.get(i["rid"]) or i["text"] or "")[:4000]]).lower()
        who_opts = sorted({i["who"] for i in items if i.get("who")}, key=lambda w: (w == "nepriskirta", w))
        return render("admin_inbox_m.html", atab="pokalbiai", items=items, counts=counts, rodyti=rodyti,
                      who_opts=who_opts, hidden=hidden, today=ctx.now().date())

    @app.get("/admin/pokalbiai/{rid}")
    def admin_chat_page(request: Request, rid: str):
        admin_guard(request)
        meta = chat_meta(rid)
        if not meta:
            raise HTTPException(404)
        notifs.mark_read(S.db, None, ctx.now(), url_prefix=f"/admin/pokalbiai/{rid}")
        return render("admin_chat_m.html", m=meta, today=ctx.now().date())

    async def save_photos(rid: str, files: list[UploadFile], kind: str) -> None:
        for f in files or []:
            if not f or not f.filename:
                continue
            data = await f.read()
            if not data or len(data) > MAX_PHOTO_BYTES:
                continue
            ext = Path(f.filename).suffix.lower()
            ext = ext if ext in {".jpg", ".jpeg", ".png", ".heic", ".webp"} else ".jpg"
            name = f"{rid.replace(':', '_')}-{secrets.token_hex(6)}{ext}"
            (ctx.photo_dir / name).write_bytes(data)
            S.add_photo(rid, name, kind)

    @app.post("/darbas/{rid}/nuotrauka")
    async def photo(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        own_job(c, rid)
        form = await request.form()
        await save_photos(rid, form.getlist("photo"), "job")
        return RedirectResponse(f"/darbas/{rid}#nuotraukos", status_code=303)

    @app.get("/darbas/{rid}/problema")
    def problem_page(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        return render("problem.html", c=c, job=own_job(c, rid))

    @app.post("/darbas/{rid}/problema")
    async def problem(request: Request, rid: str):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        job = own_job(c, rid)
        form = await request.form()
        kind = str(form.get("kind") or "Kita")[:80]
        text = str(form.get("note") or "").strip()[:1000]
        note = kind + (f": {text}" if text else "")
        S.set_status(rid, "problema", c["id"], note=note)
        await save_photos(rid, form.getlist("photo"), "problem")
        p = message(None, f"Problema ({c['name']}): {note}", job, url=f"/admin/darbas/{rid}", tag=f"problem-{rid}")
        ctx.send_push(None, p.__dict__)
        return render("done.html", title="Pranešta", text="Linas gavo jūsų žinutę ir susisieks.",
                      back=f"/darbas/{rid}")

    @app.get("/nuotrauka/{pid}")
    def photo_file(request: Request, pid: int):
        row = S.db.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(404)
        if not is_admin(request):
            c = cleaner_or_redirect(request)
            rid = row["reservation_id"]
            if rid.startswith("task-"):
                x = tk.get(S.db, int(rid[5:]))
                ok = c and x and can_see_task(c, x)
            else:
                job = S.get(rid)
                ok = c and job and job.cleaner_id == c["id"]
            if not ok:
                raise HTTPException(404)
        return FileResponse(ctx.photo_dir / row["filename"])

    # ---- push subscription -------------------------------------------------------------------
    @app.post("/api/push")
    async def push_subscribe(request: Request):
        s = session(request)
        if not s:
            raise HTTPException(401)
        body = await request.json()
        try:
            S.save_sub(body["endpoint"], body["keys"]["p256dh"], body["keys"]["auth"], s["cleaner_id"])
        except (KeyError, TypeError):
            raise HTTPException(400)
        return {"ok": True}

    @app.post("/api/push/test")
    def push_test(request: Request):
        s = session(request)
        if not s:
            raise HTTPException(401)
        n = ctx.send_push(s["cleaner_id"], test_message())
        return {"sent": n}

    # ---- admin -----------------------------------------------------------------------------------
    @app.get("/admin/prisijungti")
    def admin_login_page(klaida: int = 0):
        return render("login.html", error=klaida == 1, pw_error=klaida == 2, admin_mode=True)

    @app.post("/admin/prisijungti")
    def admin_login(request: Request, password: str = Form(...)):
        if throttled(request) or not ctx.admin_password or not hmac.compare_digest(
                password.encode(), ctx.admin_password.encode()):
            fail(request)
            return RedirectResponse("/admin/prisijungti?klaida=2", status_code=303)
        return login_response(None, "/admin")

    @app.post("/admin/as-pin")
    def admin_identify(request: Request, pin: str = Form(""), back: str = Form("/admin/daugiau")):
        """A password login says who it is by typing that person's own PIN (no picking from a list)."""
        admin_guard(request)
        back = back if back.startswith("/admin") else "/admin/daugiau"
        back = back.replace("?pinklaida=1", "").replace("&pinklaida=1", "")
        row = None if throttled(request) else S.db.execute(
            "SELECT * FROM cleaners WHERE pin_hash=? AND active=1", (ctx.pin_hash(pin.strip()),)).fetchone()
        if not row or "admin" not in tk.roles_of(row):
            fail(request)
            return RedirectResponse(back + ("&" if "?" in back else "?") + "pinklaida=1", status_code=303)
        S.set_session_person(request.cookies.get(COOKIE), row["id"])
        S.log(None, row["id"], "patvirtino tapatybę PIN kodu")
        return RedirectResponse(back, status_code=303)

    def admin_guard(request: Request):
        if not is_admin(request):
            raise HTTPException(303, headers={"Location": "/admin/prisijungti"})

    def phone(request: Request) -> bool:
        """Admin pages in the phone app style (like the cleaners' app) on phones; a switch overrides."""
        pick = request.cookies.get(VIEW_COOKIE)
        if pick in ("pilnas", "telefonas"):
            return pick == "telefonas"
        ua = request.headers.get("user-agent", "")
        return "Mobi" in ua or "iPhone" in ua or ("Android" in ua and "Tablet" not in ua)

    @app.get("/admin/vaizdas")
    def admin_view(request: Request, v: str = "pilnas"):
        admin_guard(request)
        r = RedirectResponse("/admin", status_code=303)
        r.set_cookie(VIEW_COOKIE, "telefonas" if v == "telefonas" else "pilnas", max_age=365 * 24 * 3600,
                     httponly=True, samesite="lax", secure=ctx.secure_cookies)
        return r

    @app.get("/admin/apimtis")
    def admin_scope(request: Request, v: str = "visi", back: str = "/admin"):
        """The "Mano butai / Visi" switch in the admin header."""
        admin_guard(request)
        r = RedirectResponse(back if back.startswith("/admin") else "/admin", status_code=303)
        r.set_cookie(SCOPE_COOKIE, "mano" if v == "mano" else "visi", max_age=365 * 24 * 3600, httponly=True,
                     samesite="lax", secure=ctx.secure_cookies)
        return r

    @app.post("/admin/objektai/{lid}/admin")
    async def admin_property_admin(request: Request, lid: str):
        """Which administrators look after this apartment (none: everyone sees it)."""
        admin_guard(request)
        form = await request.form()
        ok = {p["id"] for p in admin_people()}
        ids = [int(v) for v in form.getlist("admin_id") for v in str(v).split(",") if v.isdigit() and int(v) in ok]
        S.set_property_admins(S.canonical(lid), ids)
        return RedirectResponse(f"/admin/objektai#{S.canonical(lid)}", status_code=303)

    @app.get("/admin/daugiau")
    def admin_more(request: Request):
        admin_guard(request)
        return render("admin_more.html", atab="daugiau", ph=phone(request))

    # ---- big events (Renginiai): information for setting prices early ----------------------
    @app.get("/admin/renginiai")
    def admin_events(request: Request, r: str = "", ok: str = ""):
        admin_guard(request)
        today = ctx.now().date()
        rows = []
        for e in events.upcoming(S.db, today, include_hidden=True):
            start = date.fromisoformat(e["start_date"])
            reg = region_of(e["city"])
            if r and reg != r:
                continue
            rows.append({"e": e, "start": start, "end": date.fromisoformat(e["end_date"]), "region": reg,
                         "days": (start - today).days, "free": events.free_count(S, e["city"], start, today)})
        shown = [x for x in rows if not x["e"]["hidden"]]
        months: list[tuple[str, list]] = []
        for x in shown:
            label = f"{MONTHS_NOM[x['start'].month - 1]} {x['start'].year}"
            if not months or months[-1][0] != label:
                months.append((label, []))
            months[-1][1].append(x)
        kw = dict(months=months, hidden=[x for x in rows if x["e"]["hidden"]], region=r, ok=ok,
                  regions=["Vilnius", "Kaunas", "Pajūris"], sources=events.sources(S.db),
                  ignore=S.meta("events_ignore") if S.meta("events_ignore") is not None else events.DEFAULT_IGNORE,
                  venues="\n".join(f"{n} = {c}" for n, c in events.venues(S.db)),
                  last=S.meta("events_date") or "", WD=["Pr", "An", "Tr", "Kt", "Pn", "Št", "Sk"],
                  remind_days=events.REMIND_DAYS, can_check=ctx.check_events is not None)
        if phone(request):
            return render("admin_events_m.html", atab="daugiau", **kw)
        return render("admin_events.html", page="events", **kw)

    def events_back(form, eid: int | None = None) -> RedirectResponse:
        reg = str(form.get("r") or "")
        q = f"?r={quote(reg)}" if reg in ("Vilnius", "Kaunas", "Pajūris") else ""
        return RedirectResponse(f"/admin/renginiai{q}" + (f"#e{eid}" if eid else ""), status_code=303)

    @app.post("/admin/renginiai/{eid}/{what}")
    async def admin_event_flag(request: Request, eid: int, what: str):
        admin_guard(request)
        form = await request.form()
        e = events.get(S.db, eid)
        if not e or what not in ("kainos", "slepti"):
            raise HTTPException(404)
        flag = "prices_done" if what == "kainos" else "hidden"
        events.set_flag(S.db, eid, flag, not e[flag])
        return events_back(form, eid)

    @app.post("/admin/renginiai")
    async def admin_event_add(request: Request):
        """An event typed in by hand (heard about it before any ticket site)."""
        admin_guard(request)
        form = await request.form()
        title, city = str(form.get("title") or "").strip(), str(form.get("city") or "").strip()
        try:
            start = date.fromisoformat(str(form.get("start") or ""))
            end = date.fromisoformat(str(form.get("end") or "")) if form.get("end") else start
        except ValueError:
            return RedirectResponse("/admin/renginiai?ok=klaida#prideti", status_code=303)
        if not title or not city or end < start:
            return RedirectResponse("/admin/renginiai?ok=klaida#prideti", status_code=303)
        eid = events.save(S.db, events.Found(title[:160], start, end, str(form.get("url") or "").strip()[:500]),
                          city, str(form.get("venue") or "").strip()[:80], None, ctx.now())
        return RedirectResponse("/admin/renginiai" + (f"#e{eid}" if eid else "?ok=yra"), status_code=303)

    @app.post("/admin/renginiai-saltiniai")
    async def admin_event_sources(request: Request):
        """Add or remove a page to read, change the words to skip, or read all pages now."""
        admin_guard(request)
        form = await request.form()
        act = str(form.get("act") or "")
        if act == "prideti":
            name, city, url = (str(form.get(k) or "").strip() for k in ("name", "city", "url"))
            if not (name and (city or form.get("popular")) and url.startswith(("https://", "http://"))):
                return RedirectResponse("/admin/renginiai?ok=klaida#saltiniai", status_code=303)
            events.add_source(S.db, name[:80], city[:40], url[:500], bool(form.get("popular")))
        elif act == "istrinti" and str(form.get("id") or "").isdigit():
            events.delete_source(S.db, int(str(form.get("id"))))
        elif act == "zodziai":
            S.set_meta("events_ignore", str(form.get("ignore") or "")[:500])
        elif act == "vietos":
            S.set_meta("events_venues", str(form.get("venues") or "")[:3000])
        elif act == "tikrinti" and ctx.check_events:
            ctx.check_events()
            return RedirectResponse("/admin/renginiai?ok=tikrinu#saltiniai", status_code=303)
        return RedirectResponse("/admin/renginiai#saltiniai", status_code=303)

    def admin_planned(start: date, end: date, ids: set[str] | None) -> dict[date, list[dict]]:
        """Beyond the job horizon: every check-out is a planned cleaning (from stored reservations)."""
        if end < start:
            return {}
        lo, _ = day_bounds(start)
        _, hi = day_bounds(end)
        stays = unit_stays(S.stays_overlapping(lo, hi + timedelta(days=45),
                                               listing_ids=None if ids is None else S.expand(ids)))
        by_listing: dict[str, list] = {}
        for st in stays:
            by_listing.setdefault(st.listing_id, []).append(st)
        out: dict[date, list[dict]] = {}
        for st in stays:
            day_ = st.check_out.date()
            if not start <= day_ <= end or (ids is not None and st.listing_id not in ids):
                continue
            following = [n for n in by_listing[st.listing_id] if n.id != st.id and n.check_in >= st.check_out]
            nxt_stay = min(following, key=lambda n: n.check_in, default=None)
            out.setdefault(day_, []).append({"stay": st, "next": nxt_stay,
                                             "same_day": bool(nxt_stay and nxt_stay.check_in.date() == day_)})
        for v in out.values():
            v.sort(key=lambda p: (p["stay"].check_out, p["stay"].listing_name))
        return out

    def admin_day(request: Request, day: date, region: str):
        """The phone Lenta: the cleaners' Darbai page, for the whole team."""
        now = ctx.now()
        today = now.date()
        first, last = today - timedelta(days=14), today + timedelta(days=BROWSE_DAYS)
        horizon = today + timedelta(days=JOB_HORIZON_DAYS)
        listings = S.listings()
        regions = sorted({region_of(l["city"]) for l in listings if l["city"]})
        ids = {l["listing_id"] for l in listings if region_of(l["city"]) == region} if region else None
        mine = my_listings(request)
        if mine is not None:
            ids = {l["listing_id"] for l in listings if l["listing_id"] in mine and (ids is None or l["listing_id"] in ids)}

        def keep(j: Job) -> bool:
            return (not region or region_of(j.city) == region) and (mine is None or j.listing_id in mine)

        lo, _ = day_bounds(first)
        _, hi = day_bounds(min(last, horizon + timedelta(days=1)))
        everything = [j for j in S.jobs_between(lo, hi) if keep(j)]
        cnt: dict[date, list[int]] = {}  # day -> [all, left, problems or unassigned]
        for j in everything:
            k = cnt.setdefault(j.window_start.date(), [0, 0, 0])
            k[0] += 1
            k[1] += j.status != "baigta"
            k[2] += j.status == "problema" or (j.cleaner_id is None and j.status != "baigta")
        planned_by_day = admin_planned(horizon, last, ids)
        strip = []
        for i in range((last - first).days + 1):
            d_ = first + timedelta(days=i)
            plan = d_ >= horizon
            n, left, bad = (len(planned_by_day.get(d_, [])), 0, 0) if plan else cnt.get(d_, (0, 0, 0))
            strip.append({"day": d_, "n": n, "left": left, "bad": bad, "plan": plan, "today": d_ == today,
                          "on": d_ == day, "past": d_ < today})

        jobs = sorted((j for j in S.jobs_between(*day_bounds(day), include_cancelled=True) if keep(j)),
                      key=lambda j: (j.status == "atsaukta", j.window_start, j.listing_name))
        live = [j for j in jobs if j.status != "atsaukta"]
        done = sum(1 for j in live if j.status == "baigta")
        names = cleaner_names()
        start, _ = day_bounds(today)
        attention = [j for j in S.jobs_between(start, start + timedelta(days=14)) if keep(j) and (
            j.status == "problema" or j.cleaner_id is None
            or timeoff.is_off(S.db, j.cleaner_id, j.window_start.date())
            or (j.acked_at is None and j.last_notified_at and now - j.last_notified_at > timedelta(minutes=30)))]
        why = {}
        teams = S.teams()
        for j in attention:
            why[j.reservation_id] = ("Problema" if j.status == "problema" else
                                     ("Niekas dar nepaėmė" if len(teams.get(S.canonical(j.listing_id), [])) > 1 else "Nepriskirta")
                                     if j.cleaner_id is None
                                     else f"{names.get(j.cleaner_id, '')} nedirba"
                                     if timeoff.is_off(S.db, j.cleaner_id, j.window_start.date())
                                     else f"{names.get(j.cleaner_id, '')} dar nematė")
        lname = {l["listing_id"]: l["listing_name"] for l in listings}
        visits = [x for x in tk.listing(S.db, limit=500) if x.status != "atsaukta" and x.plan_from
                  and x.plan_from.date() == day and (ids is None or x.listing_id in ids)]
        msgs = {r[0]: r[1] for r in S.db.execute(
            "SELECT reservation_id, COUNT(*) FROM messages WHERE cleaner_id IS NOT NULL AND read_at IS NULL "
            "GROUP BY reservation_id")}
        return render("admin_day.html", atab="lenta", day=day, today=today, first=first, last=last, strip=strip,
                      jobs=jobs, done=done, total=len(live), left=len(live) - done,
                      unassigned=sum(1 for j in live if j.cleaner_id is None and j.status != "baigta"),
                      unseen=sum(1 for j in live if j.cleaner_id and not j.acked_at and j.status != "baigta"),
                      problems=sum(1 for j in live if j.status == "problema"),
                      names=names, nxt={j.reservation_id: S.get_stay(j.next_reservation_id) for j in live},
                      outs={j.reservation_id: S.get_stay(j.reservation_id) for j in live},
                      planned=planned_by_day.get(day, []) if day >= horizon else [],
                      attention=attention, why=why, visits=visits, lname=lname, msgs=msgs,
                      regions=regions if len(regions) > 1 else [], region=region, ovs=overrides.all_(S.db),
                      prev=day - timedelta(days=1) if day > first else None,
                      next=day + timedelta(days=1) if day < last else None,
                      base="/admin?" + (f"regionas={quote(region)}&" if region else "") + "d=",
                      last_sync=S.meta("last_sync"), last_sync_error=S.meta("last_sync_error"),
                      names_n=S.db.execute("SELECT COUNT(*), SUM(guest_name != '') FROM stays WHERE status != 'canceled' "
                                           "AND check_out >= ?", (today.isoformat(),)).fetchone())

    @app.get("/admin")
    def admin_board(request: Request, diena: str | None = None, regionas: str = "", d: str | None = None):
        admin_guard(request)
        today = ctx.now().date()
        if phone(request):
            return admin_day(request, parse_day(d or diena, today, lo=-14, hi=BROWSE_DAYS), regionas)
        try:
            d = date.fromisoformat(diena or d) if (diena or d) else today
        except ValueError:
            d = today
        jobs = S.jobs_between(*day_bounds(d), include_cancelled=True)
        regions = sorted({region_of(j.city) for j in jobs})
        if regionas:
            jobs = [j for j in jobs if region_of(j.city) == regionas]
        cleaners = {c["id"]: c for c in S.cleaners(include_inactive=True, include_deleted=True)}
        # Attention list: across the next 14 days
        start, _ = day_bounds(today)
        upcoming = S.jobs_between(start, start + timedelta(days=14))
        now = ctx.now()
        attention = [j for j in upcoming if j.status == "problema"
                     or timeoff.is_off(S.db, j.cleaner_id, j.window_start.date())
                     or (j.cleaner_id is None)
                     or (j.acked_at is None and j.last_notified_at and now - j.last_notified_at > timedelta(minutes=30))]
        off_ids = {j.reservation_id for j in attention if timeoff.is_off(S.db, j.cleaner_id, j.window_start.date())}
        counts = {s: sum(1 for j in jobs if j.status == s) for s in
                  ("naujas", "priimta", "vyksta", "baigta", "problema", "atsaukta")}
        return render("admin_board.html", jobs=jobs, day=d, today=today, regions=regions, region=regionas,
                      cleaners=cleaners, active_cleaners=job_cleaners(), attention=attention, counts=counts, off_ids=off_ids,
                      prev=d - timedelta(days=1), next=d + timedelta(days=1), last_sync=S.meta("last_sync"),
                      last_sync_error=S.meta("last_sync_error"), ovs=overrides.all_(S.db),
                      notes={j.reservation_id: [(w, st.cleaner_note) for w, st in
                                                (("Išvykstantys", S.get_stay(j.reservation_id)),
                                                 ("Atvykstantys", S.get_stay(j.next_reservation_id)))
                                                if st is not None and st.cleaner_note]
                             for j in jobs if j.status != "atsaukta"})

    def name_bars(rows) -> None:
        """Admin calendars: reservation bars carry the guest's name, like in Guesty."""
        for r in rows:
            for b in r.bars:
                if b.stay.guest_name:
                    b.label = b.stay.guest_name
                b.job_label = "Atidaryti valymą"

    def admin_chunk(start: date, region: str, rodyti: str, mine: set[str] | None = None) -> tuple:
        """Two weeks of the whole-farm calendar: every apartment, cleanings with who cleans, tasks."""
        today = ctx.now().date()
        names = cleaner_names()
        listings = [l for l in S.listings() if (not region or region_of(l["city"]) == region)
                    and (mine is None or l["listing_id"] in mine)]
        ids = {l["listing_id"] for l in listings}
        lo = datetime.combine(start, dtime(0), tzinfo=TZ)
        hi = lo + timedelta(days=CHUNK)
        stays = unit_stays(S.stays_overlapping(lo, hi, listing_ids=S.expand(ids)))
        jobs = S.jobs_between(lo, hi, include_cancelled=True) if rodyti != "uzduotys" else []
        marks = task_marks(lambda x: True, lambda x: f"/admin/uzduotys/{x.id}") if rodyti != "valymai" else []
        cols, rows = cal.build(listings, stays, jobs, start, today=today, region_of=region_of, show_cancelled=True,
                         job_url=lambda j: f"/admin/darbas/{j.reservation_id}", tasks=marks, days=CHUNK,
                         marker_label=lambda j: names.get(j.cleaner_id, "nepriskirta") if j.cleaner_id else "nepriskirta",
                         label_all=True, clip_right=False, occupancy_only=rodyti == "uzduotys",
                         planned_from=today + timedelta(days=JOB_HORIZON_DAYS) if rodyti != "uzduotys" else None,
                         planned_url=lambda st: f"/admin?d={st.check_out.date().isoformat()}")
        name_bars(rows)
        return cols, rows

    def cal_style(request: Request) -> str:
        v = request.cookies.get(CALSTYLE_COOKIE, "")
        return v if v in ("dabar", "ramus", "juosta") else "ramus"

    @app.get("/admin/kalendorius/stilius")
    def admin_cal_style(request: Request, v: str = "dabar"):
        admin_guard(request)
        r = RedirectResponse("/admin/kalendorius", status_code=303)
        r.set_cookie(CALSTYLE_COOKIE, v if v in ("dabar", "ramus", "juosta") else "ramus", max_age=365 * 24 * 3600,
                     httponly=True, samesite="lax", secure=ctx.secure_cookies)
        return r

    @app.get("/admin/kalendorius/dalis")
    def admin_calendar_chunk(request: Request, nuo: str, regionas: str = "", rodyti: str = "visi"):
        admin_guard(request)
        today = ctx.now().date()
        try:
            start = date.fromisoformat(nuo)
        except ValueError:
            raise HTTPException(400)
        lo, hi = chunk_bounds(today)
        if not lo <= start <= hi:
            return Response(status_code=204)
        cols, rows = admin_chunk(start, regionas, rodyti, my_listings(request))
        return render("_cal_chunk.html", chunk={"start": start, "cols": cols, "rows": rows}, today=today,
                      chunk_days=CHUNK, fragments=True, occ=rodyti == "uzduotys", admin_names=True,
                      cal_style=cal_style(request))

    @app.get("/admin/kalendorius")
    def admin_calendar(request: Request, nuo: str | None = None, regionas: str = "", rodyti: str = "visi"):
        admin_guard(request)
        today = ctx.now().date()
        if rodyti not in ("visi", "valymai", "uzduotys"):
            rodyti = "visi"
        if phone(request):
            starts = [today - timedelta(days=CHUNK), today, today + timedelta(days=CHUNK)]
            chunks = []
            mine = my_listings(request)
            for st_ in starts:
                cols, rows = admin_chunk(st_, regionas, rodyti, mine)
                chunks.append({"start": st_, "cols": cols, "rows": rows, "by_id": {r.listing_id: r for r in rows}})
            seen: dict[str, set[str]] = {}
            for ch in chunks:
                for r in ch["rows"]:
                    ids_ = seen.setdefault(r.listing_id, set())
                    r.bars = [b for b in r.bars if b.stay.id not in ids_]
                    ids_.update(b.stay.id for b in r.bars)
            lo, hi = chunk_bounds(today)
            regions = sorted({region_of(l["city"]) for l in S.listings() if l["city"]})
            return render("admin_cal_m.html", atab="kalendorius", admin_names=True, cal_style=cal_style(request), chunks=chunks, rows=chunks[0]["rows"], today=today,
                          chunk_days=CHUNK, min_start=lo, max_start=hi, occ=rodyti == "uzduotys", rodyti=rodyti,
                          regions=regions if len(regions) > 1 else [], region=regionas,
                          src=f"/admin/kalendorius/dalis?regionas={quote(regionas)}&rodyti={rodyti}&nuo=")
        start = parse_day(nuo, today)
        ids = None
        regions = sorted({region_of(l["city"]) for l in S.listings()})
        if regionas:
            ids = {l["listing_id"] for l in S.listings() if region_of(l["city"]) == regionas}
        marks = task_marks(lambda x: True, lambda x: f"/admin/uzduotys/{x.id}") if rodyti != "valymai" else []
        cols, rows, ti = calendar_view(start, ids, lambda j: f"/admin/darbas/{j.reservation_id}",
                                       tasks=marks, jobs_too=rodyti != "uzduotys")
        name_bars(rows)
        return render("admin_calendar.html", page="calendar", show_channel=True, admin_names=True, cols=cols, rows=rows, today_index=ti, grouped=True,
                      rodyti=rodyti,
                      start=start, today=today, prev=start - timedelta(days=7), next=start + timedelta(days=7),
                      regions=regions, region=regionas)

    @app.get("/admin/darbas/{rid}")
    def admin_job(request: Request, rid: str):
        admin_guard(request)
        job = S.get(rid)
        if not job:
            raise HTTPException(404)
        log = list(S.db.execute("SELECT * FROM log WHERE reservation_id=? ORDER BY at DESC", (rid,)))
        notifs.mark_read(S.db, None, ctx.now(), url_prefix=f"/admin/darbas/{rid}")
        marks = json.loads(day_marks_json(job.listing_id))
        d0 = max(ctx.now().date(), job.window_start.date())
        move_opts = []
        for k in range(4):
            dd = d0 + timedelta(days=k)
            m = marks.get(dd.isoformat(), {})
            move_opts.append({"iso": dd.isoformat(), "wd": ["Pr", "An", "Tr", "Kt", "Pn", "Št", "Sk"][dd.weekday()],
                              "md": dd.strftime("%m-%d"), "k": m.get("k", "free"), "t": m.get("t", ""),
                              "rel": rel_day(dd, ctx.now().date())})
        return render("admin_job_m.html" if phone(request) else "admin_job.html", move_opts=move_opts, show_names=True,
                      cl_last=S.db.execute("SELECT * FROM messages WHERE reservation_id=? ORDER BY id DESC LIMIT 1", (rid,)).fetchone(),
                      cl_unread=S.db.execute("SELECT COUNT(*) FROM messages WHERE reservation_id=? AND cleaner_id IS NOT NULL "
                                             "AND read_at IS NULL", (rid,)).fetchone()[0],
                      address=S.addresses().get(job.listing_id), visits=tasks_for_job(job), cover_lid=S.canonical(job.listing_id),
                      cleaner_name=cleaner_names().get(job.cleaner_id) if job.cleaner_id else None, job=job, show_channel=True, checks=S.checks(rid), photos=S.photos(rid), log=log,
                      out_stay=S.get_stay(job.reservation_id), in_stay=S.get_stay(job.next_reservation_id),
                      cleaners={c["id"]: c for c in S.cleaners(include_inactive=True, include_deleted=True)},
                      active_cleaners=job_cleaners(), ov=overrides.get(S.db, rid), REASONS=overrides.REASONS,
                      move_day=(job.window_start.date() + timedelta(days=1)).isoformat(),
                      today=ctx.now().date(), times=[f"{h:02d}:{m}" for h in range(7, 23) for m in ("00", "30")],
                      next_in=job.window_end if job.next_reservation_id else None,
                      clean=cleanings.get(S.db, rid), pay_url=f"/admin/darbas/{rid}", me_admin=True,
                      pay_locked=bool(request.query_params.get("uzrakinta")), stays_on=cleanings.guest_stays(S, job),
                      bad_move=bool(request.query_params.get("klaida")), done=request.query_params.get("ok", ""),
                      day_marks=day_marks_json(job.listing_id))

    def tell_cleaner(job: Job, kind: str) -> None:
        """The cleaner hears about an admin change like about a Guesty change: one push, then it waits."""
        job.change_kind = kind
        job.acked_at, job.notify_count, job.last_notified_at, job.admin_alerted = None, 0, None, False
        if not job.cleaner_id:
            job.acked_at = ctx.now()

    @app.post("/admin/darbas/{rid}/perkelti")
    def admin_move(request: Request, rid: str, diena: str = Form(...), nuo: str = Form("11:00"), iki: str = Form("")):
        admin_guard(request)
        job = S.get(rid)
        ov0 = overrides.get(S.db, rid)
        if not job or job.status == "baigta" or (job.status == "atsaukta" and not ov0):
            raise HTTPException(404)
        try:
            d = date.fromisoformat(diena)
            a = datetime.combine(d, dtime.fromisoformat(nuo), tzinfo=TZ)
            b = datetime.combine(d, dtime.fromisoformat(iki), tzinfo=TZ) if iki else None
        except ValueError:
            return RedirectResponse(f"/admin/darbas/{rid}?klaida=1#keisti", status_code=303)
        if b is None or b <= a:
            # Until the next guests arrive, or the end of that day.
            nxt = job.window_end if job.next_reservation_id else None
            b = nxt if nxt and nxt > a else datetime.combine(d, dtime(20, 0), tzinfo=TZ)
        ov = overrides.get(S.db, rid)
        orig = (ov.orig_start, ov.orig_end) if ov else (job.window_start, job.window_end)
        overrides.save(S.db, rid, "move", orig_start=orig[0], orig_end=orig[1], now=ctx.now(), start=a, end=b)
        was_off = job.status == "atsaukta"
        job.window_start, job.window_end = a, b
        if was_off:
            job.status, job.note = "naujas", None
        tell_cleaner(job, "naujas" if was_off else "data")
        S.upsert(job)
        S.log(rid, None, f"perkelta į {a:%m-%d %H:%M}–{b:%H:%M}")
        return RedirectResponse(f"/admin/darbas/{rid}?ok=perkelta", status_code=303)

    @app.post("/admin/darbas/{rid}/nereikia")
    def admin_skip(request: Request, rid: str, priezastis: str = Form("nereikia"), pastaba: str = Form(""),
                   back: str = Form("")):
        admin_guard(request)
        job = S.get(rid)
        ov = overrides.get(S.db, rid)
        if not job or (job.status == "atsaukta" and not ov):
            raise HTTPException(404)
        if cleanings.get(S.db, rid).payments:
            return pay_locked(rid)
        skip_cleaning(job, priezastis, pastaba, None)
        return RedirectResponse(back if back.startswith("/admin") else f"/admin/darbas/{rid}?ok=nereikia", status_code=303)

    def pay_locked(rid: str) -> RedirectResponse:
        return RedirectResponse(f"/admin/darbas/{rid}?uzrakinta=1#atlygis", status_code=303)

    def skip_cleaning(job: Job, reason: str, note: str, by: int | None) -> None:
        """Mark a cleaning as not needed; `by` is the cleaner who says so (None: an administrator)."""
        rid, ov = job.reservation_id, overrides.get(S.db, job.reservation_id)
        orig = (ov.orig_start, ov.orig_end) if ov else (job.window_start, job.window_end)
        overrides.save(S.db, rid, "skip", orig_start=orig[0], orig_end=orig[1], now=ctx.now(),
                       reason=reason if reason in overrides.REASONS else "kita", note=note[:300])
        past = job.status == "baigta" or job.window_start.date() < ctx.now().date()
        job.status, job.note = "atsaukta", overrides.get(S.db, rid).reason_text
        if by is None and not past:
            tell_cleaner(job, "atsauktas")
        else:   # she said it herself, or the day is over: no news to her
            job.change_kind, job.acked_at = "atsauktas", ctx.now()
        S.upsert(job)
        S.log(rid, by, f"valymo nereikia: {job.note}")

    @app.post("/admin/darbas/{rid}/priedas")
    async def admin_extra_add(request: Request, rid: str):
        admin_guard(request)
        if not S.get(rid):
            raise HTTPException(404)
        extra_from_form(rid, await request.form(), None)
        return RedirectResponse(f"/admin/darbas/{rid}#atlygis", status_code=303)

    @app.post("/admin/darbas/{rid}/priedas/{xid}/istrinti")
    def admin_extra_delete(request: Request, rid: str, xid: int):
        admin_guard(request)
        cleanings.delete_extra(S.db, rid, xid)
        S.log(rid, None, "priedas ištrintas")
        return RedirectResponse(f"/admin/darbas/{rid}#atlygis", status_code=303)

    @app.post("/admin/darbas/{rid}/kaina")
    def admin_clean_price(request: Request, rid: str, price: str = Form("")):
        admin_guard(request)
        if not S.get(rid):
            raise HTTPException(404)
        value = money(price)
        if value is not None or not price.strip():
            cleanings.set_price(S.db, rid, value)
            S.log(rid, None, f"valymo kaina: {cleanings.money(value) if value is not None else 'įprasta'}")
        return RedirectResponse(f"/admin/darbas/{rid}#atlygis", status_code=303)

    @app.post("/admin/darbas/{rid}/grazinti")
    def admin_restore(request: Request, rid: str):
        admin_guard(request)
        job = S.get(rid)
        ov = overrides.clear(S.db, rid)
        if not job or not ov:
            return RedirectResponse(f"/admin/darbas/{rid}", status_code=303)
        was_off = job.status == "atsaukta"
        job.window_start, job.window_end = ov.orig_start, ov.orig_end
        if was_off:
            job.status, job.note = "naujas", None
        tell_cleaner(job, "naujas" if was_off else "data")
        S.upsert(job)
        S.log(rid, None, "grąžinta kaip Guesty")
        return RedirectResponse(f"/admin/darbas/{rid}?ok=grazinta", status_code=303)

    @app.post("/admin/darbas/{rid}/valytoja")
    def admin_assign(request: Request, rid: str, cleaner_id: str = Form(""), back: str = Form("/admin")):
        admin_guard(request)
        job = S.get(rid)
        if not job:
            raise HTTPException(404)
        new = int(cleaner_id) if cleaner_id else None
        if new != job.cleaner_id and cleanings.get(S.db, rid).payments:
            return pay_locked(rid)
        if new != job.cleaner_id:
            job.cleaner_id = new
            job.acked_at, job.notify_count, job.last_notified_at, job.admin_alerted = None, 0, None, False
            job.change_kind = "naujas"
            S.upsert(job)
            S.log(rid, None, f"priskirta valytojai {new}")
            for x in tasks_for_job(job):
                if new:
                    notify_now(new, "Meistras atvyks", f"{_short(prop_name(x.listing_id))}\n{tk.plan_text(x)} · {x.title}",
                               f"/uzduotys/{x.id}", f"visit-{x.id}")
        return RedirectResponse(back if back.startswith("/admin") else "/admin", status_code=303)

    @app.post("/admin/darbas/{rid}/busena")
    def admin_status(request: Request, rid: str, status: str = Form(...), back: str = Form("")):
        admin_guard(request)
        clean = cleanings.get(S.db, rid)
        if clean and clean.payments and status != "baigta":
            return pay_locked(rid)
        if status in ("naujas", "priimta", "vyksta", "baigta", "problema"):
            S.set_status(rid, status)
        return RedirectResponse(back if back.startswith("/admin") else f"/admin/darbas/{rid}", status_code=303)

    @app.get("/admin/valytojos")
    def admin_cleaners(request: Request, naujas_pin: str = "", kam: str = "", istrinta: str = ""):
        admin_guard(request)
        rows = []
        for c in S.cleaners(include_inactive=True):
            subs = S.subs_for(c["id"])
            ok = any(s["last_ok"] and not s["last_error"] for s in subs)
            rows.append({"c": c, "subs": subs, "ok": ok, "pin": ctx.decrypt_pin(c["pin_enc"]),
                         "count": len(S.db.execute("SELECT 1 FROM property_cleaners WHERE cleaner_id=?", (c["id"],)).fetchall())})
        open_tasks = dict(S.db.execute("SELECT p.person_id, COUNT(*) FROM tasks t JOIN task_people p ON p.task_id=t.id "
                                       "WHERE t.status IN ('nauja','vykdoma') GROUP BY p.person_id"))
        for r in rows:
            r["roles"] = [tk.ROLES[k] for k in tk.ROLES if k in tk.roles_of(r["c"])]
            r["tasks"] = open_tasks.get(r["c"]["id"], 0)
        if phone(request):
            return render("admin_team_m.html", atab="daugiau", rows=rows, deleted=istrinta, admin_subs=S.subs_for(None),
                          today=ctx.now().date())
        return render("admin_cleaners.html", rows=rows, new_pin=naujas_pin, new_pin_for=kam, deleted=istrinta,
                      admin_subs=S.subs_for(None))

    def unique_pin(except_id: int | None = None) -> str:
        for _ in range(500):
            pin = f"{secrets.randbelow(10000):04d}"
            if not pin_problem(pin) and not S.pin_taken(ctx.pin_hash(pin), except_id):
                return pin
        raise RuntimeError("no free PIN")

    def set_pin(cid: int, pin: str) -> None:
        S.update_cleaner(cid, pin_hash=ctx.pin_hash(pin), pin_enc=ctx.encrypt_pin(pin))
        S.delete_sessions_for(cid)  # old PIN logins end; she logs in again with the new one
        S.log(None, None, f"valytojos {cid} PIN pakeistas")

    def edit_page(c, error: str = "", saved: str = "") -> HTMLResponse:
        rates = report.rates(S.db, c["id"])
        own = S.listing_ids_for_cleaner(c["id"])
        mine = [l for l in S.listings() if l["listing_id"] in own or l["listing_id"] in rates]
        hm = S.handyman_listings(c["id"])
        by_city: dict[str, list] = {}
        for l in sorted(S.listings(), key=lambda l: (l["city"] or "", _short(l["listing_name"]))):
            if S.canonical(l["listing_id"]) == l["listing_id"]:   # one row per physical apartment
                by_city.setdefault(l["city"] or "Kita", []).append(l)
        return render("admin_cleaner.html", c=c, pin=ctx.decrypt_pin(c["pin_enc"]), error=error, saved=saved,
                      ROLES=tk.ROLES, c_roles=tk.roles_of(c), hm=hm, hm_cities=by_city, short=_short,
                      rates=rates, rate_props=mine,
                      props=list(S.db.execute(
                          "SELECT l.name, l.city FROM property_cleaners p LEFT JOIN listings l ON l.listing_id=p.listing_id "
                          "WHERE p.cleaner_id=? ORDER BY l.city, l.name", (c["id"],))))

    def live_cleaner(cid: int):
        c = S.cleaner(cid)
        if not c or c["deleted"]:
            raise HTTPException(404)
        return c

    @app.post("/admin/valytojos")
    def admin_add_cleaner(request: Request, name: str = Form(...), region: str = Form("")):
        admin_guard(request)
        pin = unique_pin()
        cid = S.add_cleaner(name.strip()[:60], ctx.pin_hash(pin), region.strip()[:30], ctx.encrypt_pin(pin))
        return RedirectResponse(f"/admin/valytojos/{cid}?issaugota=naujas", status_code=303)

    @app.get("/admin/valytojos/{cid}")
    def admin_cleaner(request: Request, cid: int, issaugota: str = ""):
        admin_guard(request)
        return edit_page(live_cleaner(cid), saved=issaugota)

    @app.post("/admin/valytojos/{cid}")
    async def admin_edit_cleaner(request: Request, cid: int):
        admin_guard(request)
        c = live_cleaner(cid)
        form = await request.form()
        name = str(form.get("name") or "").strip()[:60]
        if not name:
            return edit_page(c, error="Įrašykite vardą.")
        roles = [r for r in form.getlist("roles") if r in tk.ROLES] or ["valytoja"]
        S.update_cleaner(cid, name=name, region=str(form.get("region") or "").strip()[:30],
                         see_team=1 if form.get("see_team") else 0)
        S.db.execute("UPDATE cleaners SET roles=? WHERE id=?", (",".join(roles), cid))
        S.db.commit()
        return RedirectResponse(f"/admin/valytojos/{cid}?issaugota=duomenys", status_code=303)

    @app.post("/admin/valytojos/{cid}/meistro-butai")
    async def admin_handyman_listings(request: Request, cid: int):
        """The apartments this handyman works in: he sees them and their free tasks (none = his region)."""
        admin_guard(request)
        live_cleaner(cid)
        form = await request.form()
        known = {l["listing_id"] for l in S.listings()}
        S.set_handyman_listings(cid, [S.canonical(str(v)) for v in form.getlist("listing") if str(v) in known])
        return RedirectResponse(f"/admin/valytojos/{cid}?issaugota=butai#meistro-butai", status_code=303)

    @app.post("/admin/valytojos/{cid}/pin")
    def admin_new_pin(request: Request, cid: int, pin: str = Form("")):
        """Empty field: generate a PIN. Otherwise use the admin's 4 digits if allowed."""
        admin_guard(request)
        c = live_cleaner(cid)
        pin = pin.strip()
        if not pin:
            pin = unique_pin(cid)
        else:
            problem = pin_problem(pin)
            if not problem and S.pin_taken(ctx.pin_hash(pin), cid):
                problem = "Toks PIN jau priklauso kitai valytojai. Pasirinkite kitą."
            if problem:
                return edit_page(c, error=problem)
        set_pin(cid, pin)
        return RedirectResponse(f"/admin/valytojos/{cid}?issaugota=pin", status_code=303)

    @app.get("/admin/valytojos/{cid}/istrinti")
    def admin_delete_confirm(request: Request, cid: int):
        admin_guard(request)
        c = live_cleaner(cid)
        start, _ = day_bounds(ctx.now().date())
        future = [j for j in S.jobs_between(start, start + timedelta(days=60))
                  if j.cleaner_id == cid and j.status != "baigta"]
        props = S.db.execute("SELECT COUNT(*) FROM property_cleaners WHERE cleaner_id=?", (cid,)).fetchone()[0]
        return render("admin_cleaner_delete.html", c=c, future=len(future), props=props)

    @app.post("/admin/valytojos/{cid}/istrinti")
    def admin_delete(request: Request, cid: int, confirm: str = Form("")):
        admin_guard(request)
        c = live_cleaner(cid)
        if confirm != "taip":
            return RedirectResponse(f"/admin/valytojos/{cid}/istrinti", status_code=303)
        S.delete_cleaner(cid, ctx.now())
        return RedirectResponse(f"/admin/valytojos?istrinta={c['name']}", status_code=303)

    @app.post("/admin/valytojos/{cid}/aktyvi")
    def admin_toggle(request: Request, cid: int):
        admin_guard(request)
        c = S.cleaner(cid)
        if c and not c["deleted"]:
            S.update_cleaner(cid, active=0 if c["active"] else 1)
            if c["active"]:
                S.delete_sessions_for(cid)
        return RedirectResponse("/admin/valytojos", status_code=303)

    @app.post("/admin/valytojos/{cid}/bandymas")
    def admin_test_push(request: Request, cid: int):
        admin_guard(request)
        ctx.send_push(cid, test_message())
        return RedirectResponse("/admin/valytojos", status_code=303)

    @app.get("/admin/objektai")
    def admin_properties(request: Request, klaida: str = "", ok: str = "", pilnas: int = 0):
        admin_guard(request)
        if phone(request) and not pilnas:
            ls = S.listings()
            names = {c["id"]: c["name"] for c in S.cleaners(include_inactive=True)}
            by_city: dict[str, list] = {}
            for l in sorted(ls, key=lambda l: l["listing_name"]):
                by_city.setdefault(l["city"] or "Kita", []).append(l)
            raw = S.raw_listings()
            lo, _ = day_bounds(ctx.now().date() - timedelta(days=CALENDAR_PAST_DAYS))
            _, hi = day_bounds(ctx.now().date() + timedelta(days=BROWSE_DAYS))
            teams = S.teams()
            return render("admin_props_m.html", atab="daugiau", by_city=sorted(by_city.items()), names=names,
                          admins=admin_people(), owners=S.property_admins(), me=admin_person(request),
                          cleaners=job_cleaners(), n=len(ls), units=S.units(), error=klaida, ok=ok, teams=teams,
                          n_suggest=len(units_mod.suggest(raw, S.stays_overlapping(lo, hi))),
                          unassigned=sum(1 for l in ls if not teams.get(l["listing_id"])))
        lo, _ = day_bounds(ctx.now().date() - timedelta(days=CALENDAR_PAST_DAYS))
        _, hi = day_bounds(ctx.now().date() + timedelta(days=BROWSE_DAYS))
        raw = S.raw_listings()
        suggestions = units_mod.suggest(raw, S.stays_overlapping(lo, hi))
        return render("admin_properties.html", listings=S.listings(), cleaners=job_cleaners(), units=S.units(), teams=S.teams(),
                      suggestions=suggestions, free=[l for l in raw if not l["unit_id"]], error=klaida, ok=ok)

    @app.post("/admin/objektai/sujungti")
    async def admin_merge(request: Request):
        """Merge listings into one apartment (from a suggestion or ticked by hand)."""
        admin_guard(request)
        form = await request.form()
        ids = [str(i) for i in form.getlist("ids") if i]
        name = str(form.get("name") or "").strip()[:80]
        if len(ids) < 2 or not name:
            return RedirectResponse("/admin/objektai?klaida=Pažymėkite bent du skelbimus ir įrašykite pavadinimą.#sujungimai",
                                    status_code=303)
        try:
            S.merge_listings(ids, name)
        except ValueError:
            return RedirectResponse("/admin/objektai?klaida=Šių skelbimų sujungti nepavyko (gal jau sujungti?).#sujungimai",
                                    status_code=303)
        ctx.sync_now()  # recompute cleanings on the combined timeline right away (quietly)
        return RedirectResponse(f"/admin/objektai?ok=Sujungta: {name}#sujungimai", status_code=303)

    @app.post("/admin/objektai/vienetas/{uid}/pavadinimas")
    def admin_rename_unit(request: Request, uid: int, name: str = Form(...)):
        admin_guard(request)
        if name.strip():
            S.rename_unit(uid, name.strip()[:80])
        return RedirectResponse("/admin/objektai#sujungimai", status_code=303)

    @app.post("/admin/objektai/vienetas/{uid}/atskirti")
    def admin_split_unit(request: Request, uid: int):
        admin_guard(request)
        S.split_unit(uid)
        ctx.sync_now()
        return RedirectResponse("/admin/objektai?ok=Atskirta#sujungimai", status_code=303)

    @app.post("/admin/objektai/{listing_id}")
    async def admin_set_property(request: Request, listing_id: str):
        admin_guard(request)
        form = await request.form()
        ids = [int(x) for v in form.getlist("cleaner_id") for x in str(v).split(",") if x.strip().isdigit()]
        ids = list(dict.fromkeys(ids))
        S.set_property_team(listing_id, ids, str(form.get("access_info") or "").strip()[:500] or None)
        # Future, unfinished cleanings follow silently (she sees them in her list): one cleaner gets
        # them all; with several, each keeps the ones she has and the rest are free to take.
        start = datetime.combine(ctx.now().date(), dtime(0), tzinfo=TZ)
        for j in S.jobs_between(start, start + timedelta(days=60)):
            if j.listing_id != listing_id or j.status == "baigta":
                continue
            new = ids[0] if len(ids) == 1 else (j.cleaner_id if j.cleaner_id in ids else None)
            if j.cleaner_id != new:
                j.cleaner_id, j.acked_at = new, ctx.now()
                S.upsert(j)
        back = str(form.get("back") or "")
        return RedirectResponse((back if back.startswith("/admin/") else "/admin/objektai") + "#" + listing_id,
                                status_code=303)

    @app.post("/admin/sinchronizuoti")
    def admin_sync(request: Request, back: str = Form("/admin")):
        admin_guard(request)
        ctx.sync_now()
        return RedirectResponse(back if back.startswith("/admin") else "/admin", status_code=303)

    @app.exception_handler(HTTPException)
    async def http_exc(request: Request, exc: HTTPException):
        if exc.status_code == 303:
            return RedirectResponse(exc.headers["Location"], status_code=303)
        return HTMLResponse(f"<h1>{exc.status_code}</h1>", status_code=exc.status_code)

    # ---- inventory (admin) ---------------------------------------------------------------
    def inv_props():
        return [l for l in S.listings()]

    @app.get("/admin/inventorius")
    def admin_inventory(request: Request, regionas: str = "", objektas: str = "", visi: int = 0):
        admin_guard(request)
        props = inv_props()
        regions = sorted({region_of(p["city"]) for p in props if p["city"]})
        rows, checked = [], {}
        for p in props:
            if regionas and region_of(p["city"]) != regionas:
                continue
            if objektas and p["listing_id"] != objektas:
                continue
            its = inv.items(S.db, p["listing_id"])
            stamps = [i.updated_at for i in its if i.updated_at]
            checked[p["listing_id"]] = (max(stamps) if stamps else None, sum(1 for i in its if i.needs),
                                        sum(1 for i in its if i.updated_at is None), len(its))
            rows += [(i, p) for i in its if i.needs or (visi and i.value is not None)]
        rows.sort(key=lambda r: r[0].urgency)
        totals: dict[str, int] = {}
        for i, _ in rows:
            if i.needs:
                totals[i.name] = totals.get(i.name, 0) + 1
        if phone(request):
            by_prop: dict[str, list] = {}
            for i, p in rows:
                by_prop.setdefault(p["listing_id"], []).append(i)
            pmap = {p["listing_id"]: p for p in props}
            return render("admin_inventory_m.html", atab="daugiau", by_prop=[(pmap[k], v) for k, v in by_prop.items()],
                          props=[p for p in props if p["listing_id"] in checked], regions=regions, region=regionas,
                          totals=sorted(totals.items(), key=lambda kv: -kv[1]), checked=checked, visi=visi,
                          n_needs=sum(1 for i, _ in rows if i.needs))
        return render("admin_inventory.html", page="inv", rows=rows, props=props, regions=regions, region=regionas,
                      prop=objektas, totals=sorted(totals.items(), key=lambda kv: -kv[1]), checked=checked,
                      visi=visi, short=_short)

    @app.get("/admin/inventorius/{lid}")
    def admin_inventory_prop(request: Request, lid: str, ok: str = ""):
        admin_guard(request)
        props = inv_props()
        p = next((x for x in props if x["listing_id"] == lid), None)
        if not p:
            raise HTTPException(404)
        return render("admin_inventory_prop.html", page="inv", p=p, props=props, ok=ok, short=_short,
                      groups=inv.grouped(inv.items(S.db, lid, all_items=True)), CATEGORIES=inv.CATEGORIES, ICON_CHOICES=icons.CHOICES,
                      LEVEL=inv.LEVEL)

    @app.post("/admin/inventorius/{lid}")
    async def admin_inventory_save(request: Request, lid: str):
        admin_guard(request)
        form = await request.form()
        on = set(form.getlist("on"))
        def num(key, lo, hi):
            try:
                return max(lo, min(hi, int(form.get(key, ""))))
            except ValueError:
                return None
        rows = [(i.id, str(i.id) in on, num(f"t{i.id}", 0, 999), num(f"l{i.id}", 0, 100))
                for i in inv.items(S.db, lid, all_items=True)]
        inv.save_settings(S.db, lid, rows)
        return RedirectResponse(f"/admin/inventorius/{lid}?ok=1", status_code=303)

    @app.post("/admin/inventorius/{lid}/nauja")
    def admin_inventory_add(request: Request, lid: str, name: str = Form(...), category: str = Form(...),
                            kind: str = Form("level"), target: int = Form(0), icon: str = Form("")):
        admin_guard(request)
        if name.strip():
            inv.add_item(S.db, lid, category.strip()[:40] or "Papildomai", name.strip()[:60], kind, target, icon)
        return RedirectResponse(f"/admin/inventorius/{lid}?ok=2", status_code=303)

    @app.post("/admin/inventorius/{lid}/kopijuoti")
    async def admin_inventory_copy(request: Request, lid: str):
        admin_guard(request)
        dests = [d for d in (await request.form()).getlist("to") if d]
        known = {p["listing_id"] for p in inv_props()}
        inv.copy_settings(S.db, lid, [d for d in dests if d in known])
        return RedirectResponse(f"/admin/inventorius/{lid}?ok=3", status_code=303)

    # ---- reports (admin) ------------------------------------------------------------------
    def money(v: str):
        v = (v or "").replace(",", ".").replace("€", "").strip()
        try:
            return round(max(0.0, min(10000.0, float(v))), 2) if v else None
        except ValueError:
            return None

    @app.post("/admin/valytojos/{cid}/ikainiai")
    async def admin_rates(request: Request, cid: int):
        admin_guard(request)
        c = live_cleaner(cid)
        form = await request.form()
        S.update_cleaner(c["id"], rate_job=money(form.get("rate_job")), rate_hour=money(form.get("rate_hour")))
        report.set_rates(S.db, c["id"], {k[2:]: money(v) for k, v in form.items() if k.startswith("r_")})
        return RedirectResponse(f"/admin/valytojos/{cid}?issaugota=ikainiai#ikainiai", status_code=303)

    @app.get("/admin/ataskaitos")
    def admin_reports(request: Request, men: str = ""):
        admin_guard(request)
        first, nxt = report.month_bounds(men, ctx.now().date())
        rows = report.month_rows(S.db, first, nxt)
        unmarked = cleanings.unmarked(S.db, ctx.now().date(), first, nxt)
        debts: dict[int, float] = defaultdict(float)   # of all months
        for r in cleanings.finished(S.db):
            debts[r.cleaner_id] += r.due
        names = {c["id"]: c["name"] for c in S.cleaners(include_inactive=True, include_deleted=True)}
        debts = [(names.get(cid, "?"), cid, round(v, 2)) for cid, v in debts.items() if abs(v) >= 0.005]
        per: dict[int, list] = {}
        for r in rows:
            per.setdefault(r.cleaner_id, []).append(r)
        summary = [(rs[0].cleaner, cid, report.totals(rs)) for cid, rs in per.items()]
        trows = list(S.db.execute(
            """SELECT c.name, COUNT(*) n, SUM(COALESCE(t.minutes,0)) mins, SUM(COALESCE(t.cost,0)) cost
               FROM tasks t JOIN task_people p ON p.task_id=t.id JOIN cleaners c ON c.id=p.person_id
               WHERE t.status='atlikta' AND t.done_at >= ? AND t.done_at < ? GROUP BY c.id ORDER BY c.name""",
            (first.isoformat(), nxt.isoformat())))
        if phone(request):
            days: dict = {}
            for r in sorted(rows, key=lambda r: (r.day, r.started or datetime.min.replace(tzinfo=TZ)), reverse=True):
                days.setdefault(r.day, []).append(r)
            return render("admin_reports_m.html", atab="daugiau", unmarked=unmarked, debts=sorted(debts), task_rows=trows, month=first, summary=summary,
                          days=list(days.items()), tot=report.totals(rows), today=ctx.now().date(),
                          prev_m=(first - timedelta(days=1)).strftime("%Y-%m"),
                          next_m=nxt.strftime("%Y-%m") if nxt <= ctx.now().date() else None)
        return render("admin_reports.html", page="reports", unmarked=unmarked, debts=sorted(debts), task_rows=trows, month=first, summary=summary, rows=rows,
                      tot=report.totals(rows), short=_short,
                      prev_m=(first - timedelta(days=1)).strftime("%Y-%m"), next_m=nxt.strftime("%Y-%m"))

    @app.get("/admin/ataskaitos.xlsx")
    def admin_reports_xlsx(request: Request, men: str = ""):
        admin_guard(request)
        first, nxt = report.month_bounds(men, ctx.now().date())
        data = report.xlsx(report.month_rows(S.db, first, nxt), _short)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="valymai-{first:%Y-%m}.xlsx"'})

    @app.get("/admin/ataskaitos/{cid}")
    def admin_pay(request: Request, cid: int, men: str = "", m: str = ""):
        """One cleaner's month: each cleaning with its price and extras, and what is settled."""
        admin_guard(request)
        who = S.cleaner(cid)
        if not who:
            raise HTTPException(404)
        first, nxt = report.month_bounds(men, ctx.now().date())
        rows = sorted(report.month_rows(S.db, first, nxt, cid), key=lambda r: (r.day, r.listing_name))
        return render("admin_pay_m.html" if phone(request) else "admin_pay.html", atab="daugiau", page="reports", who=who,
                      month=first, rows=rows, tot=report.totals(rows), today=ctx.now().date(), msg=m,
                      other=[(x, v) for x, v in cleanings.owed(cleanings.finished(S.db, cleaner_id=cid)) if x != first],
                      pays=cleanings.payments(S.db, cid, [r.reservation_id for r in rows]),
                      prev_m=(first - timedelta(days=1)).strftime("%Y-%m"), next_m=nxt.strftime("%Y-%m"))

    @app.post("/admin/ataskaitos/{cid}/atsiskaityta")
    async def admin_settle(request: Request, cid: int):
        admin_guard(request)
        if not S.cleaner(cid):
            raise HTTPException(404)
        form = await request.form()
        first, _ = report.month_bounds(str(form.get("men") or ""), ctx.now().date())
        back = lambda m: RedirectResponse(f"/admin/ataskaitos/{cid}?men={first:%Y-%m}&m={m}", status_code=303)
        try:
            expected = {rid: float(v) for rid, _, v in (str(x).rpartition("|") for x in form.getlist("v"))}
            day = date.fromisoformat(str(form.get("day") or ""))
        except ValueError:
            raise HTTPException(400)
        if not expected:
            return back("nieko")
        total = cleanings.settle(S.db, cid, expected, day, str(form.get("note") or ""), admin_person(request), ctx.now())
        if total is None:
            return back("pasikeite")
        notify_now(cid, f"Atsiskaityta: {cleanings.money(total)}", f"Už {len(expected)} valym., sumokėta {day:%m-%d}.",
                   f"/profilis?men={first:%Y-%m}#menuo", f"paid-{cid}")
        return back("ok")

    @app.post("/admin/ataskaitos/{cid}/atsaukti/{pid}")
    def admin_unsettle(request: Request, cid: int, pid: int, men: str = Form("")):
        admin_guard(request)
        cleanings.cancel_payment(S.db, cid, pid, ctx.now())
        first, _ = report.month_bounds(men, ctx.now().date())
        return RedirectResponse(f"/admin/ataskaitos/{cid}?men={first:%Y-%m}&m=atsaukta", status_code=303)

    # ---- time off (admin) -------------------------------------------------------------------
    @app.get("/admin/nedirba")
    def admin_time_off(request: Request):
        admin_guard(request)
        today = ctx.now().date()
        entries = []
        for r in timeoff.upcoming(S.db, today):
            start, end = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
            entries.append((r, jobs_in(r["cleaner_id"], max(start, today), end)))
        if phone(request):
            return render("admin_timeoff_m.html", atab="daugiau", entries=entries, cleaners=job_cleaners(),
                          today=today, past=timeoff_past(today))
        return render("admin_timeoff.html", page="off", entries=entries, cleaners=S.cleaners(), short=_short,
                      lt_date=lt_date)

    def timeoff_past(today: date) -> list:
        """The last few finished time-off periods (for a phone glance; nothing to do there)."""
        return list(S.db.execute("SELECT t.*, c.name FROM time_off t JOIN cleaners c ON c.id=t.cleaner_id "
                                 "WHERE t.end < ? ORDER BY t.end DESC LIMIT 5", (today.isoformat(),)))

    @app.post("/admin/nedirba/{tid}/istrinti")
    def admin_time_off_delete(request: Request, tid: int):
        admin_guard(request)
        timeoff.delete(S.db, tid)
        return RedirectResponse("/admin/nedirba", status_code=303)

    @app.get("/admin/atmintine/{lid}")
    def admin_guide(request: Request, lid: str, ok: int = 0):
        admin_guard(request)
        ids = [lid] + sorted(S.expand({lid}) - {lid})
        return render("admin_guide.html", page="props", lid=lid, pname=prop_name(lid), g=guides.get(S.db, ids), ok=ok)

    @app.post("/admin/atmintine/{lid}")
    def admin_guide_save(request: Request, lid: str, text: str = Form("")):
        admin_guard(request)
        guides.set_cleaner_text(S.db, lid, text)
        return RedirectResponse(f"/admin/atmintine/{lid}?ok=1", status_code=303)

    # ---- maintenance tasks (užduotys) ---------------------------------------------------------
    def task_photos(tid: int):
        return S.photos(f"task-{tid}")

    def job_cleaners():
        """People who can be given a cleaning (not repair-only or admin-only people)."""
        return [x for x in S.cleaners() if "valytoja" in tk.roles_of(x)]

    def handyman_area(c) -> set[str] | None:
        """The apartments (every listing ID) a handyman works in; None = not set (free tasks anywhere,
        his region(s) in the calendar)."""
        own = S.handyman_listings(c["id"])
        return S.expand(own) if own else None

    def works_at(c, lid: str) -> bool:
        """Does this handyman see free tasks (and get their pushes) in this apartment?"""
        area = handyman_area(c)
        return area is None or lid in area or S.canonical(lid) in area   # not set: every apartment, as before

    def handymen(lid: str | None = None):
        return [x for x in S.cleaners() if "meistras" in tk.roles_of(x) and (lid is None or works_at(x, lid))]

    def task_people():
        """Who a task can be given to: handymen, administrators and apartment owners."""
        return [x for x in S.cleaners() if {"meistras", "admin", "savininkas"} & tk.roles_of(x)]

    def windows_for(lid: str):
        if not lid:
            return []
        now = ctx.now()
        stays = S.stays_overlapping(now - timedelta(days=30), now + timedelta(days=15), listing_ids=S.expand({lid}))
        return tk.free_windows(stays, now)

    def day_marks_json(lid: str) -> str:
        """Occupied / guest-change days for the visit date picker (no guest data)."""
        if not lid:
            return "{}"
        now = ctx.now()
        stays = S.stays_overlapping(now - timedelta(days=30), now + timedelta(days=125), listing_ids=S.expand({lid}))
        return json.dumps(tk.day_marks(stays, now.date()), separators=(",", ":"))

    def window_text(w) -> str:
        a, b = w
        now = ctx.now()
        def when(d, first=False):
            day = "šiandien" if d.date() == now.date() else "rytoj" if d.date() == now.date() + timedelta(days=1) \
                else f"{['pr', 'an', 'tr', 'kt', 'pn', 'št', 'sk'][d.weekday()]} {d:%m-%d}"
            return f"{day} {d:%H:%M}"
        start = "dabar" if a <= now + timedelta(minutes=1) else when(a)
        if b and start != "dabar" and a.date() == b.date():
            return f"{when(a)}–{b:%H:%M}"
        return f"{start} – {when(b)}" if b else f"{start}, toliau neužsakyta"

    def free_now(ws) -> bool:
        return bool(ws) and ws[0][0] <= ctx.now() + timedelta(minutes=1)

    def task_card(x):
        ws = windows_for(x.listing_id) if x.open else []
        return {"t": x, "name": prop_name(x.listing_id), "windows": [window_text(w) for w in ws[:2]], "free_now": free_now(ws),
                "plan": tk.plan_text(x)}

    def notify_task(x, title: str, to: list[int | None]) -> None:
        body = f"{x.title}\n{_short(prop_name(x.listing_id))}"
        sent = set()
        for cid in dict.fromkeys(to):
            if cid is not None and owner_views.owner_only(S.cleaner(cid)):
                notify_now(cid, title, body, f"/savininkas/uzduotys/{x.id}", f"task-{x.id}")
                continue
            if cid is not None and not ({"meistras", "valytoja"} & tk.roles_of(S.cleaner(cid) or {})):
                cid = None   # an administrator without the worker app gets it on the admin side
            if cid in sent:
                continue
            sent.add(cid)
            notify_now(cid, title, body, f"/admin/uzduotys/{x.id}" if cid is None else f"/uzduotys/{x.id}", f"task-{x.id}")

    def task_cleaners(x) -> dict[int, Job]:
        """Cleaners with a cleaning of this apartment on the day the handyman plans to come."""
        if not x.plan_from or not x.open or not x.listing_id:
            return {}
        lo, hi = day_bounds(x.plan_from.date())
        ids = S.expand({x.listing_id})
        return {j.cleaner_id: j for j in S.jobs_between(lo, hi) if j.listing_id in ids and j.cleaner_id}

    def tasks_for_job(job: Job):
        """Open tasks whose planned visit falls on this cleaning's day, at this apartment."""
        lid = S.canonical(job.listing_id)
        return [x for x in tk.listing(S.db, listing_id=lid, open_only=True)
                if x.plan_from and x.plan_from.date() == job.window_start.date()]

    def can_see_task(c, x) -> bool:
        return (x.has(c["id"]) or (x.assignee_id is None and x.open and x.listing_id and "meistras" in tk.roles_of(c)
                                   and works_at(c, x.listing_id))
                or c["id"] in task_cleaners(x))

    def can_chat_task(c, x) -> bool:
        return x.has(c["id"]) or c["id"] in task_cleaners(x)

    def tell_cleaners_about_visit(x) -> None:
        """One push per change to the cleaner(s) working there that day."""
        x = tk.get(S.db, x.id)
        for cid, job in task_cleaners(x).items():
            if x.has(cid):
                continue
            notify_now(cid, "Meistras atvyks" + (f" ({x.who})" if x.who else ""), f"{_short(prop_name(x.listing_id))}\n{tk.plan_text(x)} · {x.title}",
                       f"/uzduotys/{x.id}", f"visit-{x.id}")

    @app.get("/uzduotys")
    def task_list(request: Request):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/admin/uzduotys" if is_admin(request) else "/prisijungti", status_code=303)
        if owner_views.owner_only(c):
            return RedirectResponse("/savininkas/uzduotys", status_code=303)
        mine = [task_card(x) for x in tk.listing(S.db, assignee_id=c["id"], open_only=True)]
        free = [task_card(x) for x in tk.listing(S.db, open_only=True)
                if x.assignee_id is None and x.listing_id and works_at(c, x.listing_id)] \
            if "meistras" in tk.roles_of(c) else []
        for group in (mine, free):
            group.sort(key=lambda d: (not d["t"].urgent, not d["free_now"], d["t"].created_at))
        done = [x for x in tk.listing(S.db, assignee_id=c["id"], limit=40) if not x.open][:10]
        return render("tasks.html", c=c, mine=mine, free=free, done=done, tab="uzduotys")

    @app.get("/uzduotys/{tid}")
    def task_page(request: Request, tid: int, klaida: int = 0):
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        if owner_views.owner_only(c):
            return RedirectResponse(f"/savininkas/uzduotys/{tid}", status_code=303)
        x = tk.get(S.db, tid)
        if not x or not can_see_task(c, x):
            raise HTTPException(404)
        notifs.mark_read(S.db, c["id"], ctx.now(), url_prefix=f"/uzduotys/{tid}")
        ws = windows_for(x.listing_id)
        prop = S.property(x.listing_id) if x.has(c["id"]) else None
        return render("task.html", c=c, x=x, plan=tk.plan_text(x), request_error=klaida, can_chat=can_chat_task(c, x),
                      is_cleaner_view=not x.has(c["id"]) and c["id"] in task_cleaners(x),
                      plan_day=(x.plan_from.date() if x.plan_from else (ws[0][0].date() if ws else ctx.now().date())).isoformat(),
                      today=ctx.now().date(), pname=prop_name(x.listing_id), windows=[window_text(w) for w in ws],
                      free_now=free_now(ws), photos=task_photos(tid), address=S.addresses().get(x.listing_id),
                      access=prop["access_info"] if prop else None, mine=x.has(c["id"]),
                      day_marks=day_marks_json(x.listing_id))

    @app.post("/uzduotys/{tid}/{action}")
    async def task_action(request: Request, tid: int, action: str):
        if action == "pokalbis":  # this route is matched first; the chat has its own handler
            return await task_chat_post(request, tid)
        c = cleaner_or_redirect(request)
        if not c:
            return RedirectResponse("/prisijungti", status_code=303)
        x = tk.get(S.db, tid)
        if not x or not can_see_task(c, x) or not x.open:
            raise HTTPException(404)
        if action == "imu" and "meistras" not in tk.roles_of(c):
            raise HTTPException(403)
        now = ctx.now().isoformat(timespec="seconds")
        if action == "imu":
            if x.assignee_id is None:
                tk.update(S.db, tid, assignee_id=c["id"])
                notify_task(x, f"Užduotį paėmė {c['name']}", [None])
        elif action == "planas" and x.has(c["id"]):
            form = await request.form()
            try:
                d = date.fromisoformat(str(form.get("diena") or ""))
                h1 = dtime.fromisoformat(str(form.get("nuo") or "10:00"))
                h2 = dtime.fromisoformat(str(form.get("iki") or "")) if form.get("iki") else None
            except ValueError:
                return RedirectResponse(f"/uzduotys/{tid}?klaida=1#planas", status_code=303)
            a_ = datetime.combine(d, h1, tzinfo=TZ)
            b_ = datetime.combine(d, h2, tzinfo=TZ) if h2 and h2 > h1 else None
            old = (x.plan_from, x.plan_to)
            tk.update(S.db, tid, plan_from=a_.isoformat(timespec="minutes"), plan_to=b_.isoformat(timespec="minutes") if b_ else None)
            if (a_, b_) != old:
                y = tk.get(S.db, tid)
                notify_task(y, f"{c['name']} atvyks {tk.plan_text(y)}", [None, *(set(y.ids) - {c["id"]})])
                tell_cleaners_about_visit(y)
        elif action == "pradejau" and x.has(c["id"]):
            tk.update(S.db, tid, status="vykdoma", started_at=now)
        elif action == "atlikta" and x.has(c["id"]):
            form = await request.form()
            def num(k, cast):
                try:
                    v = str(form.get(k) or "").replace(",", ".").strip()
                    return cast(float(v)) if v else None
                except ValueError:
                    return None
            tk.update(S.db, tid, status="atlikta", done_at=now, done_note=str(form.get("note") or "").strip()[:1000],
                      minutes=num("minutes", int), cost=num("cost", lambda v: round(v, 2)),
                      started_at=x.started_at.isoformat(timespec="seconds") if x.started_at else now)
            await save_photos(f"task-{tid}", form.getlist("photo"), "after")
            notify_task(x, f"Užduotis atlikta ({c['name']})", [None, *(set(x.ids) - {c["id"]})])
            return render("done.html", title="Užduotis atlikta", text="Ačiū! Linas gavo pranešimą.", back="/uzduotys")
        else:
            raise HTTPException(400)
        return RedirectResponse(f"/uzduotys/{tid}", status_code=303)

    # chat on a task (same component as on cleanings)
    @app.get("/uzduotys/{tid}/pokalbis")
    def task_chat_get(request: Request, tid: int, after: int = 0):
        c = cleaner_or_redirect(request)
        x = tk.get(S.db, tid)
        if not c or not x or not can_chat_task(c, x):
            raise HTTPException(404)
        return chat_feed(f"task-{tid}", after, by_admin=False)

    @app.post("/uzduotys/{tid}/pokalbis")
    async def task_chat_post(request: Request, tid: int):
        c = cleaner_or_redirect(request)
        x = tk.get(S.db, tid)
        if not c or not x or not can_chat_task(c, x):
            raise HTTPException(404)
        form = await request.form()
        text = str(form.get("text") or "").strip()
        photo = await save_chat_photo(f"task-{tid}", form.get("photo"))
        if not text and not photo:
            raise HTTPException(400)
        chat.add(S.db, f"task-{tid}", c["id"], text, photo, ctx.now())
        notify_now(None, f"Žinutė: {c['name']} · {x.title}", text or "Nuotrauka", f"/admin/pokalbiai/task-{tid}", f"chat-task-{tid}")
        for other in {*x.ids, *task_cleaners(x)} - {c["id"], None}:
            notify_now(other, f"Žinutė: {c['name']}", text or "Nuotrauka", f"/uzduotys/{tid}#pokalbis", f"chat-task-{tid}")
        return chat_feed(f"task-{tid}", int(form.get("after") or 0), by_admin=False)

    @app.get("/admin/uzduotys/{tid}/pokalbis")
    def admin_task_chat_get(request: Request, tid: int, after: int = 0):
        admin_guard(request)
        return chat_feed(f"task-{tid}", after, by_admin=True)

    @app.post("/admin/uzduotys/{tid}/pokalbis")
    async def admin_task_chat_post(request: Request, tid: int):
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        form = await request.form()
        text = str(form.get("text") or "").strip()
        photo = await save_chat_photo(f"task-{tid}", form.get("photo"))
        if not text and not photo:
            raise HTTPException(400)
        chat.add(S.db, f"task-{tid}", None, text, photo, ctx.now(), admin_id=admin_person(request))
        for other in {*x.ids, *task_cleaners(x)} - {None}:
            notify_now(other, f"Žinutė · {x.title}", text or "Nuotrauka", f"/uzduotys/{tid}#pokalbis", f"chat-task-{tid}")
        return chat_feed(f"task-{tid}", int(form.get("after") or 0), by_admin=True)

    # ---- tasks (admin) ----------------------------------------------------------------------
    @app.get("/admin/uzduotys")
    def admin_tasks(request: Request, busena: str = "atviros", kas: str = "", objektas: str = "",
                    nauja: int = 0, title: str = "", details: str = "", saltinis: str = "", is_rid: str = "",
                    is_msg: int = 0):
        admin_guard(request)
        pre = {"open": bool(nauja or title or is_rid or is_msg), "objektas": objektas, "title": title,
               "details": details, "saltinis": saltinis, "is_rid": is_rid, "is_msg": is_msg}
        if phone(request):
            return admin_tasks_m(request, busena, kas, pre)
        rows = tk.listing(S.db, listing_id=objektas or None, open_only=busena == "atviros")
        if busena in tk.STATUSES:
            rows = [x for x in rows if x.status == busena]
        if kas == "laisvos":
            rows = [x for x in rows if x.assignee_id is None]
        elif kas.isdigit():
            rows = [x for x in rows if x.has(int(kas))]
        cards = [task_card(x) for x in rows]
        return render("admin_tasks.html", page="tasks", cards=cards, props=S.listings(), men=task_people(),
                      KINDS=tk.KINDS, STATUSES=tk.STATUSES, f_busena=busena, f_kas=kas, f_obj=objektas,
                      pre=pre, short=_short, name_of=prop_name)

    def day_opts(lid: str, d0: date, n: int = 4) -> list[dict]:
        """Quick day chips for a date picker, with the apartment's occupancy (no guest data)."""
        marks = json.loads(day_marks_json(lid))
        out = []
        for k in range(n):
            dd = d0 + timedelta(days=k)
            m = marks.get(dd.isoformat(), {})
            out.append({"iso": dd.isoformat(), "wd": tk.WD[dd.weekday()], "md": dd.strftime("%m-%d"),
                        "k": m.get("k", "free"), "t": m.get("t", ""), "rel": rel_day(dd, ctx.now().date())})
        return out

    def admin_tasks_m(request: Request, busena: str, kas: str, pre: dict):
        """Phone: every task on one screen, compact. Mine first, then today's new ones, then the rest;
        chips, a person picker and a search box filter the list right in the browser."""
        people = task_people()
        me = admin_person(request)
        mine = my_listings(request)
        every = tk.listing(S.db, open_only=True, limit=500)
        open_all = [x for x in every if task_in_scope(x, mine, me)]
        hidden = len(every) - len(open_all)   # "Mano" is on: other administrators' open tasks
        known = {p["id"] for p in people}
        extra = {pid: nm for x in open_all for pid, nm in x.people if pid not in known}
        done = busena == "atliktos"
        rows = [x for x in tk.listing(S.db, limit=300) if not x.open and task_in_scope(x, mine, me)][:80] if done else open_all
        today = ctx.now().date()
        cards = [task_card(x) for x in rows]
        far = datetime.max.replace(tzinfo=TZ)
        for d in cards:
            x = d["t"]
            d["mine"] = bool(me and x.has(me))
            d["new"] = x.created_at.astimezone(TZ).date() == today if x.created_at else False
            d["who"] = ",".join(map(str, x.ids)) if x.ids else ("ext" if x.ext_name else "")
            d["red"] = x.open and x.urgent and (d["mine"] or not d["who"])
            d["q"] = " ".join(filter(None, [x.title, _short(d["name"]) if x.listing_id else "Administravimas",
                                            x.assignee or x.ext_name or "Nepriskirta", x.details or ""])).lower()
        if not done:
            cards.sort(key=lambda d: (not d["red"], d["t"].plan_from or far, d["t"].created_at))
            sections = [("mano", "Mano", [d for d in cards if d["mine"]]),
                        ("naujos", "Naujos šiandien", [d for d in cards if not d["mine"] and d["new"]]),
                        ("kitos", "Kitos", [d for d in cards if not d["mine"] and not d["new"]])]
        else:
            sections = [("atliktos", None, cards)]
        counts = {"visos": len(open_all), "mano": sum(1 for x in open_all if me and x.has(me)),
                  "naujos": sum(1 for x in open_all if x.created_at and x.created_at.astimezone(TZ).date() == today),
                  "laisvos": sum(1 for x in open_all if not x.assignee_id and not x.ext_name)}
        for x in open_all:
            for pid in x.ids:
                counts[str(pid)] = counts.get(str(pid), 0) + 1
        kas = {"visi": "visos", "laisva": "laisvos"}.get(kas, kas)
        chips = ([("mano", "Mano")] if me else []) + [("naujos", "Naujos"), ("visos", "Visos"), ("laisvos", "Nepriskirtos")]
        if kas not in dict(chips) and not (kas.isdigit() or kas == "ext"):
            kas = "visos"
        who_opts = [(str(p["id"]), p["name"] + (" (aš)" if p["id"] == me else "")) for p in people] + \
                   [(str(k), v) for k, v in extra.items()] + \
                   ([("ext", "Išoriniai specialistai")] if any(x.ext_name for x in rows) else [])
        today = ctx.now().date()
        return render("admin_tasks_m.html", atab="uzduotys", sections=sections, chips=chips, counts=counts, kas=kas, hidden=hidden,
                      who_opts=who_opts, done=done, people=people, me=me, props=S.listings(), pre=pre, short=_short, today=today,
                      new_days=day_opts("", today), times=[f"{h:02d}:{m}" for h in range(7, 23) for m in ("00", "30")],
                      unread=dict(S.db.execute("SELECT reservation_id, COUNT(*) FROM messages WHERE cleaner_id IS NOT NULL "
                                               "AND read_at IS NULL AND reservation_id LIKE 'task-%' GROUP BY reservation_id")))

    @app.post("/admin/uzduotys")
    async def admin_task_create(request: Request):
        admin_guard(request)
        form = await request.form()
        lid = str(form.get("objektas") or "")
        title = str(form.get("title") or "").strip()
        office = lid == "admin" or form.get("vieta") == "admin"
        if (not lid and not office) or not title:
            return RedirectResponse("/admin/uzduotys?nauja=1", status_code=303)
        lid = "" if office else S.canonical(lid)
        picked = [str(v) for v in form.getlist("assignee")]
        who = "ext" if "ext" in picked else ""
        allowed = {p["id"] for p in task_people()}
        ids = [] if who else [int(v) for v in picked if v.isdigit() and int(v) in allowed]
        assignee = ids[0] if ids else None
        ext = str(form.get("ext_name") or "").strip()[:60] if who == "ext" else ""
        tid = tk.create(S.db, lid, title, str(form.get("details") or ""), str(form.get("kind") or "kita"),
                        bool(form.get("urgent")), assignee, str(form.get("saltinis") or "Administratorius"), ctx.now())
        if len(ids) > 1:
            tk.set_people(S.db, tid, ids)
        when = plan_from_form(str(form.get("diena") or ""), str(form.get("nuo") or ""), "")
        if when:
            tk.update(S.db, tid, plan_from=when[0].isoformat(timespec="minutes"))
        if ext:
            tk.update(S.db, tid, ext_name=ext, ext_phone=str(form.get("ext_phone") or "").strip()[:30] or None)
        await save_photos(f"task-{tid}", form.getlist("photo"), "task")
        # photos from the source: a cleaner's problem report or a chat message
        src_rid = str(form.get("is_rid") or "")
        if src_rid:
            for ph in S.photos(src_rid):
                if ph["kind"] == "problem":
                    S.add_photo(f"task-{tid}", ph["filename"], "task")
        msg_id = str(form.get("is_msg") or "")
        if msg_id.isdigit():
            m = S.db.execute("SELECT photo FROM messages WHERE id=?", (int(msg_id),)).fetchone()
            if m and m["photo"]:
                S.add_photo(f"task-{tid}", m["photo"], "task")
        x = tk.get(S.db, tid)
        me = admin_person(request)
        to = [i for i in ids if i != me] if ids else ([] if office else [m_["id"] for m_ in handymen(lid)])
        if not ext and to:  # an outside specialist isn't in the app: nobody to push
            notify_task(x, "Nauja užduotis" + (" (skubu)" if x.urgent else ""), to)
        if form.get("back") == "list":
            return RedirectResponse("/admin/uzduotys?sukurta=" + str(tid), status_code=303)
        return RedirectResponse(f"/admin/uzduotys/{tid}?sukurta=1", status_code=303)

    def plan_from_form(diena: str, nuo: str, iki: str):
        """(from, until or None) from a day and optional times; a day without a time is stored at 00:00."""
        try:
            d = date.fromisoformat(diena)
            h1 = dtime.fromisoformat(nuo) if nuo else dtime(0)
            h2 = dtime.fromisoformat(iki) if (iki and nuo) else None
        except ValueError:
            return None
        a_ = datetime.combine(d, h1, tzinfo=TZ)
        return a_, (datetime.combine(d, h2, tzinfo=TZ) if h2 and h2 > h1 else None)

    def task_back(form, tid: int) -> str:
        b = str(form.get("back") or "")
        return b if b.startswith("/admin/uzduotys") else f"/admin/uzduotys/{tid}"

    @app.post("/admin/uzduotys/{tid}/priskirti")
    async def admin_task_assign(request: Request, tid: int):
        """One tap: give the task to someone else (or leave it free / to an outside specialist)."""
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        form = await request.form()
        picked = [str(v) for v in form.getlist("assignee")]
        who = "ext" if "ext" in picked else ""
        ids = [] if who else [int(v) for v in picked if v.isdigit()]
        if set(ids) - ({p["id"] for p in task_people()} | set(x.ids)):
            raise HTTPException(400)
        ext = str(form.get("ext_name") or "").strip()[:60] if who == "ext" else ""
        if who == "ext" and not ext:
            ext = x.ext_name or ""
        tk.set_people(S.db, tid, ids)
        tk.update(S.db, tid, ext_name=ext or None,
                  ext_phone=((str(form.get("ext_phone") or "").strip()[:30] or x.ext_phone) if ext else None))
        added = [i for i in ids if not x.has(i) and i != admin_person(request)]
        if added and x.open:
            notify_task(tk.get(S.db, tid), "Jums užduotis" + (" (skubu)" if x.urgent else ""), added)
        elif not ids and not ext and x.assignee_id and x.listing_id and x.open:
            notify_task(tk.get(S.db, tid), "Laisva užduotis", [m_["id"] for m_ in handymen(x.listing_id)])
        return RedirectResponse(task_back(form, tid), status_code=303)

    @app.post("/admin/uzduotys/{tid}/busena")
    async def admin_task_status(request: Request, tid: int):
        admin_guard(request)
        x = tk.get(S.db, tid)
        form = await request.form()
        st = str(form.get("status") or "")
        if not x or st not in tk.STATUSES:
            raise HTTPException(404 if not x else 400)
        now = ctx.now().isoformat(timespec="seconds")
        f = {"status": st}
        if st == "vykdoma" and not x.started_at:
            f["started_at"] = now
        if st in ("atlikta", "atsaukta") and x.open:
            f["done_at"] = now
        if st in ("nauja", "vykdoma"):
            f["done_at"] = None
        tk.update(S.db, tid, **f)
        return RedirectResponse(task_back(form, tid), status_code=303)

    @app.post("/admin/uzduotys/{tid}/redaguoti")
    async def admin_task_edit(request: Request, tid: int):
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        form = await request.form()
        lid = str(form.get("objektas") or "")
        tk.update(S.db, tid, title=(str(form.get("title") or "").strip()[:120] or x.title),
                  details=str(form.get("details") or "").strip()[:2000], urgent=int(bool(form.get("urgent"))),
                  listing_id="" if lid == "admin" else (S.canonical(lid) if lid else x.listing_id))
        await save_photos(f"task-{tid}", form.getlist("photo"), "task")
        return RedirectResponse(f"/admin/uzduotys/{tid}", status_code=303)

    @app.post("/admin/uzduotys/{tid}/planas")
    def admin_task_plan(request: Request, tid: int, diena: str = Form(""), nuo: str = Form("10:00"), iki: str = Form("")):
        """Admin sets the visit (e.g. for an outside specialist who doesn't use the app)."""
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        if not diena:
            tk.update(S.db, tid, plan_from=None, plan_to=None)
            return RedirectResponse(f"/admin/uzduotys/{tid}", status_code=303)
        when = plan_from_form(diena, nuo, iki)
        if not when:
            return RedirectResponse(f"/admin/uzduotys/{tid}", status_code=303)
        a_, b_ = when
        if (a_, b_) != (x.plan_from, x.plan_to):
            tk.update(S.db, tid, plan_from=a_.isoformat(timespec="minutes"), plan_to=b_.isoformat(timespec="minutes") if b_ else None)
            y = tk.get(S.db, tid)
            tell_cleaners_about_visit(y)
            to = [i for i in y.ids if i != admin_person(request)]
            if to:
                notify_task(y, f"{'Kada' if y.office else 'Atvykimas'}: {tk.plan_text(y)}", to)
        return RedirectResponse(f"/admin/uzduotys/{tid}", status_code=303)

    @app.get("/admin/uzduotys/{tid}")
    def admin_task(request: Request, tid: int, sukurta: int = 0):
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        notifs.mark_read(S.db, None, ctx.now(), url_prefix=f"/admin/uzduotys/{tid}")
        ws = windows_for(x.listing_id)
        if phone(request):
            rid = f"task-{tid}"
            d0 = x.plan_from.date() if x.plan_from and x.plan_from.date() > ctx.now().date() else ctx.now().date()
            return render("admin_task_m.html", atab="uzduotys", x=x, plan=tk.plan_text(x), pname=prop_name(x.listing_id),
                          people=task_people(), me=admin_person(request), STATUSES=tk.STATUSES, photos=task_photos(tid),
                          sukurta=sukurta, windows=[window_text(w) for w in ws], free_now=free_now(ws),
                          props=S.listings(), short=_short, address=S.addresses().get(x.listing_id) if x.listing_id else None,
                          day_marks=day_marks_json(x.listing_id), plan_opts=day_opts(x.listing_id, ctx.now().date()),
                          today=ctx.now().date(), times=[f"{h:02d}:{m}" for h in range(7, 23) for m in ("00", "30")],
                          plan_day=(x.plan_from.date() if x.plan_from else d0).isoformat(),
                          cl_last=S.db.execute("SELECT * FROM messages WHERE reservation_id=? ORDER BY id DESC LIMIT 1", (rid,)).fetchone(),
                          cl_unread=S.db.execute("SELECT COUNT(*) FROM messages WHERE reservation_id=? AND cleaner_id IS NOT NULL "
                                                 "AND read_at IS NULL", (rid,)).fetchone()[0])
        return render("admin_task.html", page="tasks", x=x, plan=tk.plan_text(x), pname=prop_name(x.listing_id), men=task_people(),
                      KINDS=tk.KINDS, STATUSES=tk.STATUSES, photos=task_photos(tid), sukurta=sukurta,
                      windows=[window_text(w) for w in ws], props=S.listings(), short=_short,
                      day_marks=day_marks_json(x.listing_id))

    @app.post("/admin/uzduotys/{tid}")
    async def admin_task_save(request: Request, tid: int):
        admin_guard(request)
        x = tk.get(S.db, tid)
        if not x:
            raise HTTPException(404)
        form = await request.form()
        who = str(form.get("assignee") or "")
        assignee = int(who) if who.isdigit() else None
        ext = str(form.get("ext_name") or "").strip()[:60] if who == "ext" else ""
        tk.update(S.db, tid, ext_name=ext or None,
                  ext_phone=(str(form.get("ext_phone") or "").strip()[:30] or None) if ext else None)
        status = str(form.get("status") or x.status)
        fields = dict(title=str(form.get("title") or x.title).strip()[:120], details=str(form.get("details") or "").strip()[:2000],
                      kind=str(form.get("kind") or x.kind), urgent=int(bool(form.get("urgent"))),
                      status=status if status in tk.STATUSES else x.status)
        if assignee != x.assignee_id:   # the desktop form has one select; a group stays as it is unless changed
            fields["assignee_id"] = assignee
        if fields["status"] in ("nauja", "vykdoma") and not x.open:
            fields["done_at"] = None  # reopened
        tk.update(S.db, tid, **fields)
        await save_photos(f"task-{tid}", form.getlist("photo"), "task")
        if assignee and assignee != x.assignee_id and fields["status"] in ("nauja", "vykdoma"):
            notify_task(tk.get(S.db, tid), "Nauja užduotis" + (" (skubu)" if fields["urgent"] else ""), [assignee])
        return RedirectResponse(f"/admin/uzduotys/{tid}", status_code=303)

    owner_views.register(app, SimpleNamespace(
        S=S, ctx=ctx, render=render, cleaner_or_redirect=cleaner_or_redirect, is_admin=is_admin,
        admin_guard=admin_guard, admin_person=admin_person, prop_name=prop_name, region=region_of, notifs=notifs, TZ=TZ,
        task_photos=task_photos, save_photos=save_photos, notify_now=notify_now, unique_pin=unique_pin))

    return app
