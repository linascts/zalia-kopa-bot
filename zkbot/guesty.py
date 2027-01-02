"""Read-only client for the Guesty Open API.

Two Guesty limits shape this module:

* Each client ID may create only 5 access tokens per 24 hours, and a token
  lives 24 hours. We therefore cache the token on disk and reuse it, refresh it
  about an hour before it expires, and refuse to request a fourth token inside
  24 hours so a bug can never lock the account out.
* The account shares 15 requests/second, 120/minute and 5,000/hour across all
  tokens (the website uses the same pool). On HTTP 429 we wait for Retry-After
  and try again a few times.

The client reads Guesty data. Its one write: an owner's own stay, once the
admin approves it in the app, is created in Guesty as an owner reservation
(and canceled there if the owner or admin cancels it). Nothing else is changed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterator

import httpx

log = logging.getLogger(__name__)

TOKEN_URL = "https://open-api.guesty.com/oauth2/token"
API_BASE = "https://open-api.guesty.com/v1"

REFRESH_MARGIN_SECONDS = 60 * 60  # refresh one hour before expiry
MAX_TOKENS_PER_DAY = 3  # Guesty allows 5; keep two spare for manual use
DAY = 24 * 60 * 60
PAGE_SIZE = 100


class TokenBudgetExceeded(RuntimeError):
    """Raised instead of asking Guesty for a token we can't afford."""


@dataclass
class TokenCache:
    path: Path

    def load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)


class GuestyClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_cache_path: Path,
        *,
        http: httpx.Client | None = None,
        clock=time.time,
        sleep=time.sleep,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._cache = TokenCache(token_cache_path)
        self._http = http or httpx.Client(timeout=30)
        self._clock = clock
        self._sleep = sleep

    # ---- authentication -------------------------------------------------

    def access_token(self) -> str:
        data = self._cache.load()
        now = self._clock()
        token = data.get("access_token")
        if token and data.get("expires_at", 0) - REFRESH_MARGIN_SECONDS > now:
            return token

        recent = [t for t in data.get("issued_at", []) if now - t < DAY]
        if len(recent) >= MAX_TOKENS_PER_DAY:
            # Still usable? Prefer an almost-expired token over a lockout.
            if token and data.get("expires_at", 0) > now + 60:
                return token
            raise TokenBudgetExceeded(
                f"Already requested {len(recent)} Guesty tokens in the last 24h; "
                "refusing to request another. Check for a bug or a deleted token cache."
            )

        resp = self._http.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "scope": "open-api",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        body = resp.json()
        new = {
            "access_token": body["access_token"],
            "expires_at": now + int(body.get("expires_in", DAY)),
            "issued_at": recent + [now],
        }
        self._cache.save(new)
        return new["access_token"]

    # ---- requests -------------------------------------------------------

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(5):
            resp = self._http.get(
                f"{API_BASE}{path}",
                params=params,
                headers={
                    "Authorization": f"Bearer {self.access_token()}",
                    "Accept": "application/json",
                },
            )
            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                self._sleep(min(wait, 60))
                continue
            resp.raise_for_status()
            return resp.json()
        resp.raise_for_status()
        raise RuntimeError("Guesty kept answering 429 Too Many Requests")

    def send(self, method: str, path: str, body: dict[str, Any]) -> Any:
        """A write (POST/PUT). Used only for owner reservations, see the module notes.
        Never retried on errors other than 429, so a stay can't be created twice."""
        for attempt in range(5):
            resp = self._http.request(
                method, f"{API_BASE}{path}", json=body,
                headers={"Authorization": f"Bearer {self.access_token()}",
                         "Accept": "application/json", "Content-Type": "application/json"},
            )
            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                self._sleep(min(wait, 60))
                continue
            if resp.status_code >= 400:
                raise GuestyWriteError(resp.status_code, _error_text(resp))
            try:
                return resp.json()
            except ValueError:
                return {}
        raise GuestyWriteError(429, "Guesty kept answering 429 Too Many Requests")

    def _paged(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        skip = 0
        while True:
            body = self.get(path, {**params, "limit": PAGE_SIZE, "skip": skip})
            results = body.get("results", [])
            yield from results
            skip += len(results)
            if not results or skip >= body.get("count", skip):
                return

    # ---- data -----------------------------------------------------------

    def listings(self, guide: bool = False) -> list[dict[str, Any]]:
        fields = "_id nickname title address.city address.full timezone defaultCheckInTime defaultCheckOutTime active"
        if guide:  # apartment guide for cleaners: photos and the check-in instructions guests get
            fields += " pictures checkInInstructions"
        return list(self._paged("/listings", {"fields": fields}))

    def custom_fields(self) -> list[dict[str, Any]]:
        """The account's custom field definitions (id, key = name shown in Guesty, type)."""
        body = self.get("/accounts/custom-fields")
        return body if isinstance(body, list) else body.get("results", body.get("customFields", []))

    def guest_full_name(self, guest_id: str) -> str:
        """The booker's name (GET /guests-crud/{id}); shown on admin pages only."""
        body = self.get(f"/guests-crud/{guest_id}", {"fields": "firstName lastName fullName"})
        return guest_name({"guest": body}) if isinstance(body, dict) else ""

    def reservations_between(self, field: str, start: str, end: str) -> list[dict[str, Any]]:
        """Reservations whose `field` ("checkIn" or "checkOut") falls in [start, end].

        start/end are local ISO dates (YYYY-MM-DD). Uses the v3 search endpoint
        (the legacy GET /reservations is deprecated and refused for new keys).
        Results are normalised to one flat record per stay segment, see
        `normalise_v3`.
        """
        params = {
            f"filter[{field}][gte]": start,
            f"filter[{field}][lte]": end,
            "sort": field,
        }
        return [rec for r in self._search_v3(params) for rec in normalise_v3(r)]

    def _search_v3(self, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        skip = 0
        while True:
            body = self.get("/reservations-v3/search", {**params, "limit": PAGE_SIZE, "skip": skip})
            results = body.get("results", [])
            yield from results
            skip += len(results)
            if not results or not (body.get("pagination") or {}).get("hasMore"):
                return

    def reservation_notes(self, start: str, end: str) -> dict[str, str]:
        """{reservation ID: its "Reservation notes"} for check-outs in [start, end], for the comments in the
        owners' sheets. Only that field: key codes, special requests and cleaners' notes stay out."""
        day = timedelta(days=1)   # the search goes by UTC, a day around the edges loses nothing
        lo, hi = date.fromisoformat(start) - day, date.fromisoformat(end) + day
        params = {"filter[checkOut][gte]": lo.isoformat(), "filter[checkOut][lte]": hi.isoformat(), "sort": "checkOut"}
        return {str(r.get("reservationId") or r.get("_id")): reservation_note(r.get("notes"))
                for r in self._search_v3(params)}

    def money_and_notes(self, start: str, end: str) -> list[dict[str, Any]]:
        """`reservation_money` with each stay's note. The notes are extra: without them the money still
        comes, and "notes" is then None (unknown)."""
        out = self.reservation_money(start, end)
        try:
            notes = self.reservation_notes(start, end) if out else {}
        except Exception:
            log.exception("Reservation notes could not be read")
            notes = {}
        return [{**r, "notes": notes.get(r["id"])} for r in out]

    def payment_notes(self, reservation_id: str) -> list[dict[str, Any]]:
        """A stay's payments that carry a note: [{amount, date, note}]. The reports search has the payments
        without their notes, so this asks for one reservation at a time."""
        body = self.get("/payments", {"reservationId": reservation_id})
        return [{"amount": _num(p.get("amount")), "date": str(p.get("paidAt") or p.get("shouldBePaidAt") or "")[:10],
                 "note": note}
                for p in (body.get("payments") or [] if isinstance(body, dict) else [])
                if isinstance(p, dict) and _paid(p) and (note := " ".join(str(p.get("note") or "").split())[:200])]

    def reservation_money(self, start: str, end: str) -> list[dict[str, Any]]:
        """Money of the stays checking out in [start, end] (local dates), for the owners' pages.

        Reservation search (v3) has no money, so this reads the reports search, which returns
        Guesty's money object. Read-only, 100 per page. Returns flat records, see `money_record`.
        """
        params = {
            "filter[checkOutDate][gte]": start,
            "filter[checkOutDate][lte]": end,
            "filter[status][in]": "confirmed,checked_in,checked_out",
            "sort": "checkOut",
        }
        out: list[dict[str, Any]] = []
        skip = 0
        while True:
            body = self.get("/reservations-reports/reservations/search", {**params, "limit": PAGE_SIZE, "skip": skip})
            results = body.get("results", []) if isinstance(body, dict) else []
            out.extend(rec for r in results if (rec := money_record(r)))
            skip += len(results)
            total = body.get("count") if isinstance(body, dict) else None
            more = (body.get("pagination") or {}).get("hasMore") if isinstance(body, dict) else None
            if not results or len(results) < PAGE_SIZE or more is False or (total is not None and skip >= total):
                return out

    # ---- owner reservations (the only writes) ---------------------------

    def listing_owner_ids(self, listing_id: str) -> list[str]:
        """Guesty owners of a listing (largest share first)."""
        body = self.get(f"/owners/listings/{listing_id}/ownerships")
        rows = body.get("ownerships", []) if isinstance(body, dict) else []
        rows = sorted((r for r in rows if r.get("ownerId")), key=lambda r: -float(r.get("share") or 0))
        return [str(r["ownerId"]) for r in rows]

    def create_owner_reservation(self, listing_id: str, check_in: str, check_out: str, guests: int,
                                 note: str = "", owner_id: str | None = None) -> str:
        """Create a confirmed owner reservation; returns Guesty's reservation ID."""
        owner = owner_id or next(iter(self.listing_owner_ids(listing_id)), None)
        if not owner:
            raise GuestyWriteError(0, "Guesty šiam butui nepriskirtas savininkas (Owners)")
        body: dict[str, Any] = {
            "listingId": listing_id,
            "checkInDateLocalized": check_in,
            "checkOutDateLocalized": check_out,
            "source": "owner",
            "guestsCount": max(1, guests),
            "numberOfGuests": {"numberOfAdults": max(1, guests)},
            "creationInfo": {"owner": {"_id": owner}},
        }
        if note.strip():
            body["notes"] = {"other": note.strip()[:500]}
        res = self.send("POST", "/reservations-v3/owner/confirmed", body)
        rid = (res or {}).get("reservationId") or (res or {}).get("_id")
        if not rid:
            raise GuestyWriteError(0, "Guesty negrąžino rezervacijos ID")
        return str(rid)

    def cancel_reservation(self, reservation_id: str, by: str = "OWNER") -> None:
        self.send("PUT", f"/reservations-v3/{reservation_id}/status", {"status": "canceled", "canceledBy": by})


class GuestyWriteError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}" if status else message)
        self.status, self.message = status, message


def _error_text(resp: Any) -> str:
    try:
        body = resp.json()
    except ValueError:
        return (resp.text or "")[:200]
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err)[:200]
    return str(err or body.get("message") if isinstance(body, dict) else body)[:200]


def _num(v: Any) -> float:
    try:
        return round(float(v), 2) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _line_kind(it: dict[str, Any]) -> str:
    """"vat", "tax" (the city's) or "" for anything else, by the names of an invoice line."""
    words = " ".join(str(it.get(k) or "") for k in ("title", "name", "type", "normalType")).upper()
    if re.search(r"(?<![A-Z])(VAT|PVM)(?![A-Z])|VALUE.ADDED", words):
        return "vat"
    if re.search(r"(?<![A-Z])(TAX|CITY.TAX|TOURIS|OCCUPANCY|PAGALV|RINKLIAV|MIESTO)", words):
        return "tax"
    return ""


def _counted_tax(it: dict[str, Any]) -> bool:
    return bool(it.get("isTax")) or "TAX" in str(it.get("normalType") or it.get("type") or "").upper()


def misfiled_city_tax(m: dict[str, Any], taxes: float) -> float:
    """The city tax that came as an ordinary fee (some Booking.com stays), so Guesty's `totalTaxes` lacks it.
    When VAT was worked out on it as well, the guest's 2 € a night stand there as 1.65 € plus VAT."""
    lines = [it for it in m.get("invoiceItems") or [] if isinstance(it, dict)]
    city = sum(_num(it.get("amount")) for it in lines if _line_kind(it) == "tax" and not _counted_tax(it))
    if city <= 0 or taxes > city - 0.05:   # counted already
        return 0.0
    vat = included_vat(m)
    rest = sum(_num(it.get("amount")) for it in lines if _line_kind(it) != "vat")
    if vat > 0 and abs(vat - rest * 0.21) < 0.05:
        city *= 1.21
    return round(city, 2)


def included_vat(m: dict[str, Any]) -> float:
    """The VAT in the price of a stay. Guesty counts it among the taxes, together with the city tax, but
    it is a part of the price the guest agreed to (Booking.com: "Rate includes 21 % VAT")."""
    vat = 0.0
    for it in m.get("invoiceItems") or []:
        if isinstance(it, dict) and _line_kind(it) == "vat":
            vat += _num(it.get("amount"))
    return vat


def money_record(r: dict[str, Any]) -> dict[str, Any] | None:
    """One reservation's dates and money, flat. None when it lacks an ID, listing or dates."""
    m = r.get("money") or {}
    listing = r.get("listing") if isinstance(r.get("listing"), dict) else {}
    lid = r.get("listingId") or listing.get("_id")
    ci = str(r.get("checkInDateLocalized") or r.get("checkIn") or "")[:10]
    co = str(r.get("checkOutDateLocalized") or r.get("checkOut") or "")[:10]
    rid = r.get("_id") or r.get("reservationId")
    if not (rid and lid and len(ci) == 10 and len(co) == 10):
        return None
    if str(r.get("source") or "").lower() in ("owner", "owner-guest"):
        return None  # the owner's own stays earn nothing; they are shown in the calendar instead
    # Guesty breaks the commission down with its tax only for newer reservations: an older one can have 0 there
    fees = _num(m.get("hostServiceFeeIncTax")), _num(m.get("hostServiceFee"))
    if "booking" in str(r.get("source") or (r.get("integration") or {}).get("platform") or "").lower():
        fees = fees[::-1]   # before VAT: `owners.channel_fee` adds it, together with what Guesty leaves out
    channel_fee = fees[0] or fees[1]
    acc = m.get("fareAccommodationAdjusted")
    if acc in (None, ""):
        acc = m.get("fareAccommodation")
    taxes = round(max(_num(m.get("totalTaxes")) - included_vat(m), 0.0), 2)
    taxes = round(taxes + misfiled_city_tax(m, taxes), 2)
    return {
        "id": str(rid), "listing_id": str(lid), "check_in": ci, "check_out": co,
        "nights": int(r.get("nightsCount") or 0), "status": str(r.get("status") or ""),
        "channel": str(r.get("source") or (r.get("integration") or {}).get("platform") or ""),
        "currency": str(m.get("currency") or "EUR"),
        "accommodation": _num(acc), "cleaning_fee": _num(m.get("fareCleaning")),
        "payout": _num(m.get("hostPayout")), "channel_fee": channel_fee, "taxes": taxes,
        "guests": int(_num(r.get("guestsCount"))) or sum(
            _count(r, k) for k in ("numberOfAdults", "numberOfChildren", "numberOfInfants")),
        "pay": payment_kind(r),
        "details": money_details(r),
    }


def _pay_kind(p: dict[str, Any]) -> str:
    pm = p.get("paymentMethod") if isinstance(p.get("paymentMethod"), dict) else {}
    raw = " ".join(str(x or "") for x in (pm.get("method"), p.get("method"), pm.get("type"), pm.get("provider"),
                                           pm.get("paymentProviderType"))).upper()
    if "CASH" in raw:
        return "grynais"
    if "BANK" in raw or "TRANSFER" in raw or "WIRE" in raw:
        return "pavedimas"
    if "VCC" in raw or "VIRTUAL" in raw or "CHANNEL" in raw or "PLATFORM" in raw:
        return "platforma"
    return "kortele" if raw.strip() else ""


def _paid(p: dict[str, Any]) -> bool:
    status = str(p.get("status") or "").upper()
    return not status or status in ("SUCCEEDED", "PAID", "SUCCESS", "COMPLETED")


def money_details(r: dict[str, Any]) -> dict[str, Any]:
    """The invoice lines (accommodation, cleaning, late check-out, pet, taxes...) and the payments
    (how, how much, when; their notes come from `payment_notes`) of a reservation, as Guesty has them; for the owner's stay list."""
    m = r.get("money") or {}
    items = []
    for it in m.get("invoiceItems") or []:
        if not isinstance(it, dict):
            continue
        amount = _num(it.get("amount"))
        if abs(amount) < 0.005:
            continue
        typ = str(it.get("normalType") or it.get("type") or "")
        items.append({"title": str(it.get("title") or it.get("name") or typ or "Kita")[:60], "amount": amount,
                      "type": typ.upper()[:20],
                      "tax": _counted_tax(it) or bool(_line_kind(it))})
    payments = []
    for p in m.get("payments") or []:
        if isinstance(p, dict) and _paid(p) and abs(_num(p.get("amount"))) >= 0.005:
            payments.append({"kind": _pay_kind(p), "amount": _num(p.get("amount")),
                             "date": str(p.get("paidAt") or p.get("shouldBePaidAt") or "")[:10]})
    return {"items": items, "payments": payments}


PLATFORM_CHANNELS = ("airbnb", "booking", "expedia", "vrbo", "homeaway", "agoda", "tripadvisor")


def payment_kind(r: dict[str, Any]) -> str:
    """How the guest paid: 'platforma' (Airbnb, Booking.com... collect and pay out), 'pavedimas',
    'grynais', 'kortele', or '' when Guesty doesn't say. Taken from the payments recorded on the
    reservation (money.payments[].paymentMethod.method), the largest amount wins."""
    m = r.get("money") or {}
    sums: dict[str, float] = {}
    for p in m.get("payments") or []:
        if not isinstance(p, dict) or not _paid(p):
            continue
        kind = _pay_kind(p)
        if kind:
            sums[kind] = sums.get(kind, 0.0) + abs(_num(p.get("amount")))
    if sums:
        return max(sums.items(), key=lambda kv: kv[1])[0]
    channel = str(r.get("source") or (r.get("integration") or {}).get("platform") or "").lower().replace(".", "")
    if any(channel.startswith(c) for c in PLATFORM_CHANNELS):
        return "platforma"   # the channel collected the money and pays it out
    return ""


def reservation_note(notes: Any) -> str:
    """Guesty's "Reservation notes" (the key is "other")."""
    text = notes.get("other") if isinstance(notes, dict) else None
    return text.replace("\r", "").strip()[:1000].strip() if isinstance(text, str) else ""


def _cleaning_note(notes: Any) -> str:
    if not isinstance(notes, dict):
        return ""
    for key, value in notes.items():
        if "clean" in key.lower() and isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _count(seg: dict[str, Any], key: str) -> int:
    try:
        return int((seg.get("numberOfGuests") or {}).get(key) or 0)
    except (TypeError, ValueError):
        return 0


def guest_name(r: dict[str, Any]) -> str:
    """The main guest's name as Guesty shows it (for the admin calendar only)."""
    def name_of(g: Any) -> str:
        if not isinstance(g, dict):
            return ""
        full = g.get("fullName") or g.get("name") or " ".join(
            x for x in (g.get("firstName"), g.get("lastName")) if isinstance(x, str) and x)
        return full.strip() if isinstance(full, str) else ""
    for key in ("guest", "mainGuest", "primaryGuest"):
        if n := name_of(r.get(key)):
            return n
    guests = r.get("guests")
    if isinstance(guests, list):
        main = [g for g in guests if isinstance(g, dict) and (g.get("isMainGuest") or g.get("isPrimary"))]
        for g in main + [g for g in guests if isinstance(g, dict)]:
            if n := name_of(g) or name_of(g.get("guest")):
                return n
    for key in ("guestName", "guestFullName"):
        if isinstance(r.get(key), str) and r[key].strip():
            return r[key].strip()
    return ""


def normalise_v3(r: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a v3 reservation into one record per stay segment.

    Most reservations have a single segment. A mid-stay move between units
    becomes several segments, and each one needs its own cleaning, so each
    gets its own record with ID "<reservationId>:<n>".
    """
    rid = r.get("reservationId") or r.get("_id")
    stays = r.get("stay") or [r]
    records = []
    for i, seg in enumerate(stays):
        records.append({
            "_id": rid if len(stays) == 1 else f"{rid}:{i}",
            "reservationId": rid,
            "listingId": seg.get("listingId") or r.get("listingId"),
            "status": r.get("status"),
            "confirmationCode": r.get("confirmationCode"),
            "source": r.get("source"),
            "checkIn": seg.get("checkIn") or r.get("checkIn"),
            "checkOut": seg.get("checkOut") or r.get("checkOut"),
            "checkInDateLocalized": seg.get("checkInDateLocalized") or r.get("checkInDateLocalized"),
            "checkOutDateLocalized": seg.get("checkOutDateLocalized") or r.get("checkOutDateLocalized"),
            # Agreed early check-in / late check-out, if Guesty sends one.
            "plannedArrival": seg.get("plannedArrival") or r.get("plannedArrival"),
            "plannedDeparture": seg.get("plannedDeparture") or r.get("plannedDeparture"),
            "guestsCount": seg.get("guestsCount"),
            "channel": r.get("channel"),
            "guestName": guest_name(r),
            "guestId": r.get("guestId") if isinstance(r.get("guestId"), str) else None,
            # stay[].numberOfGuests = {numberOfAdults, numberOfChildren, numberOfInfants[, numberOfPets]}
            "adults": _count(seg, "numberOfAdults"),
            "children": _count(seg, "numberOfChildren"),
            "infants": _count(seg, "numberOfInfants"),
            "pets": _count(seg, "numberOfPets"),
            # Guesty's own "Notes for cleaner" (reservation notes; the key holds "clean").
            # General notes and special requests are deliberately not shown to cleaners.
            "notes_cleaner": _cleaning_note(r.get("notes")),
            # Custom field values (fieldId -> value); only the cleaner-note field is ever shown.
            "customFields": {c.get("fieldId"): c.get("value") for c in (r.get("customFields") or [])
                             if isinstance(c, dict) and c.get("fieldId")},
        })
    return records
