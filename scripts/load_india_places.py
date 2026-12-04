"""
Load the India mobile-number places (2.6 M rows) and the website-enrichment results so far into the dashboard's
places database, for the "India places" page (backend/app/api/v1/places.py).

Why not the app's CSV import: it de-duplicates every row against the businesses table (about 100 rows/s here, 7 h+
for India) and has no columns for the enrichment (emails/phones/WhatsApp/socials with source page, needs_website).

Where   PLACES_DB (default %LOCALAPPDATA%\\SiteBlitzLeadGen\\data\\india_places.db): its own SQLite file on the SSD.
        The crawler uses the E: disk, the workflow database (siteblitz_leads.db) stays small, and copying the old
        PC's siteblitz_leads.db over the workflow one (docs/DASHBOARD.md) cannot wipe 2.6 M places.
Input   1. base   the India CSV parts listed in <india>\\READY.txt (the same files india_enrich.py reads).
        2. enrich <india>\\enriched\\visits.jsonl, the crawler's append-only checkpoint (one line per visited website,
                  the newest line of a URL wins). The crawler deletes and rewrites its CSV parts after every run, so
                  they are never read here. Read-only; the crawler keeps appending while this runs.
        The website of a row, the visit fields and the extra phones come from india_enrich.py's own functions
        (row_website, site_fields, input_phones), so the numbers match its summary.
Fields  every input column, plus website_checked, site_domain, needs_website (yes | no | unknown = website listed
        but not visited yet), needs_website_reason, site_status (pending | domain_cap until visited), the site_*
        hints, found_emails / found_extra_phones / found_whatsapp / found_<social>, evidence_json (kind, value,
        source_url, method, excerpt) and the filter flags has_email (listing or own-site email) / has_whatsapp.
Resume  idempotent by overture_id (upsert); load_meta keeps the rows done per file and the byte offset reached in
        visits.jsonl, committed with each batch. Run the same command again to continue, or later to pick up new
        visits (only the new lines are read). --reenrich reads visits.jsonl from the start again; --reload-base
        reads CSV files already marked done again (a new export under the same names; visit results are kept).
Search  indexes that carry every filter column (counts never read the 2.3 GB table) and an FTS5 trigram index on
        the name (any 3+ letter part, rebuilt after a base load). Unfiltered state/category counts are cached in
        load_meta (facets_unfiltered) with the summary.
Rank    every place gets a lead score 0-100 with short reasons (backend/app/places_ranking.py, weights in
        docs/DASHBOARD.md "Lead score"), its rank in its state and in India (place_rank), and the states a leaderboard.
        Changed rows are rescored in the same transaction as their visit; all rows when the weights change
        (SCORE_VERSION), after a base load, or with --rescore. web_rank = the place's domain in the Tranco top-1M list
        (--tranco, loaded again when the file changes). The default run then writes the ranked files: <india>\\ranked\\
        state_leaderboard.csv, top_500_<State>.csv and India_top_leads_by_state.xlsx (--ranked-dir; tests give none).
Gentle  --batch rows per transaction (5000), --pause-ms between batches (E: is shared with the crawler),
        --min-free-mb (2000) stops cleanly when free RAM runs low. Nothing is held in memory but one batch.

Usage   .venv\\Scripts\\python.exe scripts\\load_india_places.py                 (base + enrich + indexes + summary)
        .venv\\Scripts\\python.exe scripts\\load_india_places.py --enrich-only   (new visits since the last run)
Exit    0 done, 3 stopped early (low RAM / --max-minutes): run the same command again.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.india_enrich import (  # noqa: E402
    SOCIAL_KINDS,
    Columns,
    domain_key,
    input_phones,
    iter_rows,
    ready_files,
    row_website,
    site_fields,
)
from scripts.pool_e1 import free_ram_mb  # noqa: E402
from backend.app import places_hot as hot  # noqa: E402
from backend.app import places_ranking as ranking  # noqa: E402

INDIA = Path("E:/SiteBlitz-World-Business-Data/india")
TRANCO = Path("E:/SiteBlitz-World-Business-Data/_work/tranco/top-1m.csv.zip")   # tranco-list.eu, downloaded once
MAX_PER_DOMAIN = 20   # india_enrich.py --max-per-domain default: URLs past it are never visited (domain_cap)
EXCERPT_CHARS = 240

BASE_COLUMNS = ["mobile", "other_mobiles", "landlines", "name", "category", "address", "city", "state", "state_from",
                "pincode", "pincode_from", "lat", "lon", "website", "facebook", "instagram", "linkedin", "tiktok",
                "youtube", "twitter", "whatsapp", "linktree", "emails", "online_presence", "confidence", "source"]
SITE_COLUMNS = ["site_status", "needs_website_reason", "site_note", "site_http_status", "site_final_url", "site_https",
                "site_mobile_friendly_hint", "site_tech", "site_generator", "site_copyright_year",
                "site_modified_hint", "found_emails", "found_phones", "found_whatsapp"] + \
               [f"found_{kind}" for kind in SOCIAL_KINDS] + ["evidence_count", "site_visited_at"]
PHONE_COLS = Columns(phone=["mobile", "other_mobiles", "landlines"])

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    overture_id TEXT NOT NULL UNIQUE,
    {", ".join(f"{c} {'REAL' if c in ('lat', 'lon', 'confidence') else 'TEXT'}" for c in BASE_COLUMNS)},
    source_file TEXT,
    website_checked TEXT,
    site_domain TEXT,
    needs_website TEXT NOT NULL,
    {", ".join(f"{c} {'INTEGER' if c == 'evidence_count' else 'TEXT'}" for c in SITE_COLUMNS if c != "needs_website_reason")},
    needs_website_reason TEXT,
    found_extra_phones TEXT,
    evidence_json TEXT,
    has_email INTEGER NOT NULL DEFAULT 0,
    has_whatsapp INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS load_meta (key TEXT PRIMARY KEY, value TEXT);
-- Name search: a LIKE '%x%' reads all 2.3 GB (40 s); a trigram index finds any 3+ letter part of a name at once.
-- External content: the names are not stored twice. Rebuilt by the loader after a base load (fts_built in load_meta).
CREATE VIRTUAL TABLE IF NOT EXISTS places_fts USING fts5(name, content='places', content_rowid='id', tokenize='trigram');
"""
# Built after the bulk insert (faster than keeping them up to date row by row). website first: the enrich step needs it.
# Every filter index also carries the other filter and facet columns, so a count or a GROUP BY over any mix of
# state / category / needs_website / has_email / has_whatsapp is read from an index alone, never from the 2.3 GB table.
INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_places_website ON places(website_checked)",
    "CREATE INDEX IF NOT EXISTS ix_places_state_filters ON places(state, city COLLATE NOCASE, category, needs_website, "
    "has_email, has_whatsapp)",
    "CREATE INDEX IF NOT EXISTS ix_places_city ON places(city COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS ix_places_cat_filters ON places(category, state, needs_website, has_email, has_whatsapp)",
    "CREATE INDEX IF NOT EXISTS ix_places_needs_filters ON places(needs_website, has_email, has_whatsapp, state, category)",
    "CREATE INDEX IF NOT EXISTS ix_places_email_filters ON places(has_email, has_whatsapp, state, category)",
    "CREATE INDEX IF NOT EXISTS ix_places_whatsapp_filters ON places(has_whatsapp, state, category)",
]
# The narrower first versions (2026-12-04 load), replaced by the ones above.
OLD_INDEXES = ["ix_places_state_city", "ix_places_category_state", "ix_places_needs_state", "ix_places_email_state",
               "ix_places_whatsapp_state", "ix_places_state_city_cat"]
FACET_CATEGORIES = 80   # categories listed in the filter (the API uses the same number)


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


def default_db() -> Path:
    from backend.app.auth import default_auth_dir

    return default_auth_dir() / "data" / "india_places.db"


def connect(path: Path) -> sqlite3.Connection:
    from backend.app.auth import ensure_dir  # Store Python would hide a folder it makes under AppData

    ensure_dir(path.parent)
    # 120 s: the hourly refresh and a manual run can overlap; the second one waits instead of failing.
    db = sqlite3.connect(path, timeout=120)
    db.execute("PRAGMA journal_mode=WAL")      # the dashboard can read while this writes
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA cache_size=-131072")    # 128 MB
    db.executescript(SCHEMA)
    ranking.ensure_schema(db)
    hot.ensure_schema(db)
    return db


def meta_get(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM load_meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(db: sqlite3.Connection, key: str, value) -> None:
    db.execute("INSERT INTO load_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, str(value)))


def _float(value: str):
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def base_record(label: str, row: dict, cols: Columns) -> tuple:
    url, reason = row_website(row, cols)
    values = [(row.get(c) or "").strip() for c in BASE_COLUMNS]
    for i, c in enumerate(BASE_COLUMNS):
        if c in ("lat", "lon", "confidence"):
            values[i] = _float(values[i])
    emails, whatsapp = row.get("emails") or "", row.get("whatsapp") or ""
    return (
        (row.get("overture_id") or "").strip(), *values, label, url, domain_key(url) if url else None,
        "unknown" if url else "yes", reason or None, "pending" if url else None,
        int(bool(emails.strip())), int(bool(whatsapp.strip())),
    )


_BASE_INSERT_COLS = ["overture_id", *BASE_COLUMNS, "source_file", "website_checked", "site_domain", "needs_website",
                     "needs_website_reason", "site_status", "has_email", "has_whatsapp"]
# A re-run refreshes the listing columns but never undoes what a visit found (those columns are not in the SET list,
# and the flags keep a found email / WhatsApp).
BASE_UPSERT = (
    f"INSERT INTO places ({', '.join(_BASE_INSERT_COLS)}) VALUES ({', '.join('?' * len(_BASE_INSERT_COLS))}) "
    "ON CONFLICT(overture_id) DO UPDATE SET "
    + ", ".join(f"{c} = excluded.{c}" for c in [*BASE_COLUMNS, "source_file"])
    + ", has_email = MAX(excluded.has_email, COALESCE(found_emails, '') != '')"
    + ", has_whatsapp = MAX(excluded.has_whatsapp, COALESCE(found_whatsapp, '') != '')"
)


def load_base(db: sqlite3.Connection, files: list[Path], batch: int, pause_ms: int, min_free_mb: int,
              deadline: float) -> str:
    """'done' or the reason it stopped. Skips the rows a previous run committed (per file)."""
    stats = {"rows": 0, "skipped": 0, "no_id": 0}
    for path in files:
        key = f"base_rows:{path.name}"
        if meta_get(db, f"base_done:{path.name}") == "1":
            log(f"base {path.name}: already loaded")
            continue
        done = int(meta_get(db, key, "0") or 0)
        log(f"base {path.name}: starting after row {done:,}")
        pending, number = [], 0
        for label, row, cols in iter_rows([path]):
            number += 1
            if number <= done:
                continue
            record = base_record(label, row, cols)
            if not record[0]:
                stats["no_id"] += 1   # no overture_id: nothing to key it on
            else:
                pending.append(record)
            if len(pending) >= batch:
                db.executemany(BASE_UPSERT, pending)
                meta_set(db, key, number)
                meta_set(db, "fts_built", 0)   # names may have changed: rebuild the name index at the end
                meta_set(db, "score_version", "")   # listing columns changed: rescore every row at the end
                db.commit()
                stats["rows"] += len(pending)
                pending.clear()
                if stats["rows"] % 100_000 < batch:
                    log(f"base {path.name}: row {number:,} ({stats['rows']:,} this run, free RAM {free_ram_mb()} MB)")
                if free_ram_mb() < min_free_mb:
                    return f"free RAM below {min_free_mb} MB"
                if time.monotonic() > deadline:
                    return "time limit"
                if pause_ms:
                    time.sleep(pause_ms / 1000)
        if pending:
            db.executemany(BASE_UPSERT, pending)
            stats["rows"] += len(pending)
            meta_set(db, "fts_built", 0)
            meta_set(db, "score_version", "")
        meta_set(db, key, number)
        meta_set(db, f"base_done:{path.name}", "1")
        db.commit()
        log(f"base {path.name}: done, {number:,} rows in the file")
    if stats["no_id"]:
        meta_set(db, "rows_without_overture_id", stats["no_id"])
        db.commit()
    return "done"


def mark_domain_cap(db: sqlite3.Connection, max_per_domain: int = MAX_PER_DOMAIN) -> int:
    """URLs past the first `max_per_domain` of a domain (in input order) are never visited by the crawler."""
    before = db.total_changes   # cursor.rowcount is -1 for a statement that starts with WITH
    db.execute(
        """
        WITH urls AS (SELECT site_domain, website_checked, MIN(id) AS first_id FROM places
                      WHERE website_checked IS NOT NULL GROUP BY site_domain, website_checked),
             ranked AS (SELECT website_checked, ROW_NUMBER() OVER (PARTITION BY site_domain ORDER BY first_id) AS n
                        FROM urls)
        UPDATE places SET site_status = 'domain_cap'
        WHERE site_status = 'pending' AND website_checked IN (SELECT website_checked FROM ranked WHERE n > ?)
        """,
        (max_per_domain,),
    )
    db.commit()
    return db.total_changes - before


def evidence_of(record: dict) -> str:
    items = []
    for kind in ("emails", "phones", "whatsapp", "socials"):
        for item in record.get(kind) or []:
            items.append({
                "kind": item.get("detail") if kind == "socials" else kind.rstrip("s"),
                "value": item.get("value") or "",
                "source_url": item.get("source_url") or "",
                "method": item.get("method") or "",
                "excerpt": (item.get("excerpt") or "")[:EXCERPT_CHARS],
            })
    return json.dumps(items, ensure_ascii=False) if items else ""


ENRICH_SET = ", ".join(f"{c} = ?" for c in SITE_COLUMNS) + (
    ", needs_website = ?, found_extra_phones = ?, evidence_json = ?"
    ", has_email = (COALESCE(emails, '') != '' OR ? != '')"
    ", has_whatsapp = (COALESCE(whatsapp, '') != '' OR ? != '')"
)


def apply_visit(db: sqlite3.Connection, record: dict) -> list[int]:
    """Write one visit onto every place listing that website. Returns the ids of the rows updated."""
    url = record.get("listed_url")
    if not url:
        return []
    rows = db.execute("SELECT id, mobile, other_mobiles, landlines FROM places WHERE website_checked = ?",
                      (url,)).fetchall()
    if not rows:
        return []
    fields = site_fields(record)
    found = set(filter(None, fields["found_phones"].split("; ")))
    evidence = evidence_of(record)
    needs = "yes" if fields["needs_website_reason"] else "no"
    base = [fields[c] if fields[c] != "" else None for c in SITE_COLUMNS]   # empty = NULL, as in the base rows
    for place_id, mobile, other, landlines in rows:
        own = input_phones({"mobile": mobile, "other_mobiles": other, "landlines": landlines}, PHONE_COLS) if found else set()
        extra = "; ".join(sorted(found - own)) or None
        db.execute(f"UPDATE places SET {ENRICH_SET} WHERE id = ?",
                   (*base, needs, extra, evidence or None, fields["found_emails"], fields["found_whatsapp"], place_id))
    return [r[0] for r in rows]


def load_visits(db: sqlite3.Connection, path: Path, batch: int, pause_ms: int, min_free_mb: int,
                deadline: float) -> str:
    """Apply the visits.jsonl lines after the saved byte offset; only complete lines (the crawler may be mid-write)."""
    offset = int(meta_get(db, "visits_offset", "0") or 0)
    size = path.stat().st_size
    if offset > size:   # the checkpoint was replaced by a shorter one: start again
        offset = 0
    log(f"enrich: {path} from byte {offset:,} of {size:,}")
    lines = rows = unreadable = 0
    changed: list[int] = []   # ids of this batch: rescored in the same transaction as their visit
    with open(path, "rb") as handle:
        handle.seek(offset)
        position = offset
        while position < size:
            raw = handle.readline()
            if not raw.endswith(b"\n"):
                break   # a line still being written: next run
            position += len(raw)
            try:
                record = json.loads(raw)
            except ValueError:
                unreadable += 1
                continue
            ids = apply_visit(db, record)
            rows += len(ids)
            changed.extend(ids)
            lines += 1
            if lines % batch == 0:
                ranking.rescore_ids(db, changed)
                changed.clear()
                meta_set(db, "visits_offset", position)
                db.commit()
                if lines % (batch * 10) == 0:
                    log(f"enrich: {lines:,} visits, {rows:,} rows updated, byte {position:,}")
                if free_ram_mb() < min_free_mb:
                    return f"free RAM below {min_free_mb} MB"
                if time.monotonic() > deadline:
                    return "time limit"
                if pause_ms:
                    time.sleep(pause_ms / 1000)
        ranking.rescore_ids(db, changed)
        meta_set(db, "visits_offset", position)
        meta_set(db, "visits_lines_unreadable", int(meta_get(db, "visits_lines_unreadable", "0") or 0) + unreadable)
        meta_set(db, "visits_read_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        db.commit()
    log(f"enrich: done, {lines:,} visits applied to {rows:,} rows")
    meta_set(db, "visits_rows_last_run", rows)
    db.commit()
    return "done"


def write_summary(db: sqlite3.Connection) -> dict:
    """Totals for the page header, kept in load_meta so the page does not count 2.6 M rows on every visit."""
    one = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
    summary = {
        "rows": one("SELECT COUNT(*) FROM places"),
        "needs_website": dict(db.execute("SELECT needs_website, COUNT(*) FROM places GROUP BY needs_website").fetchall()),
        "has_email": one("SELECT COUNT(*) FROM places WHERE has_email = 1"),
        "has_found_email": one("SELECT COUNT(*) FROM places WHERE COALESCE(found_emails, '') != ''"),
        "has_whatsapp": one("SELECT COUNT(*) FROM places WHERE has_whatsapp = 1"),
        "visited_rows": one("SELECT COUNT(*) FROM places WHERE site_visited_at IS NOT NULL AND site_visited_at != ''"),
        "with_website": one("SELECT COUNT(*) FROM places WHERE website_checked IS NOT NULL"),
        "site_status": dict(db.execute("SELECT COALESCE(site_status, 'no_site_listed'), COUNT(*) FROM places "
                                       "GROUP BY 1 ORDER BY 2 DESC").fetchall()),
        "states": one("SELECT COUNT(DISTINCT state) FROM places"),
        "loaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "visits_read_at": meta_get(db, "visits_read_at"),
        "score_bands": json.loads(meta_get(db, "score_bands") or "{}"),
        "ranked_at": meta_get(db, "ranked_at"),
        "web_rank_list": meta_get(db, "web_rank_source"),
    }
    meta_set(db, "summary", json.dumps(summary))
    # The unfiltered filter lists (1-2 s to count each time): the page opens without filters.
    facets = {
        "states": [{"value": v, "count": n} for v, n in
                   db.execute("SELECT state, COUNT(*) AS n FROM places GROUP BY state ORDER BY n DESC")],
        "categories": [{"value": v, "count": n} for v, n in
                       db.execute("SELECT category, COUNT(*) AS n FROM places GROUP BY category ORDER BY n DESC LIMIT ?",
                                  (FACET_CATEGORIES,))],
    }
    meta_set(db, "facets_unfiltered", json.dumps(facets))
    db.commit()
    return summary


def build_name_index(db: sqlite3.Connection) -> bool:
    """Rebuild the trigram name index when a base load wrote rows since the last build. True when it ran."""
    if meta_get(db, "fts_built") == "1":
        return False
    db.execute("INSERT INTO places_fts(places_fts) VALUES ('rebuild')")
    meta_set(db, "fts_built", 1)
    db.commit()
    return True


def iter_tranco(path: Path):
    """(domain, rank) from the Tranco CSV ("rank,domain" lines), zipped or plain; streamed, never held whole."""
    import csv
    import io
    import zipfile

    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            name = next(n for n in archive.namelist() if n.lower().endswith(".csv"))
            with archive.open(name) as raw:
                for row in csv.reader(io.TextIOWrapper(raw, encoding="utf-8")):
                    if len(row) >= 2 and row[0].strip().isdigit():
                        yield row[1], int(row[0])
    else:
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) >= 2 and row[0].strip().isdigit():
                    yield row[1], int(row[0])


HOT_REBUILD_HOURS = 6   # the hot list scan takes 6-27 min under load: not on every hourly refresh


def hot_leads_due(db: sqlite3.Connection) -> bool:
    """A new HOT_VERSION, no list yet, or the last build is HOT_REBUILD_HOURS old."""
    if meta_get(db, "hot_version") != hot.HOT_VERSION or not meta_get(db, "hot_built_at"):
        return True
    built = datetime.fromisoformat(meta_get(db, "hot_built_at"))
    return (datetime.now(timezone.utc) - built).total_seconds() >= HOT_REBUILD_HOURS * 3600


def update_hot_leads(db: sqlite3.Connection, count_file: Path | None = None) -> None:
    """The hot-lead list (backend/app/places_hot.py, rules in docs/DASHBOARD.md "Hot leads"): rebuilt with the ranks,
    in SQL. Photos and lead.json files come from scripts/hot_leads_fetch.py and are kept across rebuilds."""
    started = time.monotonic()
    result = hot.rebuild(db, log=log)
    meta_set(db, "hot_version", hot.HOT_VERSION)
    meta_set(db, "hot_built_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    meta_set(db, "hot_counts", json.dumps(hot.counts(db)))
    db.commit()
    log(f"hot leads: tier 1 {result['tier1']:,}, tier 2 {result['tier2']:,} in {time.monotonic() - started:.0f} s")
    # The Director's KPI reads the last line (finished = mobile + >= 1 photo); a rebuild can drop fetched leads.
    if count_file and count_file.parent.is_dir():
        with open(count_file, "a", encoding="utf-8") as handle:
            handle.write(f"{hot.counts(db)['finished']}\n")


def hot_count_file(ranked_dir: Path | None) -> Path | None:
    """<india>/hot_leads/COUNT.txt next to <india>/ranked (only for runs that write the ranked files)."""
    return ranked_dir.parent / "hot_leads" / "COUNT.txt" if ranked_dir else None


def update_ranking(db: sqlite3.Connection, tranco: Path | None, ranked_dir: Path | None, force: bool) -> None:
    """web_rank, scores, ranks, the state leaderboard and the ranked files (backend/app/places_ranking.py)."""
    full = force or meta_get(db, "score_version") != ranking.SCORE_VERSION
    if tranco and tranco.is_file():
        stat = tranco.stat()
        source = f"{tranco.name} {stat.st_size} {int(stat.st_mtime)}"
        if meta_get(db, "web_rank_source") != source:
            started = time.monotonic()
            count = ranking.load_web_ranks(db, iter_tranco(tranco))
            meta_set(db, "web_rank_source", source)
            db.commit()
            log(f"web rank: {count:,} Tranco domains loaded in {time.monotonic() - started:.0f} s")
            full = True
        elif full:
            ranking.apply_web_ranks(db)   # new base rows: their domains looked up
    elif tranco:
        log(f"web rank: no {tranco} (skipped)")
    if full:
        started = time.monotonic()
        log(f"score: {ranking.build_category_values(db):,} categories; scoring every row")
        ranking.rescore_all(db, log=log)
        meta_set(db, "score_version", ranking.SCORE_VERSION)
        db.commit()
        log(f"score: every row in {time.monotonic() - started:.0f} s")
    for statement in ranking.RANK_INDEXES:
        db.execute(statement)
        db.commit()
    changed = int(meta_get(db, "visits_rows_last_run", "0") or 0)
    ranked = db.execute("SELECT COUNT(*) FROM place_rank").fetchone()[0]
    bands = json.loads(meta_get(db, "score_bands") or "{}")
    new_bands = bands.get("hot_score") != ranking.HOT_SCORE or bands.get("warm_score") != ranking.WARM_SCORE
    new_ranking = meta_get(db, "rank_version") != ranking.RANK_VERSION   # e.g. a new state alias
    if not (full or changed or new_bands or new_ranking or ranked == 0 or not meta_get(db, "state_leaderboard")):
        log("ranks: nothing changed")
        if hot_leads_due(db):
            update_hot_leads(db, hot_count_file(ranked_dir))
        return
    started = time.monotonic()
    log(f"ranks: {ranking.rebuild_ranks(db):,} places ranked in {time.monotonic() - started:.0f} s")
    board = ranking.build_leaderboard(db)
    meta_set(db, "state_leaderboard", json.dumps(board))
    meta_set(db, "score_bands", json.dumps(ranking.score_bands(board)))
    meta_set(db, "ranked_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    meta_set(db, "visits_rows_last_run", 0)
    meta_set(db, "rank_version", ranking.RANK_VERSION)
    db.commit()
    if hot_leads_due(db):
        update_hot_leads(db, hot_count_file(ranked_dir))
    if ranked_dir:
        from scripts.places_ranked_files import write_ranked_files

        started = time.monotonic()
        written = write_ranked_files(db, ranked_dir, board, log=log)
        log(f"ranked files: {written} files in {ranked_dir} in {time.monotonic() - started:.0f} s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path)
    parser.add_argument("--ready", type=Path, default=INDIA / "READY.txt")
    parser.add_argument("--input", type=Path, nargs="*", help="CSV files instead of READY.txt (tests, samples)")
    parser.add_argument("--visits", type=Path, default=INDIA / "enriched" / "visits.jsonl")
    parser.add_argument("--enrich-only", action="store_true")
    parser.add_argument("--reenrich", action="store_true", help="read visits.jsonl from the start again")
    parser.add_argument("--reload-base", action="store_true",
                        help="read the CSV files again although they are marked done (a new export with the same names)")
    parser.add_argument("--batch", type=int, default=5000)
    parser.add_argument("--pause-ms", type=int, default=0)
    parser.add_argument("--min-free-mb", type=int, default=2000)
    parser.add_argument("--max-minutes", type=float, default=0)
    parser.add_argument("--rescore", action="store_true", help="score every row again (scores change with the weights)")
    parser.add_argument("--tranco", type=Path, help=f"Tranco top-1M list (default {TRANCO} for the default database)")
    parser.add_argument("--ranked-dir", type=Path,
                        help=f"where the ranked CSV / xlsx files go (default {INDIA / 'ranked'} for the default database)")
    args = parser.parse_args(argv)
    # The real files only for the real database: a test (--db) never touches E: unless it asks.
    production = args.db is None and not os.environ.get("PLACES_DB")
    tranco = args.tranco or (TRANCO if production else None)
    ranked_dir = args.ranked_dir or (INDIA / "ranked" if production else None)

    started = time.monotonic()
    deadline = started + args.max_minutes * 60 if args.max_minutes else float("inf")
    path = args.db or Path(os.environ.get("PLACES_DB") or default_db())
    db = connect(path)
    log(f"db {path}")
    if args.reenrich:
        meta_set(db, "visits_offset", 0)
        db.commit()

    if not args.enrich_only:
        files = args.input or ready_files(args.ready)
        if args.reload_base:
            db.executemany("DELETE FROM load_meta WHERE key IN (?, ?)",
                           [(f"base_done:{f.name}", f"base_rows:{f.name}") for f in files])
            db.commit()
        result = load_base(db, files, args.batch, args.pause_ms, args.min_free_mb, deadline)
        if result != "done":
            log(f"stopped: {result}. Run the same command again to continue.")
            return 3
        meta_set(db, "base_files", json.dumps([str(f) for f in files]))
        db.commit()
    db.execute(INDEXES[0])
    db.commit()
    log(f"domain cap: {mark_domain_cap(db):,} more rows will not be visited (over {MAX_PER_DOMAIN} sites of one domain)")
    if args.visits.exists():
        result = load_visits(db, args.visits, args.batch, args.pause_ms, args.min_free_mb, deadline)
        if result != "done":
            log(f"stopped: {result}. Run the same command again to continue.")
            return 3
    else:
        log(f"no {args.visits}: base rows only")
    for name in OLD_INDEXES:
        db.execute(f"DROP INDEX IF EXISTS {name}")   # names from the constant above, not from input
    db.commit()
    for statement in INDEXES[1:]:
        log(statement.split(" ON ")[0].replace("CREATE INDEX IF NOT EXISTS ", "index "))
        db.execute(statement)
        db.commit()
    log("name index: rebuilding" if meta_get(db, "fts_built") != "1" else "name index: up to date")
    build_name_index(db)
    update_ranking(db, tranco, ranked_dir, args.rescore)
    db.execute("ANALYZE")
    summary = write_summary(db)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    log(f"done in {time.monotonic() - started:.0f} s: {json.dumps(summary)}")
    log(f"db size {path.stat().st_size / 1e6:,.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
