"""A small India places database with the same tables and indexes the leads service reads (no real data)."""

import sqlite3
from pathlib import Path

import pytest

PLACES_COLUMNS = (
    "id INTEGER PRIMARY KEY, overture_id TEXT NOT NULL UNIQUE, mobile TEXT, other_mobiles TEXT, landlines TEXT, name TEXT, "
    "category TEXT, address TEXT, city TEXT, state TEXT, pincode TEXT, lat REAL, lon REAL, website TEXT, facebook TEXT, "
    "instagram TEXT, linkedin TEXT, youtube TEXT, twitter TEXT, whatsapp TEXT, emails TEXT, online_presence TEXT, "
    "confidence REAL, source TEXT, needs_website TEXT NOT NULL, site_status TEXT, site_https TEXT, "
    "site_mobile_friendly_hint TEXT, found_emails TEXT, found_phones TEXT, found_whatsapp TEXT, found_facebook TEXT, "
    "found_instagram TEXT, found_linkedin TEXT, found_youtube TEXT, found_twitter TEXT, site_visited_at TEXT, "
    "needs_website_reason TEXT, found_extra_phones TEXT, has_email INTEGER NOT NULL DEFAULT 0, "
    "has_whatsapp INTEGER NOT NULL DEFAULT 0, score INTEGER"
)
SOURCE = "Overture Maps Places 2026-10-21.0"


def build_db(path: Path, n_hot: int = 60) -> Path:
    c = sqlite3.connect(path)
    c.executescript(f"""
        CREATE TABLE places ({PLACES_COLUMNS});
        CREATE TABLE hot_lead (id INTEGER PRIMARY KEY, tier INTEGER NOT NULL, hot_score INTEGER NOT NULL, signal TEXT NOT NULL,
            hot_reasons TEXT, state_canonical TEXT, hot_rank INTEGER NOT NULL);
        CREATE TABLE place_rank (id INTEGER PRIMARY KEY, state_rank INTEGER NOT NULL, india_rank INTEGER NOT NULL);
        CREATE TABLE place_state_canonical (state TEXT PRIMARY KEY, canonical TEXT);
        CREATE TABLE load_meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE VIRTUAL TABLE places_fts USING fts5(name, content='places', content_rowid='id', tokenize='trigram');
        CREATE INDEX ix_hot_lead_rank ON hot_lead(hot_rank);
        CREATE INDEX ix_hot_lead_state ON hot_lead(state_canonical, tier, hot_rank);
        CREATE INDEX ix_places_state ON places(state, id);
    """)
    states = [("Gujarat", "Gujarat"), ("Maharashtra", "Maharashtra"), ("Jammu and Kashmir", "Jammu and Kashmir"),
              ("Jammu & Kashmir", "Jammu and Kashmir"), ("Jammu and Kashmir (State)", "Jammu and Kashmir"),
              ("(state not given)", None), ("Surat", None)]
    c.executemany("INSERT INTO place_state_canonical VALUES (?,?)", states)
    names = ["SHREE GANESH STORE", "Smile Dental Clinic", "pavan_realestate", "Hotel  Sea View", "Navsari Salon & Spa",
             "Dr Mehta Dental Care", "Om Sai Traders", "Kashmir Handicrafts", "Sharma Sweets", "Patel Coaching Classes"]
    cats = ["dental_clinic", "dental_clinic", "real_estate_agent", "hotel", "beauty_salon", "dental_clinic", "shopping",
            "shopping", "bakery", "school"]
    cities = ["Surat", "Navsari", "Surat", "Goa", "Navsari", "Pune", "Surat", "Srinagar", "Pune", "Navsari"]
    state_of = ["Gujarat", "Gujarat", "Gujarat", "Maharashtra", "Gujarat", "Maharashtra", "Gujarat", "Jammu & Kashmir",
                "Maharashtra", "Gujarat"]
    rows = []
    for i in range(1, 201):
        k = (i - 1) % 10
        spell = state_of[k]
        if i % 17 == 0 and spell == "Jammu & Kashmir":
            spell = "Jammu and Kashmir (State)"
        third = k % 3
        rows.append({
            "id": i, "overture_id": f"oid-{i:05d}", "mobile": "+91" + str(6000000000 + i * 7919), "other_mobiles": "",
            "landlines": "", "name": f"{names[k]} {i}", "category": cats[k], "address": f"{i} Main Road", "city": cities[k],
            "state": spell, "pincode": "395007" if k % 2 == 0 else "", "lat": 21.17 + k / 100, "lon": 72.83,
            "website": "" if third == 0 else f"http://site{i}.example/", "facebook": "https://www.facebook.com/1077" + str(i),
            "instagram": "", "linkedin": "", "youtube": "", "twitter": "", "whatsapp": "",
            "emails": f"info{i}@shop{k}.in" if k % 2 == 0 else "",
            "online_presence": "social only, no website" if third == 0 else "has website", "confidence": 0.9,
            "source": SOURCE, "needs_website": "yes" if third == 0 else ("no" if third == 1 else "unknown"),
            "site_status": None if third == 0 else ("dead" if third == 1 else "live"),
            "site_https": "yes" if third == 2 else None, "site_mobile_friendly_hint": "yes" if third == 2 else None,
            "site_visited_at": "2026-12-03T20:25:48+00:00" if third else None,
            "needs_website_reason": "no_website" if third == 0 else None,
            "has_email": 1 if k % 2 == 0 else 0, "has_whatsapp": 0, "score": 80 - k})
    cols = list(rows[0])
    c.executemany(f"INSERT INTO places ({','.join(cols)}) VALUES ({','.join(':' + x for x in cols)})", rows)
    c.execute("INSERT INTO places_fts(places_fts) VALUES ('rebuild')")
    hot = []
    for rank, pid in enumerate(range(1, n_hot + 1), start=1):
        st = state_of[(pid - 1) % 10]
        st = "Jammu and Kashmir" if st == "Jammu & Kashmir" else st
        hot.append((pid, 1 if rank <= n_hot // 2 else 2, 90 - rank // 2, "no_website" if pid % 3 == 1 else "domain_not_resolving",
                    "no website, good category for a website, map confidence 90%, email", st, rank))
    c.executemany("INSERT INTO hot_lead VALUES (?,?,?,?,?,?,?)", hot)
    c.executemany("INSERT INTO place_rank VALUES (?,?,?)", [(i, 1, i) for i in range(1, 201)])
    c.executemany("INSERT INTO load_meta VALUES (?,?)", [
        ("summary", '{"rows": 200, "has_email": 100, "has_whatsapp": 0, "needs_website": {"yes": 70, "no": 70, "unknown": 60}, '
                    '"loaded_at": "2026-12-06T21:49:46+00:00"}'),
        ("facets_unfiltered", '{"states": [], "categories": [{"value": "dental_clinic", "count": 60}, {"value": "", "count": 4}]}'),
        ("hot_counts", '{"tiers": {"1": 30, "2": 30}, "signals": {"no_website": 20, "domain_not_resolving": 40}}'),
        ("hot_built_at", "2026-12-06T17:00:06+00:00"), ("ranked_at", "2026-12-04T17:01:45+00:00"),
        ("state_leaderboard", '[{"state": "Gujarat", "places": 100, "pct_needs_website": 40.0}]')])
    c.commit()
    c.close()
    return path


@pytest.fixture
def places_db(tmp_path) -> Path:
    return build_db(tmp_path / "india_places.db")
