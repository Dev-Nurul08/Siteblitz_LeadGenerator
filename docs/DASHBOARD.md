# Dashboard - permanent address, sign-in, autostart, data (2026-12-04)

## Address
- Inside the tailnet (phone / laptop with Tailscale on): **http://desktop-ejj0kne-1.tail753754.ts.net:8730/**
- On this PC: http://127.0.0.1:8730/
- The server binds exactly `127.0.0.1` and the Tailscale address `100.71.173.21`, port **8730** (8000 belongs to PIS).
  Never `0.0.0.0`, no Tailscale Funnel: nothing is reachable from the public internet.
- One process serves the API and the built frontend (`frontend/dist`); there is no Vite dev server in production.
- Plain HTTP inside the tailnet: WireGuard already encrypts the traffic, and browsers refuse `Secure` cookies on HTTP,
  so `AUTH_COOKIE_SECURE` stays `false`.

## Sign-in
- One owner account. ID: `owner`. The first password is generated on the first start and written to
  **`%LOCALAPPDATA%\SiteBlitzLeadGen\FIRST-PASSWORD.txt`** (`C:\Users\A\AppData\Local\SiteBlitzLeadGen\`).
  Save it in a password manager, then delete that file.
- The account file `owner.json` (same folder) holds the ID, an **argon2id** hash and the cookie-signing secret. The
  password itself is stored nowhere else. Nothing of it is in git.
- New password (signs every browser out), in the project folder:
  ```
  .venv\Scripts\python.exe -m backend.app.auth_cli set-password              (asks twice, hidden)
  .venv\Scripts\python.exe -m backend.app.auth_cli set-password --generate   (new one into FIRST-PASSWORD.txt)
  .venv\Scripts\python.exe -m backend.app.auth_cli status
  ```
  The running server picks the change up on the next request; no restart.
- Session: HttpOnly, SameSite=Lax cookie `sb_session`, signed (HMAC-SHA256), 30 days (`AUTH_SESSION_DAYS`).
- Wrong guesses: 5 per client address and 20 in total per 15 minutes, then `429` with `Retry-After`.
- Behind the sign-in: every `/api/...` route, `/docs`, `/redoc`, `/openapi.json`. Open: `/health`, the login route and
  the frontend files (code, no data). Code: `backend/app/auth.py`, tests: `backend/tests/test_auth/`.
- The test suite turns the sign-in off (`backend/tests/conftest.py` sets `AUTH_REQUIRED=false`); everything else,
  including `run_all.py` (dev), has it on.

## Autostart
- Task Scheduler: **`SiteBlitz Lead Generator dashboard (logon)`**, at logon of `DESKTOP-EJJ0KNE\A`, no admin, runs
  `.venv\Scripts\pythonw.exe scripts\serve_dashboard.py` (no window), no time limit.
- Register / remove: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dashboard\register-dashboard-task.ps1`
  (`-Unregister`, `-NoStart`).
- Start / stop / check: `scripts\dashboard\start-dashboard.ps1` (`-Stop`, `-Status`).
- Tailscale often comes up after logon: the server starts on `127.0.0.1` alone, checks every 15 s and re-binds with the
  Tailscale address as soon as it exists (and again if it drops and returns).
- Log: `%LOCALAPPDATA%\SiteBlitzLeadGen\logs\dashboard.log` (moved to `.log.1` above 5 MB).
- After a frontend change: `npm run build` in `frontend\`, then reload the page (no server restart needed). After a
  backend change: `start-dashboard.ps1 -Stop`, then `start-dashboard.ps1`.

## Data
Two SQLite files:

| Data | File | Page |
|---|---|---|
| India places: 2.6 M businesses + website-visit results | `%LOCALAPPDATA%\SiteBlitzLeadGen\data\india_places.db` (C: SSD, 2.8 GB) | **India places** (`#/places`) |
| Workflow: searches, Review, Hot leads, Outreach | `siteblitz_leads.db` in the project folder (gitignored) | Find, Review, Hot leads, Outreach |

### India places (loaded 2026-12-04)
- **2,598,248 rows** = part01 1,000,000 + part02 1,000,000 + part03 598,248. One row per `overture_id`: no duplicate
  ids and no row without one, so the count equals the export's 2,598,248 (and the crawler's `summary.json`).
- Website visits: read from `enriched\visits.jsonl` up to 2026-12-03 22:31 UTC: **299,199** places with a visited
  website, of 1,144,355 that list one. 212,011 will never be visited (past 20 URLs of one domain, the crawler's cap);
  the rest are visited as the crawler goes on. Run `--enrich-only` to bring them in.
- `needs_website`: **yes** 1,520,935 (no website listed, dead domain, listing or social page only, redirect to a
  listing / social page, parked); **no** 232,157 (its own site answered); **unknown** 845,156 (a site is listed but
  not visited yet: shown as "Website not checked yet").
- `has_email` 1,472,383: an email in the listing (Overture) or found on the business's own site (133,914). `has_whatsapp`
  61,623. Emails, extra phones (numbers on the site that the listing does not have), WhatsApp and social pages found on
  the site keep the page they were on and a short excerpt (`evidence_json`; detail drawer and the CSV `evidence` column).
  Nothing is guessed.
- States are as written in the map data: 520 values; 373 of them have fewer than 10 rows (a city typed in the state
  field and similar), and 55,532 rows are "(state not given)".
- Loader: `scripts/load_india_places.py` (batched upserts by `overture_id`, parameterised, resumable, idempotent; tests
  in `backend/tests/test_scripts/test_load_india_places.py`). Why not the CSV import below: about 100 rows/s, 7 h+ for
  India, and it has no fields for the visit results.
  ```
  # first load, or to continue after a stop (exit 3 = stopped on low RAM / --max-minutes: run the same command again):
  .venv\Scripts\python.exe scripts\load_india_places.py --pause-ms 20
  # new website visits since the last run (a few minutes; any time, e.g. after each crawler chunk):
  .venv\Scripts\python.exe scripts\load_india_places.py --enrich-only
  # apply every visit again (after a loader change):
  .venv\Scripts\python.exe scripts\load_india_places.py --enrich-only --reenrich
  # a new export under the same file names (rows updated by overture_id, visit results kept):
  .venv\Scripts\python.exe scripts\load_india_places.py --reload-base
  ```
  Log the output to `%LOCALAPPDATA%\SiteBlitzLeadGen\logs\`. The dashboard keeps running while the loader writes
  (WAL); no restart is needed after a load.
- Measured on 2026-12-04: full load 1,068 s (base rows 8.7 min, enrich 2 min, indexes 6 min); `--reenrich` 319 s;
  `--enrich-only` 2-4 min (most of it the domain-cap pass and the summary counts). `--min-free-mb 2000` stops cleanly
  on low RAM. The base load reads the three CSVs from E: once (the HDD the crawler uses): start it when E: is idle.
- The page: filters for state, city, category, needs a website (yes / has one / not checked yet), has email, has
  WhatsApp and name contains (3+ letters); places per state; **Export CSV** of the filtered list (every matching row,
  with an `evidence` column "kind: value <source page>"); a detail drawer with the visit and its evidence.
- Speed on 2.6 M rows: list + count 0.1-0.6 s, filter counts 0.1-1 s, name search 0.2-0.6 s; the first request after a
  restart can take 3-4 s (cold disk cache). Indexes carry every filter column, the name has an FTS5 trigram index and
  the unfiltered counts are cached by the loader (`facets_unfiltered`).

### Lead score (India places)
Every place gets a **score 0-100** and short reasons (`score`, `score_reasons`), its rank in its state
(`state_rank`, 1 = best) and in India (`india_rank`). Code: `backend/app/places_ranking.py` (SQL, batched; no Python
loop over rows). Order: score DESC, then map confidence DESC, then id. Ranks live in the narrow table `place_rank`
(rebuilt in one statement and swapped), so the hourly refresh does not rewrite the 2.9 GB places table.

| Part | Signal | Points |
|---|---|---|
| A. Website need (max 45) | `no_website` (no site listed) | 45 |
| | `domain_not_resolving` (listed site's domain is dead) | 45 |
| | `parked_page` | 43 |
| | `site_redirects_to_social` / `social_only` | 40 |
| | `site_redirects_to_listing` / `listing_only` (directory page only) | 38 |
| | site does not load (`site_status = dead`, no DNS failure) | 35 |
| | site listed, not visited yet (`needs_website = unknown`) | 12 |
| | chain site not visited (`domain_cap`, > 20 places on one domain) | 5 |
| | live own site: no https +10, no viewport (not phone-ready) +10, copyright year <= 2022 +8 | 0-28 |
| | own domain in the Tranco top-1M list (popular, established site) | -15 |
| B. Reachability (max 25) | mobile (every row of the export) | 8 |
| | WhatsApp (`has_whatsapp`: listing or own site) | 7 |
| | email (`has_email`: listing or own site) | 6 |
| | extra phone (other mobiles, landlines, or a number on the site the listing lacks) | 4 |
| C. Category value (max 15) | the opportunity scorer's tier words (`backend/app/engines/opportunity/scorer.py`, PREMIUM / MID sets, 20 / 15 / 10 there), matched anywhere in the Overture category (`dental_clinic` -> premium) | premium 15, mid 11, other 7 |
| D. Map confidence (max 8) | round(Overture confidence 0..1 x 8) | 0-8 |
| E. Online presence (max 7) | distinct social kinds (facebook, instagram, linkedin, youtube, twitter) in the listing or on the site | 1 kind 4, 2+ kinds 7 |

The total is clamped to 0..100. **Bands: hot >= 80, warm 70-79, cool < 70.** Hot means, for example: no website (45) +
mobile (8) + email (6) + a mid category (11) + good map confidence (7) + a social page (4) = 81; a business with a
working modern site cannot reach 80. First run (2026-12-04, 2,598,248 rows): hot 172,377 (6.6 %), warm 1,029,419,
cool 1,396,452; top score 93; 260,294 places (9,675 domains, nearly all chains: IOCL, HDFC Ergo, Muthoot, ...) have a
`web_rank`. Change a weight in `places_ranking.py`, bump `SCORE_VERSION`, and the next loader
run rescores every row.

- **web_rank**: the place's registered domain (`site_domain`) in the Tranco top-1M list (tranco-list.eu, free,
  research-grade ranking of the most popular domains). File: `E:\SiteBlitz-World-Business-Data\_work\tranco\top-1m.csv.zip`
  (list id 94LV2, downloaded 2026-12-04). Loaded again when the file changes (`--tranco` for another file).
- **State leaderboard** (`GET /api/v1/places/leaderboard`, page "Top leads"): states ranked by hot leads, then average
  score; with places, warm leads, average and top score, % needing a website, % with WhatsApp, % with email.
- **One name per state** (`canonical_state` in `places_ranking.py`, applied in the rank step only; the places table
  keeps the value as written). The map data spells some states several ways; they are ranked, counted and filed as the
  official name: case, spaces, `&`, accents, a `/India` or `, India` tail, a `(State)` tail and a `> City` part are
  ignored ("Jammu and Kashmir (State)", "Jammu & Kashmir", "Karnataka/India", "Maharashtra > Pune"); `STATE_ALIASES`
  maps the rest: Jammu Kashmir -> Jammu and Kashmir, Orissa -> Odisha, Pondicherry / Union Territory of Puducherry ->
  Puducherry, Uttaranchal -> Uttarakhand, National Capital Territory of Delhi / NCT of Delhi / Delhi Division -> Delhi,
  Andaman Nicobar Islands / Andaman Islands -> Andaman and Nicobar Islands, Dadra and Nagar Haveli / Daman and Diu /
  Diu -> Dadra and Nagar Haveli and Daman and Diu (one UT since 2020), AP -> Andhra Pradesh, and single-row typos
  (Aandra / Andra Pradesh, Chattisgarh, Himachal, Karnatak, Karnatka, KeralaI, Maharashta, Mdahya Pradesh, Rajastan,
  Utter Pradesh). A value that ends with a state name ("New Delhi", "South Goa", "Mumbai Maharashtra") is that state.
  Ladakh stays its own UT. **Ranked = the 28 states + 8 union territories** (`INDIA_STATES`), whatever their size;
  every other value (a city such as "Sikar", "India", "Delhi NCR", "(state not given)") is listed by the API with
  `rank: null` and gets no file. The Top leads list for a state (`sort=score&state=Jammu and Kashmir`) includes every
  spelling of it. Change the map, bump `RANK_VERSION`, and the next loader run re-ranks.
- **Files** (rewritten after every rank rebuild, also by the hourly refresh), `E:\SiteBlitz-World-Business-Data\india\ranked\`:
  `state_leaderboard.csv`, `top_500_<State>.csv` per ranked state (state_rank, india_rank, score, band, reasons, name,
  category, city, mobile, WhatsApp, email + its source, other phones, website, needs_website, site status, web_rank,
  facebook, instagram, address, overture_id) and `India_top_leads_by_state.xlsx` (Leaderboard sheet + one sheet per
  state with the same 500 rows). A file open in Excel is kept and written on the next run (log line).
- **When scores change**: a visit batch rescores its rows in the same transaction; all rows after a base load, a new
  Tranco file, a `SCORE_VERSION` change or `--rescore`. Ranks, leaderboard and files are rebuilt when anything changed.
- API: `GET /api/v1/places?sort=score` (best first; with `state=` it is that state's order = `state_rank`),
  `sort=state_rank` (every state's #1, then every #2, ...), default `sort=id`. Every filter still applies. Each row
  carries `score`, `score_reasons`, `web_rank`, `state_rank`, `india_rank`.

### Hot leads (India places, 2026-12-04)
The businesses with a mobile number that most likely buy a website now. Code: `backend/app/places_hot.py` (SQL; the
loader rebuilds the list with the ranks), photos and `lead.json` by `scripts/hot_leads_fetch.py`, API
`GET /api/v1/places/hot`, page **India places -> Hot leads + photos** (`#/places?view=hot`).

**Tier 1 = they already tried to get online** (one signal, the first that matches):

| Signal | Rule (columns) | Points |
|---|---|---|
| `parked_page` | the listed domain shows a parking / for-sale page | 40 |
| `domain_not_resolving` | the listed domain has no DNS (lapsed), and it is under a real public suffix (a typo such as `hospital.inlUD` is dropped) | 38 |
| `site_down` | the site does not load (timeout, server error), DNS fine | 36 |
| `free_builder` | the site is live on a free builder subdomain (blogspot, wixsite, godaddysites, business.site, site123, wordpress.com, netlify, ...) | 34 |
| `site_redirects_to_social` | the listed site forwards to Facebook / Instagram | 34 |
| `social_only` | a social page typed in as the website | 32 |
| `site_redirects_to_listing` / `listing_only` | the "website" is a directory page (Justdial, IndiaMART, ...) | 30 |
| `whatsapp_only` | no website, a WhatsApp number listed | 28 |

**Tier 2 = no website at all** (`no_website`, 22 points) **and** a category where a site pays (value A or B below)
**and** map confidence >= 0.7.

Hot score 0-100 = signal points (max 40) + category value (A 25: clinics, dentists, hospitals, diagnostics, vets,
ayurveda/homeopathy, real estate, builders, architects, interior designers, hotels/resorts/lodging, lawyers,
accountants/tax, schools/coaching/tutoring/colleges, wedding/banquet venues, manufacturers; B 18: restaurants, cafes,
bakeries, sweets, caterers, salons/spa/beauty, gyms/yoga/dance, car/bike showrooms, furniture, jewellery, clothing,
electronics, travel, photography, printing, IT/computer, insurance, pharmacy, opticians, building supply; other 8)
+ trust round(Overture confidence x 20) + reach (mobile 5, WhatsApp 5, email 3, extra phone 2). Order: tier, score,
confidence, id -> `hot_rank`.

**Dropped** (never listed): no mobile or no name; map confidence < 0.5 (often closed or a duplicate); the own domain
in the Tranco top 1M; chains (the same name 15+ times in India, the same Facebook page on 3+ places, the same own
domain on 3+ places); categories with government, place of worship, religious, ATM, bank, credit union, stock broker,
fuel, utility, historic site, landmark, police, post office, public service, library, community service, NGO,
cemetery, stations, airport, embassy, military, court, political, charity, telecom, monument, or no category; names
with govt / government / municipal / panchayat / Kendriya Vidyalaya / Navodaya / Zilla Parishad / Anganwadi / primary
health centre / police / post office / ATM / nagar nigam / collectorate / tehsil / railway / sarkari. Franchise
branches whose names differ (`CHAIN_BRANDS` in `places_hot.py`, name prefixes: OYO, FabHotel, Treebo, EuroKids, Kidzee,
Apollo, Delhi Public School, Lenskart, Dr Lal, Naturals, Lakme, Domino's, car/bike brands, banks, ...; added in
`HOT_VERSION` 2 after the first build's top 2,000 showed them). `HOT_VERSION` 3 adds hotel chains (Mercure, ibis, Novotel,
Marriott, Lemon Tree, Ginger, Radisson, Club Mahindra, Sterling, ...): the next hourly refresh rebuilds the list.

**Not in the data**: ratings, review counts, opening hours and opening date (Overture has none), so "many good
reviews" and "recently opened" are not scored; a Google Places API key would add them. "Coming soon" pages are seen
only when the fetch step loads a page (`coming_soon` in `hot_lead_media`).

First build (2026-12-04, 2,598,248 places): **tier 1 127,824** (lapsed domain 96,844, site down 16,970, free builder
6,000, WhatsApp only 3,967, directory as website 2,467, parked 1,303, goes to a directory 136, goes to social 126,
social page as website 11), **tier 2 211,879**. Chains found: 2,173 names, 87 shared Facebook pages, 17,085 shared
domains; 665 typo domains. Rebuild time 6-27 min (load-dependent), so the hourly refresh rebuilds the list at most every 6 h
(`HOT_REBUILD_HOURS`) or at once after a `HOT_VERSION` change. v2 (franchise brands dropped, 2026-12-04 13:16):
**tier 1 134,220, tier 2 209,600**.

**Photos** (`scripts/hot_leads_fetch.py`, best `hot_rank` first; one request at a time per source, 0.5-1.5 s apart,
crawler UA, 30 s / 2-4 MB cap per request):
1. Facebook page picture: `graph.facebook.com/<page id>/picture?redirect=0` (documented, no token; numeric page ids
   only). `is_silhouette` = no picture; an error = the page is gone (the lead is then not "finished"). Note: that
   host's robots.txt says `Disallow: /` (it is an API host, not pages); the call count is one per lead.
2. Their own page when it still loads (free builder, directory): robots.txt first; og:image, logo, large images,
   description, headings, "coming soon" text.
3. Wayback Machine (archive.org) for lapsed / parked / dead domains: the newest snapshot that is not a parking page
   (then one before 2023); logo, up to 5 images, description, headings - often the business's own old site.
Not used: Instagram, Facebook pages themselves, Google Maps, Justdial (robots.txt or a login).

Files: `E:\SiteBlitz-World-Business-Data\india\hot_leads\<overture_id>\lead.json` + `NN_<kind>.<ext>`
(kinds: facebook_profile, logo, site_image, archived_image), `hot_leads.csv` / `hot_leads.xlsx` (sheets Hot leads,
Per state, Per signal) and `COUNT.txt` (a new last line after every run = leads with a mobile and >= 1 photo).

```
.venv\Scripts\python.exe -X utf8 scripts\hot_leads_fetch.py --tier 1 --limit 1000 --sources facebook,site
.venv\Scripts\python.exe -X utf8 scripts\hot_leads_fetch.py --tier 2 --limit 500 --sources facebook
.venv\Scripts\python.exe -X utf8 scripts\hot_leads_fetch.py --tier 1 --limit 300 --refetch      (adds the archive)
.venv\Scripts\python.exe -X utf8 scripts\hot_leads_fetch.py --state Gujarat --limit 200
```

### Workflow database
- **The old database did not come over to this PC.** The transfer kit (`ShivamTransfer-2026-12-03`, inventory line 90)
  left out the 137 MB of git-ignored local data: `siteblitz_leads.db` (38 MB) and the `city_test*.db` files. Which of
  them holds the earlier work (searches, checks, the E1 pool) is to be confirmed on the old PC. To bring it: stop the
  dashboard, copy `siteblitz_leads.db` from the old PC's `E:\tmp\Siteblitz_LeadGenerator\` over this one (keep this
  one as `siteblitz_leads.sample.db` first), start the dashboard. The India places are in their own file and stay.
- Kept: the **10,000-row sample** of the India mobile export (every Navsari row, then Surat; pilot areas), loaded
  through the app's own CSV import, as workflow data in Review. The full 2.6 M rows live in the places file above.

### Pushing chosen India rows into the workflow (Review)
`scripts/import_india_csv.py` feeds rows through the same import as the CSV upload on the Find page (csv_import adapter
+ DiscoveryService: same de-duplication, one discovery job per 5,000 rows). Columns: name, category, address, city,
state, pincode, website, mobile -> phone, email = first of `found_emails` (enrichment, own-site evidence) else first of
`emails` (Overture). "(city not given)" becomes empty. Nothing is guessed. Use it for a chosen slice (a state, a city,
an exported CSV from the India places page), not for all 2.6 M rows.

```
# one state, pilot cities first (what was loaded on 2026-12-04, with --limit 10000):
.venv\Scripts\python.exe scripts\import_india_csv.py --state Gujarat --prefer-city Navsari --prefer-city Surat ^
    E:\SiteBlitz-World-Business-Data\india\IN_mobile_places_part01_of_03.csv
# the enrichment output, once india_enrich.py has finished (needs_website rows are the sales leads):
.venv\Scripts\python.exe scripts\import_india_csv.py E:\SiteBlitz-World-Business-Data\india\enriched\needs_website\part-0001.csv ...
```
- Rows already in the database count as duplicates, so re-running is safe; `--start-row N` skips ahead after a stop
  (each chunk prints the next start row).
- Speed measured on the sample: about 100 rows/s on this PC (the duplicate check slows down as the table grows). Run
  it as its own job: not while `india_enrich.py` is running (both use the E: HDD), with the dashboard stopped
  (`start-dashboard.ps1 -Stop`), and with > 2 GB free RAM.
- Gujarat is one block of about 202,000 rows in part 01 (the files are sorted by state); Surat about 36,600 rows,
  Navsari about 1,700.
