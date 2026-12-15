"""scripts/load_india_places.py and the India places API (backend/app/api/v1/places.py).

Small CSVs with the real India export header and a hand-written visits.jsonl; no network, no real data.
"""

import csv
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from scripts import load_india_places as loader
from scripts.india_enrich import NO_DNS_NOTE

HEADER = ["mobile", "other_mobiles", "landlines", "name", "category", "address", "city", "state", "state_from",
          "pincode", "pincode_from", "lat", "lon", "website", "facebook", "instagram", "linkedin", "tiktok", "youtube",
          "twitter", "whatsapp", "linktree", "emails", "online_presence", "confidence", "source", "overture_id"]


def place(oid, name, website="", city="Surat", state="Gujarat", mobile="+919000000010", **extra):
    row = {h: "" for h in HEADER}
    row.update(mobile=mobile, name=name, category="retail", city=city, state=state, website=website, overture_id=oid,
               lat="21.17", lon="72.83", confidence="0.9", source="Overture Maps Places 2026-10-21.0", **extra)
    return row


ROWS = [
    place("id-a", "Shop A", "https://shop-a.in/"),
    place("id-b", "Dead B", "https://dead-b.in", city="Navsari"),
    place("id-c", "Social C", facebook="https://www.facebook.com/c", emails="c@gmail.com", city="Navsari"),
    place("id-d", "Pending D", "https://pending-d.in", state="Bihar", city="Patna", whatsapp="+919000000026"),
    place("id-e", "Listing E", "https://www.tradeindia.com/e-shop", state="Bihar", city="Patna"),
    place("id-a", "Shop A again", "https://shop-a.in/"),   # same overture_id: one row
]


def visit(url, outcome="ok", note=None, **found):
    return {"listed_url": url, "outcome": outcome, "note": note, "final_url": url, "http_status": 200,
            "has_https": True, "has_viewport": False, "tech": ["wordpress"], "generator": None, "copyright_year": 2019,
            "modified_hint": None, "visited_at": "2026-12-03T16:08:36+00:00", "requests": 2,
            "emails": found.get("emails", []), "phones": found.get("phones", []),
            "whatsapp": found.get("whatsapp", []), "socials": found.get("socials", [])}


def item(value, source, detail="", method="link"):
    return {"value": value, "source_url": source, "method": method, "detail": detail, "excerpt": "Call us " + value}


VISIT_A = visit("https://shop-a.in", emails=[item("hello@shop-a.in", "https://shop-a.in/contact")],
                phones=[item("+919000000010", "https://shop-a.in/contact", "mobile"),      # the listed mobile
                        item("+919000000011", "https://shop-a.in/contact", "mobile")],     # an extra one
                whatsapp=[item("+919000000013", "https://shop-a.in/", "mobile")],
                socials=[item("https://www.instagram.com/shopa", "https://shop-a.in/", "instagram")])
VISIT_B = visit("https://dead-b.in", outcome="failed", note=NO_DNS_NOTE)


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def setup(tmp_path):
    csv_path = tmp_path / "IN_part01.csv"
    write_csv(csv_path, ROWS)
    visits = tmp_path / "visits.jsonl"
    # The last line is still being written by the crawler (no newline yet): it must wait for the next run.
    visits.write_text(json.dumps(VISIT_A) + "\n" + json.dumps(VISIT_B) + "\n" + '{"listed_url": "https://pend',
                      encoding="utf-8")
    db = tmp_path / "places.db"
    args = ["--db", str(db), "--input", str(csv_path), "--visits", str(visits), "--min-free-mb", "0"]
    return db, visits, args


def rows_by_id(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    out = {r["overture_id"]: dict(r) for r in con.execute("SELECT * FROM places")}
    con.close()
    return out


def test_load_base_and_visits(setup):
    db, visits, args = setup
    assert loader.main(args) == 0
    rows = rows_by_id(db)
    assert sorted(rows) == ["id-a", "id-b", "id-c", "id-d", "id-e"]   # the repeated overture_id is one row
    a, b, c, d, e = (rows[k] for k in ("id-a", "id-b", "id-c", "id-d", "id-e"))
    assert a["name"] == "Shop A again"   # upsert: the later line of the same id wins
    assert a["website_checked"] == "https://shop-a.in"
    assert (a["site_status"], a["needs_website"], a["needs_website_reason"]) == ("live", "no", None)
    assert a["found_emails"] == "hello@shop-a.in"
    assert a["found_extra_phones"] == "+919000000011"          # the listed mobile is not "extra"
    assert a["found_whatsapp"] == "+919000000013"
    assert a["found_instagram"] == "https://www.instagram.com/shopa"
    assert (a["has_email"], a["has_whatsapp"]) == (1, 1)
    evidence = json.loads(a["evidence_json"])
    assert {(i["kind"], i["value"], i["source_url"]) for i in evidence} >= {
        ("email", "hello@shop-a.in", "https://shop-a.in/contact"),
        ("whatsapp", "+919000000013", "https://shop-a.in/"),
        ("instagram", "https://www.instagram.com/shopa", "https://shop-a.in/")}
    assert (b["site_status"], b["needs_website"], b["needs_website_reason"]) == ("dead", "yes", "domain_not_resolving")
    assert (c["needs_website"], c["needs_website_reason"], c["site_status"], c["has_email"]) == ("yes", "no_website", None, 1)
    assert (d["needs_website"], d["site_status"], d["has_whatsapp"], d["has_email"]) == ("unknown", "pending", 1, 0)
    assert (e["needs_website"], e["needs_website_reason"]) == ("yes", "listing_only")
    con = sqlite3.connect(db)
    meta = dict(con.execute("SELECT key, value FROM load_meta").fetchall())
    con.close()
    assert int(meta["visits_offset"]) == visits.read_bytes().index(b'{"listed_url": "https://pend')
    summary = json.loads(meta["summary"])
    assert summary["rows"] == 5 and summary["needs_website"] == {"no": 1, "unknown": 1, "yes": 3}
    assert summary["has_email"] == 2 and summary["has_whatsapp"] == 2 and summary["visited_rows"] == 2


def test_rerun_is_idempotent_and_keeps_enrichment(setup):
    db, _, args = setup
    loader.main(args)
    first = rows_by_id(db)
    assert loader.main(args) == 0                       # files marked done: only new visits are read
    assert rows_by_id(db) == first
    assert loader.main([*args, "--reload-base"]) == 0   # every row upserted again: same result, visits kept
    assert rows_by_id(db) == first


def test_name_index_follows_a_renamed_place(setup, tmp_path):
    db, _, args = setup
    loader.main(args)
    write_csv(tmp_path / "IN_part01.csv", [{**r, "name": "Renamed Bakery"} if r["overture_id"] == "id-b" else r
                                           for r in ROWS])
    assert loader.main([*args, "--reload-base"]) == 0
    con = sqlite3.connect(db)
    search = lambda text: [r[0] for r in con.execute(  # noqa: E731
        "SELECT name FROM places WHERE id IN (SELECT rowid FROM places_fts WHERE places_fts MATCH ?)", (f'"{text}"',))]
    assert search("bakery") == ["Renamed Bakery"] and search("dead b") == []
    assert loader.meta_get(con, "fts_built") == "1"
    facets = json.loads(loader.meta_get(con, "facets_unfiltered"))   # the page's unfiltered lists, counted once
    assert {s["value"]: s["count"] for s in facets["states"]} == {"Gujarat": 3, "Bihar": 2}
    con.close()


def test_resume_after_a_stop(setup, tmp_path):
    db, _, args = setup
    con = loader.connect(db)
    # Deadline already passed: stops after the first batch of 2 rows, with the row count committed.
    assert loader.load_base(con, [tmp_path / "IN_part01.csv"], 2, 0, 0, time.monotonic() - 1) == "time limit"
    assert con.execute("SELECT COUNT(*) FROM places").fetchone()[0] == 2
    assert loader.meta_get(con, "base_rows:IN_part01.csv") == "2"
    con.close()
    assert loader.main(args) == 0
    assert len(rows_by_id(db)) == 5


def test_new_visits_are_picked_up_incrementally(setup):
    db, visits, args = setup
    loader.main(args)
    text = visits.read_text(encoding="utf-8")
    finished = text[: text.rindex('{"listed_url": "https://pend')] + json.dumps(
        visit("https://pending-d.in", emails=[item("d@pending-d.in", "https://pending-d.in/about")])) + "\n"
    visits.write_text(finished, encoding="utf-8")
    assert loader.main([*args, "--enrich-only"]) == 0
    d = rows_by_id(db)["id-d"]
    assert (d["site_status"], d["needs_website"], d["found_emails"], d["has_email"]) == ("live", "no", "d@pending-d.in", 1)
    con = sqlite3.connect(db)
    # Text mode on Windows writes CR LF line ends, as the crawler's own appends do: compare with the bytes on disk.
    assert int(dict(con.execute("SELECT key, value FROM load_meta").fetchall())["visits_offset"]) == len(visits.read_bytes())
    con.close()


def test_urls_past_the_domain_cap_are_marked(tmp_path):
    rows = [place(f"chain-{i}", f"Chain {i}", f"https://bigchain.com/store/{i}") for i in range(loader.MAX_PER_DOMAIN + 2)]
    write_csv(tmp_path / "chain.csv", rows)
    db = tmp_path / "chain.db"
    assert loader.main(["--db", str(db), "--input", str(tmp_path / "chain.csv"), "--visits", str(tmp_path / "none.jsonl"),
                        "--min-free-mb", "0"]) == 0
    statuses = {k: v["site_status"] for k, v in rows_by_id(db).items()}
    assert statuses[f"chain-{loader.MAX_PER_DOMAIN}"] == "domain_cap"
    assert statuses[f"chain-{loader.MAX_PER_DOMAIN + 1}"] == "domain_cap"
    assert statuses[f"chain-{loader.MAX_PER_DOMAIN - 1}"] == "pending"


# --- API -----------------------------------------------------------------------------------------------------

@pytest.fixture
def api(setup, monkeypatch):
    db, _, args = setup
    loader.main(args)
    from backend.app.api.v1 import places
    from backend.app.main import app

    monkeypatch.setattr(places, "places_db_path", lambda: db)
    return TestClient(app)


def test_api_summary_and_list_filters(api):
    summary = api.get("/api/v1/places/summary").json()
    assert summary["loaded"] is True and summary["rows"] == 5
    names = lambda **q: sorted(i["name"] for i in api.get("/api/v1/places", params=q).json()["items"])  # noqa: E731
    assert names(needs_website="yes") == ["Dead B", "Listing E", "Social C"]
    assert names(needs_website="unknown") == ["Pending D"]
    assert names(has_email="true") == ["Shop A again", "Social C"]
    assert names(has_whatsapp="true") == ["Pending D", "Shop A again"]
    assert names(has_email="false", has_whatsapp="false") == ["Dead B", "Listing E"]
    assert names(state="Gujarat", city="navsari") == ["Dead B", "Social C"]   # city ignores case
    assert names(category="retail", state="Bihar") == ["Listing E", "Pending D"]
    assert names(q="%%%") == []                                               # % is a character, not a wildcard
    assert names(q="shop") == ["Shop A again"]
    assert names(q="OP A AG") == ["Shop A again"]                              # any part of the name, any case
    assert names(q='p "A') == []                                              # a double quote is only a character
    assert names(q="shop", state="Bihar") == []                               # combines with the other filters
    page = api.get("/api/v1/places", params={"page_size": 2, "page": 2}).json()
    assert (page["total"], page["pages"], len(page["items"])) == (5, 3, 2)


def test_api_rejects_bad_filters(api):
    assert api.get("/api/v1/places", params={"needs_website": "maybe"}).status_code == 422
    assert api.get("/api/v1/places", params={"page_size": 1000}).status_code == 422
    assert api.get("/api/v1/places", params={"state": "x" * 201}).status_code == 422
    assert api.get("/api/v1/places", params={"q": " ab "}).status_code == 422   # the name index needs 3 letters
    assert api.get("/api/v1/places/export", params={"q": "ab"}).status_code == 422


def test_api_facets(api):
    facets = api.get("/api/v1/places/facets").json()
    assert {s["value"]: s["count"] for s in facets["states"]} == {"Gujarat": 3, "Bihar": 2}
    assert facets["cities"] == []
    facets = api.get("/api/v1/places/facets", params={"state": "Gujarat", "needs_website": "yes"}).json()
    assert {c["value"]: c["count"] for c in facets["cities"]} == {"Navsari": 2}
    assert {s["value"]: s["count"] for s in facets["states"]} == {"Gujarat": 2, "Bihar": 1}   # other filters apply


def test_api_detail_has_evidence_with_source(api):
    first = api.get("/api/v1/places", params={"q": "Shop"}).json()["items"][0]
    detail = api.get(f"/api/v1/places/{first['id']}").json()
    assert detail["overture_id"] == "id-a"
    assert {"kind": "email", "value": "hello@shop-a.in", "source_url": "https://shop-a.in/contact"}.items() <= \
        next(e for e in detail["evidence"] if e["kind"] == "email").items()
    assert api.get("/api/v1/places/999999").status_code == 404


def test_api_export_csv(api):
    res = api.get("/api/v1/places/export", params={"state": "Gujarat", "has_email": "true"})
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert 'filename="india-places-gujarat-email-' in res.headers["content-disposition"]
    rows = list(csv.DictReader(res.text.lstrip("﻿").splitlines()))
    assert sorted(r["name"] for r in rows) == ["Shop A again", "Social C"]
    shop = next(r for r in rows if r["name"] == "Shop A again")
    assert shop["found_emails"] == "hello@shop-a.in"
    assert "email: hello@shop-a.in <https://shop-a.in/contact>" in shop["evidence (kind: value <source page>)"]


def test_api_not_loaded(monkeypatch, tmp_path):
    from backend.app.api.v1 import places
    from backend.app.main import app

    monkeypatch.setattr(places, "places_db_path", lambda: tmp_path / "missing.db")
    client = TestClient(app)
    assert client.get("/api/v1/places/summary").json() == {"loaded": False}
    assert client.get("/api/v1/places").status_code == 503
    assert client.get("/api/v1/places/export").status_code == 503
