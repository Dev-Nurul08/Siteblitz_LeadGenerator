# HANDOFF addendum - D4b hot leads: archive for all tier 1 + checked details - 2026-12-08

- Gap found: 2,380 tier 1 leads (own domain lapsed / parked) never had the Wayback step (only the top 200 had it;
  67% of those had an old site). `hot_leads_fetch.py --add-archive` adds it without deleting saved photos (resume by
  `site_check`). Full run started 11:10 for 2,350 leads (~30 s each, ~20 h): log
  `E:\SiteBlitz-World-Business-Data\_work\hot_archive\full-2026-12-08.log`. Test on 8: 3 old sites, 2-5 images each.
- `scripts/hot_leads_details.py`: ScrapeGraphAI (local Qwen) reads the archived page (saved as `old_site.html`) for
  about / services / people / year / timings / phones / emails / address / prices; every value is checked against the
  page text, the rest goes to `details.dropped`. Test on 6: 4 with details, 0 invented values kept. Output
  `hot_leads_details.csv`. A loop (`_work\hot_archive\details-loop.ps1`) runs it every 30 min until the archive pass ends.
- Tools: Scrapling not needed (archive pages are plain HTML, httpx works). Agent Reach not used: Facebook / Instagram
  need a login and its browser port is still the default (rule 9). Tier 2 (no website, 1,456) gets nothing new
  from these sources.
- Next: when both logs say done, zip `india\hot_leads` for the founder (asked 2026-12-08).

# HANDOFF addendum - D4 India hot leads - 2026-12-04 (Director task)

## Done
- `backend/app/places_hot.py`: tier 1 (tried to get online) / tier 2 (no website, site-pays category, confidence
  >= 0.7), chains / govt / worship / ATM / bank / low-confidence / Tranco-popular dropped, hot_score + hot_rank, in
  SQL (TEMP-table scan, short swap). The loader rebuilds it with the ranks (`update_hot_leads`, `HOT_VERSION`).
- `scripts/hot_leads_fetch.py`: Facebook page picture (Graph, no token), own page (robots.txt first), Wayback
  snapshot of lapsed / parked / dead sites; `lead.json` + photos per lead in
  `E:\SiteBlitz-World-Business-Data\india\hot_leads\<overture_id>\`, `hot_leads.csv/xlsx`, `COUNT.txt` (KPI line).
- API `GET /api/v1/places/hot`, `/places/hot/{id}/files/{name}`; page India places -> "Hot leads + photos".
- Rules and weights: `docs/DASHBOARD.md` "Hot leads". Tests: `backend/tests/test_scripts/test_places_hot.py` (8);
  with ranking + loader tests 30 passed. Shots: `E:\SiteBlitz-World-Business-Data\_work\dashboard_screens\2026-12-04\hot\`.

## Numbers (2026-12-04 14:38, list v3)
- Tier 1 139,189, tier 2 209,412. Photos checked 4,102 leads; finished (mobile + >= 1 photo) 3,878 = COUNT.txt
  (tier 1 2,485, tier 2 1,393). Facebook picture found for 3,937, none for 138, no numeric page id 22.
  Archive snapshots used for 127 of the top 200 tier 1; 107 tier 1 leads have 2+ photos (logo + site / archive images).
- Tier 1 is thin in states the crawler has not reached yet (Punjab, UP, Tamil Nadu, West Bengal): it grows as
  visits.jsonl grows (495k of 813k sites on 2026-12-04).

## Known gaps
- The archive name check is a word match: a common distinctive word ("Prime Eye Care") can pass on another
  business's page. Read the snapshot link in lead.json before using its text.
- No ratings / reviews / hours / opening date in Overture: not scored, shown as "not in the data".
- graph.facebook.com robots.txt says `Disallow: /` (API host); one call per lead. Turn off with `--sources site,archive`.
- The hourly refresh holds the write lock for minutes; the fetcher retries (`while_locked`). It adds 6-9 min to a
  refresh when ranks change.

## Next
- More photos: `.venv\Scripts\python.exe -X utf8 scripts\hot_leads_fetch.py --tier 1 --limit 1000 --sources facebook,site`
  then `--refetch --limit N` (adds the archive, ~25 s per lead) for the leads you will pitch first.

# HANDOFF — SiteBlitz Lead Generator — Phase E (email engine v2, E1-E6) — 2026-11-12

## Done
- **Two strategy rounds with ChatGPT** (`docs/debate/2026-11-12-clients-without-selling/`, `docs/debate/2026-11-12-email-engine-personas/`).
  - The agency kit is in `docs/agency/`.
  - The founder then chose email: spec lock `docs/spec/email-engine-v2.md` (20 rows), approved with "go for all".
- **E1 eligibility.** For each (business, email) the app decides TIER1 / TIER2 / HOLD, with reason codes. Every address keeps its source URL, capture date and an excerpt.
  - Email verification: syntax + MX, then Bouncer when a key is set.
  - A rendered 390 px phone check takes a screenshot.
  - SITE_DOWN is re-checked right before sending.
  - The founder's Instagram check is an API.
  - `discover_contacts()` and the generated-email CSVs are deleted.
  - Pool: 10,725 Gujarat businesses visited; 26 are eligible once verified.
- **E2 sending core.**
  - Scheduler: Tue-Thu, 09:00-11:30 / 14:00-16:30 IST.
  - Caps: 30 per mailbox per day; 25 campaign + 5 replies; ramp 10/15/20.
  - Worker: lock file; fresh website suppression check before every SMTP submission; RFC 8058 headers.
  - DSN parser and the pause/stop rules.
  - An UNCERTAIN send is never retried.
- **E3 batch screen** (React Outreach tab).
  - Flow: select → AI writes T1-T3 → validator → READY/HOLD cards with evidence → approve → scheduled.
  - The 11th lead on a 10-a-day day is refused.
  - Screenshots: `docs/screenshots/e3-batch/`.
- **E4 reply loop.**
  - IMAP reconcile at least every 24 h.
  - Deterministic stop / complaint / out-of-office rules; the model labels the rest.
  - AI drafts wait for approval; snapshots are created on the website.
  - Daily brief API and `/start-day` (`.claude/commands/start-day.md`).
  - 87-reply eval set: 0 missed stop.
- **E5 recordings.** The founder's recorded voice per vertical comes from `docs/outreach/recordings.json`.
- **Website (E:\Temp\SiteBlitz) O1** is built and live:
  - `/u/` unsubscribe, the suppression API and `/s/` snapshot pages; 368 tests.
  - The truthful site was deployed by the website session (fa3cd13). Claude checked production: 0 invented reviews, no Mumbai, no withdrawn prices.
- **Pre-send persona review (gate h)** with ChatGPT and a Claude panel; 5 fixes applied:
  - NO_VIEWPORT sentence and subject reworded;
  - T2 names the sender;
  - WhatsApp/phone replies can stop a sequence;
  - Instagram-only leads with an own-domain address are held.
- **Tests:** 805 passed on the final code (after the pre-send fixes); the frontend build passes; the website has 368 tests.

## Files changed
- `backend/app/engines/eligibility/`, `services/eligibility_service.py`, `models/eligibility.py`, `api/v1/outreach.py` — E1 rules, verification, render check, API.
- `backend/app/engines/sending/`, `models/sending.py`, `services/{sending,delivery_rules,outreach_worker}_service.py`, `api/v1/outreach_sending.py`, `scripts/outreach_worker.py` — E2 sending core, plus replied-elsewhere and sequence search.
- `backend/app/engines/writer/{writer,validator}.py`, `models/outreach_batch.py`, `services/batch_service.py`, `api/v1/outreach_batches.py`, `frontend/src/pages/BatchScreen.jsx` — E3 pilot templates and batch screen.
- `backend/app/engines/replies/`, `models/replies.py`, `services/{reply,inbox_guard,brief}_service.py`, `api/v1/outreach_replies.py`, `scripts/outreach_reconcile.py`, `scripts/register_outreach_tasks.ps1`, `.claude/commands/start-day.md` — E4.
- `scripts/pool_e1.py`, `scripts/render_check.cjs`; `enrichment/site_visit.py` and `discovery.py` — crawl memory fixes and UTC times.
- `docs/spec/email-engine-v2.md`, `email-engine-v2-contracts.md` — spec and the cross-repo contract, with the token known-answer vector.
- `docs/outreach/{pilot-templates,e2-notes,e3-notes,e4-notes,e1-eligibility-run-2026-11-12,email-engine-setup,e6-launch-gates}.md`, `recordings.json` — templates, decisions, the founder setup guide, the gate log.
- `docs/agency/` — the agency kit; `docs/PHASES.md`, `docs/DECISIONS.md`, `CLAUDE.md`.

## Decisions made
- India-only pilot.
  - Tier 1 addresses only: found on the business's own page, or seen by the founder.
  - Three observations: SOCIAL_ONLY / NO_VIEWPORT / SITE_DOWN.
  - Mailforge is the sending service: its Terms §3.4(1) allow unsolicited B2B outreach where the law allows it.
  - No Gmail, Workspace or Vercel sending.
- The website's suppression list is authoritative. The laptop keeps only a display copy.
- Synthetic voice stays banned; only the founder's own recording is used.
- Sample pages only after a positive reply; no tracking pixels and no "opens" count.
- Worker phases ran in separate git worktrees, then were merged; conflicts were additive only.
- Defaults for the open questions are listed in `docs/DECISIONS.md` (2026-11-12, email engine v2 build).

## Known broken / deliberately skipped
- **Website outreach routes answer 503** — `OUTREACH_API_KEY` and `OUTREACH_SIGNING_SECRET` are not set in Vercel. Claude's Vercel production change was denied by the safety classifier, so this needs the founders (O2).
- **0 leads are sendable** — there is no `BOUNCER_API_KEY`, sender facts, sending domains or Mailforge mailboxes yet. 26 leads become eligible once verified.
- **Pool too small for more than about 2 weeks** — automated Instagram reading is banned, so SOCIAL_ONLY needs the founder's checks and a separate import.
- **Real AI-writer pass rate and cost not measured** — the tests stub the model. Start with a batch of 1.
- **Seed tests, 10-reader test, "founder reads 20" (gates c, g, i) not done** — they need the founders.
- **Leftover worktrees** `E:\tmp\_lg_e2`, `_lg_e3`, `_lg_e4` (branches merged) and `.claude/worktrees/agent-a8e5388c0ea15d512` (unused) remain. `_lg_e3\frontend\node_modules` is a JUNCTION to the main checkout's folder: remove the junction with `rmdir` (no `/s`) before `git worktree remove`, never `rm -rf`.
- **Scratch folders** `E:\tmp\_strategy\`, `E:\tmp\_sb_deploy_e0\`, `E:\tmp\_lg_e3_qa\`, `E:\tmp\_sb_outreach_qa\` and `%TEMP%\lg_e2_smoke` can be deleted.

## Next session starts here
- Phase E6 (pilot launch): once the founders finish `docs/outreach/email-engine-setup.md` sections 2-4, run the remaining launch gates (seed tests, live unsubscribe, verification of the 26). Then write batch 1 with ONE lead, read it, and raise the ramp to stage 1.
- First command: `.venv\Scripts\python.exe scripts\outreach_worker.py --check`
- Watch out for: this PC often has < 1 GB free RAM. Crawls need `--min-free-mb`, and the full test suite (~5 min) can hit MemoryError while other sessions run.
