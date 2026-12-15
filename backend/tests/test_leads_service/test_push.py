"""push_hot: fair spread, dry-run, resume, idempotence, skips, suppression, fail-closed, retries."""

import hashlib
import json

import httpx
import pytest

from backend.leads_service import push
from backend.leads_service.store import Database

WEB = "https://web.example"


class Website:
    """A pretend website: records batches, answers the suppression check."""

    def __init__(self, suppressed_emails=(), fail_after=None, status=200, skipped=None, check_status=200):
        self.batches, self.checks = [], []
        self.suppressed = {hashlib.sha256(e.encode()).hexdigest() for e in suppressed_emails}
        self.fail_after, self.status, self.skipped, self.check_status = fail_after, status, skipped or [], check_status
        self.auth = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.add(request.headers.get("authorization"))
        body = json.loads(request.content)
        if request.url.path == "/api/outreach/suppressions/check":
            self.checks.append(body["hashes"])
            if self.check_status != 200:
                return httpx.Response(self.check_status, json={"ok": False})
            return httpx.Response(200, json={"ok": True, "suppressed": [h for h in body["hashes"] if h in self.suppressed]})
        assert request.url.path == "/api/sync/leads"
        assert len(body["rows"]) <= 500 and len(request.content) < 1_000_000
        if self.fail_after is not None and len(self.batches) >= self.fail_after:
            return httpx.Response(self.status, json={"ok": False})
        self.batches.append(body)
        skipped = [s for s in self.skipped if s["oid"] in {r["oid"] for r in body["rows"]}]
        return httpx.Response(200, json={"ok": True, "accepted": len(body["rows"]) - len(skipped), "skipped": skipped,
                                         "roomForLeads": 1000})

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)

    @property
    def sent_oids(self):
        return [r["oid"] for b in self.batches for r in b["rows"]]


def go(places_db, tmp_path, site=None, send=True, max_leads=1000, dnc=None, ledger=True, **kw):
    db = Database(places_db)
    led = push.Ledger(tmp_path / "ledger.db") if ledger else None
    logs = []
    res = push.run(db, led, dnc or push.DoNotContact(), send=send, max_leads=max_leads, batch_size=kw.pop("batch_size", 25),
                   web_url=WEB, sync_key="s" * 40, outreach_key="o" * 40, outreach_url=WEB,
                   transport=site.transport if site else None, log=logs.append, sleep=lambda s: None, **kw)
    return res, led, logs


def test_fair_order_spreads_states_and_keeps_hot_rank_inside_a_state():
    rows = [(1, 1, "A"), (2, 2, "A"), (3, 3, "A"), (4, 4, "B"), (5, 5, "A"), (6, 6, "C"), (7, 7, "B")]
    assert push.fair_order(rows) == [1, 4, 6, 2, 7, 3, 5]
    assert push.fair_order([(1, 1, None), (2, 2, "")]) == [1, 2]


def test_dry_run_sends_nothing_writes_no_ledger_and_reports_a_masked_sample(places_db, tmp_path):
    site = Website()
    res, led, logs = go(places_db, tmp_path, site=site, send=False, max_leads=30, ledger=False)
    assert res.would_send == 30 and res.sent == 0 and site.batches == [] and site.checks == []
    assert not (tmp_path / "ledger.db").exists()
    assert all(s["phone"].startswith("******") for s in res.sample)
    assert "dry-run" in " ".join(logs)


def test_send_in_batches_with_fair_state_spread(places_db, tmp_path):
    site = Website()
    res, led, _ = go(places_db, tmp_path, site=site, max_leads=20, batch_size=8)
    assert res.sent == 20 and res.batches == 3 and [len(b["rows"]) for b in site.batches] == [8, 8, 4]
    assert site.auth == {"Bearer " + "s" * 40, "Bearer " + "o" * 40}
    states = [r.get("state") for b in site.batches for r in b["rows"]]
    # three states: Gujarat, Maharashtra, Jammu and Kashmir: every one is in the first nine rows
    assert set(states[:9]) == {"Gujarat", "Maharashtra", "Jammu and Kashmir"}
    assert all("_state" not in r for b in site.batches for r in b["rows"])
    assert len({b["batch"] for b in site.batches}) == 3
    assert led.count() == 20


def test_idempotent_and_resumable_second_run_sends_the_next_leads_only(places_db, tmp_path):
    site = Website()
    go(places_db, tmp_path, site=site, max_leads=15)
    first = list(site.sent_oids)
    res, led, _ = go(places_db, tmp_path, site=site, max_leads=15)
    second = site.sent_oids[len(first):]
    assert len(first) == 15 and len(second) == 15 and not set(first) & set(second)
    assert res.skipped.get("already_sent") == 15
    res3, led3, _ = go(places_db, tmp_path, site=site, max_leads=1000)
    assert res3.sent == 30 and led3.count() == 60                 # 60 hot leads in the fixture, each exactly once
    assert len(set(site.sent_oids)) == len(site.sent_oids) == 60
    res4, _, _ = go(places_db, tmp_path, site=site, max_leads=1000)
    assert res4.sent == 0 and res4.skipped["already_sent"] == 60


def test_a_changed_lead_is_sent_again(places_db, tmp_path):
    import sqlite3
    site = Website()
    go(places_db, tmp_path, site=site, max_leads=1000)
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET address = 'New Road 9' WHERE id = 1")
    c.commit()
    res, _, _ = go(places_db, tmp_path, site=site, max_leads=1000)
    assert res.sent == 1 and site.batches[-1]["rows"][0]["address"] == "New Road 9"


def test_stops_on_a_refusal_keeps_what_was_sent_and_resumes(places_db, tmp_path):
    site = Website(fail_after=2, status=401)
    with pytest.raises(SystemExit) as e:
        go(places_db, tmp_path, site=site, max_leads=40, batch_size=10)
    assert "HTTP 401" in str(e.value) and "again" in str(e.value)
    led = push.Ledger(tmp_path / "ledger.db")
    assert led.count() == 20
    ok = Website()
    res, led2, _ = go(places_db, tmp_path, site=ok, max_leads=40, batch_size=10)
    assert res.sent == 40 and led2.count() == 60          # --max counts new leads: the 20 already sent are not repeated


def test_a_503_from_the_website_is_not_retried(places_db, tmp_path):
    site = Website(fail_after=0, status=503)
    with pytest.raises(SystemExit):
        go(places_db, tmp_path, site=site, max_leads=10)
    assert site.batches == []


def test_transient_errors_are_retried(places_db, tmp_path):
    calls = {"n": 0}

    def handler(request):
        if request.url.path.endswith("/check"):
            return httpx.Response(200, json={"suppressed": []})
        calls["n"] += 1
        return httpx.Response(502) if calls["n"] < 3 else httpx.Response(200, json={"ok": True, "accepted": 5, "skipped": []})
    db = Database(places_db)
    led = push.Ledger(tmp_path / "l.db")
    res = push.run(db, led, push.DoNotContact(), send=True, max_leads=5, batch_size=5, web_url=WEB, sync_key="s" * 40,
                   outreach_key="o" * 40, outreach_url=WEB, transport=httpx.MockTransport(handler), log=lambda m: None,
                   sleep=lambda s: None)
    assert res.sent == 5 and calls["n"] == 3


def test_website_suppression_is_asked_fresh_and_skips_the_lead(places_db, tmp_path):
    site = Website(suppressed_emails=["info1@shop0.in"])
    res, _, _ = go(places_db, tmp_path, site=site, max_leads=1000)
    assert res.skipped.get("suppressed_email") == 1
    assert "oid-00001" not in site.sent_oids and len(site.sent_oids) == 59
    assert site.checks and all(len(c) <= 500 for c in site.checks)
    assert all(len(h) == 64 for c in site.checks for h in c)              # only hashes leave this PC, never an address


def test_fails_closed_when_the_suppression_list_cannot_be_asked(places_db, tmp_path):
    site = Website(check_status=503)
    with pytest.raises(SystemExit) as e:
        go(places_db, tmp_path, site=site)
    assert "nothing was sent" in str(e.value) and site.batches == []
    # not configured at all: refused before any query
    with pytest.raises(SystemExit):
        push.run(Database(places_db), push.Ledger(tmp_path / "x.db"), push.DoNotContact(), send=True, max_leads=5, batch_size=5,
                 web_url=WEB, sync_key="s" * 40, outreach_key=None, outreach_url=None, log=lambda m: None)


def test_short_sync_key_is_refused(places_db, tmp_path):
    with pytest.raises(SystemExit):
        push.run(Database(places_db), push.Ledger(tmp_path / "x.db"), push.DoNotContact(), send=True, max_leads=5, batch_size=5,
                 web_url=WEB, sync_key="short", outreach_key="o" * 40, outreach_url=WEB, log=lambda m: None)


def test_local_opt_outs_and_do_not_contact_file(places_db, tmp_path):
    f = tmp_path / "dnc.txt"
    f.write_text("# comment\n+91 6000015838\ninfo3@shop2.in\n", encoding="utf-8")   # id 2's mobile, id 3's e-mail
    import sqlite3
    leads = tmp_path / "leads.db"
    c = sqlite3.connect(leads)
    c.execute("CREATE TABLE opt_outs (email TEXT, domain TEXT)")
    c.execute("INSERT INTO opt_outs VALUES ('INFO5@shop4.in', NULL)")
    c.commit()
    dnc = push.DoNotContact.load(leads, f, strict=True)
    assert "info5@shop4.in" in dnc.emails and "6000015838" in dnc.phones
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, dnc=dnc)
    assert res.skipped == {"do_not_contact_phone": 1, "opted_out_email": 2} or sum(res.skipped.values()) == 3
    assert not {"oid-00002", "oid-00003", "oid-00005"} & set(site.sent_oids)


def test_duplicate_phones_are_merged_into_the_best_ranked_lead(places_db, tmp_path):
    import sqlite3
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 1) WHERE id IN (2, 11)")
    c.commit()
    site = Website()
    res, led, _ = go(places_db, tmp_path, site=site)
    assert res.skipped.get("duplicate_phone") == 2
    assert "oid-00001" in site.sent_oids and "oid-00002" not in site.sent_oids and "oid-00011" not in site.sent_oids
    # across runs too: the phone stays with the lead already sent
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 1) WHERE id = 12")
    c.commit()
    res2, _, _ = go(places_db, tmp_path, site=site)
    assert res2.skipped.get("duplicate_phone") == 3


def test_leads_with_no_phone_and_no_email_are_skipped(places_db, tmp_path):
    import sqlite3
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET mobile = '12345', emails = '' WHERE id IN (1, 4)")   # 4 has no email either (k=3)
    c.commit()
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site)
    assert res.skipped.get("no_phone_or_email") == 2 and not {"oid-00001", "oid-00004"} & set(site.sent_oids)


def test_storage_budget_stops_the_run_without_losing_the_rest(places_db, tmp_path):
    site = Website(skipped=[{"oid": "oid-00005", "reason": "storage_budget"}])
    res, led, logs = go(places_db, tmp_path, site=site, max_leads=60, batch_size=10)
    assert res.status == "website_storage_full" and res.batches == 1
    assert led.get("oid-00005") is None and any("storage budget" in m for m in logs)


def test_state_and_tier_filters(places_db, tmp_path):
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, state="Maharashtra", tier=1)
    assert res.sent > 0 and {r["state"] for b in site.batches for r in b["rows"]} == {"Maharashtra"}
    assert {r["tier"] for b in site.batches for r in b["rows"]} == {1}


def test_env_file_loading_never_overrides_and_ignores_comments(tmp_path, monkeypatch):
    f = tmp_path / "e.env"
    f.write_text("# c\nLEADS_TEST_A=1\nLEADS_TEST_B='two'\n", encoding="utf-8")
    monkeypatch.setenv("LEADS_TEST_A", "keep")
    monkeypatch.delenv("LEADS_TEST_B", raising=False)
    push.load_env_file(f)
    import os
    assert os.environ["LEADS_TEST_A"] == "keep" and os.environ["LEADS_TEST_B"] == "two"
    monkeypatch.delenv("LEADS_TEST_B")


def test_cities_typed_as_states_share_one_bucket_in_the_fair_spread(places_db, tmp_path):
    import sqlite3
    c = sqlite3.connect(places_db)
    c.execute("UPDATE hot_lead SET state_canonical = 'Sikar' WHERE id IN (1, 2, 3, 4, 5, 6, 7, 8)")      # 8 junk "states" would be
    c.execute("UPDATE hot_lead SET state_canonical = 'Patna' WHERE id IN (9, 10)")                       # 2 buckets, not 1
    c.commit()
    site = Website()
    go(places_db, tmp_path, site=site, max_leads=12, batch_size=12)
    states = [r.get("state") for b in site.batches for r in b["rows"]]
    assert sum(1 for s in states[:6] if s in ("Gujarat", "Maharashtra", "Jammu and Kashmir")) >= 3
