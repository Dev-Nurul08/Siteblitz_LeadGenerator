"""FIX-LEADS-1212: one test per review finding (1-10, 12, 13). Each one fails on the code as it was at 5dfa908."""

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.leads_service import push, serve_copy
from backend.leads_service.app import RowBudget, create_app
from backend.leads_service.store import Database, decode_cursor, BadCursor
from backend.tests.test_leads_service.test_push import WEB, Website, go

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}


def phone_of(i: int) -> str:
    return "+91" + str(6000000000 + i * 7919)


def make_leads_db(path, emails=(), domains=()):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE opt_outs (id INTEGER PRIMARY KEY, email TEXT, domain TEXT)")
    c.executemany("INSERT INTO opt_outs(email, domain) VALUES (?, ?)", [(e, None) for e in emails] + [(f"x@{d}", d) for d in domains])
    c.commit()
    c.close()
    return path


# ------------------------------------------------------------------------------------------------ finding 1
def test_1_every_phone_whatsapp_email_and_domain_is_checked(places_db, tmp_path):
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET other_mobiles = ? WHERE id = 2", (phone_of(77),))       # a second number on lead 2
    c.execute("UPDATE places SET whatsapp = ? WHERE id = 4", ("https://wa.me/" + phone_of(88).lstrip("+"),))   # whatsapp of lead 4
    c.commit()
    f = tmp_path / "dnc.txt"
    f.write_text(f"{phone_of(77)}\n{phone_of(88)}\n", encoding="utf-8")                 # neither is a primary phone
    leads = make_leads_db(tmp_path / "leads.db", domains=["shop2.in"])                  # lead 3's address domain (info3@shop2.in)
    dnc = push.DoNotContact.load(leads, f, strict=True)
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, dnc=dnc)
    sent = set(site.sent_oids)
    assert "oid-00002" not in sent and "oid-00004" not in sent                           # otherPhones and whatsapp
    assert "oid-00003" not in sent and "oid-00013" not in sent                           # domain opt-out, e-mail on shop2.in
    assert res.skipped.get("do_not_contact_phone") == 2 and res.skipped.get("opted_out_domain", 0) >= 2


def test_1_a_website_on_an_opted_out_domain_and_its_subdomains_are_blocked(places_db, tmp_path):
    leads = make_leads_db(tmp_path / "leads.db", domains=["site5.example"])
    f = tmp_path / "dnc.txt"
    f.write_text("", encoding="utf-8")
    site = Website()
    go(places_db, tmp_path, site=site, dnc=push.DoNotContact.load(leads, f, strict=True))
    assert "oid-00005" not in site.sent_oids                                             # website http://site5.example/
    d = push.DoNotContact()
    d.domains.add("shop.in")
    assert d.domain_listed("mail.shop.in") and d.domain_listed("SHOP.in") and not d.domain_listed("myshop.in")


# ------------------------------------------------------------------------------------------------ finding 2
def test_2_send_stops_when_an_opt_out_source_is_missing_or_unreadable(tmp_path):
    good_db = make_leads_db(tmp_path / "leads.db")
    good_file = tmp_path / "dnc.txt"
    good_file.write_text("", encoding="utf-8")
    push.DoNotContact.load(good_db, good_file, strict=True)                              # both there: fine
    with pytest.raises(push.DncError, match="workflow database"):
        push.DoNotContact.load(tmp_path / "missing.db", good_file, strict=True)
    with pytest.raises(push.DncError, match="do-not-contact file is missing"):
        push.DoNotContact.load(good_db, tmp_path / "missing.txt", strict=True)
    no_table = tmp_path / "other.db"
    sqlite3.connect(no_table).execute("CREATE TABLE x (a)").connection.close()
    with pytest.raises(push.DncError, match="opt_outs"):
        push.DoNotContact.load(no_table, good_file, strict=True)
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"this is not a database" * 100)
    with pytest.raises(push.DncError, match="cannot be read"):
        push.DoNotContact.load(garbage, good_file, strict=True)
    # a dry run still loads, and keeps the problems in view instead of hiding them
    soft = push.DoNotContact.load(tmp_path / "missing.db", tmp_path / "missing.txt")
    assert len(soft.problems) == 2


def test_2_run_refuses_to_send_with_a_problem_and_nothing_leaves(places_db, tmp_path):
    site = Website()
    soft = push.DoNotContact.load(tmp_path / "missing.db", tmp_path / "missing.txt")
    with pytest.raises(SystemExit) as e:
        go(places_db, tmp_path, site=site, dnc=soft)
    assert "nothing was sent" in str(e.value) and site.batches == [] and site.checks == []


def test_2_the_count_is_printed_and_every_unparsed_line_is_listed_by_number(places_db, tmp_path):
    f = tmp_path / "dnc.txt"
    f.write_text("# header\n+91 6000015838\nowner@shop.in\n@blocked.example\nbad.example\n"
                 "6000O15838\nsomeword\nowner@@typo\n0261-2345678\n+44 20 7946 0958\n12345\n", encoding="utf-8")
    leads = make_leads_db(tmp_path / "leads.db", emails=["A@b.in"])
    with pytest.raises(push.DncError, match=r"line numbers: 4, 6, 7, 8, 10, 11.*Expected format"):   # --send: stops, numbers only
        push.DoNotContact.load(leads, f, strict=True)
    dnc = push.DoNotContact.load(leads, f)
    assert len(dnc.emails) == 2 and dnc.domains == {"bad.example"} and dnc.phones == {"6000015838", "2612345678"}
    assert dnc.bad_lines == [f"dnc.txt line {n}" for n in (4, 6, 7, 8, 10, 11)]
    _, _, logs = go(places_db, tmp_path, site=Website(), send=False, ledger=False, max_leads=3, dnc=dnc)
    text = "\n".join(logs)
    assert "opt-outs loaded: 2 e-mails, 1 domains, 2 phone numbers" in text
    assert text.count("cannot be read, NOT applied") == 6 and "Expected" not in text or "expected:" in text
    assert "6000O15838" not in text and "owner@@typo" not in text and "12345" not in text      # the line numbers only, never the line


# ------------------------------------------------------------------------------------------------ finding 3
@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>login</html>"),
    httpx.Response(200, json={"ok": False, "accepted": 0, "skipped": []}),
    httpx.Response(200, json={"ok": True, "accepted": 3, "skipped": []}),            # said 3 for 25 rows
    httpx.Response(200, json={"ok": True, "accepted": 25, "skipped": [{"oid": "oid-99999", "reason": "x"}]}),
    httpx.Response(200, json={"accepted": 25, "skipped": []}),                       # no ok at all
])
def test_3_ledger_is_marked_only_when_the_website_proves_it_took_the_batch(places_db, tmp_path, answer):
    site = Website()
    site.handler_orig = site.handler

    def handler(request):
        if request.url.path == "/api/sync/leads":
            return answer
        return site.handler_orig(request)

    db = Database(places_db)
    led = push.Ledger(tmp_path / "ledger.db")
    with pytest.raises(SystemExit) as e:
        push.run(db, led, push.DoNotContact(), send=True, max_leads=50, batch_size=25, web_url=WEB, sync_key="s" * 40,
                 outreach_key="o" * 40, outreach_url=WEB, transport=httpx.MockTransport(handler), log=lambda m: None,
                 sleep=lambda s: None)
    assert "Nothing from the failed batch is marked" in str(e.value)
    assert led.count() == 0                                                              # not one lead recorded as sent


def test_3_a_correct_answer_still_marks_everything(places_db, tmp_path):
    res, led, _ = go(places_db, tmp_path, site=Website(), max_leads=50)
    assert res.sent == 50 and led.count() == 50


# ------------------------------------------------------------------------------------------------ finding 4
@pytest.mark.parametrize("web, outreach, why", [
    ("http://web.example", "https://web.example", "https"),                              # plain http to a real host
    ("https://web.example", "https://other.example", "not the host of OUTREACH_PUBLIC_BASE_URL"),
    ("https://user:pw@web.example", "https://web.example", "bare origin"),
    ("https://web.example/some/path", "https://web.example", "bare origin"),
    ("ftp://web.example", "https://web.example", "https"),
    ("http://127.0.0.1:9102", "http://127.0.0.1:9101", "not the host"),                  # the reviewer's two ports
    ("https://web.example", "http://web.example", "https"),                              # the suppression side too
])
def test_4_the_destination_must_be_https_and_the_same_host_as_the_suppression_list(places_db, tmp_path, web, outreach, why):
    site = Website()
    with pytest.raises(SystemExit) as e:
        push.run(Database(places_db), push.Ledger(tmp_path / "l.db"), push.DoNotContact(), send=True, max_leads=5, batch_size=5,
                 web_url=web, sync_key="s" * 40, outreach_key="o" * 40, outreach_url=outreach, transport=site.transport,
                 log=lambda m: None)
    assert why in str(e.value) and site.batches == [] and site.checks == []


def test_4_loopback_over_http_is_allowed_for_tests_and_the_host_is_printed(places_db, tmp_path):
    site = Website()
    db = Database(places_db)
    logs = []
    push.run(db, push.Ledger(tmp_path / "l.db"), push.DoNotContact(), send=True, max_leads=5, batch_size=5,
             web_url="http://127.0.0.1:8851", sync_key="s" * 40, outreach_key="o" * 40, outreach_url="http://127.0.0.1:8851/",
             transport=site.transport, log=logs.append, sleep=lambda s: None)
    assert any("destination: 127.0.0.1:8851" in m for m in logs) and len(site.sent_oids) == 5
    _, _, logs = go(places_db, tmp_path, site=Website(), max_leads=2)
    assert any(m.startswith("destination: web.example") for m in logs)


# ------------------------------------------------------------------------------------------------ finding 5
def test_5_garbage_without_a_key_never_uses_up_the_real_clients_allowance(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, rate_per_minute=5))
    for _ in range(60):                                                                  # 60 key-less hits from the same client
        assert c.get("/v1/places").status_code in (401, 429)
    # the real client (same address) still has its whole allowance
    assert [c.get("/v1/places?limit=1", headers=AUTH).status_code for _ in range(5)] == [200] * 5
    assert c.get("/v1/places?limit=1", headers=AUTH).status_code == 429                  # its own 6th


def test_5_wrong_keys_are_still_limited_per_client(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    codes = [c.get("/v1/stats", headers={"Authorization": "Bearer nope"}).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]


# ------------------------------------------------------------------------------------------------ finding 6
def test_6_has_phone_false_needs_a_state_city_or_category(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    r = c.get("/v1/places?hasPhone=false", headers=AUTH)
    assert r.status_code == 422 and "state, city or category" in r.json()["error"]
    assert c.get("/v1/places?hasPhone=false&tier=1", headers=AUTH).status_code == 422
    assert c.get("/v1/places?hasPhone=false&state=Gujarat", headers=AUTH).status_code == 200
    assert c.get("/v1/places?hasPhone=false&city=Surat", headers=AUTH).status_code == 200
    assert c.get("/v1/places?hasPhone=false&category=dental_clinic", headers=AUTH).status_code == 200
    assert c.get("/v1/places?hasPhone=true", headers=AUTH).status_code == 200


# ------------------------------------------------------------------------------------------------ finding 7
@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace an open file")
def test_7_the_build_fails_in_a_second_when_the_service_holds_the_copy_open(places_db, tmp_path):
    out = tmp_path / "serve.db"
    serve_copy.build(Database(places_db), out, log=lambda m: None)
    holder = sqlite3.connect(out)                                                        # the running service's connection
    holder.execute("SELECT count(*) FROM hot").fetchone()
    try:
        with pytest.raises(serve_copy.ServeCopyInUse, match="Stop it first"):
            serve_copy.build(Database(places_db), out, log=lambda m: None)
        assert out.is_file() and not out.with_name(out.name + ".probe").exists()          # the copy is untouched
        assert not out.with_suffix(".building").exists()                                  # and no 400 MB of work was started
    finally:
        holder.close()
    assert serve_copy.build(Database(places_db), out, log=lambda m: None) == 60            # once released it works


# ------------------------------------------------------------------------------------------------ finding 8
def test_8_the_default_is_30_a_minute_and_the_limits_come_from_the_environment(places_db, monkeypatch):
    monkeypatch.delenv("LEADS_RATE_PER_MINUTE", raising=False)
    monkeypatch.delenv("LEADS_DAILY_ROW_BUDGET", raising=False)
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    codes = [c.get("/v1/places?limit=1", headers=AUTH).status_code for _ in range(31)]
    assert codes == [200] * 30 + [429]
    monkeypatch.setenv("LEADS_RATE_PER_MINUTE", "3")
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    assert [c.get("/v1/places?limit=1", headers=AUTH).status_code for _ in range(4)] == [200, 200, 200, 429]
    monkeypatch.setenv("LEADS_RATE_PER_MINUTE", "not a number")                          # a typo falls back, never switches it off
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    assert [c.get("/v1/places?limit=1", headers=AUTH).status_code for _ in range(31)][-1] == 429


def test_8_the_daily_row_budget_stops_a_key_and_survives_a_restart(places_db, tmp_path, monkeypatch):
    monkeypatch.setenv("LEADS_DAILY_ROW_BUDGET", "25")
    f = tmp_path / "budget.json"
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, rate_per_minute=1000, budget_path=f))
    assert c.get("/v1/places?limit=20", headers=AUTH).status_code == 200                # 20 rows
    assert c.get("/v1/places?limit=20", headers=AUTH).status_code == 200                # 40 rows: the one that crosses is served
    r = c.get("/v1/places?limit=20", headers=AUTH)
    assert r.status_code == 429 and "budget" in r.json()["error"] and int(r.headers["Retry-After"]) >= 60
    assert c.get("/v1/stats", headers=AUTH).status_code == 200                           # stats returns no rows: not a budget matter
    assert KEY not in f.read_text(encoding="utf-8")
    again = TestClient(create_app(places_db, key_getter=lambda: KEY, rate_per_minute=1000, budget_path=f))   # service restarted
    assert again.get("/v1/places?limit=1", headers=AUTH).status_code == 429
    assert again.get("/health").status_code == 200


def test_8_the_budget_starts_again_the_next_utc_day():
    day = ["2026-12-12"]
    b = RowBudget(10, today=lambda: day[0])
    b.add("k", 10)
    assert b.exhausted("k")
    day[0] = "2026-12-13"
    assert not b.exhausted("k") and b.used("k") == 0


# ------------------------------------------------------------------------------------------------ finding 9
def test_9_a_lead_skipped_for_an_opt_out_blocks_its_phone_for_the_others(places_db, tmp_path):
    c = sqlite3.connect(places_db)
    # lead 1 (e-mail info1@shop0.in, opted out) shares its number with leads 11 (better ranked later in the list) and 21
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 1) WHERE id IN (11, 21)")
    c.commit()
    leads = make_leads_db(tmp_path / "leads.db", emails=["info1@shop0.in"])
    f = tmp_path / "dnc.txt"
    f.write_text("", encoding="utf-8")
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, dnc=push.DoNotContact.load(leads, f, strict=True))
    assert not {"oid-00001", "oid-00011", "oid-00021"} & set(site.sent_oids)
    assert res.skipped.get("opted_out_email") == 1 and res.skipped.get("phone_of_opted_out_lead") == 2


def test_9_a_better_ranked_lead_already_chosen_is_taken_back(places_db, tmp_path):
    c = sqlite3.connect(places_db)
    c.execute("UPDATE hot_lead SET hot_rank = hot_rank + 100 WHERE id = 1")             # the opted-out lead now ranks AFTER lead 11
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 1) WHERE id = 11")
    c.commit()
    leads = make_leads_db(tmp_path / "leads.db", emails=["info1@shop0.in"])
    f = tmp_path / "dnc.txt"
    f.write_text("", encoding="utf-8")
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, dnc=push.DoNotContact.load(leads, f, strict=True))
    assert "oid-00011" not in site.sent_oids and "oid-00001" not in site.sent_oids
    assert res.skipped.get("phone_of_opted_out_lead") == 1


# ------------------------------------------------------------------------------------------------ finding 10
def b64(obj) -> str:
    import base64
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


@pytest.mark.parametrize("cursor", [b64({"m": "p", "k": 2 ** 63}), b64({"m": "p", "k": 2 ** 70}), b64([]), b64(5), b64("x"),
                                    b64({"m": "p", "k": -1}), b64({"m": "p", "k": True}), "é" * 10])
def test_10_a_strange_cursor_is_a_422_not_a_500(places_db, cursor):
    with pytest.raises(BadCursor):
        decode_cursor(cursor, "p")
    c = TestClient(create_app(places_db, key_getter=lambda: KEY), raise_server_exceptions=False)
    assert c.get("/v1/places", params={"after": cursor}, headers=AUTH).status_code == 422


@pytest.mark.parametrize("param", ["q", "state", "city", "category", "after"])
def test_10_a_nul_character_is_a_422_not_a_500(places_db, param):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY), raise_server_exceptions=False)
    r = c.get("/v1/places", params={param: "sh\x00ree"}, headers=AUTH)
    assert r.status_code == 422, r.text


# ------------------------------------------------------------------------------------------------ finding 12
def test_12_head_health_slash_and_auth_before_validation(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY))
    assert c.head("/health").status_code == 200
    assert c.get("/v1/places/", headers=AUTH).status_code == 404                           # no 307 to the real route
    r = c.get("/v1/places?limit=9999")                                                    # no key + bad parameter
    assert r.status_code == 401 and "limit" not in r.text and "detail" not in r.json()
    assert c.get("/v1/places?limit=9999", headers=AUTH).status_code == 422                 # with the key it is validated


# ------------------------------------------------------------------------------------------------ finding 13
def test_13_the_ledger_hash_is_salted_and_an_old_ledger_keeps_working(tmp_path):
    led = push.Ledger(tmp_path / "a.db")
    h = led.phone_hash("+916000015838")
    assert h != hashlib.sha256(b"+916000015838").hexdigest() and len(led.salt) == 32
    assert push.Ledger(tmp_path / "a.db").phone_hash("+916000015838") == h                # same salt on the next run
    old = tmp_path / "old.db"                                                             # a ledger written before the salt existed
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE pushed (oid TEXT PRIMARY KEY, phone_hash TEXT, payload_hash TEXT NOT NULL, hot_rank INTEGER, "
              "state TEXT, batch TEXT NOT NULL, pushed_at TEXT NOT NULL)")
    c.execute("INSERT INTO pushed VALUES ('o1', 'x', 'y', 1, 'S', 'b', 't')")
    c.commit()
    c.close()
    assert push.Ledger(old).phone_hash("+916000015838") == hashlib.sha256(b"+916000015838").hexdigest()


def test_13_a_batch_over_the_body_limit_is_split_not_refused(places_db, tmp_path):
    rows = [{"oid": f"o{i}", "name": "x" * 1000} for i in range(30)]
    parts = list(push.split_batches(rows, 500, max_bytes=10_000))
    assert len(parts) > 1 and sum(len(p) for p in parts) == 30
    assert all(len(json.dumps({"batch": "b", "rows": p}).encode()) < 10_000 for p in parts)
    assert [r["oid"] for p in parts for r in p] == [r["oid"] for r in rows]               # order kept, nothing lost
    assert [len(p) for p in push.split_batches(rows, 7)] == [7, 7, 7, 7, 2]               # the row limit still applies


def test_13_the_stop_hook_runs_on_a_clean_shutdown(places_db):
    stopped = []
    with TestClient(create_app(places_db, key_getter=lambda: KEY, on_stop=lambda: stopped.append(1))) as c:
        assert c.get("/health").status_code == 200 and stopped == []
    assert stopped == [1]


# ================================================================================================ round 2 (review of 625e4f7)
def dnc_file(tmp_path, text):
    f = tmp_path / "dnc.txt"
    f.write_text(text, encoding="utf-8")
    return f


# ---- 1 (high): a strict file format, notes only after "#"
def test_r2_1_entries_with_a_hash_note_are_understood(places_db, tmp_path):
    f = dnc_file(tmp_path, f"{phone_of(5)}  # Ramesh Patel\n+91 {phone_of(6)[3:8]} {phone_of(6)[8:]}   # asked on 3 Dec\n"
                           "info9@shop8.in # wrote back, stop\nexample.org  # a comment\n\n   \n# only a comment\n")
    dnc = push.DoNotContact.load(make_leads_db(tmp_path / "leads.db"), f, strict=True)       # nothing unreadable
    assert dnc.phones == {phone_of(5)[3:], phone_of(6)[3:]}
    assert dnc.emails == {"info9@shop8.in"} and dnc.domains == {"example.org"} and dnc.bad_lines == []
    site = Website()
    go(places_db, tmp_path, site=site, dnc=dnc)
    assert not {"oid-00005", "oid-00006", "oid-00009"} & set(site.sent_oids)                 # phone of 5 and 6, e-mail of 9


def test_r2_1_a_line_that_cannot_be_read_stops_the_send_before_the_first_request(places_db, tmp_path):
    f = dnc_file(tmp_path, f"{phone_of(5)}\nRamesh Patel 9000000012\n")                      # the number is not alone on its line
    leads = make_leads_db(tmp_path / "leads.db")
    with pytest.raises(push.DncError) as e:
        push.DoNotContact.load(leads, f, strict=True)
    assert "line numbers: 2" in str(e.value) and "Expected format" in str(e.value)
    assert "9000000012" not in str(e.value) and "Ramesh" not in str(e.value)
    soft = push.DoNotContact.load(leads, f)                                                   # a caller that skipped strict
    site = Website()
    with pytest.raises(SystemExit) as e2:
        go(places_db, tmp_path, site=site, dnc=soft)
    assert "nothing was sent" in str(e2.value) and site.batches == [] and site.checks == []
    assert "9000000012" not in str(e2.value) and "Expected format" in str(e2.value)


# The reviewer's 30 lines (C:/wt/tmp/rv-leads/lines.py): each is either BLOCKED (one valid entry: the keys it must produce) or
# STOPS the send (None). There is no third result: never silently ignored, never half-read.
REVIEWER_LINES = [
    ("9876543210", ["9876543210"]),
    ("+91 98765 43210", ["9876543210"]),
    ("098765 43210", ["9876543210"]),
    ("+91-98765-43210 (Ramesh Patel)", None),                 # a note without "#"
    ("Ramesh Patel 9876543210", None),
    ("9876543210, 9000000005", None),                         # two entries on one line
    ("9876543210 / 9000000005", None),
    ("9876543210 and 9000000005", None),
    ("9876543210 2024", None),                                # a year glued to the number
    ("9876543210 (2024)", None),
    ("9876543210 - asked on 03-12-2026", None),
    ("9876543210 - 03-12-2026", None),
    ("9876543210 12 Dec", None),
    ("9876543210 396001", None),                              # a PIN code after the number
    ("9876543210 PIN 396001", None),
    ("0261 2345678", ["2612345678"]),                         # STD landline, 0 prefix
    ("+91 261 2345678 (landline)", None),
    ("9876543210\tRamesh", None),
    ("\u096f\u096e\u096d\u096c\u096b\u096a\u0969\u0968\u0967\u0966", ["9876543210"]),   # Devanagari digits
    ("\u0ae6\u0ae7 9876543210", None),                       # Gujarati digits glued to a number: 12 digits, not 91 / 0
    ("\u0930\u092e\u0947\u0936 \u092a\u091f\u0947\u0932 9876543210", None),   # a Devanagari name first
    ("9876543210 \u0930\u092e\u0947\u0936", None),         # a Devanagari name after
    ("9876543210;9000000005", None),
    ("98765-43210-", ["9876543210"]),                         # stray dash: ignored like any dash
    ("call 9876543210", None),
    ("owner@shop.in 9876543210", None),                       # e-mail and number in one line
    ("Owner@Shop.IN - asked 3 Dec", None),
    ("shop.in (closed)", None),
    ("www.shop.in/contact", None),
    ("98765 43210 90000 00027", None),                        # a second number
]
REVIEWER_LINES_EXTRA = [                                      # the entry kinds the format allows, and the near-misses
    ("owner@shop.in", ["email:owner@shop.in"]), ("OWNER@Shop.IN  # asked 3 Dec", ["email:owner@shop.in"]),
    ("shop.in", ["domain:shop.in"]), ("www.shop.in  # closed", ["domain:shop.in"]),
    ("https://shop.in/page", None), ("12345", None), ("@shop.in", None), ("+", None), ("98765432101", None),
    ("\u0aea\u0aeb\u0ae6\u0ae7\u0ae8\u0ae9\u0aea\u0aeb\u0aec\u0aed", ["4501234567"]),       # Gujarati digits alone
    ("\u0663\u0664 9876543210", None),                       # Arabic-Indic digits are not converted: stop, never guess
]


@pytest.mark.parametrize("line, need", REVIEWER_LINES + REVIEWER_LINES_EXTRA, ids=lambda v: None)
def test_r2_1_the_reviewers_lines_are_blocked_or_stop_never_ignored(tmp_path, line, need):
    leads = make_leads_db(tmp_path / "leads.db")
    f = dnc_file(tmp_path, "# header\n" + line + "\n")                                       # the line is line 2
    if need is None:
        with pytest.raises(push.DncError, match=r"line numbers: 2\b.*Expected format"):
            push.DoNotContact.load(leads, f, strict=True)
        soft = push.DoNotContact.load(leads, f)
        assert soft.bad_lines == ["dnc.txt line 2"] and not (soft.phones or soft.emails or soft.domains)
    else:
        d = push.DoNotContact.load(leads, f, strict=True)
        got = set(d.phones) | {"email:" + e for e in d.emails} | {"domain:" + x for x in d.domains}
        assert got == set(need) and d.bad_lines == []


def test_r2_1_the_reviewers_table_has_30_lines():
    assert len(REVIEWER_LINES) == 30


def test_r2_1_a_file_with_many_bad_lines_lists_every_number_once(tmp_path):
    f = dnc_file(tmp_path, "".join(f"{line}\n" for line, _ in REVIEWER_LINES))                 # valid and invalid lines mixed
    expect = [n for n, (_, need) in enumerate(REVIEWER_LINES, 1) if need is None]
    assert len(expect) == 24
    with pytest.raises(push.DncError) as e:
        push.DoNotContact.load(make_leads_db(tmp_path / "leads.db"), f, strict=True)
    assert f"line numbers: {', '.join(map(str, expect))})." in str(e.value)


# ---- 2 (medium): an opted-out lead past the --max cutoff still blocks the numbers it shares
@pytest.mark.parametrize("max_leads", [3, 1000])
def test_r2_2_a_shared_number_is_blocked_whatever_max_is(places_db, tmp_path, max_leads):
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 59) WHERE id = 1")   # 1 ranks first, 59 near the end
    c.commit()
    leads = make_leads_db(tmp_path / "leads.db", emails=["info59@shop8.in"])                         # lead 59 is opted out by e-mail
    site = Website()
    res, _, logs = go(places_db, tmp_path, site=site, max_leads=max_leads,
                      dnc=push.DoNotContact.load(leads, dnc_file(tmp_path, ""), strict=True))
    assert "oid-00001" not in site.sent_oids and "oid-00059" not in site.sent_oids                    # shares 59's phone
    assert any("opt-out scan:" in m and "match an opt-out" in m for m in logs)
    assert res.skipped.get("phone_of_opted_out_lead", 0) >= 1


@pytest.mark.parametrize("max_leads", [3, 1000])
def test_r2_2_a_shared_email_is_blocked_whatever_max_is(places_db, tmp_path, max_leads):
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET emails = 'info59@shop8.in' WHERE id = 1")                           # 1 shows 59's address
    c.commit()
    dnc = push.DoNotContact.load(make_leads_db(tmp_path / "leads.db"), dnc_file(tmp_path, phone_of(59) + "\n"), strict=True)
    site = Website()
    res, _, _ = go(places_db, tmp_path, site=site, max_leads=max_leads, dnc=dnc)                      # 59 is opted out by PHONE
    assert "oid-00001" not in site.sent_oids and "oid-00059" not in site.sent_oids
    assert res.skipped.get("email_of_opted_out_lead", 0) >= 1


def test_r2_2_the_scan_reads_the_serving_copy_when_it_matches_and_gives_the_same_answer(places_db, tmp_path):
    serve = tmp_path / "serve.db"
    serve_copy.build(Database(places_db), serve, log=lambda m: None)
    c = sqlite3.connect(places_db)
    c.execute("UPDATE places SET mobile = (SELECT mobile FROM places WHERE id = 59) WHERE id = 1")
    c.commit()
    leads = make_leads_db(tmp_path / "leads.db", emails=["info59@shop8.in"])
    dnc = push.DoNotContact.load(leads, dnc_file(tmp_path, ""), strict=True)
    # the copy was built BEFORE the update above: its stamp still matches (same load), so it is used; lead 59 is in it
    logs = []
    nums, mails = push.scan_opted_out(Database(places_db), dnc, serve, logs.append)
    assert push.phone_key(phone_of(59)) in nums and "info59@shop8.in" in mails
    assert not any("no matching serving copy" in m for m in logs)
    nums2, mails2 = push.scan_opted_out(Database(places_db), dnc, tmp_path / "missing.db", logs.append)    # the slow path agrees
    assert (nums2, mails2) == (nums, mails) and any("no matching serving copy" in m for m in logs)
    assert push.scan_opted_out(Database(places_db), push.DoNotContact(), serve, logs.append) == (set(), set())   # nobody listed: no scan


# ---- 3 (medium): hasPhone=false is answered at once
def test_r3_has_phone_false_with_a_filter_is_an_empty_page_without_touching_the_table(places_db, monkeypatch):
    app = create_app(places_db, key_getter=lambda: KEY)

    def boom(*a, **k):
        raise AssertionError("the table must not be queried")
    monkeypatch.setattr(app.state.store, "page", boom)
    c = TestClient(app, raise_server_exceptions=False)
    for q in ("state=Gujarat", "category=dental_clinic", "city=Surat&tier=1"):
        r = c.get(f"/v1/places?hasPhone=false&{q}", headers=AUTH)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["items"] == [] and body["total"] == 0 and body["next"] is None and body["ok"] is True
    assert c.get("/v1/places?hasPhone=false&state=Gujarat&after=abc", headers=AUTH).json()["total"] is None   # first page only
    assert c.get("/v1/places?hasPhone=false", headers=AUTH).status_code == 422                                  # still needs a filter


# ---- 4 (low): e-mail case, exit code, stats under a used-up budget
def test_r4_emails_are_compared_in_lower_case_on_both_sides():
    d = push.DoNotContact()
    d.emails.add("owner@shop.in")
    assert d.hits({"emails": ["OWNER@Shop.IN"]}) == "opted_out_email"
    assert d.hits({"emails": [" Owner@shop.in "]}) == "opted_out_email"
    assert d.hits({"emails": ["other@shop.in"]}) is None


def test_r4_a_site_that_refuses_every_lead_is_not_a_success(places_db, tmp_path):
    every = [{"oid": f"oid-{i:05d}", "reason": "invalid"} for i in range(1, 61)]
    res, led, logs = go(places_db, tmp_path, site=Website(skipped=every), max_leads=20, batch_size=10)
    assert res.sent == 0 and res.rejected == 20 and res.status == "all_refused" and led.count() == 0
    assert any("refused all 20" in m for m in logs)
    ok, _, _ = go(places_db, tmp_path, site=Website(), max_leads=5)
    assert ok.status == "ok"
    import importlib.util
    spec = importlib.util.spec_from_file_location("push_hot_cli", Path(__file__).resolve().parents[3] / "scripts" / "push_hot.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(cli.push, "run", lambda *a, **k: res)
        monkey.setattr(cli, "Database", lambda p: None)
        monkey.setenv("LEADS_SYNC_KEY", "s" * 40)
        monkey.setenv("SITEBLITZ_MAIN_CHECKOUT", str(tmp_path))          # never read the real .env in a test
        code = cli.main(["--send", "--ledger", str(tmp_path / "cli.db"), "--dnc-file", str(dnc_file(tmp_path, "")),
                         "--leads-db", str(make_leads_db(tmp_path / "cli-leads.db")), "--web-url", WEB, "--env-file",
                         str(tmp_path / "none.env")])
    finally:
        monkey.undo()
    assert code == 3


def test_r4_stats_still_answers_when_the_daily_row_budget_is_used_up(places_db):
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, rate_per_minute=1000, daily_row_budget=5))
    assert c.get("/v1/places?limit=10", headers=AUTH).status_code == 200
    assert c.get("/v1/places?limit=1", headers=AUTH).status_code == 429
    assert c.get("/v1/stats", headers=AUTH).status_code == 200
