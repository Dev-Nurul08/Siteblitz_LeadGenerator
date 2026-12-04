"""
API v1 - India places: the 2.6 M India mobile-number places plus the website-enrichment results, loaded by
scripts/load_india_places.py into their own SQLite file (PLACES_DB, default %LOCALAPPDATA%\\SiteBlitzLeadGen\\data\\
india_places.db). Read-only here; every query is parameterised and filters are a fixed list.

GET /places/summary          totals written by the loader (no 2.6 M-row count on every page view)
GET /places/facets           rows per state / category (and per city of the chosen state) under the other filters
GET /places                  one page of rows; sort=id (default) | score (best first: India order, or the state's
                             order when a state is chosen) | state_rank (the #1 of every state, then every #2, ...)
GET /places/leaderboard      states ranked by hot leads (computed by the loader, backend/app/places_ranking.py)
GET /places/export           the filtered rows as CSV (streamed)
GET /places/{id}             one row with its evidence (each found email / phone / WhatsApp / social + source page)
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend.app import places_ranking as ranking
from backend.app.auth import default_auth_dir
from backend.app.config import get_settings

router = APIRouter(prefix="/places", tags=["India places"])

MIN_NAME_SEARCH = 3      # the trigram name index needs 3 letters
FACET_CATEGORIES = 80    # same number as the loader's cached list

LIST_COLUMNS = ["id", "name", "category", "city", "state", "pincode", "mobile", "emails", "found_emails", "whatsapp",
                "found_whatsapp", "website", "website_checked", "site_status", "needs_website", "needs_website_reason",
                "has_email", "has_whatsapp", "other_mobiles", "landlines", "found_extra_phones", "score",
                "score_reasons", "web_rank", "confidence"]
EXPORT_COLUMNS = ["score", "score_reasons", "web_rank", "overture_id", "name", "category", "address", "city", "state", "pincode", "lat", "lon", "mobile",
                  "other_mobiles", "landlines", "emails", "whatsapp", "website", "facebook", "instagram", "linkedin",
                  "youtube", "twitter", "needs_website", "needs_website_reason", "site_status", "site_final_url",
                  "site_https", "site_mobile_friendly_hint", "site_tech", "site_copyright_year", "found_emails",
                  "found_extra_phones", "found_whatsapp", "found_facebook", "found_instagram", "found_linkedin",
                  "found_youtube", "found_twitter", "site_visited_at", "online_presence", "source"]


def places_db_path() -> Path:
    configured = get_settings().PLACES_DB
    return Path(configured) if configured else default_auth_dir() / "data" / "india_places.db"


def _connect() -> sqlite3.Connection:
    path = places_db_path()
    if not path.is_file():
        raise HTTPException(status_code=503, detail="India places are not loaded yet. Run scripts/load_india_places.py")
    db = sqlite3.connect(path)
    db.execute("PRAGMA query_only = 1")
    db.row_factory = sqlite3.Row
    return db


@dataclass
class PlaceFilters:
    state: Optional[str]
    city: Optional[str]
    category: Optional[str]
    needs_website: Optional[str]
    has_email: Optional[bool]
    has_whatsapp: Optional[bool]
    q: Optional[str]
    state_in: Optional[list] = None   # the Top leads view: every state field value ranked as `state`

    def where(self, skip: tuple = ()) -> tuple[str, list]:
        clauses, params = [], []
        if self.state is not None and "state" not in skip:
            if self.state_in and len(self.state_in) > 1:
                clauses.append(f"state IN ({', '.join('?' * len(self.state_in))})")   # placeholders only
                params.extend(self.state_in)
            else:
                clauses.append("state = ?")
                params.append(self.state)
        if self.city and "city" not in skip:
            clauses.append("city = ? COLLATE NOCASE")
            params.append(self.city)
        if self.category and "category" not in skip:
            clauses.append("category = ?")
            params.append(self.category)
        if self.needs_website:
            clauses.append("needs_website = ?")
            params.append(self.needs_website)
        if self.has_email is not None:
            clauses.append("has_email = ?")
            params.append(int(self.has_email))
        if self.has_whatsapp is not None:
            clauses.append("has_whatsapp = ?")
            params.append(int(self.has_whatsapp))
        if self.q:
            # Trigram index (scripts/load_india_places.py): a quoted phrase matches any part of the name, any case.
            # Inside the quotes only a double quote is special; it is doubled. The value is still a bound parameter.
            clauses.append("places.id IN (SELECT rowid FROM places_fts WHERE places_fts MATCH ?)")
            params.append('"' + self.q.replace('"', '""') + '"')
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    def label(self) -> str:
        parts = [self.state, self.city, self.category, self.needs_website and f"needs-website-{self.needs_website}",
                 self.has_email and "email", self.has_whatsapp and "whatsapp"]
        text = "-".join(p for p in parts if p) or "all"
        return re.sub(r"[^A-Za-z0-9-]+", "-", text).strip("-").lower()[:80] or "all"


def place_filters(
    state: Optional[str] = Query(None, max_length=200),
    city: Optional[str] = Query(None, max_length=200),
    category: Optional[str] = Query(None, max_length=200),
    needs_website: Optional[Literal["yes", "no", "unknown"]] = Query(None),
    has_email: Optional[bool] = Query(None),
    has_whatsapp: Optional[bool] = Query(None),
    q: Optional[str] = Query(None, max_length=200),
) -> PlaceFilters:
    clean = lambda v: v.strip() if v and v.strip() else None  # noqa: E731
    if clean(q) and len(clean(q)) < MIN_NAME_SEARCH:
        raise HTTPException(status_code=422, detail=f"Type at least {MIN_NAME_SEARCH} letters to search by name")
    return PlaceFilters(state if state is None else state.strip(), clean(city), clean(category), needs_website,
                        has_email, has_whatsapp, clean(q))


@router.get("/summary")
async def places_summary():
    def run():
        path = places_db_path()
        if not path.is_file():
            return {"loaded": False}
        with closing(_connect()) as db:
            row = db.execute("SELECT value FROM load_meta WHERE key = 'summary'").fetchone()
        summary = json.loads(row[0]) if row else {}
        return {"loaded": bool(row), "db_mb": round(path.stat().st_size / 1e6), **summary}
    return await run_in_threadpool(run)


@router.get("/facets")
async def places_facets(f: PlaceFilters = Depends(place_filters)):
    def run():
        with closing(_connect()) as db:
            # Without filters the loader's counts are used (counting 2.6 M rows takes 1-2 s per list).
            row = db.execute("SELECT value FROM load_meta WHERE key = 'facets_unfiltered'").fetchone()
            cached = json.loads(row[0]) if row else {}

            def counts(key: str, column: str, skip: tuple, limit: int, collate: str = "") -> list[dict]:
                where, params = f.where(skip=skip)
                if not where and key in cached:
                    return cached[key]
                sql = (f"SELECT {column} AS value, COUNT(*) AS n FROM places {where} GROUP BY {column}{collate} "
                       "ORDER BY n DESC LIMIT ?")   # column / collate are constants from this function, not input
                return [{"value": r["value"], "count": r["n"]} for r in db.execute(sql, [*params, limit])]

            states = counts("states", "state", ("state", "city"), 10_000)
            categories = counts("categories", "category", ("category",), FACET_CATEGORIES)
            cities = counts("cities", "city", ("city",), 200, " COLLATE NOCASE") if f.state is not None else []
        return {"states": states, "categories": categories, "cities": cities}
    return await run_in_threadpool(run)


def _page_sql(f: PlaceFilters, sort: str, where: str) -> str:
    """The ids of one page in the chosen order. Only constants of this module go into the SQL text."""
    if sort == "score":
        # The rank indexes hold score order already: SQLite walks them and stops after the page (no 2.6 M sort).
        index = "ix_places_rank_state" if f.state is not None else "ix_places_rank"
        return (f"SELECT places.id FROM places INDEXED BY {index} {where} ORDER BY {ranking.RANK_ORDER} "
                "LIMIT ? OFFSET ?")
    if sort == "state_rank":
        return (f"SELECT places.id FROM place_rank INDEXED BY ix_place_rank_order JOIN places ON places.id = place_rank.id "
                f"{where} ORDER BY place_rank.state_rank, place_rank.india_rank LIMIT ? OFFSET ?")
    return f"SELECT places.id FROM places {where} ORDER BY places.id LIMIT ? OFFSET ?"


@router.get("")
async def list_places(
    f: PlaceFilters = Depends(place_filters),
    page: int = Query(1, ge=1, le=100_000),
    page_size: int = Query(50, ge=1, le=100),
    sort: Literal["id", "score", "state_rank"] = Query("id"),
):
    def run():
        with closing(_connect()) as db:
            if sort != "id" and f.state is not None:
                f.state_in = ranking.state_variants(db, f.state)   # "Jammu and Kashmir" + "... (State)" + ...
            where, params = f.where()
            total = db.execute(f"SELECT COUNT(*) FROM places {where}", params).fetchone()[0]
            ids = [r[0] for r in db.execute(_page_sql(f, sort, where), [*params, page_size, (page - 1) * page_size])]
            rows = db.execute(
                f"SELECT {', '.join('p.' + c for c in LIST_COLUMNS)}, r.state_rank, r.india_rank "
                "FROM places p LEFT JOIN place_rank r ON r.id = p.id WHERE p.id IN (SELECT value FROM json_each(?))",
                (json.dumps(ids),)).fetchall()
        order = {place_id: n for n, place_id in enumerate(ids)}
        items = sorted((dict(r) for r in rows), key=lambda item: order[item["id"]])
        return {"items": items, "total": total, "page": page, "page_size": page_size, "sort": sort,
                "pages": (total + page_size - 1) // page_size}
    return await run_in_threadpool(run)


@router.get("/leaderboard")
async def state_leaderboard(min_places: int = Query(ranking.LEADERBOARD_MIN_PLACES, ge=0, le=10_000_000)):
    """States ranked by hot leads, with totals, average score and the share needing a website / with WhatsApp /
    with email. Written by the loader (two index scans over 2.6 M rows), read here as one stored value."""
    def run():
        with closing(_connect()) as db:
            row = db.execute("SELECT value FROM load_meta WHERE key = 'state_leaderboard'").fetchone()
            ranked_at = db.execute("SELECT value FROM load_meta WHERE key = 'ranked_at'").fetchone()
        if row is None:
            raise HTTPException(status_code=503, detail="Scores are not computed yet. Run scripts/load_india_places.py")
        states = [s for s in json.loads(row[0]) if s["rank"] is not None or s["places"] >= min_places]
        return {"states": states, "hot_score": ranking.HOT_SCORE, "warm_score": ranking.WARM_SCORE,
                "ranked_states": sum(1 for s in states if s["rank"] is not None),
                "ranked_at": ranked_at[0] if ranked_at else None}
    return await run_in_threadpool(run)


def _evidence_text(raw: Optional[str]) -> str:
    try:
        items = json.loads(raw) if raw else []
    except ValueError:
        return ""
    return " | ".join(f"{i.get('kind')}: {i.get('value')} <{i.get('source_url')}>" for i in items)


@router.get("/export")
async def export_places(f: PlaceFilters = Depends(place_filters)):
    places_db_path_exists = await run_in_threadpool(lambda: places_db_path().is_file())
    if not places_db_path_exists:
        raise HTTPException(status_code=503, detail="India places are not loaded yet. Run scripts/load_india_places.py")
    where, params = f.where()

    def rows() -> Iterator[str]:
        # A plain generator: Starlette runs it in a worker thread, one chunk at a time, so a 2.6 M-row export
        # never sits in memory.
        db = _connect()
        try:
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow([*EXPORT_COLUMNS, "evidence (kind: value <source page>)"])
            yield "﻿" + buffer.getvalue()  # BOM: Excel opens UTF-8 (Gujarati, Hindi names) correctly
            cursor = db.execute(f"SELECT {', '.join(EXPORT_COLUMNS)}, evidence_json FROM places {where} ORDER BY id",
                                params)
            while True:
                chunk = cursor.fetchmany(2000)
                if not chunk:
                    break
                buffer.seek(0)
                buffer.truncate()
                for r in chunk:
                    writer.writerow([*(r[c] if r[c] is not None else "" for c in EXPORT_COLUMNS),
                                     _evidence_text(r["evidence_json"])])
                yield buffer.getvalue()
        finally:
            db.close()

    filename = f"india-places-{f.label()}-{datetime.now().strftime('%Y-%m-%d')}.csv"
    return StreamingResponse(rows(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/{place_id}")
async def get_place(place_id: int):
    def run():
        with closing(_connect()) as db:
            row = db.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()
            rank = db.execute("SELECT state_rank, india_rank FROM place_rank WHERE id = ?", (place_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Place not found")
        data = dict(row)
        data["state_rank"], data["india_rank"] = (rank[0], rank[1]) if rank else (None, None)
        try:
            data["evidence"] = json.loads(data.pop("evidence_json") or "[]")
        except ValueError:
            data["evidence"] = []
        return data
    return await run_in_threadpool(run)
