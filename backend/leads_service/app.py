"""
The leads service: a small READ-ONLY HTTP API over the India places database, for the SiteBlitz website's team
workspace (TEAM-CONTRACT.md, "GET {LEADS_API}/v1/places" and "/v1/stats"). It is a separate process from the
dashboard (port 8730) and binds 127.0.0.1:8731; the website reaches it later through a Cloudflare tunnel.

Security:
- `Authorization: Bearer <LEADS_SYNC_KEY>` on every route except /health. The key is 32+ characters, compared in
  constant time. No key configured (or shorter than 32) = 503 on every protected route; a wrong key = 401.
- Rate limit: a sliding window per KEY (LEADS_RATE_PER_MINUTE, default 30 requests/minute) and a daily budget of rows per
  key (LEADS_DAILY_ROW_BUDGET, default 50,000, UTC day, kept in a small file so a restart does not reset it). A request
  without the right key only counts against its own client's failed-sign-in window (10/minute): garbage can never use up
  the real client's allowance. The key is checked BEFORE the parameters are validated.
- Read-only: the database file is opened `mode=ro`; there is no route that writes. GET only.
- Parameterised SQL, `limit` <= 100, a name search of 3-80 characters, a query that runs over 8 s is cancelled.
- Nothing secret is logged: the key never appears in a log line, an error or a response.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from collections import defaultdict, deque
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from concurrent.futures import ThreadPoolExecutor


from backend.leads_service import clean, kundali, serve_copy, store
from backend.leads_service.store import BadCursor, Database, Filters, QueryTooSlow, Store

WORKERS = 4              # a few long-lived threads, each with its own warm read-only connection (not 40 cold ones)
MIN_KEY_LENGTH = 32
RATE_PER_MINUTE = 30                 # list requests per minute per key (env LEADS_RATE_PER_MINUTE)
DAILY_ROW_BUDGET = 50_000            # rows per key per UTC day (env LEADS_DAILY_ROW_BUDGET)
FAILED_PER_MINUTE = 10
NAME_MIN, NAME_MAX = 3, 80
STATS_TTL_SECONDS = 3 * 3600


class SlidingWindow:
    """At most `limit` events per `window` seconds per key. In memory: it restarts with the service."""

    def __init__(self, limit: int, window: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str) -> Optional[int]:
        """Records an event. None when allowed, else the seconds until a slot frees up."""
        now = self.clock()
        with self._lock:
            q = self._events[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return max(1, int(q[0] + self.window - now) + 1)
            q.append(now)
            if len(self._events) > 5000:               # forget clients that have been quiet for a window
                for k in [k for k, v in self._events.items() if not v or v[-1] <= now - self.window]:
                    self._events.pop(k, None)
            return None


def env_int(name: str, default: int) -> int:
    """A positive whole number from the environment, else the default (a typo must not switch a limit off)."""
    try:
        value = int(os.environ.get(name, "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


class RowBudget:
    """Rows handed out per key per UTC day. Persisted in a small JSON file (when `path` is given) so that restarting the
    service does not give a leaked key a fresh budget. The file holds a hash prefix of the key, never the key."""

    def __init__(self, limit: int, path: Optional[Path] = None, today: Callable[[], str] = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d")):
        self.limit, self.path, self.today = limit, path, today
        self._lock = threading.Lock()
        self._state: dict = {"day": today(), "rows": {}}
        if path and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("day") == self._state["day"] and isinstance(loaded.get("rows"), dict):
                    self._state = loaded
            except (OSError, ValueError):
                pass                       # an unreadable file starts a new day at zero: the limit still holds within this run

    def _roll(self) -> None:
        if self._state["day"] != self.today():
            self._state = {"day": self.today(), "rows": {}}

    def exhausted(self, who: str) -> bool:
        with self._lock:
            self._roll()
            return self._state["rows"].get(who, 0) >= self.limit

    def used(self, who: str) -> int:
        with self._lock:
            self._roll()
            return int(self._state["rows"].get(who, 0))

    def add(self, who: str, rows: int) -> None:
        if rows <= 0:
            return
        with self._lock:
            self._roll()
            self._state["rows"][who] = int(self._state["rows"].get(who, 0)) + rows
            if self.path:
                try:
                    tmp = self.path.with_name(self.path.name + ".tmp")
                    tmp.write_text(json.dumps(self._state), encoding="utf-8")
                    os.replace(tmp, self.path)
                except OSError:
                    pass                   # losing the file only loses the restart protection, never blocks a request

    def seconds_left(self) -> int:
        now = datetime.now(timezone.utc)
        return max(60, int(86400 - (now.hour * 3600 + now.minute * 60 + now.second)))


async def _run(pool: ThreadPoolExecutor, fn, *args):
    import asyncio
    return await asyncio.get_running_loop().run_in_executor(pool, fn, *args)


def places_db_path() -> Path:
    env = os.environ.get("PLACES_DB")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "SiteBlitzLeadGen" / "data" / "india_places.db"


def create_app(db_path: Optional[Path] = None, key_getter: Optional[Callable[[], Optional[str]]] = None,
               clock: Callable[[], float] = time.monotonic, rate_per_minute: Optional[int] = None,
               warm: bool = False, serve_path: Optional[Path] = None, daily_row_budget: Optional[int] = None,
               budget_path: Optional[Path] = None, on_stop: Optional[Callable[[], None]] = None,
               hot_dir: Optional[Path] = None, dnc=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        yield
        if on_stop:                       # runs when uvicorn shuts down cleanly (the start script writes its "stopped" line here)
            on_stop()

    # redirect_slashes off: "/v1/places/" is a 404, not a 307 that tells a stranger the route exists
    app = FastAPI(title="SiteBlitz leads service", version="1", docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=lifespan)
    db = Database(db_path or places_db_path())
    serve = serve_copy.ServeCopy(serve_path or serve_copy.default_path(), db)
    st = Store(db, serve)
    # Lead Profile inputs (kundali.json per hot lead folder, scripts/kundali_scan.py): only on request, see withProfile.
    # `dnc` (tests): a push.DoNotContact; default = the do-not-contact files push_hot reads, followed while the service runs.
    # A do-not-contact lead's profile is never attached; an unreadable list attaches none (kundali.ProfileStore).
    profiles = kundali.ProfileStore(hot_dir or kundali.hot_dir(), dnc=dnc)
    get_key = key_getter or (lambda: os.environ.get("LEADS_SYNC_KEY"))
    rate = rate_per_minute if rate_per_minute is not None else env_int("LEADS_RATE_PER_MINUTE", RATE_PER_MINUTE)
    budget = RowBudget(daily_row_budget if daily_row_budget is not None else env_int("LEADS_DAILY_ROW_BUDGET", DAILY_ROW_BUDGET),
                       budget_path)
    limiter = SlidingWindow(rate, clock=clock)              # per KEY
    failures = SlidingWindow(FAILED_PER_MINUTE, clock=clock)  # per client, failed sign-ins only
    pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="leads")

    async def in_pool(fn, *args):
        return await _run(pool, fn, *args)

    stats_cache: dict = {"at": 0.0, "value": None}
    stats_lock = threading.Lock()

    def reply(status: int, body: dict, headers: Optional[dict] = None) -> JSONResponse:
        h = {"Cache-Control": "no-store"}
        h.update(headers or {})
        return JSONResponse(body, status_code=status, headers=h)

    def client_of(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def guard(request: Request) -> Optional[JSONResponse]:
        """None = allowed. 503 no key configured, 401 wrong key, 429 too many (per key) or the daily row budget used up.
        Order matters: a request without the right key is judged on its own client's failed-sign-in window and never
        touches the key's allowance, so garbage cannot lock the real client out."""
        key = get_key()
        if not key or len(key) < MIN_KEY_LENGTH:
            return reply(503, {"ok": False, "error": "service key is not configured"})
        who = client_of(request)
        header = request.headers.get("authorization", "")
        scheme, _, given = header.partition(" ")
        ok = scheme.lower() == "bearer" and hmac.compare_digest(given.strip().encode(), key.encode())
        if not ok:
            wait = failures.hit(who)
            if wait is not None:
                return reply(429, {"ok": False, "error": "too many failed sign-ins"}, {"Retry-After": str(wait)})
            return reply(401, {"ok": False, "error": "unauthorized"}, {"WWW-Authenticate": "Bearer"})
        request.state.key_id = hashlib.sha256(key.encode()).hexdigest()[:16]
        wait = limiter.hit(request.state.key_id)
        if wait is not None:
            return reply(429, {"ok": False, "error": "rate limit"}, {"Retry-After": str(wait)})
        if request.url.path == "/v1/places" and budget.exhausted(request.state.key_id):     # /v1/stats returns no rows and is cached
            return reply(429, {"ok": False, "error": "daily row budget used up"}, {"Retry-After": str(budget.seconds_left())})
        return None

    @app.middleware("http")
    async def small_requests_only(request: Request, call_next):
        # GET only: a body is never read, and a big one is refused up front (contract: body max 1 MB).
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > 1_000_000:
            return reply(413, {"ok": False, "error": "body too large"})
        if request.method not in ("GET", "HEAD"):
            return reply(405, {"ok": False, "error": "read-only service"}, {"Allow": "GET, HEAD"})
        if request.url.path.startswith("/v1/"):
            denied = guard(request)          # before FastAPI validates the parameters: a stranger learns no parameter names
            if denied:
                return denied
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health():
        """Open (no data): is the process up and the database file there. The tunnel's health check uses it."""
        return {"ok": True, "database": db.path.is_file()}

    @app.get("/v1/places")
    async def places(
        request: Request,
        q: Optional[str] = Query(None, max_length=200),
        state: Optional[str] = Query(None, max_length=80),
        city: Optional[str] = Query(None, max_length=80),
        category: Optional[str] = Query(None, max_length=80),
        needsWebsite: Optional[bool] = Query(None),
        tier: Optional[int] = Query(None, ge=0, le=2, description="1 or 2 = that hot tier; 0 = any hot lead"),
        hasPhone: Optional[bool] = Query(None),
        hasEmail: Optional[bool] = Query(None),
        limit: int = Query(store.DEFAULT_LIMIT, ge=1, le=store.MAX_LIMIT),
        after: Optional[str] = Query(None, max_length=120),
        withProfile: Optional[bool] = Query(None, description="true = attach the Lead Profile inputs where a lead has them"),
    ):
        for name, value in (("q", q), ("state", state), ("city", city), ("category", category), ("after", after)):
            if value and "\x00" in value:
                return reply(422, {"ok": False, "error": f"{name}: contains a character that is not allowed"})
        if hasPhone is False and not ((state or "").strip() or (city or "").strip() or (category or "").strip()):
            # "everything without a phone number" scans millions of rows and held all 4 workers for 8 s
            return reply(422, {"ok": False, "error": "hasPhone=false needs a state, city or category"})
        if hasPhone is False:
            # every place in this database has a mobile number (the export only holds places with one: DATA-INVENTORY.md), so
            # nothing can match: answer at once instead of scanning millions of rows for 8 s
            return reply(200, {"ok": True, "items": [], "next": None, "total": None if after else 0, "totalCapped": False,
                               "source": {"name": store.SOURCE_NAME, "licence": store.LICENCE_NOTE}})
        text = q.strip() if q and q.strip() else None
        if text and not (NAME_MIN <= len(text) <= NAME_MAX):
            return reply(422, {"ok": False, "error": f"q: {NAME_MIN} to {NAME_MAX} characters"})
        f = Filters(q=text, state=(state or "").strip() or None, city=(city or "").strip() or None,
                    category=(category or "").strip() or None, needs_website=needsWebsite, tier=tier,
                    has_phone=hasPhone, has_email=hasEmail, limit=limit, after=after)
        try:
            out = await in_pool(st.page, f)
        except BadCursor as exc:
            return reply(422, {"ok": False, "error": str(exc)})
        except QueryTooSlow:
            return reply(503, {"ok": False, "error": "query took too long: add a filter (state, city or category)"})
        except FileNotFoundError:
            return reply(503, {"ok": False, "error": "the places database is not available"})
        if withProfile and out.get("items"):
            # the same key, rate limit and row budget as the page itself: no new route, nothing public
            await in_pool(attach_profiles, out["items"])
        budget.add(request.state.key_id, len(out.get("items") or []))
        return reply(200, {"ok": True, **out, "source": {"name": store.SOURCE_NAME, "licence": store.LICENCE_NOTE}})

    def attach_profiles(items: list) -> None:
        for item in items:
            prof = profiles.get(item.get("oid"), row=item)
            if prof:
                item["profile"] = prof

    @app.get("/v1/stats")
    async def stats(request: Request):
        try:
            value = await in_pool(_stats_cached)
        except QueryTooSlow:
            return reply(503, {"ok": False, "error": "statistics are being prepared, try again in a minute"})
        except FileNotFoundError:
            return reply(503, {"ok": False, "error": "the places database is not available"})
        return reply(200, value)

    def _stats_cached() -> dict:
        with stats_lock:
            if stats_cache["value"] is None or clock() - stats_cache["at"] > STATS_TTL_SECONDS:
                stats_cache["value"] = compute_stats(db)
                stats_cache["at"] = clock()
            return stats_cache["value"]

    def warm_up() -> None:
        """Touches the pages the website asks for first, so the first real request is not a cold-disk one (3-8 s)."""
        try:
            for kw in ({"tier": 0}, {"tier": 1}, {"tier": 0, "state": "Maharashtra"}, {"tier": 0, "state": "Gujarat"}, {}):
                st.page(Filters(limit=50, **kw))
            st.page(Filters(limit=50, q="shree"))
            _stats_cached()
        except Exception:      # a warm-up failure must never stop the service
            pass

    if warm:
        for _ in range(WORKERS):          # one warm-up per worker thread: each has its own connection and cache
            pool.submit(warm_up)
    app.state.store = st
    app.state.db = db
    app.state.compute_stats = lambda: compute_stats(db)
    return app


def _meta(db: Database, key: str):
    rows = db.run("SELECT value FROM load_meta WHERE key = ?", [key])
    if not rows:
        return None
    try:
        return json.loads(rows[0][0])
    except (ValueError, TypeError):
        return rows[0][0]


def compute_stats(db: Database) -> dict:
    """Totals per state / category / tier. The big counts come from the numbers the loader stored (a COUNT over 2.6 M rows
    takes 40 s cold); the hot-lead counts are one GROUP BY over the 425 k-row hot list."""
    summary = _meta(db, "summary") or {}
    facets = _meta(db, "facets_unfiltered") or {}
    hot_counts = _meta(db, "hot_counts") or {}
    hot_by_state = db.run("SELECT state_canonical AS s, tier AS t, count(*) AS n FROM hot_lead GROUP BY 1, 2", seconds=30)
    per_state: dict[str, dict] = {}
    for r in hot_by_state:
        name = r["s"] or "(state not given)"
        d = per_state.setdefault(name, {"state": name, "hotTier1": 0, "hotTier2": 0})
        d["hotTier1" if r["t"] == 1 else "hotTier2"] += r["n"]
    # places per official state: the loader's ranking summary (canonical names), else nothing is claimed
    board = _meta(db, "state_leaderboard") or []
    for row in board if isinstance(board, list) else []:
        name = row.get("state")
        if name in per_state or name:
            d = per_state.setdefault(name, {"state": name, "hotTier1": 0, "hotTier2": 0})
            d["places"] = row.get("places")
            d["needsWebsitePct"] = row.get("pct_needs_website")
    states = sorted(per_state.values(), key=lambda d: -((d.get("hotTier1") or 0) + (d.get("hotTier2") or 0)))
    cats = [{"category": clean.plain_category(c.get("value")) or "(no category)", "key": c.get("value") or None,
             "places": c.get("count")} for c in (facets.get("categories") or [])]
    tiers = (hot_counts.get("tiers") or {})
    return {
        "ok": True,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": {"name": store.SOURCE_NAME, "licence": store.LICENCE_NOTE,
                   "loadedAt": summary.get("loaded_at"), "visitsReadAt": summary.get("visits_read_at"),
                   "hotListBuiltAt": _meta(db, "hot_built_at"), "scoredAt": _meta(db, "ranked_at")},
        "totals": {
            "places": summary.get("rows"),
            "hot": sum(int(v) for v in tiers.values()) if tiers else None,
            "withEmail": summary.get("has_email"), "withWhatsapp": summary.get("has_whatsapp"),
            "needsWebsite": summary.get("needs_website"),
        },
        "tiers": [{"tier": int(k), "count": int(v)} for k, v in sorted(tiers.items())],
        "signals": [{"signal": k, "meaning": clean.SIGNAL_TEXT.get(k), "count": v}
                    for k, v in (hot_counts.get("signals") or {}).items()],
        "states": states,
        "categories": cats,
        "categoriesNote": "the 80 largest categories of all places",
    }
