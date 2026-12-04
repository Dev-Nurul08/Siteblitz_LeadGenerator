"""
Lead score, ranks and the state leaderboard for the India places database (scripts/load_india_places.py writes
them, backend/app/api/v1/places.py reads them). Every weight is in docs/DASHBOARD.md, section "Lead score".

Why SQL and not a Python loop: the table has 2.6 M rows (2.8 GB). The score is one UPDATE ... FROM over an id range
(batched), the ranks one window-function INSERT into a narrow side table (place_rank), the leaderboard two GROUP BYs
that read covering indexes only. Python only walks the few thousand distinct categories and the ~35 states.

Score 0-100 (integer) = website need (max 45) + reachability (max 25) + category value (max 15)
                        + map confidence (max 8) + social pages (max 7), popular-site penalty, clamped to 0..100.
Ranks: state_rank (1 = best in its state) and india_rank, ordered by score DESC, confidence DESC, id ASC.
They live in place_rank (id, state_rank, india_rank), rebuilt in one statement: writing two rank columns into the
2.8 GB places table would rewrite every page on every hourly refresh.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from typing import Iterable, Optional

from backend.app.engines.opportunity.scorer import MID_TIER_CATEGORIES, PREMIUM_TIER_CATEGORIES

SCORE_VERSION = "1"   # change it with any weight: the loader then rescores every row once

# A. Website need (max 45): the place has no working website of its own = it needs SiteBlitz.
WEBSITE_NEED = {                       # needs_website_reason -> points, label
    "no_website": (45, "no website"),
    "domain_not_resolving": (45, "website domain dead"),
    "parked_page": (43, "parked website"),
    "site_redirects_to_social": (40, "website goes to a social page"),
    "social_only": (40, "social page only"),
    "site_redirects_to_listing": (38, "website goes to a directory"),
    "listing_only": (38, "directory listing only"),
}
SITE_DOWN = 35            # site_status dead without a DNS failure (timeout, server error): the site does not load
NOT_CHECKED = 12          # a website is listed but not visited yet (needs_website = unknown)
CHAIN_NOT_CHECKED = 5     # domain_cap: more than 20 places share the domain (a chain with a central site)
WEAK_NO_HTTPS = 10        # live own site, weak points (max 28 together)
WEAK_NO_VIEWPORT = 10
WEAK_OLD_COPYRIGHT = 8
OLD_COPYRIGHT_YEAR = 2022  # copyright year <= this counts as old
POPULAR_SITE = -15        # the place's own domain is in the Tranco top 1M: an established site, rarely a lead
# B. Reachability (max 25)
MOBILE = 8                # every row of the export has a mobile number
WHATSAPP = 7              # has_whatsapp (listing or own site)
EMAIL = 6                 # has_email (listing or own site)
EXTRA_PHONE = 4           # other mobiles, landlines or a phone found on the site that the listing lacks
# C. Category value (max 15): the opportunity scorer's premium / mid tiers (20 / 15 / 10 there), scaled to 15.
CATEGORY_POINTS = {"premium": 15, "mid": 11, "other": 7}
# D. Map confidence (max 8): round(Overture confidence 0..1 x 8)
CONFIDENCE_MAX = 8
# E. Online presence (max 7): distinct social kinds (facebook, instagram, linkedin, youtube, twitter), listing or site
SOCIAL_ONE = 4
SOCIAL_TWO_PLUS = 7

# Bands. Hot = the top band (score 80+, 6.6 % of India on 2026-12-04): no working website and, on top of the mobile,
# WhatsApp or email plus a mid / premium category or social pages. A place with a working modern site cannot reach it.
# Warm = 70-79 (mostly: no website + one more contact channel). Changing a band needs no rescore.
HOT_SCORE = 80
WARM_SCORE = 70
LEADERBOARD_MIN_PLACES = 1000   # the API lists unranked state values with at least this many places
NOT_A_STATE = "(state not given)"
RANK_VERSION = "2"   # 2: ranks per canonical state (STATE_ALIASES). Change it with the map: the loader re-ranks once.

# The 28 states and 8 union territories (Dadra and Nagar Haveli and Daman and Diu merged in 2020). Only these are
# ranked; every other value in the state field (a city, "India", an address) is listed but not ranked.
INDIA_STATES = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya",
    "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura",
    "Uttar Pradesh", "Uttarakhand", "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
)
# Spellings seen in the map data (2026-12-04 leaderboard) that are not the official name once case, spaces, "&",
# accents, a "/India" or ", India" tail, a "(State)" tail and a "> City" part are dropped. Key: letters only.
STATE_ALIASES = {
    "jammukashmir": "Jammu and Kashmir",
    "orissa": "Odisha",
    "pondicherry": "Puducherry",
    "unionterritoryofpuducherry": "Puducherry",
    "uttaranchal": "Uttarakhand",
    "nationalcapitalterritoryofdelhi": "Delhi",
    "nctofdelhi": "Delhi",
    "delhidivision": "Delhi",
    "andamannicobarislands": "Andaman and Nicobar Islands",
    "andamanislands": "Andaman and Nicobar Islands",
    "anadmanandnicobarislands": "Andaman and Nicobar Islands",
    "dadraandnagarhaveli": "Dadra and Nagar Haveli and Daman and Diu",
    "damananddiu": "Dadra and Nagar Haveli and Daman and Diu",
    "diu": "Dadra and Nagar Haveli and Daman and Diu",
    "ap": "Andhra Pradesh",
    "aandrapradesh": "Andhra Pradesh",
    "andrapradesh": "Andhra Pradesh",
    "chattisgarh": "Chhattisgarh",
    "himachal": "Himachal Pradesh",
    "karnatak": "Karnataka",
    "karnatka": "Karnataka",
    "keralai": "Kerala",
    "maharashta": "Maharashtra",
    "mdahyapradesh": "Madhya Pradesh",
    "rajastan": "Rajasthan",
    "utterpradesh": "Uttar Pradesh",
}
# "New Delhi", "North Delhi", "South Goa", "Mumbai Maharashtra", "Gurugram Haryana": a place name before the state
# name; the value ends with the state's letters. Not used for "Delhi NCR" (it ends with NCR) or for a bare city.
_STATE_KEYS = {re.sub(r"[^a-z]", "", s.lower().replace("&", "and")): s for s in INDIA_STATES}
SOCIAL_KINDS = ("facebook", "instagram", "linkedin", "youtube", "twitter")
RANK_ORDER = "score DESC, confidence DESC, id"

RANK_INDEXES = [
    # Top N of one state (the Top leads view, the per-state files) and the leaderboard's score counts.
    "CREATE INDEX IF NOT EXISTS ix_places_rank_state ON places(state, score DESC, confidence DESC, id)",
    # Top N of India.
    "CREATE INDEX IF NOT EXISTS ix_places_rank ON places(score DESC, confidence DESC, id)",
]
SIDE_TABLES = """
CREATE TABLE IF NOT EXISTS place_category_value (category TEXT PRIMARY KEY, tier TEXT NOT NULL, points INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS place_rank (id INTEGER PRIMARY KEY, state_rank INTEGER NOT NULL, india_rank INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS web_rank_list (domain TEXT PRIMARY KEY, rank INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS place_state_canonical (state TEXT PRIMARY KEY, canonical TEXT);
"""
NEW_COLUMNS = {"score": "INTEGER", "score_reasons": "TEXT", "web_rank": "INTEGER"}


def canonical_state(raw: Optional[str]) -> Optional[str]:
    """The official state / union territory name for a value of the state field, or None (not a state)."""
    if not raw:
        return None
    text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    text = text.split(">")[0]                                     # "Maharashtra > Pune"
    text = re.sub(r"[\s,/]*india\s*$", "", text.strip())          # "Karnataka/India", "Tamil Nadu, India"
    text = re.sub(r"\(\s*state\s*\)\s*$", "", text.strip())        # "Jammu and Kashmir (State)"
    key = re.sub(r"[^a-z]", "", text)
    if not key:
        return None
    if key in _STATE_KEYS:
        return _STATE_KEYS[key]
    if key in STATE_ALIASES:
        return STATE_ALIASES[key]
    for state_key, name in _STATE_KEYS.items():
        if len(key) > len(state_key) and key.endswith(state_key):
            return name
    return None


def build_state_map(db: sqlite3.Connection) -> int:
    """place_state_canonical: every distinct state value -> its official name (NULL = not a state). Read from the
    state index; the 2.9 GB places table is never rewritten for this."""
    values = [r[0] for r in db.execute("SELECT DISTINCT state FROM places")]
    db.execute("DELETE FROM place_state_canonical")
    db.executemany("INSERT INTO place_state_canonical(state, canonical) VALUES (?, ?)",
                   [(v, canonical_state(v)) for v in values if v is not None])
    db.commit()
    return len(values)


def state_variants(db: sqlite3.Connection, state: str) -> list[str]:
    """The state field values ranked together as `state` (itself first when present)."""
    variants = [r[0] for r in db.execute(
        "SELECT state FROM place_state_canonical WHERE canonical = ? ORDER BY state != ?, state", (state, state))]
    return variants or [state]


def category_tier(category: Optional[str]) -> str:
    """The opportunity scorer's rule: a tier word anywhere in the category (Overture names: dental_clinic, ...)."""
    text = (category or "").lower()
    if any(word in text for word in PREMIUM_TIER_CATEGORIES):
        return "premium"
    if any(word in text for word in MID_TIER_CATEGORIES):
        return "mid"
    return "other"


def _filled(column: str) -> str:
    return f"COALESCE({column}, '') != ''"


def _case(pairs: Iterable[tuple[str, object]], default: object = "NULL") -> str:
    # Only constants from this module go into the SQL text; row values are columns, never input.
    whens = " ".join(f"WHEN {cond} THEN {value}" for cond, value in pairs)
    return f"CASE {whens} ELSE {default} END"


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _parts_sql() -> str:
    """One row per place: the five parts and their reason labels (a derived table for UPDATE ... FROM)."""
    need_pairs = [(f"needs_website_reason = {_quote(r)}", p) for r, (p, _) in WEBSITE_NEED.items()]
    need_labels = [(f"needs_website_reason = {_quote(r)}", _quote(label)) for r, (_, label) in WEBSITE_NEED.items()]
    weak = (f"(CASE WHEN site_https = 'no' THEN {WEAK_NO_HTTPS} ELSE 0 END"
            f" + CASE WHEN site_mobile_friendly_hint = 'no' THEN {WEAK_NO_VIEWPORT} ELSE 0 END"
            f" + CASE WHEN CAST(site_copyright_year AS INTEGER) BETWEEN 1990 AND {OLD_COPYRIGHT_YEAR}"
            f" THEN {WEAK_OLD_COPYRIGHT} ELSE 0 END)")
    website = _case([*need_pairs, ("site_status = 'dead'", SITE_DOWN), ("site_status = 'domain_cap'", CHAIN_NOT_CHECKED),
                     ("needs_website = 'unknown'", NOT_CHECKED)], weak)
    website_label = _case([*need_labels, ("site_status = 'dead'", "'website down'"),
                           ("site_status = 'domain_cap'", "'chain site, not checked'"),
                           ("needs_website = 'unknown'", "'website not checked yet'")])
    socials = " + ".join(f"({_filled(k)} OR {_filled('found_' + k)})" for k in SOCIAL_KINDS)
    extra_phone = f"({_filled('other_mobiles')} OR {_filled('landlines')} OR {_filled('found_extra_phones')})"
    return f"""
        SELECT id,
            {website} AS website_pts,
            {website_label} AS website_label,
            CASE WHEN needs_website != 'yes' AND COALESCE(site_status, '') NOT IN ('dead', 'domain_cap')
                 THEN CASE WHEN site_https = 'no' THEN 'no https' END END AS https_label,
            CASE WHEN needs_website != 'yes' AND COALESCE(site_status, '') NOT IN ('dead', 'domain_cap')
                 THEN CASE WHEN site_mobile_friendly_hint = 'no' THEN 'no mobile layout' END END AS viewport_label,
            CASE WHEN needs_website != 'yes' AND COALESCE(site_status, '') NOT IN ('dead', 'domain_cap')
                  AND CAST(site_copyright_year AS INTEGER) BETWEEN 1990 AND {OLD_COPYRIGHT_YEAR}
                 THEN 'copyright ' || CAST(site_copyright_year AS INTEGER) END AS old_label,
            CASE WHEN web_rank IS NOT NULL AND needs_website != 'yes' THEN {POPULAR_SITE} ELSE 0 END AS popular_pts,
            CASE WHEN web_rank IS NOT NULL AND needs_website != 'yes'
                 THEN 'popular site (Tranco #' || web_rank || ')' END AS popular_label,
            (CASE WHEN {_filled('mobile')} THEN {MOBILE} ELSE 0 END
             + CASE WHEN has_whatsapp = 1 THEN {WHATSAPP} ELSE 0 END
             + CASE WHEN has_email = 1 THEN {EMAIL} ELSE 0 END
             + CASE WHEN {extra_phone} THEN {EXTRA_PHONE} ELSE 0 END) AS reach_pts,
            CASE WHEN has_whatsapp = 1 THEN 'WhatsApp' END AS wa_label,
            CASE WHEN has_email = 1 THEN 'email' END AS email_label,
            CASE WHEN {extra_phone} THEN 'extra phone' END AS phone_label,
            COALESCE((SELECT points FROM place_category_value v WHERE v.category = places.category),
                     {CATEGORY_POINTS['other']}) AS category_pts,
            (SELECT CASE tier WHEN 'premium' THEN 'high-value category' WHEN 'mid' THEN 'mid-value category' END
             FROM place_category_value v WHERE v.category = places.category) AS category_label,
            CAST(ROUND(MIN(MAX(COALESCE(confidence, 0), 0), 1) * {CONFIDENCE_MAX}) AS INTEGER) AS confidence_pts,
            ({socials}) AS social_count
        FROM places"""


def score_update_sql(where: str) -> str:
    """UPDATE for the rows matching `where` (a constant clause with ? parameters, written by this module)."""
    return f"""
        UPDATE places SET score = s.score, score_reasons = s.reasons
        FROM (SELECT id,
                     MAX(0, MIN(100, website_pts + popular_pts + reach_pts + category_pts + confidence_pts
                         + CASE WHEN social_count >= 2 THEN {SOCIAL_TWO_PLUS} WHEN social_count = 1 THEN {SOCIAL_ONE}
                                ELSE 0 END)) AS score,
                     concat_ws(', ', website_label, https_label, viewport_label, old_label, popular_label, wa_label,
                               email_label, phone_label, category_label,
                               CASE WHEN social_count = 1 THEN '1 social page'
                                    WHEN social_count >= 2 THEN social_count || ' social pages' END) AS reasons
              FROM ({_parts_sql()} WHERE {where})) AS s
        WHERE places.id = s.id"""


def ensure_schema(db: sqlite3.Connection) -> None:
    """Score columns on places (ALTER ADD COLUMN is instant: no rewrite) and the side tables."""
    have = {r[1] for r in db.execute("PRAGMA table_info(places)")}
    for column, kind in NEW_COLUMNS.items():
        if column not in have:
            db.execute(f"ALTER TABLE places ADD COLUMN {column} {kind}")   # names from the constant above
    db.executescript(SIDE_TABLES)
    db.commit()


def build_category_values(db: sqlite3.Connection) -> int:
    """Tier per distinct category (a few thousand values, read from the category index)."""
    categories = [r[0] for r in db.execute("SELECT DISTINCT category FROM places")]
    db.execute("DELETE FROM place_category_value")
    db.executemany("INSERT INTO place_category_value(category, tier, points) VALUES (?, ?, ?)",
                   [(c, t, CATEGORY_POINTS[t]) for c in categories if c is not None
                    for t in [category_tier(c)]])
    db.commit()
    return len(categories)


def load_web_ranks(db: sqlite3.Connection, ranks: Iterable[tuple[str, int]], batch: int = 50_000) -> int:
    """Replace the Tranco list (domain, rank) and set places.web_rank by the place's registered domain."""
    db.execute("DELETE FROM web_rank_list")
    pending, count = [], 0
    for domain, rank in ranks:
        pending.append((domain.strip().lower(), int(rank)))
        if len(pending) >= batch:
            db.executemany("INSERT OR IGNORE INTO web_rank_list(domain, rank) VALUES (?, ?)", pending)
            count += len(pending)
            pending.clear()
    if pending:
        db.executemany("INSERT OR IGNORE INTO web_rank_list(domain, rank) VALUES (?, ?)", pending)
        count += len(pending)
    db.commit()
    apply_web_ranks(db)
    return count


def apply_web_ranks(db: sqlite3.Connection) -> int:
    """web_rank from the list (a primary-key lookup per place that lists a website); only changed rows are written."""
    before = db.total_changes
    db.execute("""
        UPDATE places SET web_rank = (SELECT rank FROM web_rank_list w WHERE w.domain = places.site_domain)
        WHERE web_rank IS NOT (SELECT rank FROM web_rank_list w WHERE w.domain = places.site_domain)""")
    db.commit()
    return db.total_changes - before


def rescore_ids(db: sqlite3.Connection, ids: list[int]) -> None:
    """Score the given rows (the places a batch of visits changed). The caller commits."""
    if ids:
        db.execute(score_update_sql("id IN (SELECT value FROM json_each(?))"), (json.dumps(ids),))


def rescore_all(db: sqlite3.Connection, chunk: int = 100_000, log=print) -> int:
    """Score every row, one id range per transaction (the dashboard keeps reading between them)."""
    low, high = db.execute("SELECT MIN(id), MAX(id) FROM places").fetchone()
    if low is None:
        return 0
    sql = score_update_sql("id BETWEEN ? AND ?")
    done = 0
    for start in range(low, high + 1, chunk):
        db.execute(sql, (start, start + chunk - 1))
        db.commit()
        done = min(start + chunk - 1, high) - low + 1
        if (start - low) // chunk % 5 == 4:
            log(f"score: ids up to {start + chunk - 1:,} of {high:,}")
    return done


def rebuild_ranks(db: sqlite3.Connection) -> int:
    """state_rank (within the canonical state: "Jammu and Kashmir (State)" ranks with "Jammu and Kashmir") and
    india_rank for every place, swapped in one transaction (readers see the old or the new table)."""
    build_state_map(db)
    db.execute("DROP TABLE IF EXISTS place_rank_new")
    db.execute("CREATE TABLE place_rank_new (id INTEGER PRIMARY KEY, state_rank INTEGER NOT NULL, "
               "india_rank INTEGER NOT NULL)")
    db.execute(f"""
        INSERT INTO place_rank_new (id, state_rank, india_rank)
        SELECT p.id, ROW_NUMBER() OVER (PARTITION BY COALESCE(c.canonical, p.state)
                                        ORDER BY p.score DESC, p.confidence DESC, p.id),
                     ROW_NUMBER() OVER (ORDER BY p.score DESC, p.confidence DESC, p.id)
        FROM places p LEFT JOIN place_state_canonical c ON c.state = p.state""")
    db.commit()
    # One explicit transaction: Python runs DDL outside its implicit ones, and a reader between the DROP and the
    # RENAME would find no place_rank table at all.
    db.execute("BEGIN IMMEDIATE")
    db.execute("DROP TABLE IF EXISTS place_rank")
    db.execute("ALTER TABLE place_rank_new RENAME TO place_rank")
    # The API's sort=state_rank: every state's #1, then every #2, ...
    db.execute("CREATE INDEX ix_place_rank_order ON place_rank(state_rank, india_rank)")
    db.commit()
    return db.execute("SELECT COUNT(*) FROM place_rank").fetchone()[0]


def build_leaderboard(db: sqlite3.Connection) -> list[dict]:
    """States ranked by hot leads (then average score). Two GROUP BYs over covering indexes per raw state value, then
    the values of one canonical state are added up here (a few hundred rows). Only the 36 states / UTs are ranked."""
    canonical = dict(db.execute("SELECT state, canonical FROM place_state_canonical"))
    scores = {r[0]: r[1:] for r in db.execute(
        "SELECT state, COUNT(*), SUM(score >= ?), SUM(score >= ? AND score < ?), AVG(score), MAX(score) "
        "FROM places GROUP BY state", (HOT_SCORE, WARM_SCORE, HOT_SCORE))}
    flags = {r[0]: r[1:] for r in db.execute(
        "SELECT state, SUM(needs_website = 'yes'), SUM(has_whatsapp), SUM(has_email) FROM places GROUP BY state")}
    merged: dict = {}
    for raw, (places, hot, warm, avg, top) in scores.items():
        name = canonical.get(raw) or raw
        needs, whatsapp, email = flags.get(raw, (0, 0, 0))
        m = merged.setdefault(name, {"state": name, "variants": [], "places": 0, "hot_leads": 0, "warm_leads": 0,
                                     "score_sum": 0.0, "top_score": 0, "needs_website": 0, "with_whatsapp": 0,
                                     "with_email": 0, "official": bool(canonical.get(raw))})
        m["variants"].append(raw)
        m["places"] += places
        m["hot_leads"] += hot or 0
        m["warm_leads"] += warm or 0
        m["score_sum"] += (avg or 0) * places
        m["top_score"] = max(m["top_score"], top or 0)
        m["needs_website"] += needs or 0
        m["with_whatsapp"] += whatsapp or 0
        m["with_email"] += email or 0
    rows = []
    for m in merged.values():
        places = m["places"]
        pct = lambda n: round(100.0 * n / places, 1) if places else 0.0  # noqa: E731
        m["variants"].sort(key=lambda v: (v != m["state"], -(scores[v][0] if v in scores else 0), v or ""))
        rows.append({"state": m["state"], "places": places, "hot_leads": m["hot_leads"], "warm_leads": m["warm_leads"],
                     "avg_score": round(m.pop("score_sum") / places, 1) if places else 0.0, "top_score": m["top_score"],
                     "needs_website": m["needs_website"], "pct_needs_website": pct(m["needs_website"]),
                     "with_whatsapp": m["with_whatsapp"], "pct_whatsapp": pct(m["with_whatsapp"]),
                     "with_email": m["with_email"], "pct_email": pct(m["with_email"]),
                     "official": m["official"], "variants": m["variants"]})
    ranked = sorted((r for r in rows if ranked_state(r)), key=lambda r: (-r["hot_leads"], -r["avg_score"], r["state"]))
    for position, row in enumerate(ranked, 1):
        row["rank"] = position
    others = sorted((r for r in rows if not ranked_state(r)), key=lambda r: -r["places"])
    for row in others:
        row["rank"] = None
    return ranked + others


def ranked_state(row: dict) -> bool:
    return bool(row.get("official"))


def score_bands(leaderboard: list[dict]) -> dict:
    return {"hot": sum(r["hot_leads"] for r in leaderboard), "warm": sum(r["warm_leads"] for r in leaderboard),
            "hot_score": HOT_SCORE, "warm_score": WARM_SCORE}
