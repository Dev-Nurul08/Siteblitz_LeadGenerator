"""build_index_export: shares with exact denominators, the 300+ rule, no names or phone numbers."""

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import build_index_export as bx  # noqa: E402


def make(tmp_path):
    c = sqlite3.connect(tmp_path / "p.db")
    c.executescript("""
      CREATE TABLE place_state_canonical (state TEXT PRIMARY KEY, canonical TEXT);
      CREATE TABLE places (id INTEGER PRIMARY KEY, name TEXT, mobile TEXT, state TEXT, city TEXT, category TEXT, website TEXT,
        online_presence TEXT, site_status TEXT, site_https TEXT, site_mobile_friendly_hint TEXT, needs_website_reason TEXT,
        site_visited_at TEXT);
    """)
    c.execute("INSERT INTO place_state_canonical VALUES ('Gujarat','Gujarat'), ('Guj','Gujarat'), ('Surat', NULL)")
    rows = []
    def add(n, state, city, cat, website, online, status, https, mf, reason, vis):
        for _ in range(n):
            rows.append((f"Secret Name {len(rows)}", "+919876543210", state, city, cat, website, online, status, https, mf, reason, vis))
    add(100, "Gujarat", "Surat", "salon", "", "social only, no website", None, None, None, "no_website", None)
    add(60, "Gujarat", "Surat", "salon", "http://a.in", "has website", "live", "yes", "yes", None, "2026-12-03T10:00:00+00:00")
    add(20, "Guj", "SURAT", "salon", "http://b.in", "has website", "dead", None, None, "domain_not_resolving", "2026-12-04T10:00:00+00:00")
    add(10, "Gujarat", "Surat", "salon", "http://c.in", "has website", "live", "no", "no", None, "2026-12-04T11:00:00+00:00")
    add(10, "Gujarat", "Surat", "salon", "http://fb.com/x", "has website", "redirects_to_social", None, None, "site_redirects_to_social", "2026-12-04T12:00:00+00:00")
    add(5, "Gujarat", "Surat", "salon", "http://d.in", "has website", "domain_cap", None, None, None, None)
    add(7, "Surat", "Somewhere", "bakery", "", "social only, no website", None, None, None, "no_website", None)   # a city typed as state
    c.executemany("INSERT INTO places (name, mobile, state, city, category, website, online_presence, site_status, site_https, "
                  "site_mobile_friendly_hint, needs_website_reason, site_visited_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    c.commit()
    return c


def test_figures_have_exact_numerators_denominators_and_dates(tmp_path):
    data = bx.collect(make(tmp_path), min_businesses=200, log=lambda m: None)
    files = bx.render(data, "2026-12-12T00:00:00Z")
    g = files["states.json"]["items"][0]
    assert g["state"] == "Gujarat" and g["businessesListed"] == 205            # 'Guj' spelling merged; 'Surat' is not a state
    assert g["noWebsiteListed"] == {"n": 100, "d": 205, "pct": 48.8, "asOf": "2026-10-21 (Overture release)"}
    assert g["socialPageOnly"]["n"] == 100
    assert g["checkedSitesDead"] == {"n": 20, "d": 100, "pct": 20.0, "asOf": "2026-12-03 to 2026-12-04"}   # 100 = 60+20+10+10 visited
    assert g["https"]["n"] == 60 and g["https"]["d"] == 70
    assert g["mobileFriendlyHint"]["n"] == 60 and g["mobileFriendlyHint"]["d"] == 70
    assert g["websiteIsSocialPage"] == {"n": 10, "d": 105, "pct": 9.5, "asOf": "2026-12-03 to 2026-12-04"}
    assert files["states.json"]["businessesWithoutAStateName"] == 7


def test_cities_and_trades_need_the_minimum_and_files_hold_no_personal_data(tmp_path):
    data = bx.collect(make(tmp_path), min_businesses=200, log=lambda m: None)
    files = bx.render(data, "2026-12-12T00:00:00Z")
    assert [c["city"] for c in files["cities.json"]["items"]] == ["Surat"]                 # one city, case-folded; Somewhere has 7
    assert files["cities.json"]["items"][0]["state"] == "Gujarat"
    assert [t["trade"] for t in files["trades.json"]["items"]] == ["Salon"]                # bakery has 7
    blob = json.dumps(files)
    assert "Secret Name" not in blob and "9876543210" not in blob
    other = tmp_path / "second"
    other.mkdir()
    big = bx.render(bx.collect(make(other), min_businesses=1, log=lambda m: None), "x")
    assert len(big["trades.json"]["items"]) == 2


def test_empty_denominator_gives_null_not_zero_percent():
    assert bx.figure(0, 0, "d")["pct"] is None
