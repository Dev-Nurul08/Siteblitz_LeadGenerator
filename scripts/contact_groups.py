"""
Contact groups (docs/contact-groups.md): one row per unique business, exactly one contact group, contact-quality states.

    python scripts/contact_groups.py --db <siteblitz_leads.db> --out <folder outside the repo> [--write-table]

- Reads the source tables read-only (SQLite URI mode=ro): businesses, locations, categories, source records, opt-outs,
  suppression mirror, verifier results and every contact-history table that exists.
- --write-table replaces all rows of the derived table business_contact_groups (alembic revision 005_contact_groups, or
  the app's create_all) in one transaction. No other table is written.
- Writes <out>/structured.csv (one row per unique business), <out>/counts.json and <out>/COUNTS.md. The CSV holds business
  contact data, so --out must be outside the repository (it is refused inside).
- do-not-contact.txt (--dnc-file, default %LOCALAPPDATA%/SiteBlitzLeadGen/do-not-contact.txt) is strict: a missing file
  or a line that is not one phone / e-mail / domain stops the run with exit 2 before anything is written.
- The console shows counts only: never a phone number, e-mail address or business name.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from backend.app.engines.contact_groups import rules  # noqa: E402

CSV_COLUMNS = [
    "id", "member_ids", "duplicates_merged", "merge_reasons", "name", "category", "city", "group", "group_label",
    "phones", "emails", "socials", "other_links", "phone_state", "email_state", "social_state", "states", "problems",
    "unusable_phones", "unusable_emails", "source", "source_records", "rules_version",
]
LIST_SEP = " | "
SOCIAL_RAW_KEYS = ("facebook", "instagram", "linkedin", "twitter", "youtube", "whatsapp", "socials", "social_urls")


def default_dnc_file() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SiteBlitzLeadGen" / "do-not-contact.txt"


def has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}


def _json(value):
    if value is None or isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _split_phones(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [p for v in value for p in _split_phones(v)]
    return [p.strip() for p in re.split(r"[,;/|]|\bor\b", str(value)) if p.strip()]


def _split_emails(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [e for v in value for e in _split_emails(v)]
    return [e.strip() for e in re.split(r"[,;\s]+", str(value)) if e.strip()]


def _links(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [u for v in value for u in _links(v)]
    if isinstance(value, dict):
        return rules.social_links(value)
    return [str(value).strip()] if str(value).strip() else []


def load_records(con: sqlite3.Connection) -> list[rules.Record]:
    recs: dict[int, rules.Record] = {}
    merged_into: dict[int, int] = {}
    for bid, name, phone, email, website, social, target in con.execute(
            "SELECT id, name, phone, email, website_url, social_urls, merged_into_id FROM businesses ORDER BY id"):
        rec = rules.Record(business_id=bid, name=name or "")
        rec.phones += _split_phones(phone)
        rec.emails += _split_emails(email)
        rec.links += _links(website) + rules.social_links(_json(social))
        recs[bid] = rec
        if target:
            merged_into[bid] = target
    for bid, category in con.execute(
            "SELECT business_id, COALESCE(NULLIF(TRIM(normalized_category), ''), category_name) FROM business_categories "
            "ORDER BY is_primary DESC, id"):
        if bid in recs and not recs[bid].category and category:
            recs[bid].category = category
    for bid, city in con.execute("SELECT business_id, city FROM business_locations ORDER BY is_primary DESC, id"):
        if bid in recs and not recs[bid].city and city:
            recs[bid].city = city
    slug_col = "src.slug" if has_table(con, "sources") else "NULL"
    join = "LEFT JOIN sources src ON src.id = s.source_id" if has_table(con, "sources") else ""
    for bid, raw, slug in con.execute(
            f"SELECT l.business_id, s.raw_data, {slug_col} FROM business_source_links l "
            f"JOIN source_records s ON s.id = l.source_record_id {join} ORDER BY l.business_id, l.id"):
        rec = recs.get(bid)
        if rec is None:
            continue
        rec.sources.append(slug or "unknown")
        rec.source_count += 1
        data = _json(raw)
        if not isinstance(data, dict):
            continue
        rec.phones += _split_phones(data.get("phone")) + _split_phones(data.get("phones"))
        rec.emails += _split_emails(data.get("email")) + _split_emails(data.get("emails"))
        rec.links += _links(data.get("website")) + _links(data.get("websites"))
        for key in SOCIAL_RAW_KEYS:
            rec.links += _links(data.get(key))
        if not rec.category and data.get("category"):
            rec.category = str(data["category"]).strip()
        if not rec.city and data.get("city"):
            rec.city = str(data["city"]).strip()
    for rec in recs.values():
        # An e-mail written in a website / social field is an e-mail of the business, not a link.
        rec.emails += [u for u in rec.links if rules.looks_like_email(u)]
        rec.links = [u for u in rec.links if not rules.looks_like_email(u)]
        rec.phones = list(dict.fromkeys(rec.phones))
        rec.emails = list(dict.fromkeys(rec.emails))
        rec.links = list(dict.fromkeys(rec.links))
        rec.sources = sorted(set(rec.sources))
        if rec.business_id in merged_into:
            rec.merged_into = merged_into[rec.business_id]
    return list(recs.values())


def load_history(con: sqlite3.Connection, recs: list[rules.Record]) -> dict:
    """Contact history and do-not-contact log entries, from every table that exists. Returns counts per source table."""
    by_id = {r.business_id: r for r in recs}
    seen: Counter = Counter()

    def mark(ids, attr: str, table: str) -> None:
        for (bid,) in ids:
            if bid in by_id:
                setattr(by_id[bid], attr, True)
                seen[table] += 1

    if has_table(con, "contact_logs"):
        mark(con.execute("SELECT DISTINCT business_id FROM contact_logs WHERE outcome = 'do_not_contact'"),
             "dnc_logged", "contact_logs:do_not_contact")
        mark(con.execute("SELECT DISTINCT business_id FROM contact_logs WHERE outcome != 'do_not_contact'"),
             "contacted", "contact_logs")
    simple = {
        "email_sequences": "SELECT DISTINCT business_id FROM email_sequences",
        "outreach_messages": "SELECT DISTINCT business_id FROM outreach_messages WHERE sent_at IS NOT NULL",
        "qualified_leads": "SELECT DISTINCT business_id FROM qualified_leads WHERE last_contacted_at IS NOT NULL",
        "inbound_messages": "SELECT DISTINCT business_id FROM inbound_messages WHERE business_id IS NOT NULL",
    }
    for table, sql in simple.items():
        if has_table(con, table):
            mark(con.execute(sql), "contacted", table)
    if has_table(con, "send_records"):
        hashes = {h for (h,) in con.execute(
            "SELECT DISTINCT recipient_hash FROM send_records WHERE submitted_at IS NOT NULL OR accepted_at IS NOT NULL")}
        if hashes:
            for rec in recs:
                for raw in rec.emails:
                    value = rules.check_email(raw)
                    if value and value.address and rules.email_hash(value.address) in hashes:
                        rec.contacted = True
                        seen["send_records"] += 1
                        break
    return dict(seen)


def load_facts(con: sqlite3.Connection, dnc: rules.DoNotContact) -> rules.Facts:
    facts = rules.Facts(dnc=dnc)
    if has_table(con, "opt_outs"):
        for email, domain in con.execute("SELECT email, domain FROM opt_outs"):
            if email:
                facts.suppressed_emails.add(email.strip().lower())
            if domain:
                facts.suppressed_domains.add(domain.strip().lower().removeprefix("www."))
    for table in ("suppression_mirror", "reply_suppressions"):
        if has_table(con, table):
            facts.suppressed_hashes |= {h for (h,) in con.execute(f"SELECT email_hash FROM {table}") if h}
    if has_table(con, "email_verifications"):
        best: dict[str, tuple[int, str, str]] = {}
        for email, provider, status, checked in con.execute(
                "SELECT email, provider, status, checked_at FROM email_verifications"):
            if not email:
                continue
            rank = 1 if provider == "bouncer" else 0
            key = email.strip().lower()
            if key not in best or (rank, str(checked)) > best[key][:2]:
                best[key] = (rank, str(checked), str(status or "").lower())
        facts.verification = {k: v[2] for k, v in best.items()}
    return facts


# ─── output ──────────────────────────────────────────────────────────────────


def csv_row(ub: rules.UniqueBusiness) -> dict:
    return {
        "id": ub.id,
        "member_ids": LIST_SEP.join(str(i) for i in ub.members),
        "duplicates_merged": len(ub.members) - 1,
        "merge_reasons": LIST_SEP.join(ub.merge_reasons),
        "name": ub.name,
        "category": ub.category,
        "city": ub.city,
        "group": int(ub.group),
        "group_label": rules.GROUP_LABEL[ub.group],
        "phones": LIST_SEP.join(ub.phones),
        "emails": LIST_SEP.join(ub.emails),
        "socials": LIST_SEP.join(ub.socials),
        "other_links": LIST_SEP.join(ub.other_links),
        "phone_state": ub.phone_state,
        "email_state": ub.email_state,
        "social_state": ub.social_state,
        "states": LIST_SEP.join(ub.states),
        "problems": LIST_SEP.join(ub.problems),
        "unusable_phones": LIST_SEP.join(ub.unusable_phones),
        "unusable_emails": LIST_SEP.join(ub.unusable_emails),
        "source": LIST_SEP.join(ub.sources),
        "source_records": ub.source_records,
        "rules_version": rules.RULES_VERSION,
    }


def write_csv(path: Path, businesses: list[rules.UniqueBusiness]) -> int:
    # utf-8-sig: Excel on Windows opens Gujarati / Hindi names correctly.
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for ub in businesses:
            writer.writerow(csv_row(ub))
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return sum(1 for _ in csv.DictReader(fh))


def write_table(db: Path, businesses: list[rules.UniqueBusiness], personal: list[rules.Record]) -> int:
    con = sqlite3.connect(str(db), timeout=30)
    try:
        if not has_table(con, "business_contact_groups"):
            raise SystemExit("business_contact_groups is missing: run `alembic upgrade 005_contact_groups` first")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows = []
        for ub in businesses:
            for bid in ub.members:
                primary = bid == ub.id
                rows.append((
                    bid, ub.id, primary, int(ub.group), ub.phone_state, ub.email_state, ub.social_state,
                    json.dumps(ub.states if primary else ub.states + ["merged_into:%d" % ub.id]),
                    json.dumps(ub.merge_reasons),
                    json.dumps(ub.phones if primary else []), json.dumps(ub.emails if primary else []),
                    json.dumps(ub.socials if primary else []), json.dumps(ub.other_links if primary else []),
                    json.dumps(ub.problems), False, ub.dnc, rules.RULES_VERSION, now,
                ))
        for rec in personal:
            rows.append((rec.business_id, None, False, None, None, None, None, json.dumps([rules.PERSONAL_DATA]),
                         "[]", "[]", "[]", "[]", "[]", "[]", True, False, rules.RULES_VERSION, now))
        with con:
            con.execute("DELETE FROM business_contact_groups")
            con.executemany(
                "INSERT INTO business_contact_groups (business_id, unique_business_id, is_primary, contact_group, "
                "phone_state, email_state, social_state, states, merge_reasons, phones, emails, socials, other_links, "
                "problems, personal_data, do_not_contact, rules_version, computed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        return con.execute("SELECT count(*) FROM business_contact_groups").fetchone()[0]
    finally:
        con.close()


def summarize(records: list[rules.Record], businesses: list[rules.UniqueBusiness], personal: list[rules.Record],
              dnc: rules.DoNotContact, history: dict) -> dict:
    groups = Counter(int(ub.group) for ub in businesses)
    value_problems: Counter = Counter()
    for ub in businesses:
        for value in ub.unusable_phones:
            value_problems["phone " + value.rsplit("(", 1)[-1].rstrip(")")] += 1
        for value in ub.unusable_emails:
            value_problems["email " + value.rsplit("(", 1)[-1].rstrip(")")] += 1
    merge_reasons: Counter = Counter()
    for ub in businesses:
        for why in ub.merge_reasons:
            merge_reasons[why] += 1
    return {
        "rules_version": rules.RULES_VERSION,
        "records_read": len(records),
        "personal_data_set_aside": len(personal),
        "unique_businesses": len(businesses),
        "duplicate_records_merged": sum(len(ub.members) - 1 for ub in businesses),
        "unique_businesses_with_duplicates": sum(1 for ub in businesses if len(ub.members) > 1),
        "merge_reasons_per_unique_business": dict(sorted(merge_reasons.items())),
        "groups": {str(g): groups.get(g, 0) for g in range(5)},
        "groups_sum": sum(groups.values()),
        "phone_state": dict(Counter(ub.phone_state for ub in businesses).most_common()),
        "email_state": dict(Counter(ub.email_state for ub in businesses).most_common()),
        "social_state": dict(Counter(ub.social_state for ub in businesses).most_common()),
        "business_states": {
            rules.DUPLICATE: sum(1 for ub in businesses if rules.DUPLICATE in ub.states),
            rules.PREVIOUSLY_CONTACTED: sum(1 for ub in businesses if ub.contacted),
            rules.SUPPRESSED: sum(1 for ub in businesses if ub.suppressed),
            rules.DO_NOT_CONTACT: sum(1 for ub in businesses if ub.dnc),
        },
        "unusable_values": dict(sorted(value_problems.items())),
        "businesses_with_more_than_one_usable_phone": sum(1 for ub in businesses if len(ub.phones) > 1),
        "businesses_with_more_than_one_usable_email": sum(1 for ub in businesses if len(ub.emails) > 1),
        "dnc_file_entries": {"phones": len(dnc.phones), "emails": len(dnc.emails), "domains": len(dnc.domains)},
        "contact_history_rows_matched": history,
    }


def counts_markdown(c: dict, db: Path, generated: str) -> str:
    g = c["groups"]
    lines = [
        "# Contact groups - counts",
        "",
        f"Generated {generated} by `scripts/contact_groups.py` (rules `{c['rules_version']}`, docs/contact-groups.md) "
        f"from `{db.name}`.",
        "",
        "| What | Count |",
        "|---|---:|",
        f"| Business records read | {c['records_read']} |",
        f"| Set aside as personal data (not grouped, not exported) | {c['personal_data_set_aside']} |",
        f"| Duplicate records merged into another record | {c['duplicate_records_merged']} |",
        f"| **Unique businesses** | **{c['unique_businesses']}** |",
        "",
        "## Groups",
        "",
        "| Group | Meaning | Unique businesses |",
        "|---|---|---:|",
    ]
    for key in range(5):
        lines.append(f"| {key} | {rules.GROUP_LABEL[rules.Group(key)]} | {g[str(key)]} |")
    total = " + ".join(str(g[str(k)]) for k in range(5))
    ok = "yes" if c["groups_sum"] == c["unique_businesses"] else "NO"
    lines += [f"| **sum** | {total} | **{c['groups_sum']}** |", "",
              f"Group 0+1+2+3+4 = {c['groups_sum']}; unique businesses = {c['unique_businesses']}; equal: **{ok}**.", "",
              "## Channel states (per unique business)", "", "| Channel | State | Unique businesses |", "|---|---|---:|"]
    for channel in ("phone_state", "email_state", "social_state"):
        for state, n in c[channel].items():
            lines.append(f"| {channel.split('_')[0]} | {state} | {n} |")
    lines += ["", "## Business states", "", "| State | Unique businesses |", "|---|---:|"]
    for state, n in c["business_states"].items():
        lines.append(f"| {state} | {n} |")
    lines += ["", "## Duplicates", "",
              f"- Unique businesses built from more than one record: {c['unique_businesses_with_duplicates']}",
              f"- Records merged away: {c['duplicate_records_merged']}",
              "- Merge reasons (a unique business can have several): "
              + (", ".join(f"{k} {v}" for k, v in c["merge_reasons_per_unique_business"].items()) or "none"),
              "", "## Values set aside (kept in the CSV's unusable_* columns, never used for contact)", "",
              "| Value problem | Values |", "|---|---:|"]
    for problem, n in c["unusable_values"].items():
        lines.append(f"| {problem} | {n} |")
    if not c["unusable_values"]:
        lines.append("| none | 0 |")
    lines += ["", "## Do-not-contact and suppression", "",
              f"- do-not-contact.txt entries: {c['dnc_file_entries']['phones']} phone, {c['dnc_file_entries']['emails']} "
              f"e-mail, {c['dnc_file_entries']['domains']} domain",
              f"- Unique businesses marked do_not_contact: {c['business_states'][rules.DO_NOT_CONTACT]} (all in group 0, "
              "no contact value exported)",
              f"- Unique businesses with a suppressed e-mail: {c['business_states'][rules.SUPPRESSED]}",
              f"- Contact-history rows matched: {c['contact_history_rows_matched'] or 'none (all history tables empty)'}",
              ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, type=Path, help="SQLite database (read-only unless --write-table)")
    ap.add_argument("--out", required=True, type=Path, help="output folder, outside the repository")
    ap.add_argument("--dnc-file", type=Path, default=None, help="do-not-contact.txt (default %%LOCALAPPDATA%%)")
    ap.add_argument("--write-table", action="store_true", help="replace the rows of business_contact_groups in --db")
    args = ap.parse_args(argv)

    db = args.db.resolve()
    out = args.out.resolve()
    if not db.is_file():
        print(f"database not found: {db}", file=sys.stderr)
        return 2
    if out == REPO or REPO in out.parents:
        print("--out is inside the repository; the CSV holds business contact data and must stay outside it",
              file=sys.stderr)
        return 2
    dnc_file = (args.dnc_file or default_dnc_file()).resolve()
    if not dnc_file.is_file():
        print(f"do-not-contact file missing: {dnc_file} - nothing written", file=sys.stderr)
        return 2
    dnc = rules.DoNotContact.parse(dnc_file.read_text(encoding="utf-8-sig"))
    if dnc.bad_lines:
        print(f"do-not-contact file has {len(dnc.bad_lines)} line(s) that are not one phone / e-mail / domain "
              f"(line numbers {dnc.bad_lines[:10]}) - fix them first; nothing written", file=sys.stderr)
        return 2

    con = sqlite3.connect(f"file:{quote(db.as_posix(), safe='/:')}?mode=ro", uri=True)
    try:
        if args.write_table and not has_table(con, "business_contact_groups"):
            print("business_contact_groups is missing: run `alembic upgrade 005_contact_groups` first - nothing written",
                  file=sys.stderr)
            return 2
        records = load_records(con)
        history = load_history(con, records)
        facts = load_facts(con, dnc)
    finally:
        con.close()

    businesses, personal = rules.build(records, facts)
    counts = summarize(records, businesses, personal, dnc, history)
    out.mkdir(parents=True, exist_ok=True)
    csv_rows = write_csv(out / "structured.csv", businesses)
    counts["csv_rows"] = csv_rows
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out / "counts.json").write_text(json.dumps(counts, indent=2), encoding="utf-8")
    (out / "COUNTS.md").write_text(counts_markdown(counts, db, generated), encoding="utf-8")
    mismatch = counts["groups_sum"] != counts["unique_businesses"] or csv_rows != counts["unique_businesses"]
    table_rows = write_table(db, businesses, personal) if args.write_table and not mismatch else None

    print(f"records {counts['records_read']}  personal set aside {counts['personal_data_set_aside']}  "
          f"merged {counts['duplicate_records_merged']}  unique {counts['unique_businesses']}")
    print("groups " + "  ".join(f"{k}:{v}" for k, v in counts["groups"].items())
          + f"  sum {counts['groups_sum']}  csv rows {csv_rows}"
          + (f"  table rows {table_rows}" if table_rows is not None else ""))
    if mismatch:
        print("MISMATCH: groups or CSV rows differ from unique businesses - table not written", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
