# Contact groups -> SiteBlitz panels: import mapping (not imported)

How `structured.csv` (docs/contact-groups.md) would go into the SiteBlitz website's existing import routes. Nothing
has been imported: this is the mapping only. Read on 15 Dec 2026 from the SiteBlitz repo, branch `release/1216` (live
code `fe64f6fc`; these files are identical at branch head `32059fab`):

- `src/app/api/marketing/import/route.ts` + `src/lib/marketing/contract.ts` (`DraftInput`) - Marketing section drafts.
- `src/app/api/sync/leads/route.ts` + `src/lib/team/leadSync.ts` (`LeadRow`) - leads list for Sales / callers.
- `src/app/api/admin/team/import/route.ts` is NOT a lead import: it brings old website enquiries onto the board.

## Which route takes which group

| Group | Route | Why |
|---|---|---|
| 1 phone only | `POST /api/sync/leads` | the only route with phone fields; Sales / callers work from it |
| 3 phone + email | `POST /api/sync/leads` (calls), and `POST /api/marketing/import` as an `email` draft once a draft text exists | both channels |
| 2 email only | `POST /api/marketing/import` as an `email` draft (needs a public page link, see below); also `/api/sync/leads` with `emails` | no phone |
| 4 social / other only | `POST /api/marketing/import` as a `dm` draft on the social profile | no phone or e-mail |
| 0 no usable channel | not sent to either route | nothing usable, or do-not-contact |

A do-not-contact business is group 0 and its row carries no phone, e-mail or link, so no route can receive one.

## A. `POST /api/sync/leads` (LeadRow, up to 500 rows per call, upserted by `oid`)

Auth `Authorization: Bearer <LEADS_SYNC_KEY>`; body `{ "batch": "<name>", "rows": [...] }`. The route marks a lead
`dnc` itself when one of its numbers is on the panel's do-not-contact list (`leadSync.ts`, `blockedNumbers`).

| LeadRow field | From `structured.csv` | Note |
|---|---|---|
| `oid` (required) | `"lg-cg-" + id` | stable: `id` is the lowest business id of the unique business |
| `name` (required) | `name` | |
| `category` | `category` | max 80 characters |
| `phone` | first of `phones` | E.164 (`+91` + 10 digits) |
| `otherPhones` | the rest of `phones` (max 10) | |
| `whatsapp` | - | not filled: no source says a number is on WhatsApp (never guessed) |
| `emails` | `emails` (max 10) | usable addresses; all `unverified` today |
| `city` | `city` | |
| `address`, `state`, `pincode`, `lat`, `lon` | - | not in the CSV (they are in `business_locations` if wanted later) |
| `website` | first `other_links` entry that is an own website | http(s) only |
| `facebook`, `instagram`, `linkedin`, `youtube`, `twitter` | `socials` entry with that platform | `platform=url` -> url |
| `source` | `source` (e.g. `csv_import`) | |
| `reasons` | `states` + `problems` (max 20 strings) | lets the caller see `duplicate`, `shared_with_other_businesses` |
| `tier`, `hotScore`, `hotRank`, `indiaRank`, `siteStatus`, `needsWebsite`, `needsReason`, `checkedAt`, `profile` | - | not produced by contact groups; left empty ("a missing field stays missing") |

Not sent: `unusable_phones`, `unusable_emails` (set-aside values must not reach a caller), `member_ids`.

## B. `POST /api/marketing/import` (DraftInput, up to 200 drafts per call)

Auth `Authorization: Bearer <MARKETING_IMPORT_KEY>`; body `{ "drafts": [...] }`; answer
`{ ok, created, duplicates, suppressed, rejected }`. One draft = one personal comment, DM or e-mail that a person sends
by hand; the site never sends it. The route checks do-not-contact (`suppressed`) and the e-mail suppression list by
hash itself, and dedupes by `platform|profileUrl`.

| DraftInput field | Group 2 / 3 (`email` draft) | Group 4 (`dm` draft) |
|---|---|---|
| `platform` | `email` | the `socials` platform (`instagram`, `facebook`, `linkedin`, `x`); `youtube`, `whatsapp`, listing and website links have no platform here |
| `kind` | `email` | `dm` |
| `publicEmail` | first of `emails` | - |
| `profileUrl` (required, http link) | a public page that shows the address. The CSV source (a CSV import) has no such page; use the business website from `other_links` only if that page shows the address, else the row cannot be imported as a draft yet | the social profile url from `socials` |
| `handle` (required) | the e-mail's domain (the 14 Dec e-mail drafts used the host) | the profile's first path part (`instagram.com/<handle>`) |
| `displayName` (required) | `name` | `name` |
| `businessName` | `name` | `name` |
| `website` | own website from `other_links` | own website from `other_links` |
| `category` (required) | `category`; rows with an empty category need one before import | same |
| `city`, `country` | `city`, `India` | same |
| `postUrl`, `postedAt` | - | - (only for `comment` drafts) |
| `postExcerpt` (required, may be empty) | `""` | `""` |
| `foundAt` (required, ISO date) | date of the contact-groups run | same |
| `score` (required, 0-100) | **not in the CSV** - from the drafting step's scoring; never invented | same |
| `reasons` (required, 1-5) | **not in the CSV** - the drafting step's facts (a `states` entry is not a reason to contact) | same |
| `draft`, `followups` (required; max 600 characters, no emoji) | **not in the CSV** - written by the drafting step / a person | same |
| `language`, `model`, `runId` (required) | from the drafting step | same |

So the marketing import needs a drafting step between this list and the route (the Lead Radar / e-mail-draft
writers): contact groups decide who can be reached and on which channel; they do not write messages or scores.

## Counts that would go where (run of 15 Dec 2026, `C:\wt\tmp\lgs-1215\COUNTS.md`)

The numbers are in `COUNTS.md` next to the CSV; per route: groups 1 + 3 for `/api/sync/leads`; groups 2 + 3 with a
public page link, and group 4 with an instagram / facebook / linkedin / x profile, for `/api/marketing/import`.
