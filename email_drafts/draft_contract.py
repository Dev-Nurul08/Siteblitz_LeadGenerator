"""
The outreach-draft contract for platform "email" (shared by the Lead Radar -> site import; written down in
E:\\House\\E\\Temp\\SHIVAM-BRIDGE\\director\\briefs\\_common-1214.md) plus the EMAIL-1214 order's own rules.

The contract has NO subject field, so the subject is the first line of `draft`: "Subject: ...", then a blank line.
`draft` is at most 600 characters including that line, the sign-off and the opt-out line.
"""
from __future__ import annotations

import re
from datetime import datetime

MODEL = "qwen3.8:27b"
OPT_OUT = "Reply 'no' and we will not write again."
PLATFORMS = {"x", "threads", "instagram", "facebook", "linkedin", "email"}
KINDS = {"comment", "dm", "email"}
LANGS = {"en", "hi-Latn", "hi"}
DRAFT_MAX = 600
BODY_MAX_WORDS = 120
SUBJECT_MAX = 60

BANNED_PHRASES = [
    "i hope this", "i came across", "i stumbled", "reaching out", "reach out", "quick question", "elevate", "seamless",
    "unlock", "boost", "online presence", "solutions", "stunning", "transform", "leverage", "world-class",
    "game-changer", "feel free", "wonderful", "cutting-edge", "skyrocket", "limited time", "dear sir",
]
# order: no prices, no advance-payment talk, no invented credentials
UNSOURCED = re.compile(r"(?i)\b(hours?|timings?|opening|google|search(es)?|rank(ing|s)?|visitors?|traffic|speed|fast|secure|security|"
                       r"bookings?|orders?|sales|results?|phone|call)\b")
MONEY_WORDS = re.compile(r"(?i)(₹|\brs\.?\b|\binr\b|\bprice|\bpricing\b|\bcost|\bfee\b|\bfees\b|\bpayment|\bpay\b|\badvance\b|"
                         r"\bdeposit|\bdiscount|\bfree trial|\bcheap|\bclients?\b|\breviews?\b|\bexperience\b)")
EMOJI = re.compile("[\U0001F000-\U0001FFFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
DOMAIN = re.compile(r"\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:com|in|net|org|co|io|app|site|dev|me|info|biz)\b", re.I)
SCRIPT = re.compile("[\u0900-\u097F\u0A80-\u0AFF]")


def tidy(text: str) -> str:
    """One paragraph, single spaces. Qwen sometimes puts a line break after the greeting; the word after it then
    keeps its capital ("team, Your page"), so lower that one letter (never "I")."""
    t = re.sub(r"\s+", " ", text or "").strip()
    return re.sub(r"^(Hello[^,.]{0,90},) ([A-HJ-Z])(?=[a-z ])", lambda m: m.group(1) + " " + m.group(2).lower(), t)


def words(text: str) -> list[str]:
    return re.findall(r"\S+", text or "")


def has_devanagari_or_gujarati(text: str) -> bool:
    return bool(SCRIPT.search(text or ""))


def draft_text(subject: str, body: str) -> str:
    return f"Subject: {subject.strip()}\n\n{body.strip()}\n\nRegards,\nSiteBlitz\n\n{OPT_OUT}"


def _plain_text_problems(text: str, label: str) -> list[str]:
    out = []
    if EMOJI.search(text):
        out.append(f"{label}: emoji")
    if "!" in text or ";" in text or "\u2014" in text or "\u2013" in text:
        out.append(f"{label}: exclamation mark, semicolon or dash")
    low = text.lower()
    for ph in BANNED_PHRASES:
        if ph in low:
            out.append(f"{label}: banned phrase '{ph}'")
    if UNSOURCED.search(text):
        out.append(f"{label}: claim the stored evidence does not support")
    if MONEY_WORDS.search(text):
        out.append(f"{label}: price / payment / credential word")
    if re.search(r"\[|\]|\{\{|TO FILL", text):
        out.append(f"{label}: unresolved placeholder")
    return out


def validate_copy(data: dict, business: str, facts: list[dict], host: str, category: str = "") -> list[str]:
    """Checks on what Qwen returned, before the record is built."""
    problems: list[str] = []
    for key in ("fact_id", "subject", "body", "followup_1", "followup_2"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            return [f"missing {key}"]
    if data["fact_id"] not in {f["id"] for f in facts}:
        problems.append("fact_id is not in the fact list")
    subject, body = data["subject"].strip(), data["body"].strip()
    if len(subject) > 55 or not 3 <= len(words(subject)) <= 8 or "?" in subject:
        problems.append("subject must be 3-7 words, at most 55 characters, no question mark")
    n = len(words(body))
    if not 40 <= n <= 85 or len(body) > 430:
        problems.append(f"body must be 55-80 words and at most 400 characters (now {n} words, {len(body)} chars)")
    if data["fact_id"] == "F2" and host and host not in body.lower():
        problems.append("body must write the page address exactly when fact F2 is used")
    if not body.startswith("Hello"):
        problems.append("body must start with Hello")
    if body.count("?") != 1 or not body.rstrip().endswith("?"):
        problems.append("body must end with exactly one question")
    if body.count("siteblitz.in") != 1 or "web studio at siteblitz.in" not in body:
        problems.append('body must say "a small web studio at siteblitz.in" exactly once')
    problems += _plain_text_problems(subject, "subject") + _plain_text_problems(body, "body")
    allowed_text = " ".join([business, host] + [f["fact"] for f in facts]).lower()
    for text, label in ((body, "body"), (subject, "subject"), (data["followup_1"], "followup_1"), (data["followup_2"], "followup_2")):
        for d in DOMAIN.findall(text):
            if d.lower() not in ("siteblitz.in",) and d.lower() not in allowed_text:
                problems.append(f"{label}: domain '{d}' is not in the facts")
        for num in re.findall(r"\d+", text):
            if num not in business and num not in host:
                problems.append(f"{label}: number '{num}' is not in the facts")
    # The map category is often wrong (an accountant listed as an equipment maker): never state it unless the
    # business name, its address or its own page text (F4) says the same word.
    own_text = (business + " " + host + " " + " ".join(f["fact"] for f in facts if f["id"] in ("F4",))).lower()
    everything = " ".join([body, subject, data["followup_1"], data["followup_2"]]).lower()
    for tok in re.split(r"[_\s]+", category.lower()):
        if len(tok) >= 5 and tok not in ("service", "services", "other") and re.search(rf"\b{re.escape(tok)}", everything) and tok not in own_text:
            problems.append(f"mentions '{tok}' from the map category, which the business's own name or page does not say")
    for key in ("followup_1", "followup_2"):
        t = data[key].strip()
        if not 12 <= len(words(t)) <= 60:
            problems.append(f"{key}: 12-60 words")
        problems += _plain_text_problems(t, key)
        if t.count("siteblitz.in") > 1:
            problems.append(f"{key}: siteblitz.in more than once")
    return problems


def validate_record(rec: dict, min_score: int = 60) -> list[str]:
    """The shared contract, plus the EMAIL-1214 order rules. Returns a list of problems (empty = valid)."""
    p: list[str] = []

    def s(key: str, required: bool = False, max_len: int | None = None) -> None:
        v = rec.get(key)
        if v is None:
            if required:
                p.append(f"{key} missing")
            return
        if not isinstance(v, str) or (required and not v.strip()):
            p.append(f"{key} must be a non-empty string")
        elif max_len and len(v) > max_len:
            p.append(f"{key} longer than {max_len}")

    if rec.get("platform") not in PLATFORMS:
        p.append("platform not in contract")
    if rec.get("platform") != "email" or rec.get("kind") != "email":
        p.append('this run is platform "email", kind "email"')
    if rec.get("kind") not in KINDS:
        p.append("kind not in contract")
    for k in ("profileUrl", "handle", "displayName", "category", "foundAt", "draft", "model", "runId"):
        s(k, required=True)
    for k in ("postUrl", "businessName", "website", "publicEmail", "country", "city", "postedAt"):
        s(k)
    s("postExcerpt", required=True, max_len=500)
    for k in ("foundAt", "postedAt"):
        if isinstance(rec.get(k), str):
            try:
                datetime.fromisoformat(rec[k].replace("Z", "+00:00"))
            except ValueError:
                p.append(f"{k} is not ISO")
    for k in ("profileUrl", "website"):
        if isinstance(rec.get(k), str) and not re.match(r"https?://[^\s]+$", rec[k]):
            p.append(f"{k} is not an http(s) URL")
    if rec.get("publicEmail") is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", str(rec["publicEmail"])):
        p.append("publicEmail is not an email address")
    sc = rec.get("score")
    if not isinstance(sc, int) or isinstance(sc, bool) or not 0 <= sc <= 100:
        p.append("score must be an integer 0-100")
    elif sc < min_score:
        p.append(f"score below {min_score}")
    r = rec.get("reasons")
    if not isinstance(r, list) or not 1 <= len(r) <= 5 or not all(isinstance(x, str) and x for x in r):
        p.append("reasons must be 1-5 strings")
    f = rec.get("followups")
    if not isinstance(f, list) or len(f) > 2 or not all(isinstance(x, str) and x.strip() for x in f):
        p.append("followups must be 0-2 strings")
    if rec.get("language") not in LANGS:
        p.append("language not in contract")
    d = rec.get("draft")
    if isinstance(d, str):
        if len(d) > DRAFT_MAX:
            p.append(f"draft longer than {DRAFT_MAX} characters ({len(d)})")
        lines = d.split("\n")
        if not lines[0].startswith("Subject: ") or len(lines[0]) - len("Subject: ") > SUBJECT_MAX or len(lines[0]) <= 9:
            p.append("draft must start with 'Subject: <=60 chars'")
        if len(lines) < 3 or lines[1] != "":
            p.append("draft: blank line after the subject expected")
        body = "\n".join(lines[2:])
        if len(words(body)) > BODY_MAX_WORDS + 12:  # + sign-off and opt-out line
            p.append("draft body over 120 words")
        if OPT_OUT not in d:
            p.append("opt-out line missing")
        if "siteblitz.in" not in d:
            p.append("siteblitz.in missing")
        p += _plain_text_problems(d.replace(OPT_OUT, ""), "draft")
    return p
