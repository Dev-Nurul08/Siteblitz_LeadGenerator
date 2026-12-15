# Social Lead Radar (read-only)

Finds businesses on social platforms through the owner's logged-in Chrome windows, scores each
with Qwen (`qwen3.8:27b`) and writes a personal comment / DM draft that a team member sends by
hand from the SiteBlitz admin "Marketing" section. **The radar never posts, likes, follows,
comments, sends or connects.**

Targets: businesses that market themselves on social media (offers, menus, "DM to order", reels)
but have a weak web presence (no website, link-in-bio only, WhatsApp / marketplace link only,
free-builder subdomain, dead / insecure / old / not-mobile site); people asking for a website or
a web designer. Agencies, marketers, web designers and white-label sellers are not customers: since
14 Dec they get category `partner` and a score of at most 40 (`prefilter.partner_reason`), so they
never reach a draft file at `--min-score 60`.

## Run it

All commands run from the repo root with the main checkout's virtual environment:

```powershell
$py = "E:\House\E\tmp\Siteblitz_LeadGenerator\.venv\Scripts\python.exe"

# collect + score + write drafts (platforms run in parallel, one own tab each)
& $py -m social_radar run --platforms instagram,linkedin
#   --max-loads 40          page loads per platform per rolling hour (can be lowered, never raised)
#   --searches instagram=8  search pages; the rest of the budget reads profiles
#   --min-score 60          drafts below this score are not written
#   --queries-file q.json   {"instagram": ["#dmtoorder", ...], "linkedin": [...]}
#   --port facebook=9446    another CDP port (9222 is refused in code)
#   --max-drafts 15         stop loading pages once this many drafts are written
#   --country India         keep only drafts whose data states this country
#   --no-website            skip accounts whose own website answers (dead / parked sites still count)
# example (14 Dec): India owners, Facebook pages
& $py -m social_radar run --platforms facebook --queries-file social_radar\query_sets\india_owners.json --searches facebook=8 --max-drafts 10 --country India --no-website

# score a raw file again (e.g. Qwen was offline during the run)
& $py -m social_radar score --raw social_radar\out\raw-<runId>.jsonl

# send drafts to the site (the key comes from social_radar\.env, never printed)
& $py -m social_radar import --url https://siteblitz.in --file social_radar\out\drafts-<runId>.jsonl --dry-run
& $py -m social_radar import --url https://siteblitz.in --file social_radar\out\drafts-<runId>.jsonl

# local stand-in for POST /api/marketing/import (127.0.0.1 only), then import into it
& $py -m social_radar stub-server --port 8813
& $py -m social_radar import --url http://127.0.0.1:8813 --file social_radar\out\drafts-<runId>.jsonl

# tests
& $py -m pytest social_radar
```

`social_radar\.env` (gitignored) holds `MARKETING_IMPORT_KEY=...`. Qwen's URL and key are read from
`%USERPROFILE%\.claude-os\secrets\aaziko-ollama.env` (`AAZIKO_OLLAMA_URL`, `AAZIKO_OLLAMA_API_KEY`) or
the environment. `/api/tags` is checked first; if Qwen is offline, scoring is skipped and the raw
data is kept for `score --raw`.

## Output (`social_radar\out\`, gitignored - collected data stays on this PC)

| File | What |
|---|---|
| `drafts-<runId>.jsonl` | drafts with score >= `--min-score`, in the shared contract shape, deduped |
| `drafts-<runId>.csv` | the same as CSV (reasons / follow-ups joined with ` \| `) |
| `raw-<runId>.jsonl` | every account read for scoring (post, bio, link in bio, followers, website signals) |
| `scored-<runId>.jsonl` | every Qwen answer, including low scores and drafts that broke a rule |
| `run-<runId>.log.jsonl` | every browser action, every platform stop; the last line is the summary with `write_actions` |
| `page_load_budget-<platform>.json` | page-load times of the last hour (shared by all runs) |

Draft record (contract in `director/briefs/_common-1214.md`): platform, kind (`comment` / `dm`),
postUrl (comments only, so a DM is keyed on the account), profileUrl, handle, displayName,
businessName?, website?, publicEmail? (only when shown in the bio), country? / city? (only when
stated in the data), category, postExcerpt (<= 500, post text or bio), postedAt?, foundAt, score,
reasons (1-5), draft (<= 600), followups (2), language (`en` / `hi-Latn`), model, runId.
Dedupe key: platform + (postUrl or profileUrl); one draft per account; accounts in earlier
`drafts-*.jsonl` files are skipped before any page is loaded for them.

## Safety (enforced in code, proven in `tests/test_allowlist.py`)

- **Allowlist.** Every DevTools message goes through `safety.guard_cdp_call`. Allowed: open / attach /
  close the run's own tab (`about:blank` only; never the owner's tabs), `Page.navigate`,
  `Network.getResponseBody` (read the JSON the page fetched itself), `Runtime.evaluate` of four fixed
  read scripts (scroll, page text, page HTML, links), and minimizing the window. No input events, no
  clicks, no form fills, no cookies or storage, no other scripts. A refused call is logged as
  `refused_action` and never reaches the browser.
- **Navigation.** Only `https` pages on the platform's own host; any URL with an action or account
  segment (like, follow, comment, share, send, connect, messages, direct, compose, intent, login,
  settings, edit, ...) is refused.
- **Rate.** At most 40 page loads per platform per rolling hour (stored on disk, shared by runs) and a
  random 8-20 s wait before every load and scroll.
- **Stop.** HTTP 403/429 on the page or any of its API calls, a login / checkpoint / challenge /
  authwall redirect, a CAPTCHA, "unusual activity", "try again later" or any other warning stops that
  platform at once (`platform_stopped` in the run log). It is never worked around.
- LinkedIn profiles are never opened (a visit is shown to the member); only search cards are read.
- Website checks (link in bio) are plain HTTP GETs with an SSRF guard (public addresses only,
  ports 80/443, every redirect hop checked).
- Port 9222 is refused. No login, no password, no cookie / state export.

## Browsers (found 2026-12-14 by reading the open pages)

| CDP port | Signed in |
|---|---|
| 9444 (SiteBlitz Chrome) | Instagram @siteblitzhq, Threads @siteblitzhq, LinkedIn "Site Blitz"; X and Facebook: no |
| 9446 (Meta Chrome) | Facebook "Siteblitz"; Instagram, Threads, LinkedIn, X: no |

## Known limits

- The windows stay minimized, so the page is "hidden" and scrolling does not load more results
  (infinite scroll needs a visible page). Each search gives its first page only: Instagram about 24
  posts, Threads 3-4, LinkedIn 3.
- Threads answered HTTP 429 on 2026-12-14 at the second search of the first run; the radar stopped
  Threads at once, as designed.
- Facebook (9446): page search (`/search/pages/`) + the page itself (intro, details, latest post).
  A post has no readable link, so Facebook drafts are DMs. Facebook writes a post's date as one
  obfuscated letter per line and a reel's song as `﻿<title>` + `· <artist>`;
  `facebook.clean_post_text` drops both (before 14 Dec they reached drafts as the "post").
- X: collector built (search results from the site's own GraphQL, no profile visits), never run:
  X is not signed in. The 14 Dec "Continue with Google" attempt opened no Google window (no
  password, OTP or sign-up screen appeared either), so it stopped.
- Comment vs DM: Qwen picks; a LinkedIn DM is kept to 280 characters (it may go as a connection note).
- Job ads and recruiter posts are dropped before scoring (`prefilter.job_ad_reason`; the run log
  has one "skipped job ad" note per post, the raw file still keeps them). Since 14 Dec the LinkedIn
  searches target small-business owners' own posts; the first LinkedIn run (web-design and
  white-label searches) mostly found job ads, recruiters and other web agencies.
- Other web/IT agencies are capped by the partner rule in code (Qwen alone did not always follow
  the prompt); still read drafts before sending.
- `score --raw` re-scores everything in the raw file and does not apply `--country` /
  `--no-website`; use it for a run whose Qwen was offline, and filter by hand afterwards.

## Developer probe

`python -m social_radar probe --platform instagram --url <page> --capture "<regex>"` loads one page
through the same safe session and saves the JSON the page fetched to `out\probe\` - this is how the
parsers were written. Those dumps are raw signed-in page source (gitleaks flags page tokens in
them): delete `out\probe\` when done. Test fixtures in `tests\fixtures\` use the real nesting with stand-in accounts.
