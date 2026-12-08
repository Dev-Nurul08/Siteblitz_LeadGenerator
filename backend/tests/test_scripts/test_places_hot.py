"""Hot leads (backend/app/places_hot.py), their API (backend/app/api/v1/places.py) and the page parsing of
scripts/hot_leads_fetch.py. No network, no real data."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.app import places_hot as hot
from backend.app import places_ranking as ranking
from scripts import hot_leads_fetch as fetch
from scripts import load_india_places as loader

COLUMNS = ["overture_id", "name", "category", "state", "city", "mobile", "whatsapp", "emails", "facebook",
           "confidence", "website_checked", "site_domain", "needs_website", "needs_website_reason", "site_status",
           "has_email", "has_whatsapp"]


def row(oid, **values):
    base = {"overture_id": oid, "name": f"Shop {oid}", "category": "dental_clinic", "state": "Gujarat",
            "city": "Surat", "mobile": "+919800000001", "confidence": 0.9, "needs_website": "yes",
            "needs_website_reason": "no_website", "has_email": 0, "has_whatsapp": 0,
            "facebook": f"https://www.facebook.com/1000{abs(hash(oid)) % 10**9}"}
    base.update(values)
    return base


def dead(oid, domain, **values):
    return row(oid, needs_website="yes", needs_website_reason="domain_not_resolving", site_status="dead",
               website_checked=f"http://{domain}", site_domain=domain, **values)


ROWS = [
    row("parked", needs_website_reason="parked_page", site_status="parked", website_checked="http://p.in",
        site_domain="p.in", confidence=1.0),
    dead("lapsed", "lapsed-clinic.in"),
    dead("typo", "clinic.inlud"),                                       # not a real suffix: a typo, not lapsed
    row("builder", needs_website="no", needs_website_reason=None, site_status="live",
        website_checked="https://x.blogspot.com", site_domain="x.blogspot.com"),
    row("wa", whatsapp="+919811111111", has_whatsapp=1, category="beauty_salon"),
    row("tier2"),                                                       # no website, dental, confidence 0.9
    row("tier2low", confidence=0.6),                                    # too unsure for tier 2
    row("other", category="shopping"),                                  # no website, category not worth it: out
    row("govt", name="Govt Primary School", category="school"),
    row("atm", category="atms"),
    row("lowconf", needs_website_reason="parked_page", site_status="parked", website_checked="http://q.in",
        site_domain="q.in", confidence=0.3),
    row("nomobile", mobile=""),
    dead("oyo", "oyo-cherry.in", name="OYO 7837 Cherry City Cottage", category="hotel"),   # franchise branch
    dead("dps", "dps-x.in", name="Delhi Public School -Jangareddygudem", category="school"),
    *[row(f"chain{i}", name="Apollo Pharmacy", category="pharmacy") for i in range(hot.CHAIN_NAME_MIN)],
    *[row(f"fb{i}", facebook="https://www.facebook.com/42424242") for i in range(hot.CHAIN_SHARED_MIN)],
]


@pytest.fixture
def db(tmp_path):
    con = loader.connect(tmp_path / "places.db")
    con.executemany(f"INSERT INTO places ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                    [[r.get(c) for c in COLUMNS] for r in ROWS])
    con.commit()
    ranking.build_state_map(con)
    yield con
    con.close()


def listed(con):
    return {oid: (tier, signal) for oid, tier, signal in con.execute(
        "SELECT p.overture_id, h.tier, h.signal FROM hot_lead h JOIN places p ON p.id = h.id")}


def test_tiers_signals_and_drops(db):
    result = hot.rebuild(db, log=lambda m: None)
    got = listed(db)
    assert got == {"parked": (1, "parked_page"), "lapsed": (1, "domain_not_resolving"),
                   "builder": (1, "free_builder"), "wa": (1, "whatsapp_only"), "tier2": (2, "no_website")}
    assert result["tier1"] == 4 and result["tier2"] == 1
    assert result["chains"]["typo_domains"] == 1


def test_rank_order_and_score(db):
    hot.rebuild(db, log=lambda m: None)
    order = [r[0] for r in db.execute("SELECT p.overture_id FROM hot_lead h JOIN places p ON p.id = h.id "
                                      "ORDER BY h.hot_rank")]
    assert order[0] == "parked" and order[-1] == "tier2"   # tier 1 first; parked has the top signal
    score, reasons = db.execute("SELECT hot_score, hot_reasons FROM hot_lead h JOIN places p ON p.id = h.id "
                                "WHERE p.overture_id = 'parked'").fetchone()
    # 40 parked + 25 dental (A) + round(1.0 x 20) + 5 mobile = 90
    assert score == 90
    assert reasons.startswith("domain bought, parked page, top category for a website")


def test_rebuild_keeps_media(db):
    hot.rebuild(db, log=lambda m: None)
    pid = db.execute("SELECT id FROM places WHERE overture_id = 'parked'").fetchone()[0]
    db.execute("INSERT INTO hot_lead_media (id, overture_id, photos) VALUES (?, 'parked', 2)", (pid,))
    db.commit()
    hot.rebuild(db, log=lambda m: None)
    assert hot.counts(db)["finished"] == 1


def test_loader_builds_hot_list(tmp_path):
    path = tmp_path / "p.db"
    con = loader.connect(path)
    con.executemany(f"INSERT INTO places ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                    [[r.get(c) for c in COLUMNS] for r in ROWS])
    con.commit()
    loader.update_ranking(con, None, None, force=True)
    assert loader.meta_get(con, "hot_version") == hot.HOT_VERSION
    assert json.loads(loader.meta_get(con, "hot_counts"))["tiers"] == {"1": 4, "2": 1}
    con.close()


@pytest.fixture
def api(db, tmp_path, monkeypatch):
    hot.rebuild(db, log=lambda m: None)
    pid = db.execute("SELECT id FROM places WHERE overture_id = 'parked'").fetchone()[0]
    folder = tmp_path / "hot" / "parked"
    folder.mkdir(parents=True)
    (folder / "01_facebook_profile.jpg").write_bytes(b"\xff\xd8jpeg")
    (tmp_path / "hot" / "secret.txt").write_text("no")
    files = [{"file": "01_facebook_profile.jpg", "kind": "facebook_profile", "source": "facebook page 1"}]
    db.execute("INSERT INTO hot_lead_media (id, overture_id, folder, photos, files_json) VALUES (?, ?, ?, 1, ?)",
               (pid, "parked", str(folder), json.dumps(files)))
    db.commit()
    from backend.app.api.v1 import places
    from backend.app.main import app

    path = db.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr(places, "places_db_path", lambda: __import__("pathlib").Path(path))
    return TestClient(app), pid


def test_api_hot_list_and_filters(api):
    client, pid = api
    body = client.get("/api/v1/places/hot").json()
    assert body["total"] == 5 and body["items"][0]["id"] == pid and body["finished"] == 1
    assert body["items"][0]["files"][0]["file"] == "01_facebook_profile.jpg"
    assert client.get("/api/v1/places/hot?tier=2").json()["total"] == 1
    assert client.get("/api/v1/places/hot?finished=true").json()["total"] == 1
    assert client.get("/api/v1/places/hot?state=Bihar").json()["total"] == 0
    assert client.get("/api/v1/places/hot?tier=3").status_code == 422


def test_api_hot_file_only_listed(api):
    client, pid = api
    ok = client.get(f"/api/v1/places/hot/{pid}/files/01_facebook_profile.jpg")
    assert ok.status_code == 200 and ok.content == b"\xff\xd8jpeg"
    for name in ("02_logo.jpg", "..%2Fsecret.txt", "secret.txt"):
        assert client.get(f"/api/v1/places/hot/{pid}/files/{name}").status_code == 404
    assert client.get("/api/v1/places/hot/999999/files/01_logo.jpg").status_code == 404


def test_page_fields_and_parked():
    page = """<html><head><title>Rupal Hospital</title>
      <meta property="og:image" content="/img/front.jpg"><meta name="description" content="Multi-speciality &amp; ICU">
      <link rel="apple-touch-icon" href="/icon.png"></head>
      <body><h2>Our services</h2><h3>ICU</h3><img src="/a.jpg"><img src="data:x"><img src="/b.svg">
      <p>""" + "Care for the whole family. " * 20 + "</p></body></html>"
    f = fetch.page_fields(page, "https://rupal.in/")
    assert f["images"] == ["https://rupal.in/img/front.jpg", "https://rupal.in/a.jpg"]
    assert f["logo"] == "https://rupal.in/icon.png" and f["description"] == "Multi-speciality & ICU"
    assert f["headings"] == ["Our services", "ICU"] and f["title"] == "Rupal Hospital"
    assert not fetch.looks_parked(page)
    assert fetch.looks_parked("<html><body>This domain is for sale! Buy this domain today.</body></html>")


def test_facebook_page_ids():
    for url, expected in [("https://www.facebook.com/1171424869397286", "1171424869397286"),
                          ("https://facebook.com/profile.php?id=100063612345678", "100063612345678"),
                          ("https://www.facebook.com/p/Rupal-Hospital-100054321987654/", "100054321987654"),
                          ("https://www.facebook.com/rupalhospital", None)]:
        m = fetch.FB_ID.search(url)
        assert (m.group(1) if m else None) == expected


def test_archived_page_must_name_the_business():
    assert not fetch.about_this_business("Sanjivani English Medium School", "<title>Best Computer Shop in Mohali</title>")
    assert fetch.about_this_business("Rupal Hospital", "<h1>Welcome to RUPAL Hospital, Surat</h1>")
    assert fetch.looks_parked("<p>Domain for Sale. HotelRoyalRegency.com. Request Price.</p>")


def test_add_archive_keeps_saved_photos(tmp_path, monkeypatch):
    """The add-only archive pass appends archive images after the saved ones and never deletes a file."""
    folder = tmp_path / "abc"
    folder.mkdir()
    (folder / "01_facebook_profile.jpg").write_bytes(b"old-photo")
    lead = {"overture_id": "abc", "mobile": "+919800000000", "facebook_status": "picture", "site_check": "skipped",
            "logo": "01_facebook_profile.jpg",
            "photos": [{"file": "01_facebook_profile.jpg", "kind": "facebook_profile", "source": "fb", "url": "u",
                        "bytes": 9, "width": 200, "height": 200}]}
    (folder / "lead.json").write_text(json.dumps(lead), encoding="utf-8")

    def fake_wayback(client, saver, url, data):
        assert url == "http://old.example.in"
        (saver.folder / "02_archived_image.jpg").write_bytes(b"new-photo")
        saver.files.append({"file": "02_archived_image.jpg", "kind": "archived_image", "source": "a", "url": "u2",
                            "bytes": 9, "width": 800, "height": 600})
        data["archive_snapshot"] = {"url": "https://web.archive.org/web/2020/old.example.in", "date": "2020-01-01"}
        return "snapshot"

    monkeypatch.setattr(fetch, "wayback", fake_wayback)
    out = fetch.add_archive(None, tmp_path, {"overture_id": "abc", "website_checked": "http://old.example.in"})
    assert out["archive_check"] == "snapshot" and out["finished"]
    assert [p["file"] for p in out["photos"]] == ["01_facebook_profile.jpg", "02_archived_image.jpg"]
    assert (folder / "01_facebook_profile.jpg").read_bytes() == b"old-photo"
    assert json.loads((folder / "lead.json").read_text(encoding="utf-8"))["archive_check"] == "snapshot"
    assert fetch.add_archive(None, tmp_path, {"overture_id": "missing", "website_checked": "x"}) is None


def test_details_keep_only_values_on_the_page():
    from scripts import hot_leads_details as det

    html = ("<html><script>var x='Fake Person';</script><h1>Dhange Hospital</h1><p>Established in 1979, a "
            "multi-specialty hospital serving Bhiwandi.</p><li>Emergency Dialysis</li><p>Dr. Kamran Momin, "
            "Surgeon</p><p>Call +91 86056 92226</p></html>")
    raw = {"about": "Established in 1979, a multi-specialty hospital serving Bhiwandi.",
           "services": ["Emergency Dialysis", "Heart Transplant"], "year_established": 1979,
           "people": [{"name": "Dr. Kamran Momin", "role": "Surgeon"}, {"name": "Fake Person", "role": "CEO"}],
           "phone_numbers": ["8605692226", "+91 98765 43210"], "emails": None}
    kept, dropped = det.check(raw, html)
    assert kept["services"] == ["Emergency Dialysis"]
    assert kept["year_established"] == "1979"
    assert kept["people"] == ["Dr. Kamran Momin (Surgeon)"]
    assert kept["phone_numbers"] == ["8605692226"]
    assert kept["about"].startswith("Established in 1979")
    assert "emails" not in kept
    assert len(dropped) == 3   # the invented service, the name only inside a script, the phone not on the page
    assert det.raw_url("https://web.archive.org/web/20230201022850/https://a.com/") == \
        "https://web.archive.org/web/20230201022850id_/https://a.com/"


def test_details_antivirus_flag_skips_the_lead(tmp_path, monkeypatch):
    from scripts import hot_leads_details as det

    folder = tmp_path / "x"
    folder.mkdir()
    (folder / "old_site.html").write_text("<p>bad</p>", encoding="utf-8")
    snap = "https://web.archive.org/web/2020/http://x.in/"
    (folder / "lead.json").write_text(json.dumps({"name": "X", "archive_snapshot": {"url": snap}}), encoding="utf-8")

    def refused(page):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(det, "read_retry", refused)
    assert det.one(None, folder, [0.0]) == "antivirus_flagged"
    lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
    assert "Defender" in lead["details"]["skipped"]
    assert not (folder / "old_site.html").exists()
    assert det.one(None, folder, [0.0]) == "had"   # not tried again
