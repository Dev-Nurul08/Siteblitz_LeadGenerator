# Leads service and team sync (12 Dec 2026)

The lead generator's side of `TEAM-CONTRACT.md` (website workspace <-> Sitara bot <-> lead generator):

| What | Where | Direction |
|---|---|---|
| **Leads service**: read-only API over the India places database | `backend/leads_service/`, port **8731** on `127.0.0.1` | website -> here (through a tunnel, server side only) |
| **push_hot**: sends the best hot leads to the website | `scripts/push_hot.py` | here -> website `POST /api/sync/leads` |
| **Index export**: aggregates for the India Website Index | `scripts/build_index_export.py` -> `data/index-export/` | files |

The dashboard (port 8730, owner sign-in) is untouched. The leads service is a separate process and never writes.

## Keys (never in git, never printed)
- `LEADS_SYNC_KEY`, 64 hex characters: `scripts\leads_api\make-key.ps1` writes
  `%LOCALAPPDATA%\SiteBlitzLeadGen\leads-sync.env` (only this Windows user can read it). The website gets the same value as its
  `LEADS_SYNC_KEY`. A key shorter than 32 characters or none = the service answers **503**; a wrong one **401**.
- `OUTREACH_API_KEY` + `OUTREACH_PUBLIC_BASE_URL` in the project `.env` (email engine v2): `push_hot --send` asks the
  website's suppression list with them. **Both are filled in the main checkout's `.env` since 12 Dec (checked: set, not printed),
  so a real `--send` reaches the LIVE website's suppression list and then the live `/api/sync/leads`.** Without them `--send`
  still refuses to run (fail closed). `--web-url` must be `https` and the same host as `OUTREACH_PUBLIC_BASE_URL`.

## Run the service
```
scripts\leads_api\start-leads-api.ps1            start (pid file: a second copy cannot stack up)
scripts\leads_api\start-leads-api.ps1 -Status    pid and /health
scripts\leads_api\start-leads-api.ps1 -Stop      stops only the process this script started
scripts\leads_api\register-leads-api-task.ps1    register "SiteBlitz Leads API (logon)" in Task Scheduler (NOT registered yet)
```
Log: `%LOCALAPPDATA%\SiteBlitzLeadGen\logs\leads-api.log` (a "starting" line at start and a "stopped" line on a clean shutdown such as
Ctrl-C; `-Stop` kills the process, so that case has no "stopped" line. No request log, so no search text is stored).
A warm-up thread touches the first pages at start, so the first real request is not a cold-disk one.

## Serving copy of the hot list (speed)
A page of 100 hot leads is 100 random reads in the 4 GB places table: 250-800 ms on this PC when the disk is busy. So the service
also reads a **serving copy**: `C:\wt\lg-data\leads_hot_serve.db` (SSD, about 500 MB, the finished LEAD of each of the 425,223 hot
leads, clustered by `hot_rank`, with its own indexes and name index). Build it: `.venv\Scripts\python.exe scripts\build_hot_serve.py`
(about 7-25 minutes; never on F:, which is the hard disk the live bots use). **Stop the service first**
(`start-leads-api.ps1 -Stop`): it holds the old copy open and Windows refuses the final rename; the script checks this in the
first second and stops with a message instead of failing after the work. Start the service again afterwards. It is only a cache: it stores which load of the places
database it came from, and the service ignores it (and reads the places database) as soon as that no longer matches, so run the
build again after each loader run. Another place: `LEADS_SERVE_DB` in the environment or `leads-sync.env`.

## API (`Authorization: Bearer <LEADS_SYNC_KEY>`; JSON; GET only)
`GET /health` (open, no data) -> `{ok, database}`.

`GET /v1/places` -> `{ok, items:[LEAD], next, total, totalCapped, source:{name, licence}}`

| Param | Meaning |
|---|---|
| `q` | name search, 3-80 characters (trigram index, any part of the name, any case) |
| `state` | official name (`Gujarat`, `Jammu and Kashmir`): every spelling the map data uses is included |
| `city` | exact name, any case |
| `category` | database id (`dental_clinic`) or the plain words (`Dental clinic`) |
| `needsWebsite` | `true` = no usable website; `false` = has one that worked; "not checked yet" is in neither |
| `tier` | **hot leads only**: `1`, `2`, or `0` = any hot lead; ordered by `hotRank`. Without `tier` the whole 2.6 M list, ordered by id |
| `hasPhone`, `hasEmail` | true / false |
| `limit` | 1-100, default 50 |
| `after` | the `next` of the previous page (opaque cursor; a hot-list cursor is refused on the full list and the reverse) |

- `total` is capped at 10,000 (`totalCapped: true` then), only on the first page (no `after`), and `null` if counting a rare
  filter took over 0.12 s (the page still comes). `next` is `null` on the last page.
- LEAD fields follow the contract. **Missing = absent**; arrays are `[]` when empty. `needsWebsite` is `true`/`false`, absent
  when the site was not checked. `tier`, `hotScore`, `hotRank` only for hot leads; `indiaRank` when ranked; `reasons` in plain words.
  `siteStatus` is the crawler's word (`live`, `dead`, `parked`, ...); `checkedAt` the day the site was visited (absent if never).
- The key is checked **before** the parameters, so a request without it gets 401 and learns nothing about them.
  `hasPhone=false` needs a `state`, `city` or `category` (422 otherwise) and then answers an empty page at once: every place in this
  database has a mobile number (the export only holds places with one). `/v1/stats` is not stopped by a used-up row budget.
- Errors: 401 wrong/missing key, 422 bad parameter (`limit` > 100, `q` < 3 characters, bad `after`, a NUL character),
  429 rate limit or daily row budget (`Retry-After`), 503 no key configured / database missing / a query over 8 s (add a filter).

`GET /v1/stats` -> totals (places, hot, with email / WhatsApp, needs-website split), `tiers`, `signals` (with plain meaning),
`states` (hot tier 1 / tier 2 per official state, places and % needing a website where the loader stored them), `categories`
(the 80 largest of all places), and `source` dates (listing load, website visits, hot list built, scored). Cached 3 h.

Limits (a leaked key must not be able to empty the database in an hour):
- **30 requests/minute per key** (`LEADS_RATE_PER_MINUTE`) and **50,000 rows per key per UTC day** (`LEADS_DAILY_ROW_BUDGET`,
  counted from the rows a list request returns; the request that crosses the line is served, the next ones get 429 until
  00:00 UTC). Both come from the environment (or `leads-sync.env`); a missing, zero or non-numeric value means the default,
  never "off". The day's count is kept in `%LOCALAPPDATA%\SiteBlitzLeadGen\leads-budget.json` (a hash prefix of the key, never
  the key) so a restart does not reset it. 50,000 rows a day = the whole hot list (425,223) in about 9 days.
- **Failed sign-ins: 10/minute per client address.** A request without the right key counts only there, never against the real
  key's allowance (so garbage cannot lock the website out). Behind the Cloudflare tunnel the client address comes from the
  forwarded header; **this was not tested through a real tunnel** (none exists yet).
- Bodies over 1 MB refused (413), any method but GET/HEAD is 405, `/v1/places/` (trailing slash) is 404, no `/docs`. SQL: every value is a bound parameter; a name search is one quoted FTS phrase; there is no `LIKE '%x%'`.

## Cleaning (what a LEAD shows) - `backend/leads_service/clean.py`
- **Names**: control characters out, spaces collapsed; ALL-CAPS and all-lower names get proper case (`SHREE GANESH STORE` ->
  `Shree Ganesh Store`, `pavan_realestate` -> `Pavan Realestate`); a mixed name keeps its capitals (`McDonald's`, `iPhone`, initialisms).
- **Phones**: a valid Indian mobile only (+91 and ten digits starting 6-9, not one digit repeated) as `+91XXXXXXXXXX`; `phone`
  is the listed mobile (or the next valid one), `otherPhones` the other valid mobiles from the listing and the business's own
  site, **duplicates merged**. Landlines are not shown (the export has no reliable STD code). `whatsapp` from a wa.me / api.whatsapp.com
  link or a found number; group links hold none.
- **Emails**: lower case, well-formed, no file names or placeholder domains, each once (listing + found on the business's own site).
- **Category**: `dental_clinic` -> `Dental clinic`; no category = absent (never "Other").
- **Reasons**: one sentence each ("The website address on its map listing does not open", "No website listed on the map", "The map
  is 90% sure this business exists as listed"). An unknown phrase is kept, never dropped or invented.
- **State** is the official name (36 states/UTs); a city typed in the state column gives no `state`. Coordinates outside India and
  a pincode that is not six digits are dropped, not corrected.

## push_hot
```
.venv\Scripts\python.exe scripts\push_hot.py --max 2000                                  dry-run (default): counts + sample, no network, no ledger
.venv\Scripts\python.exe scripts\push_hot.py --max 2000 --web-url https://<site> --send   sends in batches of 200 (max 500)
```
- Order: `hot_rank` with a **fair spread over states** (every state's best, then every state's second best, ...). `--state`, `--tier` narrow it.
- **Resumable and idempotent**: the ledger `%LOCALAPPDATA%\SiteBlitzLeadGen\data\push_hot_ledger.db` holds each accepted `oid`
  with a hash of what was sent (phone as a **salted** hash; the salt is stored in the ledger file). Run the same command again:
  sent leads are skipped, changed ones re-sent (the website upserts by `oid`), `--max` counts new leads. A refusal (401/403/503),
  a dead network or a full website budget (`storage_budget`) stops cleanly; nothing sent is lost. A batch is marked as sent
  **only** when the website answers JSON with `ok: true` and `accepted + skipped` equal to the rows sent; an HTML page,
  `{"ok": false}` or a wrong count stops the run and marks nothing (run again to continue). A batch whose body would pass 900 KB is split.
- **Known limit (not a bug): a crash between the website's "ok" and the ledger write** (power cut, kill) re-sends that one batch on
  the next run. The website upserts by `oid`, so it creates no duplicate rows; proven with 200 leads received twice.
- **Where it sends**: `--web-url` must be `https` (plain `http` only for `127.0.0.1` / `localhost` tests) and the same host as
  `OUTREACH_PUBLIC_BASE_URL`; no login, path or query in it. The host is printed before the first batch.
- **Opt-outs** (checked on `phone`, `otherPhones`, `whatsapp`, every e-mail, every e-mail domain and the website's domain, and a
  listed domain also covers its subdomains): the `opt_outs` table (`email` and `domain`) of `siteblitz_leads.db` (this checkout's, else the
  main checkout's; `--leads-db` overrides) and `%LOCALAPPDATA%\SiteBlitzLeadGen\do-not-contact.txt` (**strict format**: one entry per line, either a phone
  number (`+`, spaces, dashes and brackets are ignored; then 10 digits, or `91` / `0` + 10 digits; Devanagari and Gujarati digits are
  read as ASCII; mobile or STD landline), an e-mail address, or a domain such as `shop.in`; a note only after `#`; empty and `#`
  lines are fine). **Every other line is not guessed at: with `--send` it stops the run before the first request** and the message
  names the line NUMBERS (never the lines) and the expected format. So `98765 43210 (Ramesh)`, `call 98765 43210`, two numbers on
  one line, a year or PIN after a number, an e-mail plus a number, `shop.in/contact` or `@shop.in` all stop the send until you fix
  them (`98765 43210  # Ramesh` is fine). A missing or unreadable file, database or table stops it too (an empty
  `do-not-contact.txt` means "nobody listed"; create it yourself, the script never does). Every run prints how many opt-outs it loaded.
  A lead skipped for an opt-out also blocks its phone numbers and e-mail addresses. **Before the scan the whole hot list is searched**
  (the serving copy when it matches, else the places database: several minutes) for every lead that matches an opt-out; their numbers
  and e-mails are blocked for every other lead, so the result never depends on `--max`. Nobody listed = no scan. A lead sent in an
  EARLIER run that shares such a number triggers a warning (it cannot be taken back from here). E-mails are compared in lower case on
  both sides; `+tag` aliases are not folded together.
- **Skips** (counted by reason): no name; no phone and no email; `do_not_contact_phone`, `opted_out_email`, `opted_out_domain`,
  `phone_of_opted_out_lead`, `email_of_opted_out_lead`; any email on the
  **website's suppression list** (`POST /api/outreach/suppressions/check`, hashes only, asked fresh right before the send; if it
  cannot be asked nothing is sent); the **same mobile as a better-ranked lead** (merged into the best lead, also across runs);
  already sent with the same data.
- `--accept-no-web-suppression` exists for an owner decision only (local lists still apply); it is not used by any script.
- Output masks phones (last 4 digits).
- Exit code: 0 = ok (or the website's storage budget ended it after some leads were stored); **3 when the website refused every lead of the
  run** (`all_refused`) or the run stopped; 2 when an opt-out source is missing or has unreadable lines; 1 on a refused destination.

## Lead Profile inputs (kundali, order KUND-1214)
The website's Lead Profile + Call Guide (`src/lib/kundali` in the SiteBlitz repo) is built from stored facts only. This side
collects them per hot lead and sends them along the existing paths; there is no new endpoint.

- **Scan job** `scripts/kundali_scan.py` (`backend/leads_service/kundali.py`, `kundali_job.py`): at most **50 leads a run**
  (`--max`, 1-50). Order: the oids in `--oids-file` (leads assigned or about to be assigned), then leads already on the website
  (push ledger, read-only), then the hot rank. Per lead it writes `kundali.json` into the lead folder (and the lead's hash into
  `kundali_index.json` in the hot dir) **at once**, so a stop loses nothing: the next run skips every lead whose inputs did not
  change. A lead that failed 3 times is written without a scan (`scan_error`) and skipped later unless `--retry-failed`.
- **Masking:** phone numbers and e-mails are replaced by `<phone>` / `<email>` in every text field before anything is sent to
  Qwen or written; mobile, other phones, WhatsApp, e-mails and the detail lists are dropped (only `has_mobile`, `has_email`,
  `has_whatsapp`). A file that still holds one of the lead's stored numbers or e-mails is never written (`contact_leaks`).
- **Qwen** (`qwen3.8:27b` on the owner's model server, `AAZIKO_OLLAMA_URL` + key from the environment or
  `~/.claude-os/secrets/aaziko-ollama.env`; the key is never printed): `/api/tags` is checked first (exit 4 when offline, nothing
  sent); two network failures in a row stop the run (exit 3). One copy at a time (pid lock, exit 5).
- **Old site rating:** only a schema.org `aggregateRating` the archived old site published itself, stored as `old_site_rating`
  and shown on the website as "the old website's own claim". The map data has no ratings.
- **push_hot** attaches the inputs as `profile` to a lead row (part of the payload hash, so a lead is sent again once its profile
  exists or changes). `--no-profiles` leaves them out; the website keeps a stored profile when a row comes without one.
- **`GET /v1/places?withProfile=true`** adds `profile` to each item, behind the same key. The website asks for it only when the
  team picks rows into its database, never for the list the browser sees.
- Dry run: `py scripts/kundali_scan.py --dry-run --max 50` lists the leads it would scan, sends nothing.

## Expose it later through a named Cloudflare tunnel (not done)
`cloudflared` is installed (`C:\Users\A\bin\cloudflared`), but no tunnel exists on this PC. Owner steps:
```
cloudflared tunnel login                                  (browser; choose the zone)
cloudflared tunnel create siteblitz-leads
cloudflared tunnel route dns siteblitz-leads leads-api.<your-domain>
```
`%USERPROFILE%\.cloudflared\config.yml`:
```
tunnel: siteblitz-leads
credentials-file: C:\Users\A\.cloudflared\<tunnel-id>.json
ingress:
  - hostname: leads-api.<your-domain>
    service: http://127.0.0.1:8731
  - service: http_status:404
```
Run `cloudflared tunnel run siteblitz-leads` (as a logon task like the API). Then the website sets `LEADS_API=https://leads-api.<your-domain>`
and `LEADS_SYNC_KEY`. The service only ever listens on loopback; the tunnel is the only way in, and every route but `/health` needs the key.
Do not use a quick tunnel (`trycloudflare.com`): its address changes at every start.

## Data freshness
The service reads whatever the loader has written. At build time the places were loaded 2026-12-06, websites visited 2026-12-03 to
12-04, hot list built 2026-12-06 17:00 UTC (`/v1/stats` -> `source`). See `docs/DATA-INVENTORY.md`.
