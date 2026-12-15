"""The serving copy of the hot list must give exactly what the places database gives, and be ignored when stale."""

import sqlite3

import pytest

from backend.leads_service import serve_copy
from backend.leads_service.store import Database, Filters, Store

CASES = [
    dict(tier=0), dict(tier=1), dict(tier=2), dict(tier=0, state="Gujarat"), dict(tier=1, state="Maharashtra"),
    dict(tier=0, state="Jammu and Kashmir"), dict(tier=0, city="Surat"), dict(tier=0, state="Gujarat", city="navsari"),
    dict(tier=0, category="dental_clinic"), dict(tier=0, category="Dental clinic"), dict(tier=0, needs_website=True),
    dict(tier=0, needs_website=False), dict(tier=0, has_email=True), dict(tier=0, has_email=False),
    dict(tier=0, q="dental"), dict(tier=0, q="Dental Clinic", state="Gujarat"), dict(tier=0, q="nomatch"),
]


@pytest.fixture
def both(places_db, tmp_path):
    db = Database(places_db)
    out = tmp_path / "serve.db"
    serve_copy.build(db, out, log=lambda m: None)
    direct = Store(db)
    served = Store(db, serve_copy.ServeCopy(out, db))
    return direct, served, db, out


def pages(store, kw, limit):
    out, after = [], None
    while True:
        r = store.page(Filters(limit=limit, after=after, **kw))
        out.append(r)
        after = r["next"]
        if not after:
            return out


@pytest.mark.parametrize("kw", CASES, ids=[str(c) for c in CASES])
def test_served_pages_equal_direct_pages(both, kw):
    direct, served, _, _ = both
    assert served.serve.usable()
    a, b = pages(direct, kw, 7), pages(served, kw, 7)
    assert [r["items"] for r in a] == [r["items"] for r in b]
    assert [r["next"] for r in a] == [r["next"] for r in b]
    assert a[0]["total"] == b[0]["total"] and a[0]["totalCapped"] == b[0]["totalCapped"]


def test_a_stale_copy_is_ignored_and_the_direct_path_answers(both):
    direct, served, db, _ = both
    c = sqlite3.connect(db.path)
    c.execute("UPDATE load_meta SET value = '2026-12-09T00:00:00+00:00' WHERE key = 'hot_built_at'")
    c.commit()
    served.serve._checked_at = 0            # do not wait the 60 s between checks
    assert served.serve.usable() is False
    assert served.page(Filters(limit=5, tier=0))["items"] == direct.page(Filters(limit=5, tier=0))["items"]


def test_a_missing_copy_is_ignored(places_db, tmp_path):
    db = Database(places_db)
    s = Store(db, serve_copy.ServeCopy(tmp_path / "nope.db", db))
    assert s.serve.usable() is False
    assert len(s.page(Filters(limit=5, tier=0))["items"]) == 5


def test_build_swaps_the_file_in_only_when_complete(places_db, tmp_path):
    out = tmp_path / "x" / "serve.db"
    serve_copy.build(Database(places_db), out, log=lambda m: None)
    assert out.is_file() and not out.with_suffix(".building").exists()
    c = sqlite3.connect(out)
    assert c.execute("SELECT count(*) FROM hot").fetchone()[0] == 60
    assert c.execute("SELECT value FROM meta WHERE key = 'rows'").fetchone()[0] == "60"
