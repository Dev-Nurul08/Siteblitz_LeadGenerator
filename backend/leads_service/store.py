"""
Read-only access to the India places database for the leads service, and the one place that turns a database row into
a LEAD (the shape of docs TEAM-CONTRACT.md "POST /api/sync/leads").

Every query is parameterised: a value never reaches the SQL text. The only strings built into SQL are fixed fragments
chosen in this file (a column name from a closed list, a count of "?" placeholders). Name search goes through the
trigram index `places_fts`; there is no `LIKE '%x%'` anywhere.

The database is opened `mode=ro` + `query_only`. The loader (hourly refresh) writes the same file in WAL mode, so a
reader is never blocked by it.
"""

from __future__ import annotations

import base64
import heapq
import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from backend.leads_service import clean

SOURCE_NAME = "Overture Maps Places 2026-10-21.0"
LICENCE_NOTE = "Overture Maps Foundation, CDLA-Permissive-2.0"
INDIA_BOX = (6.0, 38.5, 68.0, 98.0)   # lat min/max, lon min/max: a coordinate outside is dropped, not corrected
NOT_A_STATE = {"(state not given)", ""}
TOTAL_CAP = 10_000
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
COUNT_SECONDS = 0.12    # the capped count of a rare filter can scan 150 k rows: after 0.12 s `total` is null (unknown), the page still comes
QUERY_SECONDS = 8.0     # a query that runs longer is cancelled (the service answers 503, never hangs)

# Columns read for a LEAD, and where each comes from. `h_*`/`r_*` are NULL for a place that is not a hot lead.
LEAD_COLUMNS = (
    "p.id AS id, p.overture_id, p.name, p.category, p.mobile, p.other_mobiles, p.found_extra_phones, p.found_phones, "
    "p.whatsapp, p.found_whatsapp, p.emails, p.found_emails, p.address, p.city, p.state, p.pincode, p.lat, p.lon, "
    "p.website, p.site_status, p.needs_website, p.needs_website_reason, p.facebook, p.found_facebook, p.instagram, "
    "p.found_instagram, p.linkedin, p.found_linkedin, p.youtube, p.found_youtube, p.twitter, p.found_twitter, "
    "p.source, p.site_visited_at, p.confidence, p.has_email, "
    "h.tier AS h_tier, h.hot_score AS h_score, h.hot_rank AS h_rank, h.signal AS h_signal, h.hot_reasons AS h_reasons, "
    "h.state_canonical AS h_state, r.india_rank AS r_india, sc.canonical AS sc_state"
)
LEAD_FROM_P = ("places p LEFT JOIN hot_lead h ON h.id = p.id LEFT JOIN place_rank r ON r.id = p.id "
               "LEFT JOIN place_state_canonical sc ON sc.state = p.state")
LEAD_FROM_H = ("hot_lead h JOIN places p ON p.id = h.id LEFT JOIN place_rank r ON r.id = p.id "
               "LEFT JOIN place_state_canonical sc ON sc.state = p.state")


# A city is a few thousand places: start from the city index and look each one up in the hot list, then sort that handful by
# hot_rank. (Left alone, the planner walks the whole hot list in rank order and checks the city of every row.)
LEAD_FROM_HC = ("places p CROSS JOIN hot_lead h ON h.id = p.id LEFT JOIN place_rank r ON r.id = p.id "
                "LEFT JOIN place_state_canonical sc ON sc.state = p.state")


# A name search in the hot list: start from the trigram index (a few thousand to 80 k ids), look each up in the hot list,
# sort by hot_rank. About 3x faster than walking the hot list and probing the index (measured 12 Dec 2026).
LEAD_FROM_HQ = ("places_fts f CROSS JOIN hot_lead h ON h.id = f.rowid CROSS JOIN places p ON p.id = h.id "
                "LEFT JOIN place_rank r ON r.id = p.id LEFT JOIN place_state_canonical sc ON sc.state = p.state")


def hot_from(f: "Filters") -> str:
    return LEAD_FROM_HQ if f.q else (LEAD_FROM_HC if f.city else LEAD_FROM_H)


def hot_count_from(f: "Filters") -> str:
    if f.q:
        return "places_fts f CROSS JOIN hot_lead h ON h.id = f.rowid CROSS JOIN places p ON p.id = h.id"
    return "places p CROSS JOIN hot_lead h ON h.id = p.id" if f.city else "hot_lead h JOIN places p ON p.id = h.id"


class QueryTooSlow(Exception):
    pass


class BadCursor(ValueError):
    pass


# ----------------------------------------------------------------------------------------------------- connections

class Database:
    """One read-only connection per worker thread (SQLite connections are not shared between threads)."""

    def __init__(self, path: Path, cache_mb: int = 48):
        self.path = Path(path)
        self.cache_mb = cache_mb
        self._local = threading.local()

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            if not self.path.is_file():
                raise FileNotFoundError(str(self.path))
            uri = "file:" + self.path.resolve().as_posix() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = 1")
            conn.execute(f"PRAGMA cache_size = {-self.cache_mb * 1024}")
            conn.execute("PRAGMA mmap_size = 0")
            self._local.conn = conn
        return conn

    def run(self, sql: str, params: list | tuple = (), seconds: float = QUERY_SECONDS) -> list[sqlite3.Row]:
        conn = self.connect()
        deadline = time.monotonic() + seconds

        def check() -> int:
            return 1 if time.monotonic() > deadline else 0

        conn.set_progress_handler(check, 20_000)   # every 20,000 VM steps: abort a runaway query
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc).lower():
                raise QueryTooSlow(sql[:80]) from exc
            raise
        finally:
            conn.set_progress_handler(None, 0)


# ----------------------------------------------------------------------------------------------------- the LEAD shape

def _num(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def lead_from_row(row: sqlite3.Row) -> dict:
    """A database row as a LEAD. A missing value is left out; an array is [] when empty. Nothing is guessed."""
    d = dict(row)
    lead: dict = {"oid": d["overture_id"]}

    def put(key: str, value: Any) -> None:
        if value is not None and value != "":
            lead[key] = value

    put("name", clean.proper_case_name(d.get("name")))
    put("category", clean.plain_category(d.get("category")))
    phones = clean.mobiles_from(d.get("mobile"))
    other = clean.mobiles_from(d.get("other_mobiles"), d.get("found_extra_phones"), d.get("found_phones"))
    wa = clean.whatsapp_number(d.get("found_whatsapp"), d.get("whatsapp"))
    if not phones and other:                       # the listed mobile is not a valid number: the next valid one leads
        phones, other = [other[0]], other[1:]
    primary = phones[0] if phones else None
    put("phone", primary)
    lead["otherPhones"] = [p for p in other if p != primary][:10]
    put("whatsapp", wa)
    lead["emails"] = clean.emails_from(d.get("emails"), d.get("found_emails"))[:10]
    put("address", clean.clean_text(d.get("address"), 400))
    city = clean.clean_text(d.get("city"), 80)
    if city and city.lower() not in ("(city not given)", "(not given)"):
        put("city", clean.proper_case_name(city))
    # only an official state name: the hot list's own `state_canonical` also holds cities typed in the state column
    # (11,728 hot leads on 12 Dec 2026: "Sikar", "Patna", ...), which must not appear as a state
    state = d.get("sc_state")
    if state and state not in NOT_A_STATE:
        put("state", state)
    pin = (d.get("pincode") or "").strip()
    if len(pin) == 6 and pin.isdigit() and pin[0] != "0":
        lead["pincode"] = pin
    lat, lon = _num(d.get("lat")), _num(d.get("lon"))
    if lat is not None and lon is not None and INDIA_BOX[0] <= lat <= INDIA_BOX[1] and INDIA_BOX[2] <= lon <= INDIA_BOX[3]:
        lead["lat"], lead["lon"] = round(lat, 6), round(lon, 6)
    put("website", clean.clean_url(d.get("website")))
    put("siteStatus", clean.clean_text(d.get("site_status"), 40))
    nw = d.get("needs_website")
    if nw in ("yes", "no"):                         # "unknown" = not checked yet: absent, never a guess
        lead["needsWebsite"] = nw == "yes"
    put("needsReason", clean.needs_reason_text(d.get("needs_website_reason")))
    for key, a, b in (("facebook", "facebook", "found_facebook"), ("instagram", "instagram", "found_instagram"),
                      ("linkedin", "linkedin", "found_linkedin"), ("youtube", "youtube", "found_youtube"),
                      ("twitter", "twitter", "found_twitter")):
        put(key, clean.clean_url(clean.first_nonempty(d.get(a), d.get(b))))
    if d.get("h_tier") is not None:
        lead["tier"] = int(d["h_tier"])
        lead["hotScore"] = int(d["h_score"])
        lead["hotRank"] = int(d["h_rank"])
        lead["reasons"] = clean.plain_reasons(d.get("h_signal"), d.get("h_reasons"))
    else:
        lead["reasons"] = []
    if d.get("r_india") is not None:
        lead["indiaRank"] = int(d["r_india"])
    put("source", clean.clean_text(d.get("source"), 100))
    put("checkedAt", clean.clean_text(d.get("site_visited_at"), 40))
    return lead


# ----------------------------------------------------------------------------------------------------- cursors

def encode_cursor(mode: str, key: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"m": mode, "k": key}, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(text: str, mode: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        obj = json.loads(raw)
        # a cursor of 2**63 or more cannot be a row id (SQLite integers stop there); a list or a number is not an object
        if not isinstance(obj, dict) or obj.get("m") != mode or type(obj.get("k")) is not int or not 0 <= obj["k"] < 2 ** 63:
            raise ValueError
        return obj["k"]
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        raise BadCursor("after: not a cursor from this list") from None


# ----------------------------------------------------------------------------------------------------- the query

@dataclass
class Filters:
    q: Optional[str] = None
    state: Optional[str] = None
    city: Optional[str] = None
    category: Optional[str] = None         # the database id (dental_clinic) or the plain words (Dental clinic)
    needs_website: Optional[bool] = None
    tier: Optional[int] = None             # 1, 2; any value turns on hot-lead mode. 0 = "any hot lead"
    has_phone: Optional[bool] = None
    has_email: Optional[bool] = None
    limit: int = DEFAULT_LIMIT
    after: Optional[str] = None
    state_values: list = field(default_factory=list)   # raw spellings of `state`, filled by Store.resolve_state
    state_canonical: Optional[str] = None


def fts_phrase(q: str) -> str:
    """A name search as one FTS5 phrase. Inside the quotes only a double quote is special; it is doubled."""
    return '"' + q.replace('"', '""') + '"'


class Store:
    def __init__(self, db: Database, serve=None):
        self.db = db
        self.serve = serve          # serve_copy.ServeCopy or None: a finished copy of the hot list, used only while current
        self._spellings: Optional[dict[str, tuple[str, list[str]]]] = None
        self._category_ids: Optional[dict[str, str]] = None
        self._big_categories: Optional[set] = None
        self._bounds: dict[str, tuple[int, int, float]] = {}
        self._lock = threading.Lock()

    # -- small lookups, cached for the life of the process (they change only with a loader run)
    def spellings(self) -> dict[str, tuple[str, list[str]]]:
        """official name (lower case) -> (official name, every spelling of it in the places table)."""
        with self._lock:
            if self._spellings is None:
                m: dict[str, tuple[str, list[str]]] = {}
                for r in self.db.run("SELECT state, canonical FROM place_state_canonical WHERE canonical IS NOT NULL"):
                    m.setdefault(r["canonical"].lower(), (r["canonical"], []))[1].append(r["state"])
                self._spellings = m
            return self._spellings

    def resolve_state(self, f: Filters) -> None:
        """`state` is the official name; every spelling the map data uses for it is searched (indexed `state IN (...)`)."""
        if not f.state:
            return
        found = self.spellings().get(f.state.strip().lower())
        if found:
            f.state_canonical, f.state_values = found[0], list(found[1])
        else:                                   # a value the ranking does not know: matched as written
            f.state_canonical, f.state_values = f.state.strip(), [f.state.strip()]

    def category_id(self, text: str) -> str:
        """The plain words of a category ("Dental clinic") back to its database id (dental_clinic)."""
        guess = text.strip().lower().replace(" ", "_")
        return guess

    def big_categories(self) -> set:
        """The 80 largest categories (the loader stores their sizes). A big category is dense in the table (0.4 % or more), so a
        page is found by walking the table in id order; the category index would first have to sort 100,000 ids."""
        with self._lock:
            if self._big_categories is None:
                try:
                    rows = self.db.run("SELECT value FROM load_meta WHERE key = 'facets_unfiltered'")
                    data = json.loads(rows[0][0]) if rows else {}
                    self._big_categories = {c["value"] for c in data.get("categories", []) if c.get("value") and c.get("count", 0) >= 10000}
                except (ValueError, KeyError, TypeError, sqlite3.Error):
                    self._big_categories = set()
            return self._big_categories

    def state_bounds(self, spelling: str) -> tuple[int, int]:
        """Lowest and highest row id of one spelling of a state. The export is sorted by state, so a state is one block of
        ids: a query with `id BETWEEN lo AND hi` walks that block in id order and stops after the page, instead of
        sorting every row of the state. Cached 10 minutes; the bounds only narrow the search, they never change a result
        (every row of the state is inside them)."""
        now = time.monotonic()
        with self._lock:
            hit = self._bounds.get(spelling)
            if hit and now - hit[2] < 600:
                return hit[0], hit[1]
        row = self.db.run("SELECT min(id), max(id) FROM places WHERE state = ?", [spelling])[0]
        lo, hi = (int(row[0]), int(row[1])) if row[0] is not None else (1, 0)
        with self._lock:
            self._bounds[spelling] = (lo, hi, now)
        return lo, hi

    # -- the page
    def page(self, f: Filters) -> dict:
        self.resolve_state(f)
        hot = f.tier is not None
        mode = "h" if hot else "p"
        after = decode_cursor(f.after, mode) if f.after else None
        n = f.limit + 1
        if hot and self.serve is not None and self.serve.usable():
            leads = self.serve.page(f, after, n)
            more = len(leads) > f.limit
            leads = leads[: f.limit]
            nxt = encode_cursor("h", int(leads[-1]["hotRank"])) if more and leads else None
            total, capped = (None, False)
            if after is None:
                c = self.serve.count(f)
                total, capped = (None, False) if c is None else (min(c, TOTAL_CAP), c > TOTAL_CAP)
            return {"items": leads, "next": nxt, "total": total, "totalCapped": capped}
        if hot:
            # hot_rank is tier-first, so tier 1 comes before tier 2: with a state, ask each tier from its own index range
            tiers = [f.tier] if f.tier in (1, 2) else ([1, 2] if f.state_values else [None])
            rows: list = []
            for t in tiers:
                where, params = self._where(f, True, tier=t)
                if after is not None:
                    where.append("h.hot_rank > ?")
                    params.append(after)
                rows += self.db.run(f"SELECT {LEAD_COLUMNS} FROM {hot_from(f)}{_and(where)} ORDER BY h.hot_rank LIMIT ?",
                                    params + [n - len(rows)])
                if len(rows) >= n:
                    break
        else:
            parts = []
            for spelling in (f.state_values or [None]):
                where, params = self._where(f, False, spelling=spelling)
                if after is not None:
                    where.append("p.id > ?")
                    params.append(after)
                parts.append(self.db.run(f"SELECT {LEAD_COLUMNS} FROM {LEAD_FROM_P}{_and(where)} ORDER BY p.id LIMIT ?",
                                         params + [n]))
            rows = list(heapq.merge(*parts, key=lambda r: r["id"]))[:n] if len(parts) > 1 else parts[0]
        more = len(rows) > f.limit
        rows = rows[: f.limit]
        items = [lead_from_row(r) for r in rows]
        nxt = encode_cursor(mode, int(rows[-1]["h_rank"] if hot else rows[-1]["id"])) if more and rows else None
        total, capped = (None, False)
        if after is None:                                  # the count is for the first page only (it costs a scan)
            total, capped = self._count(f, hot)
        return {"items": items, "next": nxt, "total": total, "totalCapped": capped}

    def _where(self, f: Filters, hot: bool, tier: Optional[int] = None, spelling: Optional[str] = None,
               for_count: bool = False) -> tuple[list[str], list]:
        w: list[str] = []
        p: list = []
        lo = hi = None
        if hot:
            if tier in (1, 2):
                w.append("h.tier = ?")
                p.append(tier)
            if f.state_values:
                # hot_lead.state_canonical is the official name: one equality, ix_hot_lead_state
                w.append("h.state_canonical = ?")
                p.append(f.state_canonical)
        elif spelling is not None:
            lo, hi = self.state_bounds(spelling)
            w.append("p.id BETWEEN ? AND ?")
            p.extend([lo, hi])
            w.append("p.state = ?")
            p.append(spelling)
        if f.city:
            w.append("p.city = ? COLLATE NOCASE")
            p.append(f.city.strip())
        if f.category:
            cid = self.category_id(f.category)
            # unary plus on a big category in the full list: walk in id order, do not sort 100 k index entries first
            plus = "+" if (not hot and not for_count and cid in self.big_categories()) else ""
            w.append(f"{plus}p.category = ?")
            p.append(cid)
        if f.needs_website is not None:
            # unary plus on the places list: a 25-66 % column must not pick the index and then sort by id; in the hot list
            # the column is rare among the best leads and the planner does better with the index
            w.append(("p.needs_website = ?" if hot else "+p.needs_website = ?"))
            p.append("yes" if f.needs_website else "no")
        if f.has_email is not None:
            w.append("+p.has_email = ?")
            p.append(1 if f.has_email else 0)
        if f.has_phone is not None:
            w.append("(p.mobile IS NOT NULL AND p.mobile <> '')" if f.has_phone else "(p.mobile IS NULL OR p.mobile = '')")
        if f.q and hot:
            w.append("f.places_fts MATCH ?")
            p.append(fts_phrase(f.q.strip()))
        elif f.q:
            if lo is not None:
                w.append("p.id IN (SELECT rowid FROM places_fts WHERE places_fts MATCH ? AND rowid BETWEEN ? AND ?)")
                p.extend([fts_phrase(f.q.strip()), lo, hi])
            else:
                w.append("p.id IN (SELECT rowid FROM places_fts WHERE places_fts MATCH ?)")
                p.append(fts_phrase(f.q.strip()))
        return w, p

    def _count(self, f: Filters, hot: bool) -> tuple[Optional[int], bool]:
        """Rows matching, capped at TOTAL_CAP (a count of 2.6 M rows is not worth a scan). (None, False) if it ran too long."""
        n = 0
        try:
            if hot:
                where, params = self._where(f, True, tier=f.tier)
                n = self.db.run(f"SELECT count(*) FROM (SELECT 1 FROM {hot_count_from(f)}{_and(where)} LIMIT ?)",
                                params + [TOTAL_CAP + 1], seconds=COUNT_SECONDS)[0][0]
            else:
                for spelling in (f.state_values or [None]):
                    where, params = self._where(f, False, spelling=spelling, for_count=True)
                    n += self.db.run(f"SELECT count(*) FROM (SELECT 1 FROM places p{_and(where)} LIMIT ?)",
                                     params + [TOTAL_CAP + 1], seconds=COUNT_SECONDS)[0][0]
                    if n > TOTAL_CAP:
                        break
        except QueryTooSlow:
            return None, False
        return (min(n, TOTAL_CAP), n > TOTAL_CAP)


def _and(where: list[str]) -> str:
    return (" WHERE " + " AND ".join(where)) if where else ""
