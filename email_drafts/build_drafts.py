"""
EMAIL-1214: 30 personal email drafts for the best India hot leads that publicly show an email address.

Nothing is sent by this script. It reads the India places DB read-only, picks leads, asks Qwen (qwen3.8:27b on the
owner's server) to write each draft from stored evidence only, validates every draft (draft_contract.py) and writes
out/drafts-<runId>.jsonl and out/drafts-<runId>.csv (both gitignored: they hold business emails).

Run (Git Bash, from the worktree root, with the main checkout's venv):
    E:/House/E/tmp/Siteblitz_LeadGenerator/.venv/Scripts/python.exe -X utf8 email_drafts/build_drafts.py --count 30

Why these choices (also in email_drafts/README.md):
- Only `found_emails` that have an evidence row (source page + excerpt) in `evidence_json` are used. An email from
  Overture alone has no source page, so it is never used (CLAUDE.md: emails only with source URL + excerpt).
- Every fact Qwen may use is handed to it as a numbered list; the validator rejects a draft that uses a number,
  domain or fact id that is not in that list. Prices and payment words are banned in the validator.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
import sqlite3

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from draft_contract import (  # noqa: E402
    OPT_OUT, MODEL, draft_text, validate_record, validate_copy, words, has_devanagari_or_gujarati, tidy,
)

MAIN_CHECKOUT = Path(r"E:\House\E\tmp\Siteblitz_LeadGenerator")
DB_PATH = Path(os.path.expandvars(r"%LOCALAPPDATA%\SiteBlitzLeadGen\data\india_places.db"))
HOT_FILES = Path(r"E:\SiteBlitz-World-Business-Data\india\hot_leads")
DNC_FILE = Path(os.path.expandvars(r"%LOCALAPPDATA%\SiteBlitzLeadGen\do-not-contact.txt"))
OLLAMA_ENV = Path.home() / ".claude-os" / "secrets" / "aaziko-ollama.env"

MIN_SCORE = 60
CAP_CATEGORY, CAP_CITY, CAP_STATE = 3, 2, 6
BAD_EMAIL = re.compile(r"(noreply|no-reply|donotreply|example\.|sentry|wixpress|\.(png|jpg|jpeg|gif|webp|svg)$)", re.I)


def read_env(path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
        if m and m.group(1) in keys:
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def load_dnc() -> tuple[set[str], set[str]]:
    emails, domains = set(), set()
    if DNC_FILE.exists():
        for raw in DNC_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip().lower()
            if not line:
                continue
            if "@" in line:
                emails.add(line)
            elif re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", line):
                domains.add(line)
    return emails, domains


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def pick_candidates(limit: int) -> list[dict]:
    """Best hot_rank first, with caps per category, city, state, email domain and site host."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT p.id, p.overture_id, p.name, p.category, p.city, p.state, p.website, p.site_domain, p.site_status,
                  p.found_emails, p.evidence_json, p.site_visited_at, h.tier, h.hot_score, h.signal, h.hot_reasons,
                  h.hot_rank, m.description AS media_description
           FROM hot_lead h JOIN places p ON p.id = h.id
           LEFT JOIN hot_lead_media m ON m.id = h.id
           WHERE h.hot_score >= ? AND p.found_emails IS NOT NULL AND p.found_emails <> ''
           ORDER BY h.hot_rank""", (MIN_SCORE,)).fetchall()
    con.close()
    dnc_emails, dnc_domains = load_dnc()
    cat, city, state = {}, {}, {}
    seen_email_domain, seen_host, seen_email, out = set(), set(), set(), []
    for r in rows:
        try:
            evidence = json.loads(r["evidence_json"] or "[]")
        except ValueError:
            continue
        listed = {e.strip().lower() for e in re.split(r"[;,\s]+", r["found_emails"]) if "@" in e}
        hit = None
        for ev in evidence:
            val = (ev.get("value") or "").strip().lower()
            src = ev.get("source_url") or ""
            if ev.get("kind") == "email" and val in listed and src and ev.get("excerpt") and not BAD_EMAIL.search(val):
                if host_of(src) == host_of(r["website"] or "") or host_of(src) == (r["site_domain"] or "").lower():
                    hit = ev
                    break
        if not hit or not r["name"] or not r["city"] or r["site_status"] != "live":
            continue
        email = hit["value"].strip().lower()
        edom = email.split("@", 1)[1]
        host = host_of(r["website"] or "")
        if email in dnc_emails or edom in dnc_domains or host in dnc_domains:
            continue
        if email in seen_email or (edom not in ("gmail.com", "yahoo.com", "yahoo.in", "outlook.com", "hotmail.com", "rediffmail.com") and edom in seen_email_domain) or host in seen_host:
            continue
        c, ci, st = r["category"], f'{r["city"]}|{r["state"]}', r["state"]
        if cat.get(c, 0) >= CAP_CATEGORY or city.get(ci, 0) >= CAP_CITY or state.get(st, 0) >= CAP_STATE:
            continue
        cat[c] = cat.get(c, 0) + 1
        city[ci] = city.get(ci, 0) + 1
        state[st] = state.get(st, 0) + 1
        seen_email.add(email); seen_email_domain.add(edom); seen_host.add(host)
        d = dict(r)
        d["email"], d["email_source_url"], d["email_excerpt"] = email, hit["source_url"], hit["excerpt"]
        out.append(d)
        if len(out) >= limit:
            break
    return out


async def drop_suppressed(cands: list[dict]) -> tuple[list[dict], str]:
    """Ask the website's suppression list (the authority). Unavailable = say so in the report, never 'not suppressed'."""
    from backend.app.engines.sending.suppression_client import SuppressionClient, SuppressionUnavailable
    env = read_env(MAIN_CHECKOUT / ".env", ("OUTREACH_PUBLIC_BASE_URL", "OUTREACH_API_KEY"))
    client = SuppressionClient(env.get("OUTREACH_PUBLIC_BASE_URL"), env.get("OUTREACH_API_KEY"))
    hashes = {c["email"]: hashlib.sha256(c["email"].strip().lower().encode()).hexdigest() for c in cands}
    try:
        bad = await client.check(list(hashes.values()))
    except SuppressionUnavailable as exc:
        return cands, f"UNAVAILABLE ({str(exc)[:80]}): website suppression list NOT checked"
    kept = [c for c in cands if hashes[c["email"]] not in bad]
    return kept, f"checked fresh at {datetime.now(timezone.utc).isoformat(timespec='seconds')}; {len(cands) - len(kept)} suppressed"


# ---- facts and the Qwen call ------------------------------------------------------------------------------------

def lead_json(c: dict) -> dict:
    p = HOT_FILES / c["overture_id"] / "lead.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def build_facts(c: dict) -> list[dict]:
    host = host_of(c["website"] or "")
    excerpt = re.sub(r"\s+", " ", c["email_excerpt"]).strip()[:260]
    facts = [
        {"id": "F1", "fact": f'The business is listed as "{c["name"]}" in {c["city"]}, {c["state"]}.',
         "source": "Overture Maps Places 2026-10-21.0 (India places DB)"},
        {"id": "F2", "fact": f'Its public web page is at {host}, a free builder address, not a domain of its own '
                             f'(the site loads; the owner never got their own address).',
         "source": c["website"]},
        {"id": "F3", "fact": f'Its public page shows this text next to its email: "{excerpt}"',
         "source": c["email_source_url"]},
    ]
    lj = lead_json(c)
    desc = (lj.get("website_description") or lj.get("description") or c.get("media_description") or "")
    desc = re.sub(r"\s+", " ", str(desc)).strip()
    if desc and not re.search(r"(?i)domain|wix\.com|wordpress|godaddy|create a free|blogger", desc):
        facts.append({"id": "F4", "fact": f'Its page describes itself: "{desc[:240]}"', "source": c["website"]})
    return facts


SYSTEM = f"""You write short, honest first-contact emails for SiteBlitz, a small web studio, to ONE business.
You are given a numbered FACT list. Use ONLY those facts. Never invent anything about the business or about results.
Hard rules for the email body:
- 55 to 80 words and at most 400 characters in total. Plain text, no emoji, no bullet points, no exclamation marks, no semicolons, no dashes used as pauses.
- Start with "Hello <business name> team," (keep the name exactly as given).
- Name exactly ONE checked fact from the list (give its id as fact_id) in plain words, as something the reader can check in ten seconds.
- When the fact is F2, write the page address exactly as given in PAGE ADDRESS, so the reader can check it in ten seconds.
- Give ONE concrete thing a website of their own would fix for their customers, tied to that fact: their own address instead of the free builder address, so customers can recognise and trust the address, and one clear page for what the business offers. Do not promise or claim anything about results, rankings, traffic, sales, email delivery, speed or security.
- The question is soft and about them, for example whether a short page on an address of their own would be useful for their customers. Do not offer a call, a meeting or a demo.
- Say who writes with exactly this sentence (the only place siteblitz.in appears): "SiteBlitz is a small web studio at siteblitz.in." You may start it with "We are SiteBlitz," instead of "SiteBlitz is", but keep "a small web studio at siteblitz.in".
- Write in your own words and give THIS email its own shape: the ANGLE below says which point to lead with. Do not start two emails the same way; vary sentence order and wording. Say what the business does ONLY if its name or fact F4 says so, in those words; otherwise do not say what it does at all (the map category is often wrong and is not given to you). Never name products, services or materials that are not in the facts.
- End with exactly ONE soft question (one question mark in the whole body) the reader can answer in one line.
- Never claim or hint at: opening hours, timings, search results, Google, rankings, visitors, speed, security, bookings, orders, phone numbers, prices of anything. Only the facts in the list exist.
- Never mention: price, cost, payment, advance, deposit, discount, offer, free trial, clients, reviews, years of experience, AI, automation, scraping.
- No digits at all unless the digit is inside the business name. Do not write any city as SiteBlitz's location.
- Do not use these phrases: feel free, wonderful day, I hope this finds you well, I came across, I stumbled upon, reaching out, reach out, quick question, elevate, seamless, unlock, boost, online presence, solutions, stunning, transform, leverage, world-class, game-changer.
Do NOT write a sign-off, a signature or an opt-out line: they are added afterwards.
Also write two follow-ups (followup_1, followup_2): each 20 to 45 words, plain text, no new facts beyond the list, each adds one small new useful point about the same fact, followup_2 politely closes the conversation. No prices, no opt-out line, no greeting needed beyond "Hello".
Subject: 3 to 7 words, at most 55 characters, plain and true, contains the business name or its page address, no question mark, no exclamation mark.
Language: LANG_RULE
Answer with ONE JSON object only: {{"fact_id": "F2", "subject": "...", "body": "...", "followup_1": "...", "followup_2": "..."}}"""


def ollama_chat(env: dict, system: str, user: str, temperature: float = 0.7) -> str:
    url = env["AAZIKO_OLLAMA_URL"].rstrip("/") + "/api/chat"
    payload = {"model": MODEL, "stream": False, "think": False, "format": "json",
               "options": {"temperature": temperature, "num_predict": 900},
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {env['AAZIKO_OLLAMA_API_KEY']}"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())["message"]["content"]


ANGLES = [
    "Lead with the address itself: a name of their own is easier to remember and to say out loud to a customer.",
    "Lead with what their customers see: the address shows the business name, not the name of a builder.",
    "Lead with sharing: an address of their own is easy to put on a visiting card, a board or a message.",
    "Lead with one clear page: one page that says who they are, what they do and how to contact them, on their own address.",
    "Lead with trust: a customer who checks the address bar sees the business's own name.",
]


VERIFY_SYSTEM = """You are a strict fact checker. You get FACTS about one business and an email (body and two follow-ups) written to it.
List every statement in the email that says or implies something about the business itself that the FACTS do not support: what it sells or offers, what kind of work it does, its customers, its size, its location, its quality, anything it has or does. 
Do NOT list: statements about SiteBlitz, general statements about what an address of their own would do for customers, and the page address given in the facts.
Answer with ONE JSON object only: {"unsupported": ["short quote of each unsupported statement"]}. If everything is supported, answer {"unsupported": []}."""


def unsupported_claims(env: dict, facts: list[dict], name: str, data: dict) -> list[str]:
    text = "BODY: " + data["body"] + "\nFOLLOWUP 1: " + data["followup_1"] + "\nFOLLOWUP 2: " + data["followup_2"]
    user = "FACTS:\n" + json.dumps(facts, ensure_ascii=False) + f"\nBUSINESS NAME: {name}\nEMAIL:\n" + text
    try:
        out = json.loads(ollama_chat(env, VERIFY_SYSTEM, user, temperature=0.0))
        items = out.get("unsupported", [])
        return [str(i)[:80] for i in items if str(i).strip()][:4] if isinstance(items, list) else []
    except Exception:
        return ["fact check call failed"]


def write_copy(env: dict, c: dict, facts: list[dict], lang: str, angle: str) -> tuple[dict | None, list[str]]:
    lang_rule = ("simple English." if lang == "en" else
                 "the business page is in Hindi or Gujarati, so write simple Hinglish (Hindi in Roman letters), polite, short.")
    system = SYSTEM.replace("LANG_RULE", lang_rule)
    user = f"ANGLE: {angle}\n" + "FACTS:\n" + json.dumps(facts, ensure_ascii=False, indent=1) + f'\nBUSINESS NAME: {c["name"]}\nPAGE ADDRESS: {host_of(c["website"] or "")}'
    problems: list[str] = []
    for attempt in range(3):
        msg = user if not problems else user + "\nYour last answer failed these checks, fix them: " + "; ".join(problems)
        try:
            data = json.loads(ollama_chat(env, system, msg))
        except Exception as exc:  # network, bad JSON: retry, then give up on this lead
            problems = [f"call failed: {type(exc).__name__}"]
            time.sleep(3)
            continue
        problems = validate_copy(data, c["name"], facts, host_of(c["website"] or ""), c["category"])
        if not problems:
            bad = unsupported_claims(env, facts, c["name"], data)
            if not bad:
                return data, []
            problems = ["the fact checker found statements about the business that the facts do not support: " + " | ".join(bad)]
    return None, problems


def to_iso(value: str | None) -> str:
    if value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_record(c: dict, copy: dict, lang: str, run_id: str) -> dict:
    copy = {k: (tidy(v) if isinstance(v, str) else v) for k, v in copy.items()}
    host = host_of(c["website"] or "")
    reasons = [r.strip() for r in (c["hot_reasons"] or "").split(",") if r.strip()][:3]
    reasons.append(f"email shown publicly on {host_of(c['email_source_url'])}")
    rec = {
        "platform": "email", "kind": "email",
        "profileUrl": c["email_source_url"], "handle": host, "displayName": c["name"], "businessName": c["name"],
        "website": c["website"], "publicEmail": c["email"], "country": "India", "city": c["city"],
        "category": c["category"], "postExcerpt": re.sub(r"\s+", " ", c["email_excerpt"]).strip()[:500],
        "foundAt": to_iso(c["site_visited_at"]), "score": int(c["hot_score"]), "reasons": reasons[:5],
        "draft": draft_text(copy["subject"], copy["body"]),
        "followups": [copy["followup_1"].strip(), copy["followup_2"].strip()],
        "language": lang, "model": MODEL, "runId": run_id,
    }
    rec["draft"] = draft_text(copy["subject"], copy["body"])
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--pool", type=int, default=0, help="candidates to try (default count*2)")
    ap.add_argument("--out", default=str(HERE / "out"))
    args = ap.parse_args()
    env = read_env(OLLAMA_ENV, ("AAZIKO_OLLAMA_URL", "AAZIKO_OLLAMA_API_KEY"))
    if not env.get("AAZIKO_OLLAMA_URL") or not env.get("AAZIKO_OLLAMA_API_KEY"):
        print("STOP: Qwen settings missing"); return 2
    try:
        req = urllib.request.Request(env["AAZIKO_OLLAMA_URL"].rstrip("/") + "/api/tags",
                                     headers={"Authorization": f"Bearer {env['AAZIKO_OLLAMA_API_KEY']}"})
        tags = json.loads(urllib.request.urlopen(req, timeout=30).read())
        if MODEL not in [m["name"] for m in tags.get("models", [])]:
            print("STOP: model not on server"); return 2
    except Exception as exc:
        print(f"STOP: Qwen offline ({type(exc).__name__})"); return 2

    run_id = datetime.now(timezone.utc).strftime("email-1214-%H%M%S")
    cands = pick_candidates(args.pool or args.count * 2)
    cands, supp_note = asyncio.run(drop_suppressed(cands))
    print(f"candidates {len(cands)}; suppression: {supp_note}")
    out_dir = Path(args.out); out_dir.mkdir(parents=True, exist_ok=True)
    records, skipped = [], []
    for c in cands:
        if len(records) >= args.count:
            break
        facts = build_facts(c)
        text_probe = " ".join([c["name"], c["email_excerpt"], c.get("media_description") or ""])
        lang = "hi-Latn" if has_devanagari_or_gujarati(text_probe) else "en"
        copy, problems = write_copy(env, c, facts, lang, ANGLES[len(records) % len(ANGLES)])
        if not copy:
            skipped.append((c["id"], problems)); print("skip", c["id"], problems); continue
        rec = make_record(c, copy, lang, run_id)
        errs = validate_record(rec)
        if errs:
            skipped.append((c["id"], errs)); print("skip", c["id"], errs); continue
        rec["_fact_id"] = copy.get("fact_id")  # stripped below; kept in the CSV for the reader
        records.append(rec)
        print(f"ok {len(records)}/{args.count} {c['city']} / {c['category']} fact={copy.get('fact_id')}")
    jsonl = out_dir / f"drafts-{run_id}.jsonl"
    with jsonl.open("w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps({k: v for k, v in r.items() if not k.startswith("_")}, ensure_ascii=False) + "\n")
    with (out_dir / f"drafts-{run_id}.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["business", "city", "state_category", "score", "email", "source_page", "fact_used", "subject", "draft", "followup_1", "followup_2", "language"])
        for r in records:
            subj = r["draft"].split("\n", 1)[0].removeprefix("Subject: ")
            w.writerow([r["businessName"], r["city"], r["category"], r["score"], r["publicEmail"], r["profileUrl"],
                        r["_fact_id"], subj, r["draft"], r["followups"][0], r["followups"][1], r["language"]])
    (out_dir / f"summary-{run_id}.txt").write_text(
        f"run {run_id}\nrecords {len(records)}\nsuppression: {supp_note}\nskipped {len(skipped)}\n", encoding="utf-8")
    print(f"WROTE {jsonl} ({len(records)} records, {len(skipped)} skipped)")
    return 0 if len(records) >= args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
