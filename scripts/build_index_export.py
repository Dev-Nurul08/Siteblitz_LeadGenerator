r"""
Build data/index-export/*.json for the "India Website Index": per state, per city (300+ businesses) and per trade
(300+ businesses), as shares of the Overture list in the India places database. Aggregates only: no business names,
no phone numbers, no e-mails. METHOD.md next to the files says what the figures can and cannot say.

    .venv\Scripts\python.exe scripts\build_index_export.py                 (reads the places database read-only)
    .venv\Scripts\python.exe scripts\build_index_export.py --out data\index-export --min-businesses 300

One pass over the places table (about 2.6 M rows). Every figure carries its numerator `n`, its denominator `d`, the
share `pct` (one decimal) and the date it is true for: the Overture release date for list figures, the first and last
day the websites were visited for check figures.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.leads_service import clean  # noqa: E402
from backend.leads_service.app import places_db_path  # noqa: E402

RELEASE_DATE = "2026-10-21"       # Overture Maps Places release 2026-10-21.0 (every row's `source`)
LICENCE = "Overture Maps Foundation, CDLA-Permissive-2.0"
CHECKED = {"live", "dead", "parked", "redirect", "protected", "robots_blocked", "blocked_private_address",
           "redirects_to_listing", "redirects_to_social", "error"}   # a website was visited (not: none listed, not: domain_cap)
NO_CITY = {"", "(city not given)", "(not given)"}

# index of each counter in a group's list
LISTED, NO_SITE, SOCIAL_ONLY, CHECKED_N, DEAD, SITE_IS_SOCIAL, HTTPS_KNOWN, HTTPS_YES, MF_KNOWN, MF_YES, WEB_LISTED = range(11)
N_COUNTERS = 11


def new_group() -> list:
    return [0] * N_COUNTERS + ["", ""]    # + first / last visit day


def add(group: list, website_blank: bool, online: str, status: str, https: str, mf: str, reason: str, vday: str) -> None:
    group[LISTED] += 1
    if website_blank:
        group[NO_SITE] += 1
    else:
        group[WEB_LISTED] += 1
    if online == "social only, no website":
        group[SOCIAL_ONLY] += 1
    if status in CHECKED:
        group[CHECKED_N] += 1
        if status == "dead":
            group[DEAD] += 1
        if vday:
            if not group[N_COUNTERS] or vday < group[N_COUNTERS]:
                group[N_COUNTERS] = vday
            if vday > group[N_COUNTERS + 1]:
                group[N_COUNTERS + 1] = vday
    if reason in ("social_only", "site_redirects_to_social"):
        group[SITE_IS_SOCIAL] += 1
    if https in ("yes", "no"):
        group[HTTPS_KNOWN] += 1
        group[HTTPS_YES] += https == "yes"
    if mf in ("yes", "no"):
        group[MF_KNOWN] += 1
        group[MF_YES] += mf == "yes"


def figure(n: int, d: int, as_of: str) -> dict:
    return {"n": n, "d": d, "pct": round(100.0 * n / d, 1) if d else None, "asOf": as_of}


def summarise(key: dict, g: list) -> dict:
    listed_as_of = RELEASE_DATE + " (Overture release)"
    first, last = g[N_COUNTERS], g[N_COUNTERS + 1]
    check_as_of = (first if first == last else f"{first} to {last}") if first else None
    out = dict(key)
    out["businessesListed"] = g[LISTED]
    out["noWebsiteListed"] = figure(g[NO_SITE], g[LISTED], listed_as_of)
    out["socialPageOnly"] = figure(g[SOCIAL_ONLY], g[LISTED], listed_as_of)
    out["websiteIsSocialPage"] = figure(g[SITE_IS_SOCIAL], g[WEB_LISTED], check_as_of or listed_as_of)
    out["checkedSitesDead"] = figure(g[DEAD], g[CHECKED_N], check_as_of)
    out["https"] = figure(g[HTTPS_YES], g[HTTPS_KNOWN], check_as_of)
    out["mobileFriendlyHint"] = figure(g[MF_YES], g[MF_KNOWN], check_as_of)
    return out


def collect(conn: sqlite3.Connection, min_businesses: int, log=print) -> dict:
    """The three lists plus totals. `conn` is a read-only connection to the places database."""
    canon = {r[0]: r[1] for r in conn.execute("SELECT state, canonical FROM place_state_canonical")}
    states: dict[str, list] = {}
    cities: dict[tuple, list] = {}
    trades: dict[str, list] = {}
    total = new_group()
    unassigned = 0
    t0, n = time.time(), 0
    cur = conn.execute(
        "SELECT state, city, category, (website IS NULL OR trim(website) = ''), online_presence, site_status, site_https, "
        "site_mobile_friendly_hint, needs_website_reason, substr(site_visited_at, 1, 10) FROM places")
    for state, city, category, blank, online, status, https, mf, reason, vday in cur:
        n += 1
        args = (bool(blank), online or "", status or "", https or "", mf or "", reason or "", vday or "")
        add(total, *args)
        official = canon.get(state)
        if official:
            add(states.setdefault(official, new_group()), *args)
            c = (city or "").strip()
            if c.lower() not in NO_CITY:
                add(cities.setdefault((official, c.lower()), new_group()), *args)
        else:
            unassigned += 1
        if category:
            add(trades.setdefault(category, new_group()), *args)
        if n % 500_000 == 0:
            log(f"  {n:,} rows, {time.time() - t0:.0f} s")
    return {"states": states, "cities": cities, "trades": trades, "total": total, "unassigned": unassigned, "rows": n,
            "min": min_businesses}


def render(data: dict, generated_at: str) -> dict[str, dict]:
    minb = data["min"]
    meta = {"generatedAt": generated_at, "source": "Overture Maps Places " + RELEASE_DATE + ".0", "licence": LICENCE,
            "scope": "businesses with an Indian mobile number in the Overture export (not all of India's businesses)",
            "method": "METHOD.md", "containsNames": False, "containsPhoneNumbers": False}
    # a city's display name: the most common spelling is not stored, so the first-seen form is not used: title-cased key
    states = sorted((summarise({"state": k}, g) for k, g in data["states"].items()), key=lambda d: -d["businessesListed"])
    city_items = []
    for (state, ckey), g in data["cities"].items():
        if g[LISTED] >= minb:
            city_items.append(summarise({"state": state, "city": clean.proper_case_name(ckey)}, g))
    city_items.sort(key=lambda d: -d["businessesListed"])
    trade_items = []
    for cat, g in data["trades"].items():
        if g[LISTED] >= minb:
            trade_items.append(summarise({"trade": clean.plain_category(cat), "categoryId": cat}, g))
    trade_items.sort(key=lambda d: -d["businessesListed"])
    return {
        "states.json": {**meta, "kind": "state", "minBusinesses": 1, "count": len(states), "items": states,
                        "businessesWithoutAStateName": data["unassigned"]},
        "cities.json": {**meta, "kind": "city", "minBusinesses": minb, "count": len(city_items), "items": city_items},
        "trades.json": {**meta, "kind": "trade", "minBusinesses": minb, "count": len(trade_items), "items": trade_items},
        "india.json": {**meta, "kind": "india", "item": summarise({"country": "India"}, data["total"])},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "index-export")
    ap.add_argument("--min-businesses", type=int, default=300)
    ap.add_argument("--places-db", type=Path, default=None)
    a = ap.parse_args(argv)
    db = a.places_db or places_db_path()
    conn = sqlite3.connect("file:" + db.resolve().as_posix() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = 1")
    conn.execute("PRAGMA cache_size = -65536")
    print(f"reading {db} ...")
    data = collect(conn, a.min_businesses)
    conn.close()
    files = render(data, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    a.out.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (a.out / name).write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {a.out / name} ({len(json.dumps(body)) / 1024:.0f} KB)")
    print(f"rows read: {data['rows']:,}; states {len(files['states.json']['items'])}, cities {files['cities.json']['count']}, "
          f"trades {files['trades.json']['count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
