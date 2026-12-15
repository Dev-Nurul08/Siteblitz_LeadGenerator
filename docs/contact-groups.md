# Contact groups

One de-duplicated list of businesses in which every unique business has exactly one contact group, and every
channel has a contact-quality state. Callers get the businesses with a phone; e-mail and social outreach get the
rest; nothing is thrown away.

- Rules: `backend/app/engines/contact_groups/rules.py` (pure, no database, no network), version `contact-groups-1`.
- Runner: `scripts/contact_groups.py` (reads the database read-only; writes the CSV, the counts and, with
  `--write-table`, the derived table).
- Derived table: `business_contact_groups` (`backend/app/models/contact_group.py`, alembic revision
  `005_contact_groups`, downgrade drops it).
- Tests: `backend/tests/test_contact_groups/`.

Nothing here fills in a missing phone, e-mail or profile, and nothing corrects a wrong one (`owner@gamil.com` stays
as it is and is set aside). The source tables (`businesses`, `source_records`, ...) are only read.

## Groups

| Group | Meaning | Who uses it |
|---|---|---|
| 1 | phone only (at least one usable phone, no usable e-mail) | callers |
| 2 | e-mail only (at least one usable e-mail, no usable phone) | e-mail outreach |
| 3 | phone + e-mail | callers first; e-mail outreach |
| 4 | social / other only (no usable phone or e-mail, at least one social, messaging, listing or website link) | social outreach, a person checks the link |
| 0 | no usable channel (nothing usable, or do-not-contact) | nobody; kept for the record |

Groups 1-3 keep every social and other link they have (`socials`, `other_links`). Group 0 + 1 + 2 + 3 + 4 always
equals the number of unique businesses: each unique business is in exactly one group.

"Usable" means: the value passed every check below and is not blocked by do-not-contact or suppression. An e-mail
the verifier has not checked is usable and marked `unverified`; the email engine still refuses to send to it until it
is verified (email engine v2 rules are unchanged).

## Values

### Phone numbers

| Check | Rule | Result |
|---|---|---|
| Empty | no value | `missing` |
| Digits | Devanagari and Gujarati digits count as digits; spaces, dashes, brackets are ignored; any other character (other scripts' digits) is not guessed at | |
| India | `+91`, `0091` or a leading `0` is dropped; 10 digits must remain. First digit 6-9 = mobile, 1-5 = landline with its STD code (Surat 261.., Navsari 2637..) | usable, written `+91` + 10 digits |
| Toll-free | `1800` / `1860` and 10-11 digits | usable, written as its digits |
| Other countries | only with an explicit `+` / `00`, 8-15 digits (E.164); a `(0)` trunk digit is dropped (`+44 (0)20 ...`) | usable as `+` and the digits |
| Format | anything else (too short or long, 0 as the first of the ten digits) | `invalid` (`format`) |
| Placeholder | one or two distinct digits (`99999 99999`, `98989 89898`) or a straight run (`12345 67890`, `98765 43210`) | `invalid` (`placeholder`) |
| Set aside: not theirs | the same number listed by 5 or more unique businesses whose names share no first word (a directory, agency or data-entry number) | `invalid` (`shared_unrelated`) |
| Shared | listed by 2-4 unique businesses, or by one brand's branches (`HDFC Securities - Maroli`, `HDFC Securities - Navsari`) | usable, with the note `shared_with_other_businesses` |

Why 5: measured on 15 Dec 2026 on `siteblitz_leads.db`, 12 numbers are listed by 3 unrelated names (names that look
like one group's projects, one clinic's doctors, one franchisee's two brands: real shared numbers) and one number by 10
unrelated food shops (not theirs).

### E-mail addresses

| Check | Rule | Result |
|---|---|---|
| Empty | no value | `missing` |
| Wrapping | `mailto:`, `<...>`, quotes, brackets and a trailing `.` `,` `;` are not part of the address | |
| Format | not `local@domain.tld` | `invalid` (`format`) |
| Placeholder | local part `test`, `example`, `dummy`, `abc`, `na`, `none`, ... or domain `example.com`, `test.com`, `domain.com` | `invalid` (`placeholder`) |
| Typo domain | the name before the first dot is one letter (two for names longer than 5 letters) from a free-mail provider's name (`gamil.com`, `gmai.com`, `yaho.co.in`, `hotmal.com`), or the provider's own name with a slipped ending (`gmail.con`, `gmail.co`). Never a typo: real providers near them (`mail.com`, `email.com`, `ymail.com`, `y7mail.com`, `outlook.in`) and the same provider's other country domains (`hotmail.ca`, `yahoo.it`, `protonmail.ch`); short provider names (`aol`, `msn`, `live`) are skipped because one letter from them is often a real company (`aon.com`) | `invalid` (`typo_domain`), never corrected |
| System mailbox | `noreply`, `postmaster`, `privacy`, `legal`, ... (the eligibility rules' list) | `invalid` (`system_mailbox`) |
| Verifier | `email_verifications`: latest answer, Bouncer before syntax/MX. `VALID` = `available`; `INVALID` = `invalid` (`verifier_invalid`); anything else or no answer = `unverified` | |
| Suppressed | the address or its domain is in `opt_outs`, or its sha256 hash is in `suppression_mirror` / `reply_suppressions` (checked before every other e-mail check) | `suppressed` (that address only; other channels stay). The address itself is never written out: `unusable_emails` shows `(address hidden) (suppressed)` |
| Set aside / shared | as for phones (5+ unrelated names = `shared_unrelated`; 2+ = note) | |

### Links

| Kind | Hosts | Used as |
|---|---|---|
| social | facebook, instagram, linkedin, youtube, x / twitter, tiktok (`overture.social_platform`) | `socials` (`platform=url`) |
| messaging | `wa.me`, `wa.link`, `whatsapp.com`, `t.me` | `socials`. Kept as data only: cold WhatsApp is not allowed (outreach rules) |
| listing | Google short links and Maps pages, `justdial`, `indiamart`, `zomato`, `swiggy`, `practo`, `bit.ly`, `amazon.in`, link-in-bio pages | `other_links` |
| website | any other host | `other_links`; its host is the business's own domain for duplicate checks |

A business with only links (no usable phone or e-mail) is group 4. A value in a website or social field that is an
e-mail (`mailto:a@b.in`, `a@b.in`) is treated as an e-mail of the business, never as a link; a link that carries a
user name (`https://user@host`) is not a public page and is ignored.

## Duplicates

Records are merged into one unique business when

1. they share a usable phone number, a usable e-mail address or an own domain (website host, or the domain of a
   non-free-mail address) **and** their names match: equal after normalising (case, `&` = `and`, punctuation,
   `Pvt Ltd` / `Private Limited` / `LLP` / `the` dropped), one name's words all inside the other's
   (`Mr. Bake` / `Mr. Bake - The Live Cake Shop`), or at least 60 % of the words in common; or
2. their normalised name and city are equal (`A-ONE Hair & Beauty Studio, Adajan ,Surat` = `A-One Hair and Beauty
   Studio, SURAT`), unless the two groups (after rule 1) both list phone numbers and share none: two `IndianOil`
   pumps in Navsari are two dealers, also when a third record with the same name has no phone;
3. or an earlier merge said so (`businesses.merged_into_id`).

A value shared by more than 200 records links nothing (a directory's value; it also keeps the pairwise name check
fast). A domain held by 3 or more records is a chain or directory host (`stockbroker.angelone.in`, store locators) and
links nothing (eligibility rules, `CHAIN_MIN_BUSINESSES`). A shared value with different names does not merge: the
records stay separate businesses and the value gets the `shared_with_other_businesses` note.

The unique business takes the lowest business id of its records as its id (stable across runs), the primary record's
name, and the union of all records' phones, e-mails and links (from `businesses` and every linked `source_records.raw_data`).
Keeping two records apart is the safer mistake: it costs one extra call; a wrong merge would hide a business.

## States

Each unique business has one state per channel and a list of business states.

| State | Meaning |
|---|---|
| `available` | a usable value (phone: valid format; e-mail: verifier said VALID; social: a link) |
| `unverified` | e-mail: a usable value the verifier has not confirmed (today: all of them, no verifier key is set) |
| `missing` | no value at all |
| `invalid` | values exist but none is usable (format, placeholder, typo, system mailbox, verifier invalid, set aside) |
| `suppressed` | e-mail: the only addresses are on the opt-out / suppression lists |
| `do_not_contact` | the business is on the do-not-contact list (any channel) |
| `duplicate` | business state: the unique business was built from 2+ records (`member_ids`) |
| `previously_contacted` | business state: contact history exists (`contact_logs`, `email_sequences`, sent `outreach_messages`, `qualified_leads.last_contacted_at`, `inbound_messages`, sent `send_records` by e-mail hash). The group stays; the caller sees the history first |

### Do-not-contact (DNC)

A business is `do_not_contact` when any of its phones, e-mails, e-mail domains or website hosts is in
`%LOCALAPPDATA%\SiteBlitzLeadGen\do-not-contact.txt`, or `contact_logs` has `outcome = do_not_contact` for it.
As a safety net the raw text of every value, valid or not, is also searched for a listed e-mail, a listed domain (as a
whole name) and a listed number's digits, so a misspelled or wrapped value cannot slip past the list.
A DNC business stays in the list (row, id, name, category, city) but is always group 0, every channel state is
`do_not_contact`, and **no phone, e-mail or link of it is exported or stored** in the derived table.

`do-not-contact.txt` is read in the same strict format as the Leads API push: one phone number, e-mail address or
domain per line, a note only after `#`. A missing file or any other line stops the run with exit 2 before anything is
written (the line numbers are printed, never the text). The SiteBlitz website's own suppression list is still asked
fresh before any send; this list does not replace it.

## Public business contact vs personal data

- A phone, e-mail or link published in a business listing as the business's contact is business contact data, also
  when it is a mobile number or a free-mail address (most small Indian businesses use one). It is used only to talk
  to the business about its business, and do-not-contact / suppression always win.
- Personal data is data about a private person rather than a business. Rule: a record whose name is a person's
  honorific and name (`Mr`, `Mrs`, `Miss`, `Ms.` with its dot, case as written; `MS` / `M/s` mean "Messrs", a firm)
  **and** that has no business category is set aside as
  `personal_data`: not merged, not grouped, not exported, only counted (`Mr. Bake`, a bakery, is a business; `Dr.`
  names are clinics and stay businesses). Person-level contact tables (`contacts`: named staff, LinkedIn) are not
  read or exported at all.

## Running it

```bash
# Read-only run: CSV + counts, nothing written to the database
.venv/Scripts/python.exe scripts/contact_groups.py --db siteblitz_leads.db --out <folder outside the repo>

# Also fill the derived table (after `alembic upgrade 005_contact_groups`, or the app's create_all on start)
.venv/Scripts/python.exe scripts/contact_groups.py --db siteblitz_leads.db --out <folder> --write-table
```

- `--out` inside the repository is refused: the CSV holds business contact data.
- The console prints counts only (no phone, e-mail or name).
- Output: `structured.csv` (one row per unique business), `counts.json`, `COUNTS.md`.
- Exit 1 if the groups do not add up to the unique businesses or the CSV row count differs.

### SQLite databases without alembic history

The app creates its SQLite tables with `create_all` on start, so `siteblitz_leads.db` has no `alembic_version` table.
To apply the revision to such a file by hand (a copy first):

```python
from alembic.config import Config
from alembic import command
cfg = Config("alembic.ini")
cfg.set_main_option("sqlalchemy.url", "sqlite:///<path to the copy>")
command.stamp(cfg, "004_lead_radar_strategy")   # the file already has every table up to 004
command.upgrade(cfg, "005_contact_groups")
# roll back: command.downgrade(cfg, "004_lead_radar_strategy")  (drops business_contact_groups only)
```

The stamp adds the one-row `alembic_version` table; the downgrade leaves it (at `004`). On a fresh start the app's
`create_all` also creates `business_contact_groups`, empty, until the script fills it.

## CSV columns (`structured.csv`)

| Column | Content |
|---|---|
| `id` | unique business id (lowest `businesses.id` of its records) |
| `member_ids`, `duplicates_merged`, `merge_reasons` | the records merged (`phone`, `email`, `domain`, `name_city`, `merged_before`) |
| `name`, `category`, `city` | from the primary record (category: `business_categories`, else the source's category) |
| `group`, `group_label` | 0-4 |
| `phones`, `emails` | usable values (E.164 phones, lower-case e-mails); empty for do-not-contact |
| `socials`, `other_links` | `platform=url` and other links; empty for do-not-contact |
| `phone_state`, `email_state`, `social_state` | one state each (table above) |
| `states` | all states: `phone:..`, `email:..`, `social:..`, `duplicate`, `previously_contacted`, `suppressed`, `do_not_contact` |
| `problems` | value problems and notes, e.g. `phone placeholder`, `email typo_domain`, `phone shared_with_other_businesses` |
| `unusable_phones`, `unusable_emails` | the set-aside source values with the reason in brackets (kept, never used) |
| `source`, `source_records` | source slugs and the number of source records behind the business |
| `rules_version` | `contact-groups-1` |

Lists inside a cell are separated by ` | `. The file is UTF-8 with a byte-order mark so Excel shows Gujarati and Hindi
names correctly.
