"""
Validates the outreach-draft contract (platform "email") without any network call.

- Synthetic records (stand-in names and emails, no real business data) prove the validator accepts a good record and
  rejects each kind of bad one.
- If out/drafts-*.jsonl exists (a real run, gitignored), the NEWEST file must hold 30 records, all valid with score >= 60,
  and unique publicEmail / profileUrl. On a fresh checkout there is no such file and that test is skipped.

Run: .venv/Scripts/python.exe -m pytest email_drafts/test_drafts_contract.py -q   (from the worktree root)
"""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from draft_contract import OPT_OUT, draft_text, validate_copy, validate_record  # noqa: E402

BODY = ("Hello Example Clinic team, your page is at exampleclinic.wordpress.com, a free builder address. "
        "A website on an address of your own would let patients recognise it and find one clear page for what you offer. "
        "SiteBlitz is a small web studio at siteblitz.in. Would a short page on your own address be useful for your patients?")


def good() -> dict:
    return {
        "platform": "email", "kind": "email",
        "profileUrl": "https://exampleclinic.wordpress.com/about/", "handle": "exampleclinic.wordpress.com",
        "displayName": "Example Clinic", "businessName": "Example Clinic",
        "website": "https://exampleclinic.wordpress.com/", "publicEmail": "clinic@example.invalid",
        "country": "India", "city": "Surat", "category": "clinic",
        "postExcerpt": "Contact us: clinic@example.invalid", "foundAt": "2026-12-14T08:00:00+00:00",
        "score": 93, "reasons": ["free builder address", "email shown publicly"],
        "draft": draft_text("Example Clinic website", BODY),
        "followups": ["Hello, one clear page also answers where the clinic is and what it offers.",
                      "Hello, I will close this here. The offer to help with an address of your own stays open for you."],
        "language": "en", "model": "qwen3.8:27b", "runId": "test-run",
    }


def test_good_record_validates():
    assert validate_record(good()) == []


@pytest.mark.parametrize("change, fragment", [
    ({"platform": "x"}, "email"),
    ({"score": 59}, "score"),
    ({"score": 93.5}, "score"),
    ({"reasons": []}, "reasons"),
    ({"followups": ["a", "b", "c"]}, "followups"),
    ({"language": "fr"}, "language"),
    ({"profileUrl": "exampleclinic"}, "URL"),
    ({"publicEmail": "not-an-email"}, "email"),
    ({"foundAt": "yesterday"}, "ISO"),
    ({"postExcerpt": "x" * 501}, "postExcerpt"),
    ({"draft": "Hello there"}, "Subject"),
    ({"draft": draft_text("Example Clinic website", BODY).replace(OPT_OUT, "")}, "opt-out"),
    ({"draft": draft_text("Example Clinic website", BODY + " It costs very little.")}, "price"),
    ({"draft": draft_text("Example Clinic website", BODY.replace("siteblitz.in", "our site"))}, "siteblitz.in"),
    ({"draft": draft_text("Example Clinic website", BODY + " " + "word " * 80)}, "longer than 600"),
])
def test_bad_records_are_rejected(change, fragment):
    rec = good()
    rec.update(change)
    problems = validate_record(rec)
    assert problems and any(fragment.lower() in p.lower() for p in problems), problems


FACTS = [{"id": "F1", "fact": 'Listed as "Example Clinic", clinic, Surat, Gujarat.', "source": "x"},
         {"id": "F2", "fact": "Page at exampleclinic.wordpress.com, a free builder address.", "source": "y"}]


def copy_ok() -> dict:
    return {"fact_id": "F2", "subject": "Example Clinic website address", "body": BODY,
            "followup_1": "Hello, one clear page also answers where the clinic is and what it offers to patients.",
            "followup_2": "Hello, I will close this here, and the offer to help with an address of your own stays open."}


def test_copy_validator_accepts_good_copy():
    assert validate_copy(copy_ok(), "Example Clinic", FACTS, "exampleclinic.wordpress.com") == []


def test_copy_validator_rejects_invented_number_and_domain_and_fact():
    d = copy_ok(); d["body"] = BODY.replace("Would", "In 2019 we helped others, would")
    assert any("number" in p for p in validate_copy(d, "Example Clinic", FACTS, "exampleclinic.wordpress.com"))
    d = copy_ok(); d["body"] = BODY.replace("siteblitz.in", "siteblitz.in or othersite.com")
    assert any("othersite.com" in p for p in validate_copy(d, "Example Clinic", FACTS, "exampleclinic.wordpress.com"))
    d = copy_ok(); d["fact_id"] = "F9"
    assert any("fact_id" in p for p in validate_copy(d, "Example Clinic", FACTS, "exampleclinic.wordpress.com"))


def test_real_run_file_if_present():
    files = sorted((HERE / "out").glob("drafts-*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not files:
        pytest.skip("no out/drafts-*.jsonl (outputs are gitignored)")
    records = [json.loads(line) for line in files[-1].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(records) == 30
    for i, rec in enumerate(records, 1):
        problems = validate_record(rec)
        assert problems == [], f"record {i}: {problems}"
        assert rec["score"] >= 60
        assert len(rec["followups"]) == 2
    assert len({r["publicEmail"] for r in records}) == 30
    assert len({r["profileUrl"] for r in records}) == 30
