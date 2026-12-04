"""Lead score, ranks, leaderboard and ranked files for the India places (backend/app/places_ranking.py,
scripts/load_india_places.py, scripts/places_ranked_files.py) and the API that reads them. No network, no real data."""

import csv
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.app import places_ranking as ranking
from scripts import load_india_places as loader

COLUMNS = ["overture_id", "name", "category", "state", "city", "mobile", "other_mobiles", "landlines", "emails",
           "whatsapp", "facebook", "instagram", "found_instagram", "found_extra_phones", "confidence", "website_checked",
           "site_domain", "needs_website", "needs_website_reason", "site_status", "site_https",
           "site_mobile_friendly_hint", "site_copyright_year", "has_email", "has_whatsapp"]


def row(oid, **values):
    base = {"overture_id": oid, "name": oid, "category": "", "state": "Gujarat", "city": "Surat",
            "mobile": "+919800000001", "confidence": 1.0, "needs_website": "yes", "needs_website_reason": "no_website",
            "has_email": 0, "has_whatsapp": 0}
    base.update(values)
    return base


ROWS = [
    # 45 no website + 8 mobile + 7 WhatsApp + 6 email + 15 premium + 8 confidence + 7 (two socials) = 96
    row("hot", category="dental_clinic", emails="a@b.in", whatsapp="+919811111111", has_email=1, has_whatsapp=1,
        facebook="https://facebook.com/x", found_instagram="https://instagram.com/x"),
    # weak live site: 10 no https + 10 no viewport + 8 copyright 2019, 8 mobile, 11 mid (retail), round(0.9 x 8) = 7
    row("weak", category="retail", confidence=0.9, needs_website="no", needs_website_reason=None, site_status="live",
        website_checked="https://weak.in", site_domain="weak.in", site_https="no", site_mobile_friendly_hint="no",
        site_copyright_year="2019"),
    # modern live site in the Tranco list: 0 - 15 + 8 + 7 (other) + 8 = 8
    row("popular", needs_website="no", needs_website_reason=None, site_status="live", website_checked="https://pop.in",
        site_domain="pop.in", site_https="yes", site_mobile_friendly_hint="yes", site_copyright_year="2026"),
    # 35 site down + 8 + 7 + 8 + 4 extra phone (landline) = 62
    row("down", needs_website="no", needs_website_reason=None, site_status="dead", website_checked="https://down.in",
        site_domain="down.in", landlines="+912612345678"),
    row("pending", needs_website="unknown", needs_website_reason=None, site_status="pending",   # 12 + 8 + 7 + 8 = 35
        website_checked="https://p.in", site_domain="p.in"),
    row("chain", needs_website="unknown", needs_website_reason=None, site_status="domain_cap",  # 5 + 8 + 7 + 8 = 28
        website_checked="https://chain.in/1", site_domain="chain.in", state="Bihar"),
    row("listing", needs_website_reason="listing_only", state="Bihar", confidence=0.5),          # 38 + 8 + 7 + 4 = 57
]


@pytest.fixture
def db(tmp_path):
    con = loader.connect(tmp_path / "places.db")
    con.executemany(f"INSERT INTO places ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                    [[r.get(c) for c in COLUMNS] for r in ROWS])
    con.commit()
    yield con
    con.close()


def scores(con):
    return {oid: (score, reasons) for oid, score, reasons in
            con.execute("SELECT overture_id, score, score_reasons FROM places")}


def test_score_parts_and_reasons(db):
    ranking.build_category_values(db)
    ranking.load_web_ranks(db, [("pop.in", 4321), ("google.com", 1)])
    ranking.rescore_all(db, chunk=3)   # several id ranges
    db.commit()
    got = scores(db)
    assert got["hot"] == (96, "no website, WhatsApp, email, high-value category, 2 social pages")
    assert got["weak"] == (54, "no https, no mobile layout, copyright 2019, mid-value category")
    assert got["popular"] == (8, "popular site (Tranco #4321)")
    assert got["down"] == (62, "website down, extra phone")
    assert got["pending"][0] == 35 and got["pending"][1] == "website not checked yet"
    assert got["chain"] == (28, "chain site, not checked")
    assert got["listing"] == (57, "directory listing only")
    assert db.execute("SELECT web_rank FROM places WHERE overture_id = 'popular'").fetchone()[0] == 4321
    assert db.execute("SELECT COUNT(*) FROM places WHERE web_rank IS NOT NULL").fetchone()[0] == 1


def test_score_is_clamped_and_rescore_ids_touches_only_those(db):
    ranking.build_category_values(db)
    ranking.load_web_ranks(db, [("pop.in", 10)])
    db.execute("UPDATE places SET mobile = '', confidence = 0 WHERE overture_id = 'popular'")   # 0 - 15 + 0 + 7 + 0
    ids = [r[0] for r in db.execute("SELECT id FROM places WHERE overture_id IN ('popular', 'hot')")]
    ranking.rescore_ids(db, ids)
    db.commit()
    got = scores(db)
    assert got["popular"][0] == 0 and got["hot"][0] == 96
    assert got["weak"] == (None, None)   # not in the list: untouched


def test_category_tier_uses_the_opportunity_scorer_words():
    assert ranking.category_tier("dental_clinic") == "premium"
    assert ranking.category_tier("real_estate_service") == "premium"
    assert ranking.category_tier("beauty_salon") == "mid"
    assert ranking.category_tier("hindu_place_of_worship") == "other"
    assert ranking.category_tier(None) == "other"


def test_ranks_and_leaderboard(db, monkeypatch):
    monkeypatch.setattr(ranking, "LEADERBOARD_MIN_PLACES", 1)
    ranking.build_category_values(db)
    ranking.rescore_all(db)
    for statement in ranking.RANK_INDEXES:
        db.execute(statement)
    assert ranking.rebuild_ranks(db) == len(ROWS)
    ranks = {oid: (s, i) for oid, s, i in db.execute(
        "SELECT p.overture_id, r.state_rank, r.india_rank FROM places p JOIN place_rank r ON r.id = p.id")}
    assert ranks["hot"] == (1, 1) and ranks["down"] == (2, 2)          # Gujarat: hot 96, down 62, weak 54, ...
    assert ranks["listing"] == (1, 3) and ranks["chain"] == (2, 6)    # Bihar: listing 57, chain 28
    assert ranking.rebuild_ranks(db) == len(ROWS)                      # a second rebuild swaps cleanly
    board = ranking.build_leaderboard(db)
    assert [(b["state"], b["rank"], b["hot_leads"]) for b in board] == [("Gujarat", 1, 1), ("Bihar", 2, 0)]
    gujarat = board[0]
    assert gujarat["places"] == 5 and gujarat["pct_needs_website"] == 20.0 and gujarat["pct_whatsapp"] == 20.0
    # no Tranco list in this test: "popular" is a modern site, 0 + 8 + 7 + 8 = 23
    assert gujarat["avg_score"] == round((96 + 54 + 23 + 62 + 35) / 5, 1) and gujarat["top_score"] == 96


def test_canonical_state_merges_spellings():
    c = ranking.canonical_state
    for raw in ("Jammu and Kashmir", "Jammu and Kashmir (State)", "Jammu Kashmir", "Jammu & Kashmir"):
        assert c(raw) == "Jammu and Kashmir"
    assert c("Orissa") == "Odisha" and c("Pondicherry") == c("Union Territory of Puducherry") == "Puducherry"
    assert c("National Capital Territory of Delhi") == c("New Delhi") == c("Delhi/India") == "Delhi"
    assert c("Daman & Diu") == c("Dadra And Nagar Haveli") == "Dadra and Nagar Haveli and Daman and Diu"
    assert c("Andaman Nicobar Islands") == c("Andaman & Nicobar Islands") == "Andaman and Nicobar Islands"
    assert c("Uttaranchal") == "Uttarakhand" and c("Ladakh") == "Ladakh"
    assert c("Tamil Nadu, India") == c("TAMILNADU") == c("Uttar Pradesh".replace("Uttar", "Tamil").replace("Pradesh", "Nadu")) == "Tamil Nadu"
    assert c("Maharashtra > Pune") == c("Mumbai  Maharashtra") == "Maharashtra" and c("Rajastán") == "Rajasthan"
    for raw in ("Delhi NCR", "Sikar", "India", "Indiana", ranking.NOT_A_STATE, "", None):
        assert c(raw) is None   # not a state: listed, never ranked


def test_state_variants_rank_and_count_as_one_state(db):
    db.execute("UPDATE places SET state = 'Jammu and Kashmir (State)' WHERE overture_id IN ('weak', 'popular')")
    db.execute("UPDATE places SET state = 'Jammu and Kashmir' WHERE overture_id IN ('hot', 'down')")
    db.execute("UPDATE places SET state = 'Sikar' WHERE overture_id = 'pending'")   # a city in the state field
    ranking.build_category_values(db)
    ranking.rescore_all(db)
    ranking.rebuild_ranks(db)
    ranks = {oid: r for oid, r in db.execute(
        "SELECT p.overture_id, r.state_rank FROM places p JOIN place_rank r ON r.id = p.id")}
    assert [ranks[k] for k in ("hot", "down", "weak", "popular")] == [1, 2, 3, 4]   # one ranking across both names
    board = {b["state"]: b for b in ranking.build_leaderboard(db)}
    kashmir = board["Jammu and Kashmir"]
    assert kashmir["places"] == 4 and kashmir["rank"] == 1 and kashmir["hot_leads"] == 1
    assert kashmir["variants"] == ["Jammu and Kashmir", "Jammu and Kashmir (State)"]
    assert "Jammu and Kashmir (State)" not in board
    assert board["Sikar"]["rank"] is None and board["Bihar"]["rank"] == 2
    assert ranking.state_variants(db, "Jammu and Kashmir") == ["Jammu and Kashmir", "Jammu and Kashmir (State)"]
    assert ranking.state_variants(db, "Gujarat") == ["Gujarat"]   # no variants: itself


# --- loader + files + API ----------------------------------------------------------------------------------------

from backend.tests.test_scripts.test_load_india_places import setup  # noqa: E402,F401  (fixture)


def test_loader_scores_ranks_and_writes_files(setup, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ranking, "LEADERBOARD_MIN_PLACES", 1)
    db_path, _, args = setup
    tranco = tmp_path / "tranco.csv"
    tranco.write_text("1,google.com\n2,shop-a.in\n", encoding="utf-8")
    out = tmp_path / "ranked"
    assert loader.main([*args, "--tranco", str(tranco), "--ranked-dir", str(out)]) == 0
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM places WHERE score IS NULL").fetchone()[0] == 0
    assert con.execute("SELECT web_rank FROM places WHERE overture_id = 'id-a'").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM place_rank").fetchone()[0] == 5
    summary = json.loads(con.execute("SELECT value FROM load_meta WHERE key = 'summary'").fetchone()[0])
    assert summary["score_bands"]["hot_score"] == ranking.HOT_SCORE
    con.close()
    names = sorted(p.name for p in out.iterdir())
    assert names == ["India_top_leads_by_state.xlsx", "state_leaderboard.csv", "top_500_Bihar.csv",
                     "top_500_Gujarat.csv"]
    with open(out / "top_500_Gujarat.csv", encoding="utf-8-sig") as handle:
        top = list(csv.DictReader(handle))
    assert [r["state_rank"] for r in top] == ["1", "2", "3"]
    assert [int(r["score"]) for r in top] == sorted((int(r["score"]) for r in top), reverse=True)
    from openpyxl import load_workbook

    book = load_workbook(out / "India_top_leads_by_state.xlsx", read_only=True)
    assert book.sheetnames == ["Leaderboard", "Gujarat", "Bihar"] or book.sheetnames == ["Leaderboard", "Bihar", "Gujarat"]
    book.close()
    # Nothing new: no rank rebuild, no files rewritten.
    stamp = (out / "state_leaderboard.csv").stat().st_mtime_ns
    assert loader.main([*args, "--tranco", str(tranco), "--ranked-dir", str(out), "--enrich-only"]) == 0
    assert (out / "state_leaderboard.csv").stat().st_mtime_ns == stamp


@pytest.fixture
def api(setup, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ranking, "LEADERBOARD_MIN_PLACES", 1)
    db_path, _, args = setup
    loader.main(args)
    from backend.app.api.v1 import places
    from backend.app.main import app

    monkeypatch.setattr(places, "places_db_path", lambda: db_path)
    return TestClient(app)


def test_api_sort_by_score_and_state_rank(api):
    items = api.get("/api/v1/places", params={"sort": "score"}).json()["items"]
    assert [i["score"] for i in items] == sorted((i["score"] for i in items), reverse=True)
    assert [i["india_rank"] for i in items] == [1, 2, 3, 4, 5]
    gujarat = api.get("/api/v1/places", params={"sort": "score", "state": "Gujarat", "page_size": 2}).json()
    assert [i["state_rank"] for i in gujarat["items"]] == [1, 2] and gujarat["total"] == 3
    assert all(i["score_reasons"] for i in gujarat["items"])
    by_rank = api.get("/api/v1/places", params={"sort": "state_rank"}).json()["items"]
    assert [i["state_rank"] for i in by_rank] == [1, 1, 2, 2, 3]
    filtered = api.get("/api/v1/places", params={"sort": "score", "needs_website": "yes", "q": "dead"}).json()
    assert [i["name"] for i in filtered["items"]] == ["Dead B"]          # filters still apply
    assert api.get("/api/v1/places", params={"sort": "name"}).status_code == 422
    first = by_rank[0]
    detail = api.get(f"/api/v1/places/{first['id']}").json()
    assert (detail["state_rank"], detail["india_rank"], detail["score"]) == (1, first["india_rank"], first["score"])


def test_api_leaderboard(api):
    body = api.get("/api/v1/places/leaderboard").json()
    assert body["hot_score"] == ranking.HOT_SCORE and body["ranked_states"] == 2
    assert [s["rank"] for s in body["states"]] == [1, 2]
    assert {s["state"] for s in body["states"]} == {"Gujarat", "Bihar"}
    gujarat = next(s for s in body["states"] if s["state"] == "Gujarat")
    assert gujarat["places"] == 3 and gujarat["needs_website"] == 2
    assert api.get("/api/v1/places/leaderboard", params={"min_places": -1}).status_code == 422


def test_api_leaderboard_before_scoring(monkeypatch, tmp_path):
    from backend.app.api.v1 import places
    from backend.app.main import app

    path = tmp_path / "bare.db"
    loader.connect(path).close()
    monkeypatch.setattr(places, "places_db_path", lambda: path)
    assert TestClient(app).get("/api/v1/places/leaderboard").status_code == 503
