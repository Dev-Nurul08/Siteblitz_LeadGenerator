"""Lead Profile inputs and the Qwen scan job (KUND-1214). Every business, number and address here is invented."""

import base64
import io
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.leads_service import kundali, kundali_job, push
from backend.leads_service.app import create_app
from backend.leads_service.store import Database

PHONE = "+91 90000 00000"
OTHER = "90000-11111"
EMAIL = "clinic@example.invalid"
KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}

OLD_SITE = f"""<html><head><title>Example Smile Clinic</title>
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"Dentist","name":"Example Smile Clinic",
"aggregateRating":{{"@type":"AggregateRating","ratingValue":"4.7","reviewCount":"38"}}}}</script>
<script>var phone="{PHONE}";</script></head><body>
<h1>Welcome To Example Smile Clinic</h1><a>Book an Appointment</a>
<p>Dr. Asha Rao has been engaged in private dental practice since 2009.</p>
<p>Call {PHONE} or {OTHER} or write to {EMAIL}</p>
<p>&copy; 2019 Example Smile Clinic | Developed by Example Web Co.</p></body></html>"""


def make_lead(root: Path, oid: str, rank: int = 1, old_site: bool = True, photo: bool = True, mobile: str = PHONE) -> Path:
    folder = root / oid
    folder.mkdir(parents=True)
    lead = {
        "overture_id": oid, "tier": 1, "hot_score": 90, "hot_rank": rank, "signal": "domain_not_resolving",
        "name": f"Example Smile Clinic {rank}", "category": "dental_clinic", "address": f"1 Example Road, call {PHONE}",
        "city": "Exampleton", "state": "Example State", "pincode": "000000",
        "map_link": "https://www.google.com/maps/search/?api=1&query=0,0", "map_confidence": 0.98,
        "mobile": mobile, "other_phones": [OTHER], "whatsapp": [mobile], "emails": [EMAIL],
        "socials": {"facebook": "https://www.facebook.com/example.smile"},
        "website": {"listed": "http://www.example-smile.invalid/", "status": "dead", "note": "Domain has no DNS record",
                    "reason": "domain_not_resolving"},
        "rating": None, "review_count": None, "source": "Overture Maps Places 2026-10-21.0 + SiteBlitz website visits",
        "fetched_at": "2026-12-04T07:14:54+00:00",
        "photos": [{"file": "01_facebook_profile.png", "kind": "facebook_profile", "source": "facebook page 1", "url": "https://x"}],
        "logo": "01_facebook_profile.png",
        "archive_snapshot": {"url": "https://web.archive.org/web/20250212000000/https://www.example-smile.invalid/",
                             "date": "2025-02-12"},
        "details": {"about": f"A family dental practice. WhatsApp {PHONE}.", "services": ["General Dentistry"],
                    "people": ["Dr. Asha Rao (Dentist)"], "year_established": "2009",
                    "timings": "Mon - Fri: 9:00 AM - 8:00 PM", "phone_numbers": [PHONE], "emails": [EMAIL],
                    "source": "https://web.archive.org/web/20250212000000/https://www.example-smile.invalid/"},
    }
    (folder / "lead.json").write_text(json.dumps(lead), encoding="utf-8")
    if old_site:
        (folder / "old_site.html").write_text(OLD_SITE, encoding="utf-8")
    if photo:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (640, 640), (200, 30, 40)).save(buf, "PNG")
        (folder / "01_facebook_profile.png").write_bytes(buf.getvalue())
    return folder


ANSWER = {
    "business_in_one_line": "A dental clinic.",
    "photos": [{"file": "01_facebook_profile.png", "shows": "A red square.", "fit_for_website": "unclear", "why": "plain"}],
    "website_problems": [{"problem": "Old footer year.", "evidence_quote": "2019 Example Smile Clinic"}],
    "strengths_to_mention": [{"point": "Since 2009.", "evidence_quote": "engaged in private dental practice since 2009"}],
    "likely_customer_questions": [{"question": "Can I book?", "basis": "Book an Appointment"}],
    "do_not_say": [{"point": "Do not claim the site is live.", "reason": "no DNS"}],
}


class ModelServer:
    """A pretend Ollama server: /api/tags lists the model, /api/chat answers ANSWER (or fails as told)."""

    def __init__(self, models=(kundali.MODEL,), chat_status=200, content=None, fail_chats=0):
        self.models, self.chat_status, self.content, self.fail_chats = models, chat_status, content, fail_chats
        self.chats, self.auth = [], set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.add(request.headers.get("authorization"))
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        self.chats.append(body)
        if self.fail_chats:
            self.fail_chats -= 1
            raise httpx.ConnectError("gone")
        if self.chat_status != 200:
            return httpx.Response(self.chat_status, json={"error": "x"})
        content = self.content if self.content is not None else json.dumps(ANSWER)
        return httpx.Response(200, json={"model": kundali.MODEL, "message": {"content": content}, "total_duration": 2_000_000_000,
                                         "prompt_eval_count": 900, "eval_count": 300})

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)


def job(root, server, tmp_path, **kw):
    kw.setdefault("dnc", push.DoNotContact())                                   # an empty do-not-contact list
    logs = []
    res = kundali_job.run_job(root, transport=server.transport, server=("https://model.example", "m" * 30),
                              state_path=tmp_path / "state.json", lock_path=tmp_path / "scan.lock", log=logs.append, **kw)
    return res, logs


# ------------------------------------------------------------------------------------------ masking and facts
def test_mask_hides_numbers_and_emails_but_keeps_years_and_dates():
    t = kundali.mask(f"Since 2009, open 9:00-20:00 on 12-02-2025. Call {PHONE}, {OTHER} or 9000022222, mail {EMAIL}.")
    assert "2009" in t and "9:00-20:00" in t and "12-02-2025" in t
    assert t.count("<phone>") == 3 and "<email>" in t and "90000" not in t and "@" not in t


def test_old_site_rating_reads_the_sites_own_aggregate_rating_only():
    assert kundali.old_site_rating(OLD_SITE) == {"value": 4.7, "best": 5.0, "count": 38}
    assert kundali.old_site_rating("<p>4.9 stars from 120 reviews</p>") is None        # widget text is not read
    assert kundali.old_site_rating('<script type="application/ld+json">{bad json</script>') is None
    assert kundali.old_site_rating('<script type="application/ld+json">{"aggregateRating":{"ratingValue":"9","bestRating":"5"}}</script>') is None


def test_facts_drop_every_number_and_email_and_keep_only_flags(tmp_path):
    folder = make_lead(tmp_path, "lead-a")
    facts = kundali.facts_of(json.loads((folder / "lead.json").read_text(encoding="utf-8")))
    text = json.dumps(facts)
    assert facts["has_mobile"] and facts["has_email"] and facts["has_whatsapp"]
    for k in ("mobile", "other_phones", "whatsapp", "emails"):
        assert k not in facts
    assert "phone_numbers" not in facts["details"] and "emails" not in facts["details"]
    assert "90000" not in text and "@example" not in text and "<phone>" in facts["address"]


def test_a_whatsapp_link_listed_as_the_website_is_masked_and_the_description_keeps_whose_words(tmp_path):
    folder = make_lead(tmp_path, "lead-wa")
    lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
    lead["website"] = {"listed": "https://wa.me/919000000000", "reason": "whatsapp_only"}
    lead["description"] = {"text": "Family dental care.", "source": "https://www.example-smile.invalid/", "from": "own site"}
    facts = kundali.facts_of(lead)
    assert "9000000000" not in json.dumps(facts) and "<phone>" in facts["website"]["listed"]
    assert facts["description"] == {"text": "Family dental care.", "source": "https://www.example-smile.invalid/", "from": "own site"}


def test_inputs_hold_no_contact_value_anywhere_and_a_small_thumbnail(tmp_path):
    folder = make_lead(tmp_path, "lead-a")
    inputs = kundali.build_inputs(folder, {"model": kundali.MODEL, "answer": ANSWER})
    text = json.dumps({k: v for k, v in inputs.items() if k != "photo"})
    assert "90000" not in text and "11111" not in text and EMAIL not in text
    assert kundali.contact_leaks(inputs, json.loads((folder / "lead.json").read_text(encoding="utf-8"))) == 0
    assert "<phone>" in inputs["old_site_text"] and "<email>" in inputs["evidence"]
    assert "var phone" not in inputs["old_site_text"]                       # scripts are not page text
    assert "Dr. Asha Rao has been engaged in private dental practice since 2009." in inputs["old_site_text"]
    assert inputs["old_site_rating"] == {"value": 4.7, "best": 5.0, "count": 38}
    assert inputs["photo"].startswith("data:image/jpeg;base64,") and len(inputs["photo"]) <= kundali.MAX_THUMB_BYTES
    assert inputs["v"] == kundali.VERSION and len(inputs["inputs_hash"]) == 24


def test_a_leak_the_mask_misses_stops_the_write(tmp_path, monkeypatch):
    folder = make_lead(tmp_path, "lead-a")
    monkeypatch.setattr(kundali, "mask", lambda t: t)                     # pretend the mask broke
    with pytest.raises(ValueError, match="contact value"):
        kundali.build_inputs(folder, None)


# ------------------------------------------------------------------------------------------ the model call
def test_offline_or_missing_model_stops_before_anything_is_sent(tmp_path):
    make_lead(tmp_path / "hot", "lead-a")
    for server in (ModelServer(models=("other:7b",)),):
        with pytest.raises(kundali.ModelOffline):
            job(tmp_path / "hot", server, tmp_path)
        assert server.chats == []
    dead = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))
    with pytest.raises(kundali.ModelOffline):
        kundali_job.run_job(tmp_path / "hot", transport=dead, server=("https://model.example", "m" * 30),
                            state_path=tmp_path / "s.json", lock_path=tmp_path / "l.lock", log=lambda s: None)
    assert not (tmp_path / "hot" / "lead-a" / kundali.INPUTS_FILE).exists()


def test_the_model_gets_masked_evidence_and_the_photos(tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "lead-a")
    server = ModelServer()
    res, _ = job(root, server, tmp_path)
    assert res.scanned == 1
    sent = json.dumps(server.chats[0])
    assert "90000" not in sent.replace(server.chats[0]["messages"][1]["images"][0], "") and EMAIL not in sent
    assert server.chats[0]["model"] == kundali.MODEL and len(server.chats[0]["messages"][1]["images"]) == 1
    assert server.auth == {"Bearer " + "m" * 30}
    out = json.loads((root / "lead-a" / kundali.INPUTS_FILE).read_text(encoding="utf-8"))
    assert out["scan"]["model"] == kundali.MODEL and out["scan"]["requested_at"].endswith("Z")
    assert out["scan"]["photos_sent"] == ["01_facebook_profile.png"] and out["scan"]["answer"] == ANSWER
    assert json.loads((root / kundali.INDEX_FILE).read_text(encoding="utf-8")) == {"lead-a": out["inputs_hash"]}


# ------------------------------------------------------------------------------------------ the job
def test_order_is_assigned_list_then_website_then_hot_rank_and_capped_at_50(tmp_path):
    root = tmp_path / "hot"
    for i in range(1, 61):
        make_lead(root, f"lead-{i:02d}", rank=i, old_site=False, photo=False)
    (root / "hot_leads.csv").write_text("hot_rank,overture_id\n" + "".join(f"{i},lead-{i:02d}\n" for i in range(1, 61)),
                                        encoding="utf-8")
    ledger = tmp_path / "ledger.db"
    led = push.Ledger(ledger)
    led.mark([("lead-40", None, "h", 40, "X"), ("lead-30", None, "h", 30, "X")], "b1")
    led.close()
    oids = tmp_path / "assigned.txt"
    oids.write_text("oid\nlead-55\nlead-55\nnot-a-folder\n../evil\n", encoding="utf-8")
    res, logs = job(root, ModelServer(), tmp_path, dry_run=True, max_leads=500, oids_file=oids, ledger=ledger)
    assert res.picked == 50 and res.status == "dry-run"
    assert [line.split()[3] for line in logs[:4]] == ["lead-55", "lead-30", "lead-40", "lead-01"]
    assert "assigned list" in logs[0] and "on the website" in logs[1] and "hot rank" in logs[3]
    assert not list(root.glob("*/kundali.json"))                                   # a dry run writes nothing


def test_resume_after_a_stop_continues_with_the_next_due_lead(tmp_path):
    root = tmp_path / "hot"
    for i in range(1, 6):
        make_lead(root, f"lead-{i}", rank=i, old_site=False, photo=False)
    first, _ = job(root, ModelServer(), tmp_path, max_leads=2)
    assert first.scanned == 2
    server = ModelServer()
    second, _ = job(root, server, tmp_path, max_leads=50)
    assert second.scanned == 3 and len(server.chats) == 3                         # the two done leads are not sent again
    third, logs = job(root, ModelServer(), tmp_path)
    assert third.picked == 0 and "nothing is due" in logs[-1]
    # a lead whose data changed is due again
    lj = root / "lead-2" / "lead.json"
    lj.write_text(lj.read_text(encoding="utf-8").replace("Exampleton", "Other Town"), encoding="utf-8")
    fourth, _ = job(root, ModelServer(), tmp_path)
    assert fourth.scanned == 1


def test_two_failed_requests_in_a_row_stop_the_run_and_three_failures_give_a_profile_without_scan(tmp_path):
    root = tmp_path / "hot"
    for i in range(1, 4):
        make_lead(root, f"lead-{i}", rank=i, old_site=False, photo=False)
    server = ModelServer(fail_chats=99)
    res, logs = job(root, server, tmp_path)
    assert res.status == "model_server_stopped_answering" and len(server.chats) == 2 and res.scanned == 0
    job(root, ModelServer(fail_chats=99), tmp_path)
    res3, _ = job(root, ModelServer(content="not json"), tmp_path)                 # a bad answer is a failure, not a stop
    out = json.loads((root / "lead-1" / kundali.INPUTS_FILE).read_text(encoding="utf-8"))
    assert "scan" not in out and "failed 3 times" in out["scan_error"]
    assert res3.written_without_scan >= 1
    later, logs = job(root, ModelServer(), tmp_path, dry_run=True)
    assert later.picked == 1 and "lead-3" in logs[0]                            # lead-1 and lead-2 are not retried


def test_a_second_copy_does_not_start_and_a_stale_lock_is_taken_over(tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "lead-1", old_site=False, photo=False)
    lock = tmp_path / "scan.lock"
    import os
    lock.write_text(str(os.getpid()), encoding="ascii")                         # this very process holds it
    with pytest.raises(kundali_job.AlreadyRunning):
        job(root, ModelServer(), tmp_path)
    lock.write_text("999999", encoding="ascii")                                 # a process that is gone
    res, _ = job(root, ModelServer(), tmp_path)
    assert res.scanned == 1 and not lock.exists()


# ------------------------------------------------------------------------------------------ read side
def test_profile_store_reads_indexed_inputs_only(tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "lead-1", old_site=False, photo=False)
    make_lead(root, "lead-2", old_site=False, photo=False)
    job(root, ModelServer(), tmp_path, max_leads=1)
    store = kundali.ProfileStore(root, dnc=push.DoNotContact())
    assert store.get("lead-1")["lead"]["overture_id"] == "lead-1"
    assert store.get("lead-2") is None and store.get("../lead-1") is None and store.get(None) is None
    assert store.oids() == {"lead-1"}


def test_push_hot_carries_the_profile_and_resends_a_lead_once_its_profile_exists(places_db, tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "oid-00001", old_site=True, photo=True)
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/suppressions/check"):
            return httpx.Response(200, json={"ok": True, "suppressed": []})
        sent.append(body)
        return httpx.Response(200, json={"ok": True, "accepted": len(body["rows"]), "skipped": [], "roomForLeads": 999})

    def go():
        led = push.Ledger(tmp_path / "ledger.db")
        try:
            return push.run(Database(places_db), led, push.DoNotContact(), send=True, max_leads=3, batch_size=50,
                            web_url="https://web.example", sync_key="s" * 40, outreach_key="o" * 40,
                            outreach_url="https://web.example", transport=httpx.MockTransport(handler), log=lambda s: None,
                            sleep=lambda s: None, profiles=kundali.ProfileStore(root, dnc=push.DoNotContact()).get)
        finally:
            led.close()

    go()
    rows = [r for b in sent for r in b["rows"]]
    assert "oid-00001" in [r["oid"] for r in rows] and not any("profile" in r for r in rows)
    job(root, ModelServer(), tmp_path)                                          # the profile appears
    sent.clear()
    go()
    rows = {r["oid"]: r for b in sent for r in b["rows"]}
    assert rows["oid-00001"]["profile"]["scan"]["model"] == kundali.MODEL     # sent again, now with its profile
    assert sum(1 for r in rows.values() if "profile" in r) == 1


def test_leads_api_attaches_profiles_only_when_asked_behind_the_same_key(places_db, tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "oid-00001", old_site=False, photo=False)
    job(root, ModelServer(), tmp_path)
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, hot_dir=root, dnc=push.DoNotContact()))
    plain = c.get("/v1/places?tier=0&limit=5", headers=AUTH).json()
    assert plain["ok"] and not any("profile" in i for i in plain["items"])
    asked = c.get("/v1/places?tier=0&limit=5&withProfile=true", headers=AUTH).json()
    withp = [i for i in asked["items"] if "profile" in i]
    assert [i["oid"] for i in withp] == ["oid-00001"]
    assert c.get("/v1/places?withProfile=true").status_code == 401             # no key, no data


# ------------------------------------------------------------------------------------------ review RV-KUND-1214 (KUND-FIX-1214)
# The reviewer's probe2 strings with stand-in digits (90000 / 11111 and 0000000 instead of the probe's numbers); the shapes
# are the probe's and the order's own (a dotted, slashed, bracketed mobile, a bare landline, an STD landline).
PROBE2 = [
    ("Call 90000.11111", "Call <phone>"),
    ("Call 90000/11111", "Call <phone>"),
    ("Call (90000) 11111", "Call <phone>"),
    ("Landline 0000000", "Landline <phone>"),
    ("0265-0000000", "<phone>"),
    ("Call +91 90000 11111", "Call <phone>"),
    ("mail: info [at] clinic [dot] in", "mail: <email>"),
    ("see http://www.fake-clinic-xyz.invalid/contact", "see <link>"),
    ("WhatsApp 9000011111", "WhatsApp <phone>"),
]
DNC_PHONE = "+91 90000 22222"


def test_b1_all_9_probe2_strings_are_masked_and_dates_years_hours_stay():
    for raw, masked in PROBE2:
        assert kundali.mask(raw) == masked, raw
        assert kundali.mask(masked) == masked                                   # masking twice changes nothing
        if "http" not in raw:
            assert kundali.mask_contacts(raw) == masked, raw
    assert kundali.mask_contacts(PROBE2[7][0]) == PROBE2[7][0]                  # the written facts keep links for the panel
    for kept in ("Since 2009, open 9:00-20:00 on 12-02-2025.", "© 2015-2024 Example Clinic", "Mon-Sat 10.00 - 7.00",
                 "Pin 390007", "2025-02-12", "B.Com, M.Sc", "Clinic at Alkapuri. Open daily"):
        assert kundali.mask(kept) == kept, kept
    assert kundali.mask("info(at)clinic(dot)in | info at clinic dot in | info @ clinic.in") == "<email> | <email> | <email>"
    assert kundali.mask("wa.me/919000011111 or clinic.co.in or 90000  /  11111 or +91-90000-11111") == \
        "<link> or <link> or <phone> or <phone>"


def probe_lead(root: Path, oid: str, old_html: str, mobile: str = "+919000011111") -> Path:
    """probe1's lead with stand-ins: a listed website with a path and a query, an e-mail on that domain."""
    folder = root / oid
    folder.mkdir(parents=True)
    lead = {"overture_id": oid, "name": f"Fake Clinic {oid}", "category": "dentist", "city": "Surat", "state": "Gujarat",
            "hot_score": 9, "website": {"listed": "http://www.fake-clinic-xyz.invalid/path?a=1", "reason": "not_resolving"},
            "mobile": mobile, "emails": ["fake@fake-clinic-xyz.invalid"]}
    (folder / "lead.json").write_text(json.dumps(lead), encoding="utf-8")
    (folder / "old_site.html").write_text(f"<html><body><p>{old_html}</p></body></html>", encoding="utf-8")
    return folder


def test_b1_probe1_as_written_the_model_never_gets_the_website_address_or_the_dotted_number(tmp_path):
    root = tmp_path / "hot"
    probe_lead(root, "aaa", "Call us on 90000.11111 or visit http://www.fake-clinic-xyz.invalid")
    probe_lead(root, "bbb", "Hello", mobile="+919000033333")
    server = ModelServer()
    res, _ = job(root, server, tmp_path)
    assert res.status == "ok" and res.scanned == 2 and res.skipped_leak == 0 and len(server.chats) == 2
    for chat in server.chats:
        sent = chat["messages"][1]["content"]
        assert "fake-clinic-xyz" not in sent and "http" not in sent and "www." not in sent
        assert "90000" not in sent and "11111" not in sent and "33333" not in sent
    first = server.chats[0]["messages"][1]["content"]
    assert '"listed": "a web address (not shown here)"' in first and "Call us on <phone> or visit <link>" in first


def test_b1_probe1_a_lead_whose_evidence_still_leaks_is_skipped_and_the_next_lead_is_scanned(tmp_path):
    root = tmp_path / "hot"
    probe_lead(root, "aaa", "Call 90000 (mobile) 11111")                    # split by a word: no digit run for the mask
    probe_lead(root, "bbb", "Hello", mobile="+919000033333")
    server = ModelServer()
    res, logs = job(root, server, tmp_path)
    assert res.status == "ok" and res.skipped_leak == 1 and res.scanned == 1
    assert len(server.chats) == 1 and "Fake Clinic bbb" in server.chats[0]["messages"][1]["content"]   # aaa: nothing sent
    assert not (root / "aaa" / kundali.INPUTS_FILE).exists() and (root / "bbb" / kundali.INPUTS_FILE).exists()
    assert "[1/2] aaa: skipped, its evidence still holds a stored contact value (nothing sent)" in logs
    assert not any("90000" in line or "11111" in line for line in logs)          # the oid only, never the value
    again, _ = job(root, ModelServer(), tmp_path, dry_run=True)                  # not picked again while its data is the same
    assert again.picked == 0
    (root / "aaa" / "old_site.html").write_text("<p>Hello</p>", encoding="utf-8")
    later, _ = job(root, ModelServer(), tmp_path)
    assert later.scanned == 1


def test_b1_probe1_from_the_command_line_the_run_exits_0_and_a_missing_dnc_list_sends_nothing(tmp_path, monkeypatch):
    import importlib.util
    root = tmp_path / "hot"
    probe_lead(root, "aaa", "Call 90000 (mobile) 11111")
    probe_lead(root, "bbb", "Hello", mobile="+919000033333")
    server = ModelServer()
    real_client = httpx.Client
    monkeypatch.setattr(kundali_job.httpx, "Client", lambda **kw: real_client(**{**kw, "transport": server.transport}))
    monkeypatch.setattr(kundali, "model_server", lambda: ("https://model.example", "m" * 30))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))                 # this test's own state and lock files
    spec = importlib.util.spec_from_file_location("kundali_scan_cli", Path(__file__).resolve().parents[3] / "scripts" / "kundali_scan.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    leads_db = tmp_path / "leads.db"
    c = sqlite3.connect(leads_db)
    c.execute("CREATE TABLE opt_outs (email TEXT, domain TEXT)")
    c.commit()
    c.close()
    (tmp_path / "dnc.txt").write_text("", encoding="utf-8")
    base = ["--hot-dir", str(root), "--ledger", str(tmp_path / "no-ledger.db"), "--leads-db", str(leads_db)]
    assert cli.main(base + ["--dnc-file", str(tmp_path / "missing.txt")]) == 6 and server.chats == []
    assert cli.main(base + ["--dnc-file", str(tmp_path / "dnc.txt")]) == 0
    assert len(server.chats) == 1
    assert (root / "bbb" / kundali.INPUTS_FILE).exists() and not (root / "aaa" / kundali.INPUTS_FILE).exists()


def test_b2_a_refused_write_is_one_failure_of_that_lead_and_the_run_goes_on(tmp_path, monkeypatch):
    root = tmp_path / "hot"
    for i in (1, 2, 3):
        make_lead(root, f"lead-{i}", rank=i, old_site=False, photo=False)
    real = kundali.build_inputs

    def refuse_lead_1(folder, record, error=None):
        if folder.name == "lead-1":
            raise ValueError(f"profile inputs of {folder.name} still hold 1 stored contact value(s)")
        return real(folder, record, error)

    monkeypatch.setattr(kundali, "build_inputs", refuse_lead_1)
    res, logs = job(root, ModelServer(), tmp_path)
    assert res.status == "ok" and res.scanned == 2 and res.not_written == 1
    assert not (root / "lead-1" / kundali.INPUTS_FILE).exists() and (root / "lead-3" / kundali.INPUTS_FILE).exists()
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["failures"] == {"lead-1": 1}
    assert "[1/3] lead-1: not written (a stored contact value is still in its inputs), failure 1 of 3" in logs
    # the 3-strikes rule: the third refusal tries the profile without a scan; refused too, the lead is set aside
    job(root, ModelServer(), tmp_path)
    job(root, ModelServer(), tmp_path)
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["failures"]["lead-1"] == 3
    assert not (root / "lead-1" / kundali.INPUTS_FILE).exists()
    later, _ = job(root, ModelServer(), tmp_path, dry_run=True)
    assert later.picked == 0


def test_b3_a_do_not_contact_lead_gets_no_kundali_json_and_never_appears_with_a_profile(places_db, tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "oid-00001", rank=1, old_site=False, photo=False, mobile=DNC_PHONE)
    make_lead(root, "oid-00002", rank=2, old_site=False, photo=False)
    dnc = push.DoNotContact(phones={push.phone_key(DNC_PHONE)})
    server = ModelServer()
    res, logs = job(root, server, tmp_path, dnc=dnc)
    assert res.skipped_dnc == 1 and res.scanned == 1 and len(server.chats) == 1
    assert "Example Smile Clinic 2" in server.chats[0]["messages"][1]["content"]
    assert not (root / "oid-00001" / kundali.INPUTS_FILE).exists()               # no kundali.json for the DNC lead
    assert "skipped 1 do-not-contact lead(s): not scanned, no profile" in logs
    # a profile built before they asked us to stop is never handed out: not by ProfileStore, not by /v1/places
    job(root, ModelServer(), tmp_path)                                           # an empty list: oid-00001 gets one now
    assert (root / "oid-00001" / kundali.INPUTS_FILE).exists()
    assert kundali.ProfileStore(root, dnc=dnc).get("oid-00001") is None
    assert kundali.ProfileStore(root, dnc=dnc).get("oid-00002") is not None
    c = TestClient(create_app(places_db, key_getter=lambda: KEY, hot_dir=root, dnc=dnc))
    by = {i["oid"]: i for i in c.get("/v1/places?tier=0&limit=100&withProfile=true", headers=AUTH).json()["items"]}
    assert "oid-00001" in by and "oid-00002" in by
    assert "profile" not in by["oid-00001"] and "profile" in by["oid-00002"]
    # listed by a number only the API row carries is enough too
    row_dnc = push.DoNotContact(phones={push.phone_key(by["oid-00002"]["phone"])})
    assert kundali.ProfileStore(root, dnc=row_dnc).get("oid-00002", row=by["oid-00002"]) is None
    # a list that cannot be read hands out no profile at all; the file is followed while the service runs
    assert kundali.ProfileStore(root, dnc=kundali.DncSource(tmp_path / "no.db", tmp_path / "no.txt")).get("oid-00002") is None
    leads_db = tmp_path / "leads.db"
    con = sqlite3.connect(leads_db)
    con.execute("CREATE TABLE opt_outs (email TEXT, domain TEXT)")
    con.commit()
    con.close()
    dnc_txt = tmp_path / "dnc.txt"
    dnc_txt.write_text("", encoding="utf-8")
    live = kundali.ProfileStore(root, dnc=kundali.DncSource(leads_db, dnc_txt))
    assert live.get("oid-00001") is not None
    dnc_txt.write_text(DNC_PHONE + "\n", encoding="utf-8")
    import os
    os.utime(dnc_txt, ns=(1, 10**18))                                             # a changed file, whatever the clock says
    assert live.get("oid-00001") is None and live.get("oid-00002") is not None


# ------------------------------------------------------------------------------------- review round 2 (R2-1, N-a)
# R2-1: the order's exact strings are kept; the masked ones are the order's shapes with stand-in digits
R2_KEPT = ("Mon-Sat 9.30 - 1.30 / 4.30 - 8.30", "Years 2019 2020 2021", "Offer 12.02.2025 - 15.03.2025")
R2_MASKED = ("90000.11111", "90000/11111", "(90000) 11111", "0265-0000000", "9000011111")


def test_r2_1_a_run_of_only_dates_times_or_years_is_kept_and_a_phone_among_them_is_not():
    for kept in R2_KEPT + ("10:00 - 13:00 / 16:00 - 20:00", "9.30-1.30 / 4.30-8.30", "12.02.25 - 15.03.25", "1998-2005", "Overture Maps Places 2026-10-21.0"):
        assert kundali.mask(kept) == kept and kundali.mask_contacts(kept) == kept, kept
    for raw in R2_MASKED:
        assert kundali.mask(raw) == "<phone>" and kundali.mask_contacts(raw) == "<phone>", raw
    # one part that is not a date, time or year masks the whole run
    assert kundali.mask("Open 9.30 - 1.30 / 90000.11111") == "Open <phone>"
    assert kundali.mask("Since 2019 / 90000 11111") == "Since <phone>"
    assert kundali.mask("+91 2019 2020") == "<phone>"
    # round 3: a dataset release id is a date plus a dot and 1-2 digits; a longer tail is not one
    assert kundali.mask("Places 2026-10-21.123") == "Places <phone>"
    # the panel's hours survive: details.timings is written with mask_contacts
    assert kundali.facts_of({"details": {"timings": R2_KEPT[0]}})["details"]["timings"] == R2_KEPT[0]


def test_r2_na_a_lead_whose_written_facts_would_leak_is_skipped_before_any_model_request(tmp_path):
    root = tmp_path / "hot"
    folder = probe_lead(root, "aaa", "Hello")
    lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
    # probe5: the mobile inside a Facebook link; the evidence names socials only, the panel's facts keep the link
    lead["socials"] = {"facebook": "https://www.facebook.com/fakeclinic.9000011111"}
    (folder / "lead.json").write_text(json.dumps(lead), encoding="utf-8")
    probe_lead(root, "bbb", "Hello", mobile="+919000033333")
    server = ModelServer()
    res, logs = job(root, server, tmp_path)
    assert res.status == "ok" and res.skipped_leak == 1 and res.not_written == 0 and res.scanned == 1
    assert len(server.chats) == 1 and "Fake Clinic bbb" in server.chats[0]["messages"][1]["content"]   # aaa: no request
    assert "[1/2] aaa: skipped, the facts to be written still hold a stored contact value (nothing sent)" in logs
    assert not (root / "aaa" / kundali.INPUTS_FILE).exists()
    for _ in range(3):                                                           # probe5 ran 4 times: still no request
        job(root, server, tmp_path)
    assert len(server.chats) == 1


# ------------------------------------------------------------------------------- round 3: the website's size limits
CHECKABLE = ["Welcome To Example Smile Clinic", "Book an Appointment", "engaged in private dental practice", "since 2009",
             "2019 Example Smile Clinic", "Developed by Example Web Co", "Dr. Asha Rao", "A family dental practice",
             "General Dentistry", "private dental practice since 2009"]


def twelve_problems_record() -> dict:
    """A scan whose answer has 12 website problems: 2 the website cannot check first, then 10 it can (one 700 chars long)."""
    problems = [{"problem": "Not on the old site.", "evidence_quote": "words that are nowhere in the evidence"},
                {"problem": "A masked quote.", "evidence_quote": "call <phone> now"}]
    problems += [{"problem": f"Problem {i}." + ("x" * 700 if i == 3 else ""), "evidence_quote": q} for i, q in enumerate(CHECKABLE)]
    return {"model": kundali.MODEL, "requested_at": "2026-12-14T12:00:00Z", "answered_at": "2026-12-14T12:00:09Z",
            "wall_ms": 9000, "photos_sent": [], "answer": {**ANSWER, "photos": [], "website_problems": problems}}


def test_site_limits_12_website_problems_are_written_as_the_10_the_website_can_check(tmp_path):
    root = tmp_path / "hot"
    folder = make_lead(root, "oid-limits", photo=False)
    lead, old_text, _ = kundali.read_folder(folder)
    evidence = kundali.evidence_of(lead, old_text)
    assert all(kundali.quote_holds(q, evidence) for q in CHECKABLE)
    kundali_job.write(root, folder, twelve_problems_record(), None)
    written = json.loads((folder / kundali.INPUTS_FILE).read_text(encoding="utf-8"))
    problems = written["scan"]["answer"]["website_problems"]
    assert len(problems) == 10                                                    # the website's max (stored.ts:84)
    assert [p["evidence_quote"] for p in problems] == CHECKABLE                   # the checkable ones, in the model's order
    assert max(len(p["problem"]) for p in problems) == 300                        # cut as the website cuts (str(300))
    for key, (most, _needs) in kundali.SITE_ANSWER_LISTS.items():
        assert len(written["scan"]["answer"].get(key) or []) <= most
    # nothing else changed: the other lists, the scan facts, the stored facts
    assert written["scan"]["answer"]["strengths_to_mention"] == ANSWER["strengths_to_mention"]
    assert written["scan"]["wall_ms"] == 9000 and written["lead"]["details"]["services"] == ["General Dentistry"]
    # an item without its text fields would make the website refuse the whole file: it is dropped
    broken = twelve_problems_record()
    broken["answer"]["do_not_say"] = [{"point": "Fine.", "reason": "ok"}, {"point": "No reason given."}, "not an object"]
    assert kundali.fit_scan(broken, evidence)["answer"]["do_not_say"] == [{"point": "Fine.", "reason": "ok"}]
    # photo file names are at most 120 characters and a stored photo always has a kind (stored.ts:63, 83, 104)
    long_name = "p" * 200 + ".jpg"
    shot = {**twelve_problems_record(), "photos_sent": [long_name] * 9}
    shot["answer"] = {**shot["answer"], "photos": [{"file": long_name, "shows": "A sign.", "fit_for_website": "yes", "why": "ok"}]}
    cut = kundali.fit_scan(shot, evidence)
    assert cut["photos_sent"] == ["p" * 120] * 8 and cut["answer"]["photos"][0]["file"] == "p" * 120
    assert kundali.fit_facts({"photos": [{"file": long_name, "kind": None}, {"kind": "logo"}]})["photos"] == [
        {"file": "p" * 120, "kind": "unknown"}]


class RefusingServer(ModelServer):
    """/api/chat answers HTTP 400 with a body that repeats the key, a stand-in number and e-mail, and runs long."""

    def __init__(self, body: str):
        super().__init__()
        self.body = body

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            self.chats.append(json.loads(request.content))
            return httpx.Response(400, text=self.body)
        return super().handler(request)


def test_r3_a_refused_request_logs_the_servers_answer_masked_without_the_key_and_stays_failed(tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "lead-400", old_site=False, photo=False)
    key = "m" * 30                                                     # the key job() hands the run
    server = RefusingServer(f'{{"error": "image: unknown format; auth Bearer {key}; call {PHONE}, mail {EMAIL}; {"x" * 600}"}}')
    res, logs = job(root, server, tmp_path)
    assert res.failed == 1 and res.scanned == 0 and len(server.chats) == 1
    assert any("lead-400: scan failed (model server answered HTTP 400), failure 1 of 3" in line for line in logs)
    line = next(line for line in logs if "the model server's answer:" in line)
    body = line.split("the model server's answer: ", 1)[1]
    assert body.startswith('{"error": "image: unknown format; auth Bearer <key>; call <phone>, mail <email>; xxx')
    assert key not in line and "90000" not in line and "@" not in line and len(body) == 300
    assert not (root / "lead-400" / kundali.INPUTS_FILE).exists()            # one failure: nothing written yet
    assert kundali.answer_for_log("", "k" * 30) == "" and kundali.answer_for_log(None, "") == ""


# ---- leads 067f2f09 and f316b99e (15 Dec 2026): the model server's decoder refuses progressive JPEGs

def photo_lead(root: Path, oid: str, progressive: bool) -> Path:
    """A lead whose only photo is a JPEG (progressive or not) instead of make_lead's PNG."""
    from PIL import Image
    folder = make_lead(root, oid, old_site=False, photo=False)
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (30, 120, 200)).save(buf, "JPEG", progressive=progressive)
    (folder / "01_facebook_profile.jpg").write_bytes(buf.getvalue())
    lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
    lead["photos"][0]["file"] = lead["logo"] = "01_facebook_profile.jpg"
    (folder / "lead.json").write_text(json.dumps(lead), encoding="utf-8")
    return folder


def test_k1_a_progressive_jpeg_is_sent_as_a_baseline_jpeg_and_the_stored_file_is_untouched(tmp_path):
    from PIL import Image
    root = tmp_path / "hot"
    folder = photo_lead(root, "lead-prog", progressive=True)
    stored = (folder / "01_facebook_profile.jpg").read_bytes()
    server = ModelServer()
    res, _ = job(root, server, tmp_path)
    assert res.scanned == 1 and res.failed == 0 and len(server.chats) == 1
    sent = base64.b64decode(server.chats[0]["messages"][1]["images"][0])
    with Image.open(io.BytesIO(sent)) as im:
        assert im.format == "JPEG" and not im.info.get("progressive") and im.size == (64, 64)
    assert (folder / "01_facebook_profile.jpg").read_bytes() == stored        # the stored photo is never rewritten
    # a baseline JPEG and a PNG go out byte for byte
    base = photo_lead(tmp_path / "hot2", "lead-base", progressive=False)
    assert kundali.model_image(base / "01_facebook_profile.jpg") == (base / "01_facebook_profile.jpg").read_bytes()
    png = make_lead(tmp_path / "hot3", "lead-png")
    assert kundali.model_image(png / "01_facebook_profile.png") == (png / "01_facebook_profile.png").read_bytes()


class ImageRefusingServer(ModelServer):
    """The real server's answer for a picture it cannot decode: HTTP 400 {"error": "Failed to load image ..."}."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            body = json.loads(request.content)
            if any(m.get("images") for m in body["messages"]):
                self.chats.append(body)
                return httpx.Response(400, json={"error": "Failed to load image or audio file"})
        return super().handler(request)


def test_k2_a_photo_the_server_cannot_load_costs_the_photos_once_not_the_lead(tmp_path):
    root = tmp_path / "hot"
    make_lead(root, "lead-img")
    server = ImageRefusingServer()
    res, logs = job(root, server, tmp_path)
    assert res.scanned == 1 and res.failed == 0
    assert len(server.chats) == 2                                              # the refused one, then one without photos
    assert not any(m.get("images") for m in server.chats[1]["messages"]) and "Photos attached in this order: none." in \
        server.chats[1]["messages"][1]["content"]
    data = json.loads((root / "lead-img" / kundali.INPUTS_FILE).read_text(encoding="utf-8"))
    assert data["scan"]["photos_sent"] == []                                   # the record says no photo was seen
    # any other 400 (no image in the answer) is still a failed lead, with no second request
    other = RefusingServer('{"error": "context too long"}')
    make_lead(tmp_path / "hot2", "lead-x")
    (tmp_path / "second").mkdir()                                              # its own state and lock files
    res2, _ = job(tmp_path / "hot2", other, tmp_path / "second")
    assert res2.failed == 1 and len(other.chats) == 1
