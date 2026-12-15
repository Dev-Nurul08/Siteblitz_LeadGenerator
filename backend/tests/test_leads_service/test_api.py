"""The leads service over a small database: auth, rate limit, filters, cursor, LEAD shape, read-only."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.leads_service import store
from backend.leads_service.app import SlidingWindow, create_app

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def client(places_db):
    clock = Clock()
    app = create_app(places_db, key_getter=lambda: KEY, clock=clock)
    c = TestClient(app)
    c.clock = clock
    return c


# ---------------------------------------------------------------------------------------------- auth
def test_health_is_open_and_shows_no_data(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "database": True}


def test_missing_key_is_401_and_short_server_key_is_503(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    assert c.get("/v1/places").status_code == 401
    assert c.get("/v1/places", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/v1/places", headers={"Authorization": "Basic " + KEY}).status_code == 401
    short = TestClient(create_app(places_db, key_getter=lambda: "short-key"))
    assert short.get("/v1/places", headers={"Authorization": "Bearer short-key"}).status_code == 503
    none = TestClient(create_app(places_db, key_getter=lambda: None))
    assert none.get("/v1/stats", headers=AUTH).status_code == 503


def test_the_key_never_appears_in_a_response(client):
    for path, headers in (("/v1/places", {}), ("/v1/places", {"Authorization": "Bearer " + KEY[:-1] + "x"}), ("/v1/stats", AUTH)):
        assert KEY not in client.get(path, headers=headers).text


def test_failed_sign_ins_are_limited(client):
    codes = [client.get("/v1/places", headers={"Authorization": "Bearer nope"}).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    r = client.get("/v1/places", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1


def test_rate_limit_per_minute_then_frees_up(places_db):
    clock = Clock()
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, clock=clock, rate_per_minute=5))
    assert [c.get("/v1/places?limit=1", headers=AUTH).status_code for _ in range(5)] == [200] * 5
    r = c.get("/v1/places?limit=1", headers=AUTH)
    assert r.status_code == 429 and "Retry-After" in r.headers
    clock.t += 61
    assert c.get("/v1/places?limit=1", headers=AUTH).status_code == 200


def test_sliding_window_unit():
    t = [0.0]
    w = SlidingWindow(2, 10, clock=lambda: t[0])
    assert w.hit("a") is None and w.hit("a") is None
    assert w.hit("a") >= 1
    assert w.hit("b") is None
    t[0] = 11
    assert w.hit("a") is None


def test_only_get_is_allowed(client):
    assert client.post("/v1/places", headers=AUTH, json={}).status_code == 405
    assert client.delete("/v1/places", headers=AUTH).status_code == 405
    assert client.post("/v1/places", headers=AUTH, content=b"x" * 1_000_001).status_code == 413


def test_no_docs_or_openapi_exposed(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=AUTH).status_code == 404


# ---------------------------------------------------------------------------------------------- read-only
def test_the_database_is_opened_read_only(places_db):
    app = create_app(places_db, key_getter=lambda: KEY)
    conn = app.state.db.connect()
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO load_meta VALUES ('x', 'y')")
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM places")


# ---------------------------------------------------------------------------------------------- places
def get(client, query=""):
    r = client.get("/v1/places" + query, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


def test_lead_shape_is_clean_and_has_no_invented_values(client):
    body = get(client, "?limit=5")
    first = body["items"][0]
    assert first["oid"] == "oid-00001"
    assert first["name"] == "Shree Ganesh Store 1"                     # proper case
    assert first["category"] == "Dental clinic"                         # plain words
    assert first["phone"].startswith("+91") and len(first["phone"]) == 13
    assert first["emails"] == ["info1@shop0.in"] and first["otherPhones"] == []
    assert first["needsWebsite"] is True and first["pincode"] == "395007"
    assert "website" not in first and "whatsapp" not in first and "instagram" not in first   # missing = absent
    assert first["source"].startswith("Overture Maps Places")
    assert body["source"]["licence"].startswith("Overture Maps Foundation")
    unknown = [i for i in body["items"] if i["oid"] == "oid-00003"][0]    # needs_website 'unknown'
    assert "needsWebsite" not in unknown


def test_default_order_is_id_and_cursor_pages_without_overlap(client):
    seen, after = [], None
    while True:
        body = get(client, "?limit=60" + (f"&after={after}" if after else ""))
        seen += [i["oid"] for i in body["items"]]
        after = body["next"]
        if not after:
            break
    assert seen == [f"oid-{i:05d}" for i in range(1, 201)]
    assert len(set(seen)) == 200


def test_total_is_capped_and_only_on_the_first_page(client, monkeypatch):
    first = get(client, "?limit=10")
    assert first["total"] == 200 and first["totalCapped"] is False
    second = get(client, f"?limit=10&after={first['next']}")
    assert second["total"] is None
    monkeypatch.setattr(store, "TOTAL_CAP", 50)
    capped = get(client, "?limit=10")
    assert capped["total"] == 50 and capped["totalCapped"] is True


def test_filters(client):
    assert get(client, "?state=Gujarat&limit=100")["total"] == 120
    assert {i["state"] for i in get(client, "?state=Gujarat&limit=100")["items"]} == {"Gujarat"}
    assert get(client, "?state=gujarat&city=navsari&limit=100")["total"] == 60       # case-insensitive
    assert get(client, "?category=dental_clinic")["total"] == 60
    assert get(client, "?category=Dental%20clinic")["total"] == 60                   # the plain words work too
    assert get(client, "?needsWebsite=true")["total"] == 80
    assert get(client, "?needsWebsite=false")["total"] == 60
    assert get(client, "?hasEmail=true")["total"] == 100
    assert get(client, "?hasPhone=true")["total"] == 200
    assert get(client, "?hasPhone=false&state=Gujarat")["total"] == 0
    assert get(client, "?state=Gujarat&category=dental_clinic&needsWebsite=true&hasEmail=true")["total"] == 20


def test_a_state_written_three_ways_is_one_state_and_pages_in_order(client):
    body = get(client, "?state=Jammu%20and%20Kashmir&limit=100")
    assert body["total"] == 20 and len(body["items"]) == 20
    ids = [i["oid"] for i in body["items"]]
    assert ids == sorted(ids)
    page1 = get(client, "?state=Jammu%20and%20Kashmir&limit=8")
    page2 = get(client, f"?state=Jammu%20and%20Kashmir&limit=8&after={page1['next']}")
    assert [i["oid"] for i in page1["items"] + page2["items"]] == ids[:16]
    assert {i["state"] for i in body["items"]} == {"Jammu and Kashmir"}


def test_name_search_uses_the_trigram_index_and_survives_quotes(client):
    assert get(client, "?q=dental")["total"] == 40
    assert get(client, "?q=DENTAL%20clinic")["total"] == 20          # a phrase, any case
    assert get(client, "?q=nothing-like-this")["total"] == 0
    assert get(client, '?q=a%22b%22c')["total"] == 0                 # a double quote cannot break out of the phrase
    r = client.get("/v1/places?q=ab", headers=AUTH)
    assert r.status_code == 422                                      # trigram needs 3+ letters
    assert client.get("/v1/places?q=" + "x" * 81, headers=AUTH).status_code == 422


def test_sql_injection_attempts_are_plain_text(client):
    for evil in ("'; DROP TABLE places; --", "x' OR '1'='1", "Gujarat' --", "%27%20OR%201%3D1"):
        r = client.get("/v1/places", params={"state": evil, "city": evil, "category": evil}, headers=AUTH)
        assert r.status_code == 200 and r.json()["items"] == []
    assert get(client, "")["total"] == 200                            # the table is intact


def test_limits_and_bad_input(client):
    assert len(get(client, "?limit=100")["items"]) == 100
    assert client.get("/v1/places?limit=101", headers=AUTH).status_code == 422
    assert client.get("/v1/places?limit=0", headers=AUTH).status_code == 422
    assert client.get("/v1/places?tier=3", headers=AUTH).status_code == 422
    assert client.get("/v1/places?needsWebsite=maybe", headers=AUTH).status_code == 422
    assert client.get("/v1/places?after=!!!", headers=AUTH).status_code == 422
    assert client.get("/v1/places?state=" + "x" * 81, headers=AUTH).status_code == 422


def test_a_cursor_from_the_other_list_is_refused(client):
    hot = get(client, "?tier=0&limit=5")
    assert client.get(f"/v1/places?after={hot['next']}", headers=AUTH).status_code == 422


# ---------------------------------------------------------------------------------------------- hot leads
def test_hot_list_is_ordered_by_hot_rank_with_tier_score_and_plain_reasons(client):
    body = get(client, "?tier=0&limit=100")
    ranks = [i["hotRank"] for i in body["items"]]
    assert ranks == sorted(ranks) == list(range(1, 61))
    assert body["total"] == 60
    top = body["items"][0]
    assert top["tier"] == 1 and top["hotScore"] > 0 and top["indiaRank"] == 1
    assert top["reasons"][0] == "No website listed on the map"
    assert "The map is 90% sure this business exists as listed" in top["reasons"]
    assert all("(no DNS)" not in r and "_" not in r for i in body["items"] for r in i["reasons"])


def test_hot_tier_state_and_paging(client):
    t1 = get(client, "?tier=1&limit=100")
    assert t1["total"] == 30 and {i["tier"] for i in t1["items"]} == {1}
    g = get(client, "?tier=0&state=Gujarat&limit=100")
    assert {i["state"] for i in g["items"]} == {"Gujarat"} and g["total"] == 36
    p1 = get(client, "?tier=0&limit=25")
    p2 = get(client, f"?tier=0&limit=25&after={p1['next']}")
    p3 = get(client, f"?tier=0&limit=25&after={p2['next']}")
    assert [i["hotRank"] for i in p1["items"] + p2["items"] + p3["items"]] == list(range(1, 61))
    assert p3["next"] is None


def test_non_hot_places_have_no_tier_and_empty_reasons(client):
    last = get(client, "?limit=100&after=" + get(client, "?limit=100")["next"])["items"][-1]
    assert "tier" not in last and last["reasons"] == []


# ---------------------------------------------------------------------------------------------- stats
def test_stats_totals_per_state_category_tier(client):
    r = client.get("/v1/stats", headers=AUTH)
    assert r.status_code == 200
    s = r.json()
    assert s["totals"]["places"] == 200 and s["totals"]["hot"] == 60
    assert {t["tier"]: t["count"] for t in s["tiers"]} == {1: 30, 2: 30}
    assert sum(x["hotTier1"] + x["hotTier2"] for x in s["states"]) == 60
    assert s["categories"][0] == {"category": "Dental clinic", "key": "dental_clinic", "places": 60}
    assert s["categories"][1]["category"] == "(no category)"
    assert s["source"]["hotListBuiltAt"] == "2026-12-06T17:00:06+00:00"
    assert client.get("/v1/stats").status_code == 401
