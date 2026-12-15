r"""
A compact serving copy of the hot-lead list.

Why: a page of 100 hot leads is 100 random row reads in the 4 GB `places` table (about 1.5 KB a row, hot_rank order is not id
order). On this PC, with the disk busy with other work, that was 250-800 ms a page. The copy holds the finished (cleaned) LEAD of
each of the 425 k hot leads, clustered by hot_rank, so a page is a few neighbouring pages of one 300 MB file.

It is a cache, never a source of truth: it records which load of the places database it was built from (`stamp`); when that
no longer matches the places database (a new load, a new hot list, new website visits, or a change in the cleaning code), the
service ignores the copy and reads the places database directly. Rebuild: `scripts/build_hot_serve.py`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Optional

from backend.leads_service import store as st

CLEAN_VERSION = "3"        # change it when clean.py or lead_from_row changes: copies built before are then ignored
META_KEYS = ("hot_built_at", "ranked_at", "visits_read_at", "hot_version", "score_version", "rank_version")


# On the SSD (C:\wt): a 500 MB file written and read in random order must not sit on the shared hard disk (F:), which
# also serves the live bots (Director, 12 Dec 2026).
DEFAULT_PATH = Path(r"C:\wt\lg-data\leads_hot_serve.db")


def default_path() -> Path:
    env = os.environ.get("LEADS_SERVE_DB")
    if env:
        return Path(env)
    return DEFAULT_PATH


def current_stamp(db: st.Database) -> str:
    """Identifies the state of the places database the copy must match."""
    parts = [CLEAN_VERSION]
    for k in META_KEYS:
        r = db.run("SELECT value FROM load_meta WHERE key = ?", [k])
        parts.append(f"{k}={r[0][0] if r else ''}")
    r = db.run("SELECT value FROM load_meta WHERE key = 'summary'")
    try:
        parts.append("loaded_at=" + str(json.loads(r[0][0]).get("loaded_at")))
    except (IndexError, ValueError, TypeError):
        parts.append("loaded_at=")
    return "|".join(parts)


class ServeCopyInUse(RuntimeError):
    """The serving copy is open in another process (the leads service): Windows will not let a new file replace it."""


def ensure_replaceable(out: Path) -> None:
    """Fails in a second, not after the 7-25 minutes of the build: renaming the target away and back is refused while
    another process (the running leads service) holds it open. Stop the service first (start-leads-api.ps1 -Stop)."""
    if not out.exists():
        return
    probe = out.with_name(out.name + ".probe")
    try:
        os.replace(out, probe)
        os.replace(probe, out)
    except PermissionError as exc:
        if probe.exists() and not out.exists():       # never leave the copy under the probe name
            os.replace(probe, out)
        raise ServeCopyInUse(f"{out} is open in another process (the leads service?). Stop it first "
                             "(scripts\\leads_api\\start-leads-api.ps1 -Stop), build, then start it again.") from exc


def build(places: st.Database, out: Path, log=print, chunk: int = 5000) -> int:
    """Writes the copy to `out` (through a temp file, renamed when complete). Returns the number of rows.
    The service must be stopped while this runs: it holds the old copy open and Windows refuses the final rename."""
    out.parent.mkdir(parents=True, exist_ok=True)
    ensure_replaceable(out)
    tmp = out.with_suffix(".building")
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(tmp) + suffix).unlink(missing_ok=True)
    stamp = current_stamp(places)
    c = sqlite3.connect(tmp)
    c.executescript("""
        PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;
        CREATE TABLE hot (hot_rank INTEGER PRIMARY KEY, tier INTEGER NOT NULL, state TEXT, city_l TEXT, category TEXT,
                          needs TEXT, has_email INTEGER NOT NULL, name TEXT, lead TEXT NOT NULL);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """)
    conn = places.connect()
    t0, n = time.time(), 0
    # places in id order (sequential reads of the big table), each looked up in the hot list by its primary key
    cur = conn.execute(f"SELECT {st.LEAD_COLUMNS} FROM places p CROSS JOIN hot_lead h ON h.id = p.id "
                       "LEFT JOIN place_rank r ON r.id = p.id LEFT JOIN place_state_canonical sc ON sc.state = p.state")
    batch = []
    for row in cur:
        lead = st.lead_from_row(row)
        city = (row["city"] or "").strip().lower()
        batch.append((int(row["h_rank"]), int(row["h_tier"]), row["h_state"] or None, city or None, row["category"] or None,
                      row["needs_website"] or None, 1 if row["has_email"] else 0, lead.get("name"),
                      json.dumps(lead, ensure_ascii=False, separators=(",", ":"))))
        if len(batch) >= chunk:
            c.executemany("INSERT INTO hot VALUES (?,?,?,?,?,?,?,?,?)", batch)
            n += len(batch)
            batch = []
            if n % 50000 == 0:
                log(f"  {n:,} rows, {time.time() - t0:.0f} s")
    if batch:
        c.executemany("INSERT INTO hot VALUES (?,?,?,?,?,?,?,?,?)", batch)
        n += len(batch)
    log("indexes ...")
    c.executescript("""
        CREATE INDEX ix_hot_tier ON hot(tier, hot_rank);
        CREATE INDEX ix_hot_state ON hot(state, tier, hot_rank);
        CREATE INDEX ix_hot_city ON hot(city_l, tier, hot_rank);
        CREATE INDEX ix_hot_category ON hot(category, tier, hot_rank);
        CREATE VIRTUAL TABLE hot_fts USING fts5(name, content='hot', content_rowid='hot_rank', tokenize='trigram');
        INSERT INTO hot_fts(hot_fts) VALUES ('rebuild');
    """)
    c.execute("INSERT INTO meta VALUES ('stamp', ?)", (stamp,))
    c.execute("INSERT INTO meta VALUES ('rows', ?)", (str(n),))
    c.execute("INSERT INTO meta VALUES ('built_at', ?)", (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),))
    c.commit()
    c.execute("ANALYZE")
    c.commit()
    c.close()
    os.replace(tmp, out)
    log(f"done: {n:,} rows in {time.time() - t0:.0f} s -> {out}")
    return n


class ServeCopy:
    """Read side. `usable()` is true only when the file exists and its stamp equals the places database's."""

    def __init__(self, path: Path, places: st.Database):
        self.path, self.places = Path(path), places
        self.db = st.Database(self.path)
        self._checked_at = 0.0
        self._ok = False

    def usable(self) -> bool:
        now = time.monotonic()
        if now - self._checked_at < 60:
            return self._ok
        self._checked_at = now
        try:
            if not self.path.is_file():
                self._ok = False
            else:
                got = self.db.run("SELECT value FROM meta WHERE key = 'stamp'", seconds=5)
                self._ok = bool(got) and got[0][0] == current_stamp(self.places)
        except (sqlite3.Error, st.QueryTooSlow, FileNotFoundError):
            self._ok = False
        return self._ok

    def _where(self, f: st.Filters, tier: Optional[int]) -> tuple[list[str], list]:
        w: list[str] = []
        p: list = []
        if tier in (1, 2):
            w.append("h.tier = ?")
            p.append(tier)
        if f.state_values:
            w.append("h.state = ?")
            p.append(f.state_canonical)
        if f.city:
            w.append("h.city_l = ?")
            p.append(f.city.strip().lower())
        if f.category:
            w.append("h.category = ?")
            p.append(f.category.strip().lower().replace(" ", "_"))
        if f.needs_website is not None:
            w.append("h.needs = ?")
            p.append("yes" if f.needs_website else "no")
        if f.has_email is not None:
            w.append("h.has_email = ?")
            p.append(1 if f.has_email else 0)
        if f.has_phone is False:
            w.append("0")                       # every hot lead has a mobile number
        if f.q:
            w.append("h.hot_rank IN (SELECT rowid FROM hot_fts WHERE hot_fts MATCH ?)")
            p.append(st.fts_phrase(f.q.strip()))
        return w, p

    def page(self, f: st.Filters, after: Optional[int], n: int) -> list[dict]:
        # hot_rank is tier-first: with an indexed filter each tier is read from its own index range
        tiers = [f.tier] if f.tier in (1, 2) else ([1, 2] if (f.state_values or f.city or f.category) else [None])
        leads: list[dict] = []
        for t in tiers:
            where, params = self._where(f, t)
            if after is not None:
                where.append("h.hot_rank > ?")
                params.append(after)
            sql = f"SELECT lead FROM hot h{st._and(where)} ORDER BY h.hot_rank LIMIT ?"
            leads += [json.loads(r[0]) for r in self.db.run(sql, params + [n - len(leads)])]
            if len(leads) >= n:
                break
        return leads

    def count(self, f: st.Filters) -> Optional[int]:
        where, params = self._where(f, f.tier)
        try:
            return self.db.run(f"SELECT count(*) FROM (SELECT 1 FROM hot h{st._and(where)} LIMIT ?)",
                               params + [st.TOTAL_CAP + 1], seconds=st.COUNT_SECONDS)[0][0]
        except st.QueryTooSlow:
            return None
