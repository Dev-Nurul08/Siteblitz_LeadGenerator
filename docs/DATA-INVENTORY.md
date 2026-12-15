# Data inventory - what lead data we really have (measured 12 Dec 2026)

Every number below was counted on this PC on 12 Dec 2026 (the fill-rate scan of the places table took 204 s; sources named per
row). "Full" = the field is not empty. Nothing is estimated. **One licence for all of it: Overture Maps Places release
2026-10-21.0, CDLA-Permissive-2.0** (keep the attribution "Overture Maps Foundation"; the licence allows commercial use). Phone
numbers and e-mails inside the data are personal data of business people: use under India's DPDP Act and the TRAI do-not-disturb
rules (the email engine's suppression list and `docs/outreach/` apply); the licence does not remove that duty.

## 1. India places database (the main asset)
`%LOCALAPPDATA%\SiteBlitzLeadGen\data\india_places.db` - SQLite, 4.0 GB (3,998,429,184 bytes), table `places`.

| | |
|---|---|
| **Rows** | **2,598,248** businesses, one per `overture_id` (part01 1,000,000 + part02 1,000,000 + part03 598,248) |
| Source | Overture Maps Places 2026-10-21.0 (every row), exported by `scripts/india_mobile_export.py` from 4,673,948 India places: only places with **at least one Indian mobile number** (landline-only places, 632,924, are not in it; 146,337 same-mobile-and-name duplicates removed) |
| Loaded / scored | rows loaded 2026-12-06 21:49 UTC; lead scores 2026-12-04; hot list built 2026-12-06 17:00 UTC |
| Website visits | 932,344 places visited, **2026-12-03 16:08 to 2026-12-04 16:35 UTC** (about 8 days old on 12 Dec; websites change, re-run `load_india_places.py --enrich-only` after a crawl) |

How full each field is (of 2,598,248):

| Field | Rows | % | Note |
|---|---:|---:|---|
| mobile, name, city, state, lat/lon, confidence, source | 2,598,248 | 100 | `mobile` is always an Indian mobile; `city`/`state` hold "(city not given)" / "(state not given)" when unknown (55,532 states) |
| facebook | 2,295,449 | 88.3 | mostly a numeric page id link; Overture's own source for small shops is Facebook |
| address | 2,421,047 | 93.2 | street text, often partial |
| pincode | 2,396,601 | 92.2 | |
| category | 2,470,355 | 95.1 | Overture's id (`dental_clinic`), about 1,600 distinct |
| **emails** (listing) | 1,418,592 | 54.6 | |
| **website** (listed) | 1,149,224 | 44.2 | 1,144,355 can be visited; 4,869 are not usable addresses |
| site visited (status, https, mobile hint, tech ...) | 932,344 | 35.9 | the rest: no site listed (1,453,893) or over the crawler's cap of 20 sites per domain (212,011, never visited) |
| site https known / mobile-friendly hint known | 590,019 / 545,987 | 22.7 / 21.0 | of those: https yes 499,669, no 90,350; viewport hint yes 505,197, no 40,790 |
| found e-mail on the business's own site | 382,220 | 14.7 | with the page it came from (`evidence_json`, 455,832 rows) |
| found extra phone on the site | 276,375 | 10.6 | |
| found WhatsApp / listed WhatsApp | 153,089 / 10,246 | 5.9 / 0.4 | `has_whatsapp` 163,335 |
| found Facebook / Instagram / LinkedIn / YouTube / X on the site | 300,369 / 285,962 / 157,920 / 179,308 / 139,652 | 5-12 | listed Instagram 30,892 (1.2 %), listed LinkedIn 2,915, YouTube 28,347, X 7,578, TikTok 23, Linktree 3,126 |
| site technology (wordpress, wix, shopify, ...) | 281,727 | 10.8 | |
| Tranco top-1M rank (popular domain) | 260,294 | 10.0 | used to drop established sites |
| score / score reasons (0-100) | 2,598,248 / 2,592,049 | 100 / 99.8 | bands: hot >= 80: 200,962; warm 70-79: 1,144,746 |
| `other_mobiles`, `landlines` | 33, 12 | 0.0 | the export folded landlines away: do not promise landlines |
| **Not in the data** | | | ratings, review counts, opening hours, opening date, owner / person names, employee counts, revenue |

Website status of the 2,598,248 (`needs_website`): **yes 1,725,555** (no site listed 1,453,893, dead domain 265,271, parked 3,813,
directory page 3,642 + 2,120 redirects, social 458 + 18); **no 660,682** (its own site answered, or did not load but the domain
exists); **unknown 212,011** (not visited). Of 932,344 visited: live 525,407, dead 325,017, robots-blocked 32,879, redirect 21,115,
protected 18,758, parked 3,813, blocked private address 2,776, directory redirect 2,120, social redirect 458.

**What sales can do with it:** call a business that has a mobile number and no working website (1.7 M places); open the
conversation with a concrete, checkable fact ("the website address on your Google/Maps listing does not open"); pick by state /
city / trade; send WhatsApp or email where WhatsApp (163 k) or email (1.5 M) exists, subject to the opt-out and suppression
rules; order by score so the best come first. **What it cannot do:** say who the owner is, say how big or how rich the business
is, promise a business is open today, or prove a site is "dead for good" (the crawler saw one day).

## 2. Hot leads (a view inside the same database)
Tables `hot_lead` (425,223 rows: tier 1 = 215,811, tier 2 = 209,412; built by `backend/app/places_hot.py`, rules in
`docs/DASHBOARD.md`), `place_rank` (2,598,248; state and India rank), `hot_lead_media` (4,102 rows).
- Signals (tier 1 = tried to get online): domain not resolving 167,298, site down 28,471, free builder 11,124, WhatsApp only 3,930,
  directory as website 2,457, parked 2,130, social redirect 202, directory redirect 189, social page as website 10; tier 2 =
  no website and a category where a site pays: 209,412. Chains, government, worship places, banks, ATMs, map confidence < 0.5
  are already dropped. Every hot lead has a mobile number (100 %) and a name.
- Photos / logos: `hot_lead_media` for 4,102 leads fetched 2026-12-04 (3,966 with a photo, 3,953 with a logo, 3,937 Facebook
  profile picture). Files in `E:\SiteBlitz-World-Business-Data\india\hot_leads\<overture_id>\` (4,106 entries), `hot_leads.csv`
  (2.3 MB), `hot_leads.xlsx` (1.0 MB), `hot_leads_details.csv`, `COUNT.txt` (leads with a mobile and a photo: 3,899). A 792 MB zip of it:
  `india\hot_leads_2026-12-09.zip`. Photos come from the business's Facebook page picture, its own page, and the Internet Archive:
  they are the business's own material, for a preview made *for that business*, not for resale.
- The list is **at most as fresh as 2026-12-06**; it is rebuilt by the loader every 6 h when it runs (`HOT_REBUILD_HOURS`).

## 3. Source files and crawler output (E: drive, `E:\SiteBlitz-World-Business-Data\india\`)
| Item | Size / rows | What it is |
|---|---|---|
| `IN_mobile_places_part01..03_of_03.csv` | 337 MB + 340 MB + 202 MB; 2,598,248 rows | the export the database was loaded from; columns: mobile, other_mobiles, landlines, name, category, address, city, state, state_from, pincode, pincode_from, lat, lon, website, facebook, instagram, linkedin, tiktok, youtube, twitter, whatsapp, linktree, emails, online_presence, confidence, source, overture_id |
| `IN_mobile_counts.txt`, `IN_mobile_summary.csv` | small | export totals (4,673,948 places seen; 1,875,272 list a website) |
| `enriched\visits.jsonl` | 981 MB, 932,344 visits | one JSON line per visited website: status, http, https, viewport, tech, found emails / phones / social, evidence |
| `enriched\needs_website\part-0001..0018.csv`, `with_website\` | 18 parts of about 41 MB | the crawler's split of the rows (needs a website / has one) |
| `enriched\summary.json` | 3 KB | written 2026-12-04 18:45 UTC; matches the database |
| `ranked\` | 38 files | state leaderboard + top 500 per state (CSV) + `India_top_leads_by_state.xlsx` |

## 4. World business data (not in any database)
`E:\SiteBlitz-World-Business-Data\countries\<CC Country>\` (249 country folders): `<CC>_businesses.zip` (CSV), `<CC>_categories.csv`,
`<CC>_states_and_cities.csv`; `world_summary.csv`, `countries_A_to_Z.csv`. Same Overture release. **Totals from `world_summary.csv`
(251 rows): 86,703,242 businesses; with phone 70,827,627; with e-mail 30,973,958; with website 46,956,587; social page only, no
website 32,826,337; no website and no social 6,989,391.** India's row there (4,673,948 businesses, 3,424,442 with phone) includes
landline-only places. Written 2026-12-03. Use: later expansion to other countries; nothing in the team workspace uses it now.

## 5. Workflow database (the lead generator's own pipeline)
`siteblitz_leads.db` (project folder, 14 MB, git-ignored): **9,544 businesses** (Surat 7,937, Navsari 1,557 + 41 sub-district, rest
single rows), 9,544 locations, 10,000 source records, one source ("CSV/XLSX Import", licence type MANUAL_OR_OPT_IN), two import jobs
(2026-12-03 21:27-21:28; 4,778 + 4,766 new, 222 + 234 duplicates). Fill: name, phone, country, status 100 %; **email 6,052 (63 %)**;
website 4,014 (42 %); address 9,166 (96 %); postal code 8,950 (94 %); category (source records) 9,262; coordinates 0 %; description
0 %. It is the 10,000-row pilot sample of section 1 (Navsari + Surat first). All outreach, opt-out, send and reply tables are
**empty (0 rows)**: no email has been sent from this database. The `opt_outs` and `suppression_mirror` tables (0 rows) feed
`push_hot`.

## 6. What the team workspace gets (this branch)
- API over section 1+2: `docs/LEADS-API.md` (`/v1/places`, `/v1/stats`).
- `push_hot` copies the best hot leads (name, phone, other phones, WhatsApp, e-mails, address, links, website status, plain reasons)
  into the website's MongoDB. **Not sent**: raw evidence, photos, scores internals. MongoDB room is limited: the website answers
  `storage_budget` when full and the push stops.
- Aggregates for the India Website Index: `data/index-export/` (no names, no phone numbers).

## 7. Gaps that matter to sales
1. **No ratings or reviews** anywhere: a Google Places API key (paid, per call) would add them for the top leads only.
2. **Website checks are one day's view** (3-4 Dec): "does not open" can be a bad day. The reasons say "when we checked", and
   the dashboard shows `checkedAt`.
3. 212,011 places (chains with many branches on one domain) were never visited: their site status is "not checked", never guessed.
4. 55,532 places have no state (count from the 2026-12-04 load notes); of the 520 different spellings in the state column, 414 are not a state (typos, cities, pincodes): the 106 that are map to the 36 official states / UTs.
5. The 4,102 media rows are the first hot leads only; the other 421,121 hot leads have no photo yet.
