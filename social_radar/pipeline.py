"""One radar run: collect (platforms in parallel, one own tab each) -> website check ->
Qwen scoring -> contract records -> drafts-<runId>.jsonl + .csv, with a run log."""

from __future__ import annotations

import asyncio
import json
import secrets as pysecrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .collect import collect_platform
from .config import DEFAULT_PORTS, MODEL, OUT_DIR, load_secrets
from .contract import dedupe, validate_record
from .export import append_jsonl, read_jsonl, seen_keys, write_csv, write_jsonl
from .models import Candidate
from .prefilter import PARTNER_CATEGORY, PARTNER_SCORE_CAP, job_ad_reason, partner_reason
from .safety import RunLog, utc_now_iso
from .scorer import QwenOffline, Scorer
from .website_check import check_website, classify_link, own_site_links


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%MZ") + "-" + pysecrets.token_hex(2)


def _in_text(value: str, text: str) -> bool:
    return bool(value) and value.lower() in text.lower()


def drop_job_ads(cands: list[Candidate], runlog: RunLog) -> tuple[list[Candidate], dict[str, int]]:
    """Job ads and recruiter posts are not leads: skip them before website checks and scoring."""
    keep: list[Candidate] = []
    skipped: dict[str, int] = {}
    for c in cands:
        why = job_ad_reason(c)
        if why:
            skipped[c.platform] = skipped.get(c.platform, 0) + 1
            runlog.note(c.platform, "skipped job ad", handle=c.handle, why=why)
        else:
            keep.append(c)
    return keep, skipped


def to_record(c: Candidate, r: dict[str, Any], run_id: str) -> dict[str, Any]:
    source = " ".join([c.postText, c.bio, c.displayName, c.city, c.headline, c.website])
    city = (r.get("city") or c.city or "").strip()
    city = city if _in_text(city, source) else ""
    country = (r.get("country") or "").strip()
    # A country is kept only when the data states it, or follows from a stated city.
    country = country if (_in_text(country, source) or city) else ""
    category = (r.get("category") or "small business").strip()[:80]
    score = int(r["score"])
    # agencies / marketers / web designers / white-label pitches are partners, not customers: they
    # keep their record but score below 60, so a run never writes them as a customer draft
    if partner_reason(category=category, post=c.postText,
                      profile=" ".join([c.displayName, c.handle, c.headline, c.bio, c.platformCategory]),
                      draft=" ".join([r.get("draft", "")] + list(r.get("followups") or []))):
        category, score = PARTNER_CATEGORY, min(score, PARTNER_SCORE_CAP)
    rec: dict[str, Any] = {
        "platform": c.platform,
        "kind": r["kind"],
        "profileUrl": c.profileUrl,
        "handle": c.handle,
        "displayName": c.displayName or c.handle,
        "category": category,
        "postExcerpt": (c.postText or c.bio or c.headline)[:500],
        "foundAt": c.foundAt or utc_now_iso(),
        "score": score,
        "reasons": r["reasons"][:5],
        "draft": r["draft"][:600],
        "followups": r["followups"][:2],
        "language": r.get("language") if r.get("language") in ("en", "hi-Latn") else "en",
        "model": MODEL,
        "runId": run_id,
    }
    # postUrl only for a comment: the contract's dedupe key is postUrl-or-profileUrl, so a DM
    # keyed on the profile means one DM per account across runs.
    if r["kind"] == "comment" and c.postUrl:
        rec["postUrl"] = c.postUrl
    optional = {
        "businessName": (r.get("businessName") or "").strip(),
        "website": c.website if c.website.startswith(("http://", "https://")) else "",
        "publicEmail": c.publicEmail,
        "country": country,
        "city": city,
        "postedAt": c.postedAt if c.postText else "",
    }
    rec.update({k: v for k, v in optional.items() if v})
    return rec


async def website_signals(cands: list[Candidate], runlog: RunLog, concurrency: int = 4) -> None:
    sem = asyncio.Semaphore(concurrency)

    async def one(c: Candidate) -> None:
        if c.platform == "linkedin":
            # a search card has no link field; profiles are not visited on LinkedIn
            c.websiteSignals, c.websiteNote = ["not_checked"], "LinkedIn search card has no website field"
            return
        links = [c.website, *c.bioLinks] if c.website else list(c.bioLinks)
        links = [u for u in dict.fromkeys(links) if u]
        own = own_site_links(links)
        if not links:
            c.websiteSignals = ["no_website"]
            return
        if not own:
            c.websiteSignals = sorted({s for u in links for s in classify_link(u)})
            return
        async with sem:
            runlog.action(c.platform, "http_get_website", url=own[0])
            try:
                signals, note = await check_website(own[0])
            except Exception as exc:  # a stranger's site must never stop the run
                signals, note = ["site_unreachable"], type(exc).__name__
        c.websiteSignals, c.websiteNote = signals or ["own_website_ok"], note

    await asyncio.gather(*(one(c) for c in cands))


async def score_all(cands: list[Candidate], *, run_id: str, runlog: RunLog, scored_path: Path,
                    concurrency: int = 2) -> tuple[list[dict[str, Any]], str]:
    secrets = load_secrets()
    scorer = Scorer(secrets)
    try:
        if not await scorer.online():
            return [], "Qwen offline: scoring skipped, raw data kept"
        sem = asyncio.Semaphore(concurrency)
        drafts_so_far: list[str] = []
        records: list[dict[str, Any]] = []
        offline = False

        async def one(c: Candidate) -> None:
            nonlocal offline
            if offline:
                return
            async with sem:
                runlog.action(c.platform, "qwen_call", handle=c.handle)
                try:
                    result, problems = await scorer.score(c, list(drafts_so_far))
                except QwenOffline as exc:
                    offline = True
                    runlog.note(c.platform, "Qwen went offline", error=str(exc))
                    return
            row = {"handle": c.handle, "platform": c.platform, "problems": problems,
                   "result": result}
            append_jsonl(scored_path, row)
            if result is None:
                return
            drafts_so_far.append(result["draft"])
            rec = to_record(c, result, run_id)
            errs = validate_record(rec)
            if errs:
                append_jsonl(scored_path, {"handle": c.handle, "contract_errors": errs})
                return
            records.append(rec)

        await asyncio.gather(*(one(c) for c in cands))
        return records, ("Qwen went offline during scoring" if offline else "ok")
    finally:
        await scorer.aclose()


WEAK_OWN_SITE = ("site_unreachable", "placeholder_or_parked")


def has_working_own_site(c: Candidate) -> bool:
    """True when the account links its own website and that site answered (a dead, parked or erroring
    site does not count as having a website)."""
    links = [u for u in [c.website, *c.bioLinks] if u]
    if not own_site_links(links):
        return False
    return not any(s in WEAK_OWN_SITE or s.startswith("site_error_") for s in c.websiteSignals)


def lead_filter_reason(rec: dict[str, Any], c: Candidate, *, country: str = "",
                       no_website: bool = False) -> str:
    """Run-level filters (--country, --no-website): why this scored lead is not kept, or ""."""
    if no_website and has_working_own_site(c):
        return "has a working own website"
    if country and rec.get("country", "").lower() != country.lower():
        return f"country not stated as {country}"
    return ""


async def run(platforms: list[str], queries: dict[str, list[str]], *, max_loads: int,
              search_loads: dict[str, int], min_score: int, ports: dict[str, int],
              check_sites: bool = True, run_id: str | None = None, max_drafts: int = 0,
              country: str = "", no_website: bool = False, workers: int = 2) -> dict[str, Any]:
    """Collect and score at the same time: every account read goes to a queue that the scorers
    take from. With max_drafts > 0 the collectors stop loading pages once that many drafts are kept."""
    run_id = run_id or new_run_id()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    runlog = RunLog(OUT_DIR / f"run-{run_id}.log.jsonl")
    raw_path = OUT_DIR / f"raw-{run_id}.jsonl"
    scored_path = OUT_DIR / f"scored-{run_id}.jsonl"
    skip = seen_keys(OUT_DIR)
    runlog.note("all", "run start", runId=run_id, platforms=platforms, max_loads=max_loads,
                max_drafts=max_drafts, country=country, no_website=no_website)

    collected: list[Candidate] = []
    queue: asyncio.Queue[Candidate | None] = asyncio.Queue()
    target_reached = asyncio.Event()

    def keep(c: Candidate) -> None:
        collected.append(c)
        append_jsonl(raw_path, c.to_dict())
        queue.put_nowait(c)

    scorer = Scorer(load_secrets())
    qwen_online = await scorer.online()
    qwen_status = "ok" if qwen_online else "Qwen offline: scoring skipped, raw data kept"
    records: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    drafts_so_far: list[str] = []
    skipped: dict[str, dict[str, int]] = {p: {} for p in platforms}

    def count_skip(platform: str, why: str) -> None:
        bucket = skipped.setdefault(platform, {})
        bucket[why] = bucket.get(why, 0) + 1

    async def score_one(c: Candidate) -> None:
        nonlocal qwen_online, qwen_status
        why = job_ad_reason(c)
        if why:
            count_skip(c.platform, "job ad")
            runlog.note(c.platform, "skipped job ad", handle=c.handle, why=why)
            return
        if check_sites:
            await website_signals([c], runlog)
        if no_website and has_working_own_site(c):
            count_skip(c.platform, "has a working own website")
            runlog.note(c.platform, "skipped: has a working own website", handle=c.handle)
            return
        runlog.action(c.platform, "qwen_call", handle=c.handle)
        try:
            result, problems = await scorer.score(c, list(drafts_so_far))
        except QwenOffline as exc:
            qwen_online, qwen_status = False, "Qwen went offline during scoring"
            runlog.note(c.platform, "Qwen went offline", error=str(exc))
            return
        append_jsonl(scored_path, {"handle": c.handle, "platform": c.platform, "problems": problems,
                                   "result": result})
        if result is None:
            return
        drafts_so_far.append(result["draft"])
        rec = to_record(c, result, run_id)
        errs = validate_record(rec)
        if errs:
            append_jsonl(scored_path, {"handle": c.handle, "contract_errors": errs})
            return
        records.append(rec)
        if rec["score"] < min_score:
            return
        why = lead_filter_reason(rec, c, country=country, no_website=no_website)
        if why:
            count_skip(c.platform, why)
            runlog.note(c.platform, "scored lead not kept", handle=c.handle, why=why, score=rec["score"])
            return
        if len(dedupe([*kept, rec], seen_keys=skip)) == len(kept):
            return  # same post or account as an earlier draft
        if max_drafts and len(kept) >= max_drafts:
            return  # scored while the target was reached: kept in scored-<runId>.jsonl only
        kept.append(rec)
        if max_drafts and len(kept) >= max_drafts and not target_reached.is_set():
            target_reached.set()
            runlog.note("all", "draft target reached: collectors stop", drafts=len(kept))

    async def scorer_worker() -> None:
        while True:
            c = await queue.get()
            if c is None:
                return
            if not qwen_online or target_reached.is_set():
                continue  # stays in the raw file, unscored
            await score_one(c)

    try:
        workers_tasks = [asyncio.create_task(scorer_worker()) for _ in range(max(1, workers))]
        results = await asyncio.gather(*(
            collect_platform(p, queries.get(p, []), port=ports.get(p, DEFAULT_PORTS[p]), runlog=runlog,
                             max_loads=max_loads, search_loads=search_loads.get(p, 8),
                             skip_accounts=skip, on_candidate=keep,
                             should_stop=target_reached.is_set)
            for p in platforms))
        for _ in workers_tasks:
            queue.put_nowait(None)
        await asyncio.gather(*workers_tasks)
    finally:
        await scorer.aclose()

    per_platform = {p: {"accounts_seen": len(r[0]),
                        "read_for_scoring": sum(1 for c in collected if c.platform == p),
                        "skipped": skipped.get(p, {}),
                        "stop": r[1]} for p, r in zip(platforms, results, strict=True)}
    kept = dedupe(sorted(kept, key=lambda r: -r["score"]), seen_keys=skip)
    drafts_path = OUT_DIR / f"drafts-{run_id}.jsonl"
    write_jsonl(drafts_path, kept)
    write_csv(drafts_path.with_suffix(".csv"), kept)
    summary = runlog.summary(runId=run_id, per_platform=per_platform, qwen=qwen_status,
                             scored=len(records), drafts_written=len(kept), min_score=min_score,
                             max_drafts=max_drafts, drafts_file=str(drafts_path))
    return summary


async def rescore(raw_file: Path, *, min_score: int, check_sites: bool = True) -> dict[str, Any]:
    """Score a raw-<runId>.jsonl again (e.g. after Qwen was offline during the run)."""
    run_id = raw_file.stem.removeprefix("raw-")
    runlog = RunLog(OUT_DIR / f"run-{run_id}.log.jsonl")
    cands, _job_ads = drop_job_ads([Candidate.from_dict(d) for d in read_jsonl(raw_file)], runlog)
    if check_sites:
        await website_signals([c for c in cands if not c.websiteSignals], runlog)
    drafts_path = OUT_DIR / f"drafts-{run_id}.jsonl"
    records, qwen_status = await score_all(cands, run_id=run_id, runlog=runlog,
                                           scored_path=OUT_DIR / f"scored-{run_id}.jsonl")
    kept = [r for r in records if r["score"] >= min_score]
    kept = dedupe(sorted(kept, key=lambda r: -r["score"]),
                  seen_keys=seen_keys(OUT_DIR, exclude=drafts_path))
    write_jsonl(drafts_path, kept)
    write_csv(drafts_path.with_suffix(".csv"), kept)
    return runlog.summary(runId=run_id, qwen=qwen_status, scored=len(records),
                          drafts_written=len(kept), min_score=min_score)


def load_queries(path: str | None) -> dict[str, list[str]]:
    from .queries import DEFAULT_QUERIES

    if not path:
        return DEFAULT_QUERIES
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {k: [str(q) for q in v] for k, v in data.items()}
