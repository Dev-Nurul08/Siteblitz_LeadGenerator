"""
API v1 - India places: the 2.6 M India mobile-number places plus the website-enrichment results, loaded by
scripts/load_india_places.py into their own SQLite file (PLACES_DB, default %LOCALAPPDATA%\\SiteBlitzLeadGen\\data\\
india_places.db). Read-only here; every query is parameterised and filters are a fixed list.

GET /places/summary          totals written by the loader (no 2.6 M-row count on every page view)
GET /places/facets           rows per state / category (and per city of the chosen state) under the other filters
GET /places                  one page of rows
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

from backend.app.auth import default_auth_dir
from backend.app.config import get_settings

router = APIRouter(prefix="/places", tags=["India places"])

LIST_COLUMNS = ["id", "name", "category", "city", "state", "pincode", "mobile", "emails", "found_emails", "whatsapp",
                "found_whatsapp", "website", "website_checked", "site_status", "needs_website", "needs_website_reason",
                "has_email", "has_whatsapp"]
EXPORT_COLUMNS = ["overture_id", "name", "category", "address", "city", "state", "pincode", "lat", "lon", "mobile",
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

    def where(self, skip: tuple = ()) -> tuple[str, list]:
        clauses, params = [], []
        if self.state is not None and "state" not in skip:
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
            clauses.append("name LIKE ? ESCAPE '\\'")
            params.append("%" + re.sub(r"([\\%_])", r"\\\1", self.q) + "%")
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
            where, params = f.where(skip=("state", "city"))
            states = db.execute(f"SELECT state, COUNT(*) AS n FROM places {where} GROUP BY state ORDER BY n DESC",
                                params).fetchall()
            where, params = f.where(skip=("category",))
            categories = db.execute(f"SELECT category, COUNT(*) AS n FROM places {where} GROUP BY category "
                                    "ORDER BY n DESC LIMIT 80", params).fetchall()
            cities = []
            if f.state is not None:
                where, params = f.where(skip=("city",))
                cities = db.execute(f"SELECT city, COUNT(*) AS n FROM places {where} GROUP BY city COLLATE NOCASE "
                                    "ORDER BY n DESC LIMIT 200", params).fetchall()
        return {
            "states": [{"value": r["state"], "count": r["n"]} for r in states],
            "categories": [{"value": r["category"], "count": r["n"]} for r in categories],
            "cities": [{"value": r["city"], "count": r["n"]} for r in cities],
        }
    return await run_in_threadpool(run)


@router.get("")
async def list_places(
    f: PlaceFilters = Depends(place_filters),
    page: int = Query(1, ge=1, le=100_000),
    page_size: int = Query(50, ge=1, le=100),
):
    def run():
        where, params = f.where()
        with closing(_connect()) as db:
            total = db.execute(f"SELECT COUNT(*) FROM places {where}", params).fetchone()[0]
            rows = db.execute(f"SELECT {', '.join(LIST_COLUMNS)} FROM places {where} ORDER BY id LIMIT ? OFFSET ?",
                              [*params, page_size, (page - 1) * page_size]).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size}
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
        if row is None:
            raise HTTPException(status_code=404, detail="Place not found")
        data = dict(row)
        try:
            data["evidence"] = json.loads(data.pop("evidence_json") or "[]")
        except ValueError:
            data["evidence"] = []
        return data
    return await run_in_threadpool(run)
