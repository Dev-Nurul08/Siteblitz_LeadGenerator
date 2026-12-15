"""
push_hot: send the best hot leads to the website (POST {web}/api/sync/leads) in batches.

- Dry-run by default (no network, no ledger write): it reports what it WOULD send. `--send` sends.
- Order = hot_rank, with a fair spread over states: every state's best lead first, then every state's second best, ...
  (a small state is not drowned by Maharashtra; a state with fewer leads is simply exhausted earlier).
- Resumable and idempotent: a ledger (SQLite file outside the repo) remembers every lead the website accepted, with a hash
  of what was sent. A second run skips those; a lead whose data changed is sent again (the website upserts by `oid`).
- Skips (counted by reason, never silent): no phone and no e-mail; the phone is in the do-not-contact file; an e-mail is in
  the local opt-out list or on the website's suppression list (checked fresh, right before the send); the same mobile
  number as a better-ranked lead already sent or chosen in this run (duplicate phones merged into the best lead).
- Fail closed: in --send mode, if the website's suppression list cannot be asked, nothing is sent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional
from urllib.parse import urlsplit

import httpx

from backend.leads_service import clean, store
from backend.leads_service.store import Database

BATCH_MAX = 500                  # contract: max 500 rows per request
BODY_MAX_BYTES = 900_000         # contract: body max 1 MB; stay under it
SUPPRESSION_CHUNK = 500
RETRY_WAITS = (2, 5, 12)
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def local_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "SiteBlitzLeadGen"


def load_env_file(path: Path) -> dict:
    """KEY=VALUE lines into os.environ (values already in the environment win). Never prints a value."""
    loaded = {}
    if not path.is_file():
        return loaded
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v
            loaded[k] = True
    return loaded


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def payload_hash(lead: dict) -> str:
    return hashlib.sha256(json.dumps(lead, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------- the fair order

def fair_order(rows: Iterable[tuple[int, int, Optional[str]]]) -> list[int]:
    """(id, hot_rank, state) -> ids: position within the state first, hot_rank second. Deterministic."""
    seq: dict[str, int] = {}
    keyed = []
    for pid, rank, state in sorted(rows, key=lambda r: r[1]):
        s = state or "(state not given)"
        n = seq.get(s, 0)
        seq[s] = n + 1
        keyed.append((n, rank, pid))
    keyed.sort()
    return [pid for _, _, pid in keyed]


# ---------------------------------------------------------------------------------------------------- the ledger

class Ledger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS pushed (oid TEXT PRIMARY KEY, phone_hash TEXT, payload_hash TEXT NOT NULL,
                hot_rank INTEGER, state TEXT, batch TEXT NOT NULL, pushed_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ix_pushed_phone ON pushed(phone_hash);
            CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
                sent INTEGER, skipped_json TEXT, status TEXT);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        # A phone number has only 10 digits: an unsalted sha256 of it can be reversed in seconds. The salt lives in the
        # ledger file itself. A ledger that already holds rows from before the salt existed keeps the empty salt, so its
        # old hashes still match (nothing is re-sent because of this change).
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'phone_salt'").fetchone()
        if row is None:
            legacy = self.conn.execute("SELECT count(*) FROM pushed").fetchone()[0] > 0
            salt = "" if legacy else uuid.uuid4().hex
            self.conn.execute("INSERT INTO meta(key, value) VALUES ('phone_salt', ?)", (salt,))
        else:
            salt = row[0]
        self.salt = salt
        self.conn.commit()

    def phone_hash(self, phone: str) -> str:
        return hashlib.sha256((self.salt + phone).encode()).hexdigest()

    def get(self, oid: str) -> Optional[tuple[str, Optional[str]]]:
        r = self.conn.execute("SELECT payload_hash, phone_hash FROM pushed WHERE oid = ?", (oid,)).fetchone()
        return (r[0], r[1]) if r else None

    def phone_owner(self, phash: str) -> Optional[str]:
        r = self.conn.execute("SELECT oid FROM pushed WHERE phone_hash = ? LIMIT 1", (phash,)).fetchone()
        return r[0] if r else None

    def mark(self, rows: list[tuple[str, Optional[str], str, int, Optional[str]]], batch: str) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.conn.executemany(
            "INSERT INTO pushed(oid, phone_hash, payload_hash, hot_rank, state, batch, pushed_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(oid) DO UPDATE SET phone_hash=excluded.phone_hash, payload_hash=excluded.payload_hash, "
            "hot_rank=excluded.hot_rank, state=excluded.state, batch=excluded.batch, pushed_at=excluded.pushed_at",
            [(oid, ph, h, rank, st, batch, now) for oid, ph, h, rank, st in rows])
        self.conn.commit()

    def start_run(self, run_id: str) -> None:
        self.conn.execute("INSERT INTO runs(id, started_at, status) VALUES (?,?, 'running')",
                          (run_id, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        self.conn.commit()

    def end_run(self, run_id: str, sent: int, skipped: dict, status: str) -> None:
        self.conn.execute("UPDATE runs SET finished_at=?, sent=?, skipped_json=?, status=? WHERE id=?",
                          (datetime.now(timezone.utc).isoformat(timespec="seconds"), sent, json.dumps(skipped), status, run_id))
        self.conn.commit()

    def count(self) -> int:
        return self.conn.execute("SELECT count(*) FROM pushed").fetchone()[0]

    def close(self) -> None:
        self.conn.close()


# ---------------------------------------------------------------------------------------------------- do-not-contact

class DncError(Exception):
    """A do-not-contact source is missing or unreadable: with --send nothing is sent."""


# do-not-contact.txt is STRICT: one entry per line, nothing else. A line is exactly one of
#   a phone number   (+, spaces, dashes and brackets are ignored; then 10 digits, or 91 / 0 and 10 digits; Devanagari and
#                     Gujarati digits count as ASCII digits)
#   an e-mail address
#   a domain         (shop.in, www.shop.in; a subdomain is covered too)
# followed by an optional note after "#". Anything else is not guessed at: it stops --send. There is no third result.
DNC_FORMAT = ("one entry per line: a phone number (10 digits; +91 / 0, spaces, dashes and brackets allowed), an e-mail address "
              "or a domain like shop.in; a note only after '#'; empty lines and '#' lines are fine")
_DNC_DIGITS = {**{0x0966 + i: str(i) for i in range(10)}, **{0x0AE6 + i: str(i) for i in range(10)}}   # Devanagari, Gujarati
_DNC_PHONE_CHARS = re.compile(r"^[0-9+\-() ]+$")
_DNC_EMAIL = re.compile(r"^[a-z0-9._%+'\-]+@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
_DNC_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")


def parse_dnc_entry(text: str) -> Optional[tuple[str, str]]:
    """("phone", ten digits) | ("email", address) | ("domain", name) for one entry (no note, no comment), else None."""
    text = text.strip().translate(_DNC_DIGITS)
    if not text:
        return None
    if _DNC_PHONE_CHARS.match(text):
        digits = re.sub(r"[^0-9]", "", text)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        return ("phone", digits) if len(digits) == 10 else None
    low = text.lower()
    if _DNC_EMAIL.match(low):
        return ("email", low)
    if _DNC_DOMAIN.match(low):
        return ("domain", low.removeprefix("www."))
    return None


def phone_key(raw: Optional[str]) -> Optional[str]:
    """One comparable form of a phone number. Indian spellings (+91 98765 43210, 098765 43210, 9876543210) all become the
    ten digits; any other number (landline with an STD code, foreign) is kept as its digits (7-15). None = not a number."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    elif len(digits) == 13 and digits.startswith("091"):
        digits = digits[3:]
    return digits if 7 <= len(digits) <= 15 else None


def host_of(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    try:
        host = urlsplit(url if "//" in url else "//" + url).hostname
    except ValueError:
        return None
    return host.lower().removeprefix("www.") if host else None


def lead_phone_keys(lead: dict) -> list[str]:
    """Every number a lead shows: phone, otherPhones, whatsapp."""
    cells = [lead.get("phone"), *(lead.get("otherPhones") or []), lead.get("whatsapp")]
    return [k for k in dict.fromkeys(phone_key(c) for c in cells) if k]


def lead_domains(lead: dict) -> list[str]:
    """Domains a lead can be reached through: its e-mail domains and its website."""
    found = [e.rsplit("@", 1)[1].lower() for e in lead.get("emails", []) if "@" in e]
    site = host_of(lead.get("website"))
    if site:
        found.append(site)
    return list(dict.fromkeys(found))


@dataclass
class DoNotContact:
    """Local opt-out data, read from two places: the `opt_outs` table (e-mail and domain) of the lead generator's workflow
    database, and the file `do-not-contact.txt` (one e-mail, domain or phone number per line, `#` starts a comment).
    The website's own list is asked separately, fresh, right before a send.

    `problems` lists a source that is missing or unreadable; `bad_lines` lists file lines that could not be understood.
    With strict=True a problem raises DncError, so a send never runs on an empty list by accident."""
    emails: set = field(default_factory=set)
    domains: set = field(default_factory=set)
    phones: set = field(default_factory=set)             # phone_key() forms
    problems: list = field(default_factory=list)
    bad_lines: list = field(default_factory=list)        # "do-not-contact.txt line 3" (never the line itself)
    bad_numbers: list = field(default_factory=list)
    from_db: int = 0
    from_file: int = 0

    @classmethod
    def load(cls, leads_db: Optional[Path], dnc_file: Optional[Path], strict: bool = False) -> "DoNotContact":
        d = cls()
        if leads_db is None or not Path(leads_db).is_file():
            d.problems.append(f"the workflow database with the opt_outs table is missing: {leads_db}")
        else:
            try:
                c = sqlite3.connect("file:" + Path(leads_db).resolve().as_posix() + "?mode=ro", uri=True, timeout=10)
                try:
                    for email, domain in c.execute("SELECT email, domain FROM opt_outs"):
                        if email and email.strip():
                            d.emails.add(email.strip().lower())
                            d.from_db += 1
                        if domain and domain.strip():
                            d.domains.add(domain.strip().lower().lstrip("@").removeprefix("www."))
                            d.from_db += 1
                finally:
                    c.close()
            except sqlite3.Error as exc:
                d.problems.append(f"the opt_outs table of {Path(leads_db).name} cannot be read ({type(exc).__name__}: {exc})")
        if dnc_file is None or not Path(dnc_file).is_file():
            d.problems.append(f"the do-not-contact file is missing: {dnc_file} (an empty file means nobody is listed)")
        else:
            try:
                text = Path(dnc_file).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                d.problems.append(f"the do-not-contact file cannot be read ({type(exc).__name__})")
                text = ""
            for n, raw in enumerate(text.splitlines(), 1):
                line = raw.split("#")[0].strip()
                if line and d._add_line(line):
                    d.from_file += 1
                elif line:
                    # only the line NUMBER is kept: the line itself is a person's number or address
                    d.bad_lines.append(f"{Path(dnc_file).name} line {n}")
                    d.bad_numbers.append(n)
        if strict and (d.problems or d.bad_lines):
            parts = list(d.problems)
            if d.bad_numbers:
                parts.append(f"{Path(dnc_file).name} has lines that cannot be read (line numbers: "
                             f"{', '.join(map(str, d.bad_numbers))}). Expected format: {DNC_FORMAT}")
            raise DncError("; ".join(parts))
        return d

    def _add_line(self, line: str) -> bool:
        """True when the line is one valid entry (see parse_dnc_entry)."""
        parsed = parse_dnc_entry(line)
        if parsed is None:
            return False
        kind, value = parsed
        {"phone": self.phones, "email": self.emails, "domain": self.domains}[kind].add(value)
        return True

    def domain_listed(self, domain: str) -> bool:
        parts = domain.lower().split(".")
        return any(".".join(parts[i:]) in self.domains for i in range(max(1, len(parts) - 1)))

    def hits(self, lead: dict) -> Optional[str]:
        """Why this lead must not be contacted, or None."""
        if any(k in self.phones for k in lead_phone_keys(lead)):
            return "do_not_contact_phone"
        if any(e.strip().lower() in self.emails for e in lead.get("emails", [])):
            return "opted_out_email"
        if any(self.domain_listed(dom) for dom in lead_domains(lead)):
            return "opted_out_domain"
        return None

    def summary(self) -> str:
        return (f"opt-outs loaded: {len(self.emails)} e-mails, {len(self.domains)} domains, {len(self.phones)} phone numbers "
                f"({self.from_db} entries from the opt_outs table, {self.from_file} lines from the do-not-contact file, "
                f"{len(self.bad_lines)} lines not understood)")


class SuppressionUnavailable(Exception):
    pass


def check_website_suppression(web_url: str, api_key: str, hashes: list[str],
                              transport: Optional[httpx.BaseTransport] = None) -> set[str]:
    """The subset of `hashes` the website lists as suppressed (POST /api/outreach/suppressions/check). Any failure raises."""
    found: set[str] = set()
    unique = sorted(set(hashes))
    with httpx.Client(timeout=30, transport=transport, follow_redirects=False) as client:
        for i in range(0, len(unique), SUPPRESSION_CHUNK):
            chunk = unique[i:i + SUPPRESSION_CHUNK]
            try:
                r = client.post(web_url.rstrip("/") + "/api/outreach/suppressions/check", json={"hashes": chunk},
                                headers={"Authorization": f"Bearer {api_key}"})
            except httpx.HTTPError as exc:
                raise SuppressionUnavailable(f"{type(exc).__name__}") from exc
            if r.status_code != 200:
                raise SuppressionUnavailable(f"HTTP {r.status_code}")
            try:
                data = r.json()
            except ValueError as exc:
                raise SuppressionUnavailable("invalid JSON") from exc
            sup = data.get("suppressed") if isinstance(data, dict) else None
            if not isinstance(sup, list) or not all(isinstance(h, str) and HEX64.match(h.lower()) for h in sup):
                raise SuppressionUnavailable("no 'suppressed' list in the answer")
            got = {h.lower() for h in sup}
            if not got <= set(chunk):
                raise SuppressionUnavailable("the answer lists hashes that were not asked about")
            found |= got
    return found


# ---------------------------------------------------------------------------------------------------- where the keys go

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def origin_of(url: str, what: str) -> tuple[str, str, int]:
    """(scheme, host, port) of a website address that may receive a key: https only (plain http only for a loopback test
    site), no user:password, no query or path. Anything else raises SystemExit."""
    try:
        parts = urlsplit((url or "").strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise SystemExit(f"{what} is not a valid address") from None
    if parts.scheme not in ("https", "http") or not host:
        raise SystemExit(f"{what} must start with https:// (got scheme '{parts.scheme}')")
    if parts.scheme == "http" and host not in LOOPBACK:
        raise SystemExit(f"{what} must use https: a key is never sent over plain http (host {host})")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise SystemExit(f"{what} must be a bare origin like https://example.com (no login, path or query)")
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


def check_destination(web_url: str, outreach_url: Optional[str]) -> str:
    """The sync target must be https and the SAME host as OUTREACH_PUBLIC_BASE_URL (the website whose suppression list is
    asked), so the leads can never go to another place than the one whose opt-outs were checked. Returns the host."""
    scheme, host, port = origin_of(web_url, "--web-url")
    if outreach_url:
        _, o_host, o_port = origin_of(outreach_url, "OUTREACH_PUBLIC_BASE_URL")
        if (host, port) != (o_host, o_port):
            raise SystemExit(f"--web-url host ({host}:{port}) is not the host of OUTREACH_PUBLIC_BASE_URL ({o_host}:{o_port}): "
                             "nothing was sent")
    return f"{host}:{port}" if host in LOOPBACK else host


class BadAnswer(Exception):
    """The website answered 200 but not with the expected JSON: nothing of that batch is marked as sent."""


def check_answer(data: object, rows: list[dict]) -> list[dict]:
    """The `skipped` list of an answer that proves the website took the batch: `ok` is exactly true and
    accepted + skipped equals the rows sent (an HTML page or {"ok": false} with status 200 stored nothing)."""
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise BadAnswer("the answer is not JSON with ok: true")
    accepted = data.get("accepted")
    skipped = data.get("skipped", [])
    if type(accepted) is not int or not isinstance(skipped, list) or not all(isinstance(s, dict) for s in skipped):
        raise BadAnswer("the answer has no usable 'accepted' / 'skipped'")
    oids = {r["oid"] for r in rows}
    refused = [s.get("oid") for s in skipped]
    if len(set(refused)) != len(refused) or not set(refused) <= oids:
        raise BadAnswer("'skipped' names leads that were not in the batch")
    if accepted < 0 or accepted + len(skipped) != len(rows):
        raise BadAnswer(f"the website accounts for {accepted} accepted + {len(skipped)} skipped of {len(rows)} rows sent")
    return skipped


def split_batches(rows: list[dict], batch_size: int, max_bytes: int = BODY_MAX_BYTES) -> Iterator[list[dict]]:
    """Batches of at most `batch_size` rows whose JSON body also stays under `max_bytes` (a big batch is split, not refused)."""
    part, size = [], 200                       # 200 bytes for {"batch":"...","rows":[]}
    for row in rows:
        n = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if part and (len(part) >= batch_size or size + n > max_bytes):
            yield part
            part, size = [], 200
        part.append(row)
        size += n
    if part:
        yield part


# ---------------------------------------------------------------------------------------------------- the run

@dataclass
class Result:
    sent: int = 0
    would_send: int = 0
    considered: int = 0
    skipped: dict = field(default_factory=dict)
    per_state: dict = field(default_factory=dict)
    batches: int = 0
    rejected: int = 0
    shared_with_sent: int = 0      # opted-out leads whose phone number belongs to a lead already sent in an earlier run
    status: str = "ok"
    sample: list = field(default_factory=list)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def iter_all_hot_leads(db: Database, serve_path: Optional[Path], log: Callable[[str], None]) -> Iterator[dict]:
    """Every hot lead as a finished LEAD. Fast path: the serving copy (SSD, matching this places database); otherwise the
    places database itself, which takes minutes."""
    from backend.leads_service import serve_copy
    sc = serve_copy.ServeCopy(serve_path, db) if serve_path else None
    if sc is not None and sc.usable():
        last = 0
        while True:
            rows = sc.db.run("SELECT hot_rank, lead FROM hot WHERE hot_rank > ? ORDER BY hot_rank LIMIT 5000", [last], seconds=60)
            if not rows:
                return
            for r in rows:
                last = r[0]
                yield json.loads(r[1])
    log("opt-out scan: no matching serving copy, reading the whole hot list from the places database (several minutes)")
    ids = [r[0] for r in db.run("SELECT id FROM hot_lead ORDER BY id", seconds=120)]
    yield from iter_leads(db, ids)


def scan_opted_out(db: Database, dnc: DoNotContact, serve_path: Optional[Path], log: Callable[[str], None]) -> tuple[set, set]:
    """(numbers, e-mails) of every hot lead that matches an opt-out. Nothing to scan when nobody is listed."""
    numbers: set[str] = set()
    emails: set[str] = set()
    if not (dnc.emails or dnc.domains or dnc.phones):
        return numbers, emails
    matched = 0
    for lead in iter_all_hot_leads(db, serve_path, log):
        if dnc.hits(lead):
            matched += 1
            numbers.update(lead_phone_keys(lead))
            emails.update(e.strip().lower() for e in lead.get("emails", []))
    log(f"opt-out scan: {matched} hot leads match an opt-out; their {len(numbers)} numbers and {len(emails)} e-mails are blocked "
        "for every other lead")
    return numbers, emails


def candidate_rows(db: Database, ids: list[int]) -> list[sqlite3.Row]:
    ph = ",".join("?" * len(ids))
    return db.run(f"SELECT {store.LEAD_COLUMNS} FROM {store.LEAD_FROM_H} WHERE h.id IN ({ph}) ORDER BY h.hot_rank", ids, seconds=60)


def iter_leads(db: Database, order: list[int], chunk: int = 400) -> Iterator[dict]:
    for i in range(0, len(order), chunk):
        for row in candidate_rows(db, order[i:i + chunk]):
            lead = store.lead_from_row(row)
            lead["_state"] = lead.get("state")
            yield lead


def post_batch(client: httpx.Client, url: str, key: str, batch_id: str, rows: list[dict],
               sleep: Callable[[float], None] = time.sleep) -> object:
    """POST one batch. Retries 429/5xx/network twice-three times; any other answer stops the run."""
    body = {"batch": batch_id, "rows": rows}
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > BODY_MAX_BYTES:
        raise ValueError(f"batch {batch_id} is {len(raw)} bytes, over {BODY_MAX_BYTES}")
    last = ""
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            r = client.post(url, content=raw, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            last = type(exc).__name__
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError:
                    raise BadAnswer("the answer is not JSON (an error page with status 200?)") from None
            if r.status_code in (429, 500, 502, 504):      # 503 = "key not configured" on the website: stop, do not hammer
                last = f"HTTP {r.status_code}"
            else:
                raise PermissionError(f"the website refused the batch: HTTP {r.status_code}")
        if attempt < len(RETRY_WAITS):
            sleep(RETRY_WAITS[attempt])
    raise ConnectionError(f"the website did not take batch {batch_id}: {last}")


def run(db: Database, ledger: Optional[Ledger], dnc: DoNotContact, *, send: bool, max_leads: int, batch_size: int,
        web_url: Optional[str], sync_key: Optional[str], outreach_key: Optional[str], outreach_url: Optional[str],
        state: Optional[str] = None, tier: Optional[int] = None, allow_no_web_suppression: bool = False, transport: Optional[httpx.BaseTransport] = None,
        serve_path: Optional[Path] = None, log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
        profiles: Optional[Callable[[str], Optional[dict]]] = None) -> Result:
    res = Result()
    batch_size = max(1, min(batch_size, BATCH_MAX))
    if send:
        if not (web_url and sync_key and len(sync_key) >= 32):
            raise SystemExit("send needs --web-url and LEADS_SYNC_KEY (32+ characters) in the environment or the env file")
        web_check = bool(outreach_url and outreach_key)
        if not web_check and allow_no_web_suppression:
            log("WARNING: the website's suppression list is NOT asked (owner override); local opt-outs still apply")
        elif not web_check:
            raise SystemExit("send needs OUTREACH_PUBLIC_BASE_URL and OUTREACH_API_KEY: the website's suppression list "
                             "must be asked before anything is sent (nothing was sent)")
        if ledger is None:
            raise SystemExit("send needs a ledger")
        if dnc.problems or dnc.bad_lines:      # the CLI already stops on these; a caller that built the list by hand gets the same rule
            raise SystemExit("a do-not-contact source is missing, unreadable or has lines that cannot be read, nothing was sent: "
                             + "; ".join(dnc.problems + dnc.bad_lines) + (f". Expected format: {DNC_FORMAT}" if dnc.bad_lines else ""))
        host = check_destination(web_url, outreach_url if web_check else None)
        log(f"destination: {host} (the same host as the website whose suppression list is asked)" if web_check
            else f"destination: {host}")
    log(dnc.summary())
    for problem in dnc.problems:
        log("WARNING: " + problem)
    for line in dnc.bad_lines:
        log("WARNING: cannot be read, NOT applied: " + line + " (expected: " + DNC_FORMAT + ")")

    where, params = ["1=1"], []
    if state:
        where.append("state_canonical = ?")
        params.append(state)
    if tier:
        where.append("tier = ?")
        params.append(tier)
    meta = db.run(f"SELECT id, hot_rank, state_canonical FROM hot_lead WHERE {' AND '.join(where)}", params, seconds=60)
    # the hot list's state_canonical also holds cities typed in the state column (209 values on 12 Dec 2026): they share ONE
    # bucket instead of each counting as a "state" and crowding out the 36 real ones
    official = {r[0] for r in db.run("SELECT DISTINCT canonical FROM place_state_canonical WHERE canonical IS NOT NULL")}
    order = fair_order([(r[0], r[1], r[2] if r[2] in official else None) for r in meta])
    log(f"hot leads in the list: {len(order)}")

    # Every hot lead that matches an opt-out, wherever it ranks: its numbers and e-mails are blocked for all other leads. This
    # runs before the scan, over the WHOLE list, so the result never depends on --max.
    blocked_numbers, blocked_emails = scan_opted_out(db, dnc, serve_path, log)

    chosen: list[dict] = []
    chosen_by_number: dict[str, dict] = {}        # phone_key -> the chosen lead that shows it
    phones_this_run: set[str] = set()
    for lead in iter_leads(db, order):
        res.considered += 1
        oid = lead["oid"]
        phone = lead.get("phone")
        emails = lead.get("emails", [])
        numbers = lead_phone_keys(lead)
        if not lead.get("name"):
            res.skip("no_name")
            continue
        if not phone and not emails:
            res.skip("no_phone_or_email")
            continue
        why = dnc.hits(lead)
        if why:
            res.skip(why)
            # the opted-out business's numbers stay off the list entirely: a better-ranked lead already chosen with the
            # same number is taken back, a later one is skipped
            blocked_numbers.update(numbers)
            blocked_emails.update(e.strip().lower() for e in emails)
            if ledger is not None and phone:       # a lead sharing this number may have been sent in an earlier run: say so
                owner = ledger.phone_owner(ledger.phone_hash(phone))
                if owner and owner != oid:
                    res.shared_with_sent += 1
            for k in numbers:
                other = chosen_by_number.get(k)
                if other is not None and other in chosen:
                    chosen.remove(other)
                    res.skip("phone_of_opted_out_lead")
            continue
        if any(k in blocked_numbers for k in numbers):
            res.skip("phone_of_opted_out_lead")
            continue
        if any(e.strip().lower() in blocked_emails for e in emails):
            res.skip("email_of_opted_out_lead")
            continue
        # the Lead Profile inputs (kundali.json, built by scripts/kundali_scan.py) travel with the lead and count in its hash:
        # a lead sent before its profile existed is sent again once the profile is there
        prof = profiles(oid) if profiles is not None else None
        if prof:
            lead["profile"] = prof
        ph = ledger.phone_hash(phone) if (phone and ledger is not None) else phone
        if ph and ph in phones_this_run:
            res.skip("duplicate_phone")
            continue
        if ledger is not None:
            known = ledger.get(oid)
            h = payload_hash({k: v for k, v in lead.items() if k != "_state"})
            if known and known[0] == h:
                res.skip("already_sent")
                continue
            owner = ledger.phone_owner(ph) if ph else None
            if owner and owner != oid:
                res.skip("duplicate_phone")
                continue
        if ph:
            phones_this_run.add(ph)
        chosen.append(lead)
        for k in numbers:
            chosen_by_number.setdefault(k, lead)
        if len(chosen) >= max_leads:
            break

    if res.shared_with_sent:
        log(f"WARNING: {res.shared_with_sent} opted-out lead(s) share a phone number with a lead that was sent in an earlier run "
            "(it cannot be taken back from here: remove it on the website)")

    # the website's suppression list, fresh, right before the send
    if send and chosen and (outreach_url and outreach_key):
        hashes = [email_hash(e) for lead in chosen for e in lead.get("emails", [])]
        try:
            suppressed = check_website_suppression(outreach_url, outreach_key, hashes, transport) if hashes else set()
        except SuppressionUnavailable as exc:
            res.status = "suppression_unavailable"
            raise SystemExit(f"the website's suppression list could not be asked ({exc}): nothing was sent")
        kept = []
        for lead in chosen:
            if any(email_hash(e) in suppressed for e in lead.get("emails", [])):
                res.skip("suppressed_email")
            else:
                kept.append(lead)
        chosen = kept
    elif not send:
        log("dry-run: the website's suppression list is asked only in --send mode")
    elif chosen:
        log("the website's suppression list was not asked (owner override)")

    for lead in chosen:
        res.per_state[lead.get("state") or "(state not given)"] = res.per_state.get(lead.get("state") or "(state not given)", 0) + 1
    res.would_send = len(chosen)
    if profiles is not None:
        log(f"Lead Profiles: {sum(1 for lead in chosen if lead.get('profile'))} of {len(chosen)} chosen leads carry one")
    res.sample = [{"oid": lead["oid"], "name": lead.get("name"), "state": lead.get("state"), "hotRank": lead.get("hotRank"),
                   "phone": clean.mask_phone(lead.get("phone")), "emails": len(lead.get("emails", []))} for lead in chosen[:5]]
    if not send:
        return res

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    ledger.start_run(run_id)
    url = web_url.rstrip("/") + "/api/sync/leads"
    try:
        with httpx.Client(timeout=60, transport=transport, follow_redirects=False) as client:
            all_rows = [{k: v for k, v in lead.items() if k != "_state"} for lead in chosen]
            by_oid = {lead["oid"]: lead for lead in chosen}
            for n, rows in enumerate(split_batches(all_rows, batch_size), 1):
                batch_id = f"{run_id}-{n}"
                answer = post_batch(client, url, sync_key, batch_id, rows, sleep)
                # marked as sent ONLY when the website proved it took the batch (ok: true and every row accounted for)
                skipped = check_answer(answer, rows)
                refused = {s["oid"] for s in skipped}
                budget_full = any(s.get("reason") == "storage_budget" for s in skipped)
                ok_rows = []
                for row in rows:
                    lead = by_oid[row["oid"]]
                    if row["oid"] in refused:
                        res.rejected += 1
                        res.skip("refused_by_website")
                        continue
                    ph = ledger.phone_hash(lead["phone"]) if lead.get("phone") else None
                    ok_rows.append((lead["oid"], ph, payload_hash(row), int(lead.get("hotRank") or 0), lead.get("state")))
                ledger.mark(ok_rows, batch_id)          # after the website said ok: a crash here re-sends, upsert is idempotent
                res.sent += len(ok_rows)
                res.batches += 1
                log(f"batch {batch_id}: {len(ok_rows)} accepted (room left on the website: {answer.get('roomForLeads', 'unknown')})")
                if budget_full:
                    res.status = "website_storage_full"
                    log("the website says its storage budget is full: stopping. Nothing is lost; run again later to continue.")
                    break
    except (PermissionError, ConnectionError, ValueError, BadAnswer) as exc:
        res.status = "stopped"
        ledger.end_run(run_id, res.sent, res.skipped, "stopped: " + str(exc)[:200])
        raise SystemExit(f"stopped after {res.sent} leads: {exc}. Nothing from the failed batch is marked as sent; "
                         "run the same command again to continue.")
    if res.sent == 0 and res.rejected > 0:        # the website refused every lead of this run: not a success
        res.status = "all_refused"
        log(f"the website refused all {res.rejected} leads of this run (see its reasons); nothing was stored")
    ledger.end_run(run_id, res.sent, res.skipped, res.status)
    return res
