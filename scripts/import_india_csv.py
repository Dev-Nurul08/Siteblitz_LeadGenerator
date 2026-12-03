"""
Load India lead CSVs into the dashboard database through the app's own CSV import (csv_import adapter +
DiscoveryService: same de-duplication, same Business / BusinessLocation / SourceRecord rows, one discovery job per
chunk, visible on the Find page).

Input   the India mobile export (E:\\SiteBlitz-World-Business-Data\\india\\IN_mobile_places_part0N_of_03.csv) or the
        India enrichment output (<out>\\needs_website\\part-NNNN.csv, <out>\\with_website\\part-NNNN.csv), which has the
        same columns plus the enr_/found_/site_ ones. Columns used:
          name, category, address, city, state, pincode -> postal_code, website, mobile -> phone,
          email = first of found_emails (own-site emails with evidence) else first of emails (Overture listing)
        "(city not given)" / "(state not given)" become empty. Country is IN. Nothing is guessed or built.
Select  --state Gujarat keeps one state; --prefer-city Navsari --prefer-city Surat takes those cities first (the pilot
        areas) and fills up with the rest of the state; --limit N stops after N rows (0 = all).
Chunks  --chunk 5000 rows per discovery job (the upload API's cap). --start-row N skips the first N selected rows
        (resume after a stop: the log prints the next start row after every chunk). Re-importing a row is safe: the
        app counts it as a duplicate.
DB      --db <sqlite file> (default <repo>\\siteblitz_leads.db, the dashboard's database). Stop the dashboard first for a
        long import (scripts\\dashboard\\start-dashboard.ps1 -Stop); a 10k sample can run while it serves.

Usage   python scripts/import_india_csv.py --state Gujarat --prefer-city Navsari --prefer-city Surat --limit 10000 \\
            E:/SiteBlitz-World-Business-Data/india/IN_mobile_places_part01_of_03.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import os
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT_COLUMNS = ["name", "category", "address", "city", "state", "postal_code", "country", "phone", "email", "website"]
PLACEHOLDER = re.compile(r"^\((city|state) not given\)$", re.IGNORECASE)
csv.field_size_limit(10_000_000)


def clean(value: str | None) -> str:
    value = (value or "").strip()
    return "" if PLACEHOLDER.match(value) else value


def first_email(*cells: str | None) -> str:
    for cell in cells:
        for part in re.split(r"[;,\s|]+", cell or ""):
            if "@" in part:
                return part.strip()
    return ""


def map_row(row: dict) -> dict:
    return {
        "name": clean(row.get("name")),
        "category": clean(row.get("category")),
        "address": clean(row.get("address")),
        "city": clean(row.get("city")),
        "state": clean(row.get("state")),
        "postal_code": clean(row.get("pincode") or row.get("postal_code")),
        "country": "IN",
        "phone": clean(row.get("mobile") or row.get("phone")),
        "email": first_email(row.get("found_emails"), row.get("emails"), row.get("email")),
        "website": clean(row.get("website")),
    }


def city_matches(city: str, wanted: list[str]) -> bool:
    low = city.lower()
    return any(w in low for w in wanted)


def select_rows(files: list[Path], state: str | None, prefer: list[str], limit: int) -> list[dict]:
    """Preferred-city rows first, then the rest of the state, at most `limit` (0 = no limit)."""
    preferred, others = [], []
    state_low = state.lower() if state else None
    wanted = [p.lower() for p in prefer]
    for path in files:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if state_low and clean(row.get("state")).lower() != state_low:
                    continue
                mapped = map_row(row)
                if not mapped["name"]:
                    continue
                if wanted and city_matches(mapped["city"], wanted):
                    preferred.append(mapped)
                    if limit and len(preferred) >= limit:
                        return preferred
                elif not limit or len(others) < limit:
                    others.append(mapped)
        print(f"read {path.name}: {len(preferred)} preferred + {len(others)} other rows so far", flush=True)
    rows = preferred + others
    return rows[:limit] if limit else rows


def to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=OUT_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


async def run_import(rows: list[dict], chunk: int, start_row: int, label: str) -> dict:
    from sqlalchemy import select

    import backend.app.models  # noqa: F401  (every table)
    from backend.app.database import Base, get_async_engine, get_async_session_factory
    from backend.app.engines.discovery.csv_import import CSVImportAdapter
    from backend.app.engines.discovery.registry import SourceAdapterRegistry
    from backend.app.models.source import SourceJob
    from backend.app.services.discovery_service import DiscoveryService

    SourceAdapterRegistry.register("csv_import", CSVImportAdapter)
    async with get_async_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    totals = {"found": 0, "new": 0, "duplicate": 0, "errors": 0}
    started = time.monotonic()
    for offset in range(start_row, len(rows), chunk):
        part = rows[offset:offset + chunk]
        async with get_async_session_factory()() as session:
            result = await DiscoveryService(session).run_discovery(
                "csv_import", country_code="IN", max_results=len(part),
                query_params={"csv_content": to_csv(part), "delimiter": ","},
            )
            # The upload API keeps the whole CSV text in the job record; a bulk import would copy every row twice.
            job = (await session.execute(select(SourceJob).where(SourceJob.id == result.get("job_id")))).scalar_one_or_none()
            if job is not None:
                job.query_params = {"import": label, "rows": f"{offset + 1}-{offset + len(part)}",
                                    **({"available": job.query_params["available"]} if "available" in (job.query_params or {}) else {})}
            await session.commit()
        for key in totals:
            totals[key] += int(result.get(key) or 0)
        rate = (offset + len(part) - start_row) / max(1e-6, time.monotonic() - started)
        print(f"rows {offset + 1}-{offset + len(part)}: job {result.get('job_id')} {result.get('status')} "
              f"new {result.get('new')} duplicate {result.get('duplicate')} errors {result.get('errors')} "
              f"({rate:.0f} rows/s) - next --start-row {offset + len(part)}", flush=True)
    await get_async_engine().dispose()
    totals["seconds"] = round(time.monotonic() - started, 1)
    return totals


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--state")
    parser.add_argument("--prefer-city", action="append", default=[])
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--chunk", type=int, default=5000)
    parser.add_argument("--start-row", type=int, default=0)
    parser.add_argument("--db", type=Path, default=REPO / "siteblitz_leads.db")
    args = parser.parse_args(argv)

    db = args.db.resolve().as_posix()
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db}"
    os.environ["DATABASE_URL_SYNC"] = f"sqlite:///{db}"
    os.chdir(REPO)
    sys.path.insert(0, str(REPO))

    rows = select_rows(args.files, args.state, args.prefer_city, args.limit)
    print(f"selected {len(rows)} rows -> {db}", flush=True)
    label = f"india_csv:{'+'.join(f.name for f in args.files)}"[:200]
    totals = asyncio.run(run_import(rows, args.chunk, args.start_row, label))
    print(f"done: {totals}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
