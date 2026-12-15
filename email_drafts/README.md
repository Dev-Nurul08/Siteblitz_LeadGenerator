# email_drafts - personal email drafts for hot leads (EMAIL-1214)

30 drafts for the best India hot leads that show a public email address, in the shared outreach-draft JSON format
(platform `email`, kind `email`). **Nothing here sends mail.** The team opens each draft from the admin Marketing section
and sends it by hand.

## Run
```
E:/House/E/tmp/Siteblitz_LeadGenerator/.venv/Scripts/python.exe -X utf8 email_drafts/build_drafts.py --count 30
.venv/Scripts/python.exe -m pytest email_drafts/test_drafts_contract.py -q -o addopts=""
```
Output (gitignored, it holds business emails): `out/drafts-<runId>.jsonl`, `out/drafts-<runId>.csv`, `out/summary-<runId>.txt`.

## How a lead is chosen
- From `hot_lead` (India places DB, read-only) with `hot_score >= 60`. The contract `score` is the hot score.
- The email must come from `found_emails` **and** have an evidence row in `evidence_json` (source page + excerpt) on the
  business's own page. An Overture-only email has no source page, so it is not used.
- Dropped: local `do-not-contact.txt` hits (email or domain), and anything the website's suppression list returns (asked
  fresh through `SuppressionClient`; if the website cannot answer, the summary says "NOT checked").
- Spread: at most 3 per category, 2 per city, 6 per state, one per email domain (free mail domains excepted) and per site.

## The contract has no subject field
The subject is the first line of `draft`: `Subject: ...`, a blank line, the body, `Regards,` / `SiteBlitz`, a blank line, and
the opt-out line `Reply 'no' and we will not write again.` The whole `draft` is at most 600 characters (the contract limit), so
the body is about 55-80 words. The team adds their own name to the sign-off. `followups` holds 2 short follow-ups.

## Facts and checks
Qwen (`qwen3.8:27b`) gets a numbered fact list built from stored evidence (listing, the free-builder page address, the text
shown next to the email on its source page, and the page's own description when saved). The validator
(`draft_contract.py`) rejects a draft with a number or domain that is not in the facts, any price / payment / client /
review word, emoji, banned phrases, more or fewer than one question, or a missing `siteblitz.in` / opt-out line.
Language is English unless the page text contains Devanagari or Gujarati script (then simple Hinglish, `hi-Latn`).
