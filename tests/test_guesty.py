import json

import httpx
import pytest

from zkbot.guesty import DAY, GuestyClient, TokenBudgetExceeded


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, handler, clock):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GuestyClient("id", "secret", tmp_path / "tok.json", http=http, clock=clock, sleep=lambda s: None)


def test_token_is_cached_and_reused(tmp_path):
    calls = {"token": 0}

    def handler(req):
        if req.url.path == "/oauth2/token":
            calls["token"] += 1
            return httpx.Response(200, json={"access_token": f"T{calls['token']}", "expires_in": DAY})
        assert req.headers["Authorization"] == "Bearer T1"
        return httpx.Response(200, json={"results": [], "count": 0})

    clock = Clock()
    g = make(tmp_path, handler, clock)
    for _ in range(10):
        g.listings()
    # A fresh client (e.g. after a restart) also reuses the file cache
    make(tmp_path, handler, clock).listings()
    assert calls["token"] == 1


def test_token_refreshes_before_expiry(tmp_path):
    calls = {"token": 0}

    def handler(req):
        if req.url.path == "/oauth2/token":
            calls["token"] += 1
            return httpx.Response(200, json={"access_token": f"T{calls['token']}", "expires_in": DAY})
        return httpx.Response(200, json={"results": [], "count": 0})

    clock = Clock()
    g = make(tmp_path, handler, clock)
    g.listings()
    clock.t += DAY - 30 * 60  # 30 min before expiry: inside refresh margin
    g.listings()
    assert calls["token"] == 2


def test_refuses_to_burn_token_budget(tmp_path):
    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": 10})
        return httpx.Response(200, json={"results": [], "count": 0})

    clock = Clock()
    g = make(tmp_path, handler, clock)
    for _ in range(3):
        g.access_token()
        clock.t += 20  # token expired
    with pytest.raises(TokenBudgetExceeded):
        g.access_token()
    # 24h later the budget is back
    clock.t += DAY
    assert g.access_token() == "T"


def test_retries_on_429_and_paginates(tmp_path):
    state = {"n": 0}

    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": DAY})
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        skip = int(req.url.params["skip"])
        assert json.loads(req.url.params["filters"])[0]["operator"] == "$between"
        results = [{"_id": str(i)} for i in range(skip, min(skip + 100, 150))]
        return httpx.Response(200, json={"results": results, "count": 150})

    g = make(tmp_path, handler, Clock())
    got = g.reservations_between("checkOut", "2026-12-01", "2026-12-07")
    assert len(got) == 150


def test_only_get_requests_hit_the_api(tmp_path):
    methods = set()

    def handler(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "T", "expires_in": DAY})
        methods.add(req.method)
        return httpx.Response(200, json={"results": [], "count": 0})

    g = make(tmp_path, handler, Clock())
    g.listings()
    g.reservations_between("checkIn", "2026-12-01", "2026-12-07")
    assert methods == {"GET"}
