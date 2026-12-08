"""
Business details (about, services, people, year established, timings, phones, emails, address, prices) for hot leads
whose old website was found in the Wayback Machine (hot_leads_fetch.py: site_check = 'snapshot').

How   1. The archived page (raw, `id_`) is saved next to the lead as old_site.html (polite: one request at a time,
         ARCHIVE_GAP seconds apart).
      2. ScrapeGraphAI with the shared local Ollama model reads it (C:\\tools\\bin\\sgai.py, its own venv).
      3. Every value is checked against the page text; a value the page does not contain is dropped and listed under
         details.dropped. ScrapeGraphAI can invent fields (browser-scraping rule 8): only checked values are kept.
Where <out>\\<overture_id>\\lead.json gets "details"; <out>\\hot_leads_details.csv lists every lead that has them.
Resume a lead whose lead.json already has "details" is skipped; the same command continues.
Usage .venv\\Scripts\\python.exe -X utf8 scripts\\hot_leads_details.py --limit 50
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.engines.enrichment.site_visit import USER_AGENT  # noqa: E402

OUT = Path("E:/SiteBlitz-World-Business-Data/india/hot_leads")
SGAI_PYTHON = Path("C:/tools/scraping-venv/Scripts/python.exe")
SGAI_SCRIPT = Path("C:/tools/bin/sgai.py")
ARCHIVE_GAP = 1.5
SGAI_TIMEOUT = 600
MAX_PAGE_BYTES = 2_000_000
PROMPT = ("From this business website extract JSON with these keys: about (at most 2 sentences, in the page's own "
          "words), services (list), people (list of names with their role), year_established, timings, "
          "phone_numbers (list), emails (list), address, fees_or_prices (list). Use null when the page does not say "
          "it. Do not guess and do not add anything the page does not say.")
FIELDS = ("about", "services", "people", "year_established", "timings", "phone_numbers", "emails", "address",
          "fees_or_prices")
TAG = re.compile(r"<[^>]+>")
DROP_BLOCKS = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.I | re.S)


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


def page_text(html: str) -> str:
    import html as htmllib

    return htmllib.unescape(TAG.sub(" ", DROP_BLOCKS.sub(" ", html)))


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def grounded(value, text_norm: str, digits: str, words: set) -> bool:
    """True when the page itself contains the value (so the model did not make it up)."""
    s = str(value).strip()
    if not s:
        return False
    only_digits = re.sub(r"\D", "", s)
    if len(only_digits) >= 8 and len(only_digits) >= len(re.sub(r"[\s+()-]", "", s)) - 1:   # a phone number
        return only_digits[-10:] in digits
    if norm(s) and norm(s) in text_norm:
        return True
    # A sentence or a "name - role" item: most of its words must be on the page.
    toks = [w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2]
    return bool(toks) and sum(w in words for w in toks) / len(toks) >= 0.85 and len(toks) >= 3


def check(raw: dict, html: str) -> tuple[dict, list]:
    text = page_text(html)
    text_norm, digits = norm(text), re.sub(r"\D", "", text)
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    kept, dropped = {}, []
    for key in FIELDS:
        value = raw.get(key)
        if value in (None, "", [], {}):
            continue
        items = value if isinstance(value, list) else [value]
        good = []
        for item in items:
            if isinstance(item, dict):   # {"name": .., "role": ..}
                name = str(item.get("name") or "").strip()
                if name and grounded(name, text_norm, digits, words):
                    role = str(item.get("role") or "").strip()
                    good.append(f"{name} ({role})" if role and grounded(role, text_norm, digits, words) else name)
                else:
                    dropped.append(f"{key}: {json.dumps(item, ensure_ascii=False)[:120]}")
            elif grounded(item, text_norm, digits, words):
                good.append(str(item).strip())
            else:
                dropped.append(f"{key}: {str(item)[:120]}")
        if good:
            kept[key] = good if isinstance(value, list) else good[0]
    return kept, dropped


def run_sgai(html_file: Path) -> dict:
    # -X utf8: sgai.py prints the JSON to a pipe, which is cp1252 on Windows; a "₹" in a price crashed it.
    # (-I ignores PYTHONUTF8 / PYTHONIOENCODING, so it has to be the -X flag.)
    r = subprocess.run([str(SGAI_PYTHON), "-I", "-X", "utf8", str(SGAI_SCRIPT), PROMPT, str(html_file)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SGAI_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or ["sgai failed"])
    out = json.loads(r.stdout[r.stdout.index("{"):])
    if isinstance(out.get("content"), str):   # some answers come wrapped as {"content": "<json>"}
        try:
            out = json.loads(out["content"])
        except ValueError:
            out = {}
    elif isinstance(out.get("content"), dict):
        out = out["content"]
    return out if isinstance(out, dict) else {}


def read_retry(page: Path) -> str:
    """E: (the crawler's busy disk) sometimes refuses a read of a fresh file with Errno 22: wait, then once more."""
    try:
        return page.read_text(encoding="utf-8", errors="replace")
    except OSError:
        time.sleep(2)
        return page.read_text(encoding="utf-8", errors="replace")


def flag_antivirus(lead: dict, path: Path, page: Path, snap: str) -> str:
    try:
        page.unlink()
    except OSError:
        pass
    lead["details"] = {"skipped": "Windows Defender flagged the archived page as malicious (the old site was probably "
                                  "hacked); not read", "source": snap,
                       "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.write_text(json.dumps(lead, ensure_ascii=False, indent=2), encoding="utf-8")
    return "antivirus_flagged"


def raw_url(snapshot: str) -> str:
    """https://web.archive.org/web/<ts>/<url> -> the unmodified page (id_), without the archive's toolbar."""
    return re.sub(r"/web/(\d+)/", r"/web/\1id_/", snapshot, count=1)


def one(client: httpx.Client, folder: Path, last: list) -> str:
    path = folder / "lead.json"
    lead = json.loads(path.read_text(encoding="utf-8"))
    if "details" in lead:
        return "had"
    snap = (lead.get("archive_snapshot") or {}).get("url")
    if not snap:
        return "no_snapshot"
    page = folder / "old_site.html"
    if not page.is_file():
        wait = last[0] + ARCHIVE_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            r = client.get(raw_url(snap))
        finally:
            last[0] = time.monotonic()
        if r.status_code == 429:
            raise RuntimeError("archive.org answered 429 (rate limit)")   # rule 7: stop, never push on
        if r.status_code in (502, 503, 504):
            time.sleep(30)   # archive.org overloaded: give it room; the lead is tried again next pass
        if r.status_code != 200 or len(r.content) > MAX_PAGE_BYTES:
            return f"http_{r.status_code}"
        page.write_bytes(r.content)
    # Windows Defender blocks a read of an archived page it finds malicious (a hacked old site): Errno 22. Never work
    # around it: the lead is marked, the file removed (it must not go into a zip), the pass goes on.
    try:
        html = read_retry(page)
        raw = run_sgai(page)
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and "Errno 22" not in str(exc):
            raise
        return flag_antivirus(lead, path, page, snap)
    kept, dropped = check(raw, html)
    lead["details"] = {**kept, "dropped": dropped, "source": snap, "page_file": page.name,
                       "extracted_by": "ScrapeGraphAI + local Qwen; every value checked against the page text",
                       "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.write_text(json.dumps(lead, ensure_ascii=False, indent=2), encoding="utf-8")
    return "found" if kept else "empty"


CSV_COLUMNS = ["hot_rank", "tier", "name", "category", "city", "state", "mobile", *FIELDS, "source", "folder"]


def export(folders: list[Path], out: Path) -> int:
    rows = []
    for folder in folders:
        try:
            lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        d = lead.get("details") or {}
        if not any(d.get(k) for k in FIELDS):
            continue
        row = {k: lead.get(k) for k in ("hot_rank", "tier", "name", "category", "city", "state", "mobile")}
        row.update({k: "; ".join(d[k]) if isinstance(d.get(k), list) else d.get(k) for k in FIELDS})
        row.update(source=d.get("source"), folder=str(folder))
        rows.append(row)
    rows.sort(key=lambda r: r["hot_rank"] or 0)
    with open(out / "hot_leads_details.csv", "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--export-only", action="store_true")
    args = parser.parse_args(argv)
    if args.db:
        path = args.db
    else:
        from scripts.load_india_places import default_db

        path = Path(os.environ.get("PLACES_DB") or default_db())
    # Read only: the list of leads with an archived site and their folders (lead.json files are on the busy E: disk).
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=300)
    folders = [Path(r[0]) for r in db.execute(
        "SELECT m.folder FROM hot_lead_media m JOIN hot_lead h ON h.id = m.id WHERE m.site_check = 'snapshot' "
        "ORDER BY h.hot_rank")]
    db.close()
    if not args.export_only:
        counts: dict[str, int] = {}
        done, last = 0, [0.0]
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as client:
            for folder in folders:
                if done >= args.limit:
                    break
                try:
                    result = one(client, folder, last)
                # OSError: E: (the crawler's busy disk) once refused to read a file just written (Errno 22).
                except (subprocess.TimeoutExpired, httpx.HTTPError, ValueError, OSError) as exc:
                    result = "error"
                    log(f"{folder.name}: {exc!r}"[:200])
                except RuntimeError as exc:   # the model server is down: stop, nothing is marked
                    log(f"stopped: {exc}")
                    break
                counts[result] = counts.get(result, 0) + 1
                if result != "had":
                    done += 1
                    if done % 10 == 0:
                        log(f"{done} checked: {counts}")
        log(f"run done: {counts}")
    log(f"hot_leads_details.csv: {export(folders, args.out)} leads with details")
    return 0


if __name__ == "__main__":
    sys.exit(main())
