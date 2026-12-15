# India Website Index - method and limits

Files: `india.json` (one row for all of India), `states.json` (36 states and union territories), `cities.json` (cities with 300 or more
businesses), `trades.json` (trades with 300 or more businesses). Built by `scripts/build_index_export.py` from the India places
database in one read-only pass. **No business names, no phone numbers, no e-mails** are in these files, only counts and shares.

## What the numbers are
Each figure is `{n, d, pct, asOf}`: `n` of `d`, `pct` = 100 x n / d to one decimal (`null` when `d` is 0), `asOf` the date it is true for.

| Figure | n | d (denominator) | asOf |
|---|---|---|---|
| `businessesListed` | businesses in the group | - | Overture release 2026-10-21 |
| `noWebsiteListed` | businesses whose listing has no website address | all businesses listed in the group | 2026-10-21 (release) |
| `socialPageOnly` | no website listed **and** a social page (almost always Facebook) is listed | all businesses listed | 2026-10-21 (release) |
| `websiteIsSocialPage` | the website address given is a social page, or forwards to one | businesses that list a website | first to last day of website visits |
| `checkedSitesDead` | listed sites that did not open when visited (the domain does not exist, or the server did not answer) | listed sites actually visited (`d`) | first to last day of visits, e.g. 2026-12-03 to 2026-12-04 |
| `https` | visited sites that served on `https` | visited sites where https could be read | visit days |
| `mobileFriendlyHint` | visited sites that carry the mobile "viewport" tag | visited sites where that could be read | visit days |

Groups: a **state** is the official name; the map data spells states many ways, and every spelling that maps to an official state
is counted in it (`Jammu & Kashmir`, `Orissa`, ...); businesses whose state column holds a city or nothing are not in any state
(`businessesWithoutAStateName`). A **city** is a city name inside an official state (spelling and case folded), so two cities with the
same name in different states are two rows; "(city not given)" is dropped. A **trade** is Overture's category (`dental_clinic`
-> "Dental clinic"), all India; businesses without a category are in no trade. Groups under 300 businesses are not published
(cities, trades); a state is always published.

## What the data cannot say (read before quoting a number)
1. **This is Overture's list, not a census.** It holds the businesses that Overture Maps lists *and* that have an Indian mobile
   number in the listing (2,598,248 of 4,673,948 places in India's Overture file; landline-only places are not in it). A business
   with no map listing, or without a mobile, is invisible. "42 % have no website" means 42 % **of listed businesses**, not of
   all businesses in a city.
2. **The listing is not the web.** `noWebsiteListed` counts listings with an empty website field. A business may have a website that
   the listing does not mention (the listing is often filled from Facebook). The honest wording is "no website listed", never "has no website".
3. **Most listings come from social pages.** About 88 % of rows carry a Facebook link; "social page only" is therefore nearly the same
   set as "no website listed". Do not present the two as separate groups of businesses.
4. **Site checks are one visit in 3-4 December 2026**, by a polite crawler (robots.txt respected, 20 sites per domain at most).
   "Dead" means "did not open that day": a server that was down, or one that blocks crawlers, can look dead. Sites the crawler was
   not allowed to read (robots.txt, bot protection: 51,637 of 932,344 visits), sites on a domain that has more than 20 listings (212,011),
   and listings with no website are **not** in `checkedSitesDead`'s denominator. Only about 36 % of all businesses have a
   visit result, and only places with a listed website can have one: shares of checked sites describe **businesses that list a website**,
   not all businesses.
5. **https and the mobile hint are readable only on visited sites that answered** (22.7 % and 21.0 % of rows); the `d` shows how many.
   The mobile hint is the presence of a viewport tag, **not** a mobile-friendliness test.
6. **Small groups are noisy.** Compare groups with similar `d`. A city can sit in two states' data if the map data mis-files it; cities
   are counted under the state written on the listing.
7. **The listing date, not today.** The Overture release is 2026-10-21; closed or moved businesses are still there, new ones are missing.
8. Licence: Overture Maps Foundation data, CDLA-Permissive-2.0. Say "Source: Overture Maps (listings) and SiteBlitz website checks, Dec 2026".

## Reproduce
`.venv\Scripts\python.exe scripts\build_index_export.py` (about 5-15 minutes on this PC; reads `india_places.db` read-only). The numbers
change only when the places database is loaded again or new websites are visited; re-run and compare `generatedAt`.
