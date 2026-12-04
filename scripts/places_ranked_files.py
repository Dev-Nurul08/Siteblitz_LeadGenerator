"""
The ranked India files, written by scripts/load_india_places.py after every rank rebuild (also the hourly refresh):

    <dir>\\state_leaderboard.csv              states ranked by hot leads (backend/app/places_ranking.py)
    <dir>\\top_500_<State>.csv                the best 500 places of each ranked state, state_rank 1 first
    <dir>\\India_top_leads_by_state.xlsx      a Leaderboard sheet + one sheet per ranked state (the same 500 rows)

Each file is written next to its final name and then renamed over it, so a reader never sees half a file. A file
open in Excel cannot be replaced: it is skipped with a log line and written on the next run.
"""

from __future__ import annotations

import csv
import os
import re
import sqlite3
from pathlib import Path

from backend.app import places_ranking as ranking

TOP_N = 500
LEADERBOARD_COLUMNS = ["rank", "state", "places", "hot_leads", "warm_leads", "avg_score", "top_score", "needs_website",
                       "pct_needs_website", "with_whatsapp", "pct_whatsapp", "with_email", "pct_email"]
TOP_COLUMNS = ["state_rank", "india_rank", "score", "band", "score_reasons", "name", "category", "city", "state",
               "pincode", "mobile", "whatsapp", "email", "email_source", "other_phones", "website", "needs_website",
               "needs_website_reason", "site_status", "web_rank", "facebook", "instagram", "address", "overture_id"]


def file_label(state: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", state).strip("_") or "unknown"


def sheet_label(state: str, used: set) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "", state)[:31] or "unknown"   # Excel: 31 characters, no []:*?/\
    name, n = base, 2
    while name.lower() in used:
        suffix = f" {n}"
        name, n = base[:31 - len(suffix)] + suffix, n + 1
    used.add(name.lower())
    return name


def band(score: int) -> str:
    return "hot" if score >= ranking.HOT_SCORE else "warm" if score >= ranking.WARM_SCORE else "cool"


def top_rows(db: sqlite3.Connection, state: str, limit: int = TOP_N, variants: list[str] | None = None) -> list[list]:
    """The state's best places, read from ix_places_rank_state (no scan of the state). `variants`: the state field
    values ranked as this state ("Jammu and Kashmir (State)", ...); one placeholder each, values bound."""
    variants = variants or [state]
    match = "state = ?" if len(variants) == 1 else f"state IN ({', '.join('?' * len(variants))})"
    cursor = db.execute(
        f"""SELECT r.state_rank, r.india_rank, p.score, p.score_reasons, p.name, p.category, p.city, p.state, p.pincode,
                   p.mobile, COALESCE(NULLIF(p.found_whatsapp, ''), p.whatsapp), p.found_emails, p.emails,
                   p.other_mobiles, p.landlines, p.found_extra_phones, p.website, p.needs_website,
                   p.needs_website_reason, p.site_status, p.web_rank, COALESCE(NULLIF(p.found_facebook, ''), p.facebook),
                   COALESCE(NULLIF(p.found_instagram, ''), p.instagram), p.address, p.overture_id
            FROM (SELECT id FROM places INDEXED BY ix_places_rank_state WHERE {match}
                  ORDER BY {ranking.RANK_ORDER} LIMIT ?) AS t
            JOIN places p ON p.id = t.id LEFT JOIN place_rank r ON r.id = t.id
            ORDER BY p.score DESC, p.confidence DESC, p.id""",
        (*variants, limit))
    out = []
    for (state_rank, india_rank, score, reasons, name, category, city, st, pincode, mobile, whatsapp, found_emails,
         emails, other_mobiles, landlines, extra, website, needs, reason, status, web_rank, facebook, instagram,
         address, overture_id) in cursor:
        email, source = ((found_emails or "").split("; ")[0], "own website") if found_emails else \
            ((emails or "").replace(",", ";").split(";")[0].strip(), "map listing" if emails else "")
        phones = "; ".join(x for x in (other_mobiles, landlines, extra) if x)
        out.append([state_rank, india_rank, score, band(score or 0), reasons, name, category, city, st, pincode,
                    mobile, whatsapp or "", email, source, phones, website, needs, reason, status, web_rank, facebook,
                    instagram, address, overture_id])
    return out


def _replace(tmp: Path, final: Path, log) -> bool:
    try:
        os.replace(tmp, final)
        return True
    except PermissionError:
        log(f"ranked files: {final.name} is open in another program; kept the old one (next run writes it)")
        tmp.unlink(missing_ok=True)
        return False


def _write_csv(path: Path, header: list[str], rows: list[list], log) -> bool:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8-sig") as handle:   # BOM: Excel reads Gujarati / Hindi names
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(["" if v is None else v for v in row] for row in rows)
    return _replace(tmp, path, log)


def write_ranked_files(db: sqlite3.Connection, out_dir: Path, leaderboard: list[dict], top_n: int = TOP_N,
                       log=print) -> int:
    """Writes the files; returns how many were replaced."""
    from openpyxl import Workbook

    from backend.app.auth import ensure_dir

    ensure_dir(out_dir)
    ranked = [r for r in leaderboard if r.get("rank")]
    board_rows = [[r.get(c) for c in LEADERBOARD_COLUMNS] for r in ranked]
    written = int(_write_csv(out_dir / "state_leaderboard.csv", LEADERBOARD_COLUMNS, board_rows, log))

    book = Workbook(write_only=True)   # streamed: one row at a time, not a sheet model in memory
    sheet = book.create_sheet("Leaderboard")
    sheet.append(LEADERBOARD_COLUMNS)
    for row in board_rows:
        sheet.append(row)
    used = {"leaderboard"}
    for row in ranked:
        rows = top_rows(db, row["state"], top_n, row.get("variants"))
        written += _write_csv(out_dir / f"top_{top_n}_{file_label(row['state'])}.csv", TOP_COLUMNS, rows, log)
        sheet = book.create_sheet(sheet_label(row["state"], used))
        sheet.append(TOP_COLUMNS)
        for values in rows:
            sheet.append(["" if v is None else v for v in values])
    xlsx = out_dir / "India_top_leads_by_state.xlsx"
    tmp = xlsx.with_name("India_top_leads_by_state.tmp.xlsx")
    book.save(tmp)
    written += _replace(tmp, xlsx, log)
    return written
