"""
Contact-group rules (docs/contact-groups.md). Pure functions: no database, no network.

Every phone number, e-mail address and link of a business record is checked on its own (format, placeholder, typo,
do-not-contact, suppression). Records that are the same business are merged into one unique business, and each unique
business gets exactly one contact group:

    1 phone only · 2 e-mail only · 3 phone + e-mail · 4 social / other link only · 0 no usable channel

Nothing here fills in a missing value or corrects a wrong one: a value is taken from the source record, normalised
(spaces, +91, lower case) or set aside with the reason. The source tables are never changed.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from enum import IntEnum
from functools import lru_cache
from typing import Iterable, Optional
from urllib.parse import urlparse

from backend.app.engines.discovery.overture import social_platform
from backend.app.engines.eligibility.rules import CHAIN_MIN_BUSINESSES, FREE_MAIL, SYSTEM_LOCAL_PARTS, bare_host
from backend.app.engines.intelligence.checks import is_listing

RULES_VERSION = "contact-groups-1"


class Group(IntEnum):
    NONE = 0
    PHONE_ONLY = 1
    EMAIL_ONLY = 2
    PHONE_AND_EMAIL = 3
    SOCIAL_OTHER_ONLY = 4


GROUP_LABEL = {
    Group.NONE: "no usable channel",
    Group.PHONE_ONLY: "phone only",
    Group.EMAIL_ONLY: "email only",
    Group.PHONE_AND_EMAIL: "phone + email",
    Group.SOCIAL_OTHER_ONLY: "social / other only",
}

# Contact-quality states (docs/contact-groups.md, "States").
AVAILABLE = "available"
MISSING = "missing"
INVALID = "invalid"
UNVERIFIED = "unverified"
DUPLICATE = "duplicate"
PREVIOUSLY_CONTACTED = "previously_contacted"
SUPPRESSED = "suppressed"
DO_NOT_CONTACT = "do_not_contact"
PERSONAL_DATA = "personal_data"

# Value problems (why a value is set aside). Stored and exported next to the value, never instead of it.
P_FORMAT = "format"
P_PLACEHOLDER = "placeholder"
P_TYPO_DOMAIN = "typo_domain"
P_SYSTEM_MAILBOX = "system_mailbox"
P_SHARED_UNRELATED = "shared_unrelated"
NOTE_SHARED = "shared_with_other_businesses"      # a note, not a problem: the value stays usable

# A phone or e-mail listed by this many unique businesses whose names share no first word is a directory, agency or
# data-entry value, not theirs: set aside. Measured 15 Dec 2026 on siteblitz_leads.db: 12 numbers are listed by 3
# unrelated names (names that look like one group's projects, one clinic's doctors, one franchisee's brands: real shared
# numbers) and one by 10 unrelated food shops (not theirs).
SET_ASIDE_MIN_UNRELATED = 5
# A key shared by more records than this links nothing (pairwise name checks would be quadratic).
MAX_PAIRWISE = 200
P_SUPPRESSED = "suppressed"
P_VERIFIER_INVALID = "verifier_invalid"

# ─── phone numbers ───────────────────────────────────────────────────────────

# Devanagari and Gujarati digits are digits; any other non-ASCII digit is not guessed at (the value stays invalid).
INDIC_DIGITS = {**{0x0966 + i: str(i) for i in range(10)}, **{0x0AE6 + i: str(i) for i in range(10)}}
_ASCENDING = "01234567890123456789"
_DESCENDING = "98765432109876543210"


@dataclass(frozen=True)
class PhoneValue:
    raw: str
    key: Optional[str]           # comparable form: 10 digits for India, the full digits with country code otherwise
    kind: Optional[str]          # "in_mobile" | "in_landline" | "in_tollfree" | "intl"
    problem: Optional[str]       # None = usable format

    @property
    def display(self) -> str:
        """E.164 spelling of a usable number (+91 and the ten digits for India)."""
        if not self.key:
            return self.raw.strip()
        if self.kind == "in_tollfree":
            return self.key
        return f"+91{self.key}" if self.kind in ("in_mobile", "in_landline") else f"+{self.key}"


@lru_cache(maxsize=65536)
def check_phone(raw: Optional[str]) -> Optional[PhoneValue]:
    """One phone value -> its key, kind and problem. None for an empty value (missing, not invalid).

    India: +91 / 0091 / 0 prefixes are dropped; 10 digits remain. 6-9 first = mobile; 1-5 first = landline with its STD
    code (Surat 261..., Navsari 2637...). 0 first, or any other length, is a format problem.
    Toll-free: 1800 / 1860 and 10-11 digits.
    Other countries: only with an explicit + or 00 and 8-15 digits (E.164); a "(0)" trunk digit is dropped.
    Placeholder: one or two distinct digits (99999 99999, 98989 89898) or a straight run (12345 67890, 98765 43210).
    """
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    digits = re.sub(r"[^0-9]", "", text.translate(INDIC_DIGITS).replace("(0)", ""))
    explicit_intl = text.startswith("+") or digits.startswith("00")
    if digits.startswith("00"):
        digits = digits[2:]
    if not explicit_intl and digits.startswith(("1800", "1860")) and len(digits) in (10, 11):
        return PhoneValue(text, digits, "in_tollfree", None)
    national = None
    if len(digits) == 12 and digits.startswith("91"):
        national = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        national = digits[1:]
    elif len(digits) == 10 and not explicit_intl:
        national = digits
    if national is not None:
        if national[0] == "0":
            return PhoneValue(text, None, None, P_FORMAT)
        kind = "in_mobile" if national[0] in "6789" else "in_landline"
        if len(set(national)) <= 2 or national in _ASCENDING or national in _DESCENDING:
            return PhoneValue(text, national, kind, P_PLACEHOLDER)
        return PhoneValue(text, national, kind, None)
    if explicit_intl and 8 <= len(digits) <= 15 and not digits.startswith("91"):
        if len(set(digits)) <= 2:
            return PhoneValue(text, digits, "intl", P_PLACEHOLDER)
        return PhoneValue(text, digits, "intl", None)
    return PhoneValue(text, None, None, P_FORMAT)


# ─── e-mail addresses ────────────────────────────────────────────────────────

_EMAIL = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~.\-]+@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
# Real mail providers whose names are one or two letters away from a FREE_MAIL name (never typos).
REAL_MAIL_DOMAINS = {"mail.com", "email.com", "gmx.com", "gmx.net", "zoho.com", "zohomail.in", "rediff.com",
                     "outlook.in", "live.in", "hotmail.co.in", "hotmail.co.uk", "yahoo.co.uk", "aol.in", "me.com",
                     "mac.com", "yandex.com", "inbox.com", "mail.ru", "y7mail.com"}
PLACEHOLDER_LOCAL_PARTS = {"test", "testing", "example", "sample", "dummy", "abc", "xyz", "abcd", "asdf", "qwerty",
                           "noemail", "nomail", "none", "null", "na", "nil", "no", "email", "youremail", "yourname"}
PLACEHOLDER_DOMAINS = {"example.com", "example.in", "example.org", "test.com", "domain.com", "yourdomain.com",
                       "email.example"}


def _distance(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment) distance: gamil/gmail = 1."""
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[len(a)][len(b)]


# Endings that are a slip of the finger after a provider's own name (gmail.con, gmail.co), never a real country domain
# of that provider (hotmail.ca, yahoo.it, protonmail.ch are real).
TYPO_ENDINGS = {"con", "cm", "om", "co", "comm", "coom", "cpm", "vom", "xom", "cmo", "com.com", "co.com"}


@lru_cache(maxsize=None)
def is_typo_domain(domain: str) -> bool:
    """gamil.com, gmai.com, yaho.co.in, hotmal.com: the name before the first dot is one letter (two for names longer
    than 5 letters) from a free-mail provider's name; or the provider's own name with a slipped ending (gmail.con).
    Real providers are never typos (REAL_MAIL_DOMAINS, other country domains of the same provider). Short provider
    names (aol, msn, live) are skipped: one letter from them is often a real company (aon.com)."""
    if domain in FREE_MAIL or domain in REAL_MAIL_DOMAINS:
        return False
    label, _, ending = domain.partition(".")
    for known in FREE_MAIL:
        known_label = known.split(".", 1)[0]
        if len(known_label) < 5:
            continue
        if label == known_label:
            if ending in TYPO_ENDINGS:
                return True
            continue
        if _distance(label, known_label) <= (1 if len(known_label) <= 5 else 2):
            return True
    return False


@dataclass(frozen=True)
class EmailValue:
    raw: str
    address: Optional[str]       # lower case, trimmed; None when it is not an address at all
    domain: Optional[str]
    problem: Optional[str]


@lru_cache(maxsize=65536)
def check_email(raw: Optional[str]) -> Optional[EmailValue]:
    """One e-mail value -> its address, domain and problem. None for an empty value (missing, not invalid)."""
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    # Wrapping characters are not part of the address: '<a@b.in>', 'a@b.in.' and 'mailto:a@b.in' are a@b.in.
    address = text.lower().removeprefix("mailto:").strip(" <>\"'()[]").rstrip(".,;:")
    if not _EMAIL.match(address) or ".." in address or address.startswith("."):
        return EmailValue(text, None, None, P_FORMAT)
    local, domain = address.rsplit("@", 1)
    if local in PLACEHOLDER_LOCAL_PARTS or domain in PLACEHOLDER_DOMAINS:
        return EmailValue(text, address, domain, P_PLACEHOLDER)
    if is_typo_domain(domain):
        return EmailValue(text, address, domain, P_TYPO_DOMAIN)
    if local.replace(".", "").replace("-", "").replace("_", "") in SYSTEM_LOCAL_PARTS:
        return EmailValue(text, address, domain, P_SYSTEM_MAILBOX)
    return EmailValue(text, address, domain, None)


# ─── links (website, social, messaging, listing) ─────────────────────────────

MESSAGING_HOSTS = ("wa.me", "wa.link", "whatsapp.com", "t.me")
# Short links and marketplace / map pages: they point at a listing, not at a site the business owns.
EXTRA_LISTING_HOSTS = ("g.page", "share.google", "bit.ly", "tinyurl.com", "amazon.in", "amazon.com", "flipkart.com",
                       "maps.app.goo.gl", "linktr.ee", "bio.link", "beacons.ai")


def looks_like_email(value: str) -> bool:
    """'mailto:a@b.in' or 'a@b.in' (no scheme, '@' before any '/'): an e-mail written in a link field."""
    text = value.strip().lower()
    return text.startswith("mailto:") or ("://" not in text and "@" in text.split("/", 1)[0])


def _host_in(host: str, hosts: Iterable[str]) -> bool:
    return any(host == h or host.endswith("." + h) for h in hosts)


@dataclass(frozen=True)
class LinkValue:
    url: str
    kind: str                    # "social" | "messaging" | "listing" | "website"
    platform: Optional[str]      # facebook, instagram, ... for social / messaging
    host: str


@lru_cache(maxsize=65536)
def check_link(raw: Optional[str]) -> Optional[LinkValue]:
    if raw is None or not str(raw).strip():
        return None
    url = str(raw).strip()
    if looks_like_email(url) or "@" in urlparse(url if "://" in url else f"https://{url}").netloc:
        return None              # an address or a link carrying a user name is no public page
    host = bare_host(url).rstrip(".")
    if not host or "." not in host:
        return None
    if _host_in(host, MESSAGING_HOSTS):
        return LinkValue(url, "messaging", "telegram" if _host_in(host, ("t.me",)) else "whatsapp", host)
    platform = social_platform(url)
    if platform:
        return LinkValue(url, "social", platform, host)
    if is_listing(url) or _host_in(host, EXTRA_LISTING_HOSTS):
        return LinkValue(url, "listing", None, host)
    return LinkValue(url, "website", None, host)


def social_links(value) -> list[str]:
    """Links stored in businesses.social_urls: a {platform: url} object, a list of urls, or one url."""
    if not value:
        return []
    if isinstance(value, dict):
        items = value.values()
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = [value]
    out: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, (list, tuple)):
            out.extend(x.strip() for x in item if isinstance(x, str) and x.strip())
    return out


# ─── names and cities ────────────────────────────────────────────────────────

LEGAL_WORDS = {"pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "the", "and", "m/s", "ms"}
# Case-sensitive: 'Mr', 'Mrs', 'Miss', and 'Ms.' only with its dot. 'MS', 'M/s' and 'Ms ' are 'Messrs', the usual
# Indian prefix of a firm's name ('MS Enterprises', 'M/s Patel Traders').
_HONORIFIC_PERSON = re.compile(r"^(?:Mr\.?|Mrs\.?|Miss|Ms\.)\s+[A-Za-z]")


def name_tokens(name: Optional[str]) -> tuple[str, ...]:
    text = (name or "").casefold().replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    return tuple(t for t in text.split() if t not in LEGAL_WORDS)


def name_key(name: Optional[str]) -> str:
    return " ".join(name_tokens(name))


def names_match(a: Optional[str], b: Optional[str]) -> bool:
    """Same business name: equal after normalising, one name's words all inside the other's, or 60 % word overlap.
    'Mr. Bake' / 'Mr. Bake - The Live Cake Shop' match; 'HDFC Securities - Maroli' / '... - Sisodara' do not."""
    ta, tb = set(name_tokens(a)), set(name_tokens(b))
    if not ta or not tb:
        return False
    if ta == tb or ta <= tb or tb <= ta:
        return True
    return len(ta & tb) / len(ta | tb) >= 0.6


def city_key(city: Optional[str]) -> str:
    """'Adajan ,Surat' and 'SURAT' -> 'surat'; 'Navsari Sub-District' -> 'navsari'. The last comma part is the city."""
    parts = [p.strip() for p in (city or "").split(",") if p.strip()]
    if not parts:
        return ""
    last = re.sub(r"\b(sub-district|sub district|district|taluka|tehsil|city)\b", " ", parts[-1].casefold())
    return " ".join(re.sub(r"[^\w\s]", " ", last).split())


def looks_personal(name: Optional[str], category: Optional[str]) -> bool:
    """A private person rather than a business: 'Mr./Mrs./Ms. <name>' with no business category at all.
    ('Mr. Bake' with category 'bakery' is a business; 'Dr.' names are clinics and stay businesses.)"""
    return bool(_HONORIFIC_PERSON.match((name or "").strip())) and not (category or "").strip()


# ─── do-not-contact file (strict) ────────────────────────────────────────────

_DNC_PHONE_CHARS = re.compile(r"^[0-9+\-() ]+$")
_DNC_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")


@dataclass
class DoNotContact:
    """do-not-contact.txt, the same strict format as the Leads API push (one phone, e-mail or domain per line, a note
    only after '#'). A line that is none of these is counted in `bad_lines` (its number, never its text): the caller
    must stop, because a misread line could let a do-not-contact business through."""
    phones: set = field(default_factory=set)
    emails: set = field(default_factory=set)
    domains: set = field(default_factory=set)
    bad_lines: list = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "DoNotContact":
        d = cls()
        for number, line in enumerate(text.splitlines(), start=1):
            entry = line.split("#", 1)[0].strip().translate(INDIC_DIGITS)
            if not entry:
                continue
            if _DNC_PHONE_CHARS.match(entry):
                value = check_phone(entry)
                if value and value.key:
                    d.phones.add(value.key)
                else:
                    d.bad_lines.append(number)
                continue
            low = entry.lower()
            if "@" in low:
                value = check_email(low)
                if value and value.address:
                    d.emails.add(value.address)
                else:
                    d.bad_lines.append(number)
            elif _DNC_DOMAIN.match(low):
                d.domains.add(low.removeprefix("www."))
            else:
                d.bad_lines.append(number)
        return d

    def blocks_domain(self, host: Optional[str]) -> bool:
        host = (host or "").rstrip(".")
        return bool(host) and any(host == d or host.endswith("." + d) for d in self.domains)

    def mentions(self, raw: Optional[str]) -> bool:
        """Safety net on the raw text of any value, valid or not: it contains a listed e-mail, a listed domain (as a
        whole name, subdomains included) or a listed number's digits. Misspelled or wrapped values ('<a@b.in>',
        'a@b.in.', 'https://b.in./x') must not slip past do-not-contact; matching too much only keeps a row quiet."""
        if not raw:
            return False
        low = str(raw).lower()
        if any(e in low for e in self.emails):
            return True
        if any(re.search(rf"(?:^|[^a-z0-9-]){re.escape(d)}(?:$|[^a-z0-9-])", low) for d in self.domains):
            return True
        digits = re.sub(r"[^0-9]", "", low.translate(INDIC_DIGITS))
        return any(len(k) >= 8 and k in digits for k in self.phones)

    def size(self) -> int:
        return len(self.phones) + len(self.emails) + len(self.domains)


# ─── records, merging and classification ─────────────────────────────────────


@dataclass
class Record:
    """One business row with every contact value its source records list (businesses.* first, then raw_data)."""
    business_id: int
    name: str
    category: str = ""
    city: str = ""
    phones: list = field(default_factory=list)
    emails: list = field(default_factory=list)
    links: list = field(default_factory=list)
    sources: list = field(default_factory=list)          # source slugs (csv_import, overture, ...)
    source_count: int = 0                                 # linked source records
    merged_into: Optional[int] = None                     # businesses.merged_into_id: an earlier merge, kept
    dnc_logged: bool = False          # contact_logs outcome do_not_contact
    contacted: bool = False           # any contact history (send, sequence, log, reply)


@dataclass
class Facts:
    """Lists outside the record: opt-outs / suppression hashes and the verifier's answers."""
    dnc: DoNotContact = field(default_factory=DoNotContact)
    suppressed_emails: set = field(default_factory=set)
    suppressed_domains: set = field(default_factory=set)
    suppressed_hashes: set = field(default_factory=set)     # sha256(email) from the website's suppression mirror
    verification: dict = field(default_factory=dict)        # address -> latest verifier status (lower case)


@dataclass
class UniqueBusiness:
    id: int                                   # the primary record's business id
    members: list                             # business ids, primary first
    merge_reasons: list
    name: str
    category: str
    city: str
    group: Group
    phone_state: str
    email_state: str
    social_state: str
    states: list
    phones: list                              # usable, E.164
    emails: list                              # usable (verified or unverified)
    socials: list                             # "platform=url"
    other_links: list                         # own website / listing links
    unusable_phones: list                     # "value (reason)"
    unusable_emails: list
    problems: list
    sources: list
    source_records: int
    dnc: bool
    contacted: bool
    suppressed: bool


class _Union:
    def __init__(self, ids: Iterable[int], phones: dict):
        self.parent = {i: i for i in ids}
        self.phones = {i: set(phones.get(i, ())) for i in self.parent}     # usable phone keys per cluster root

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            root, child = min(ra, rb), max(ra, rb)   # the lowest id stays the root (stable primary)
            self.parent[child] = root
            self.phones[root] |= self.phones.pop(child)


def _record_keys(rec: Record) -> dict[str, set[str]]:
    keys: dict[str, set[str]] = {"phone": set(), "email": set(), "domain": set()}
    for raw in rec.phones:
        value = check_phone(raw)
        if value and value.key and value.problem is None:
            keys["phone"].add(value.key)
    for raw in rec.emails:
        value = check_email(raw)
        if value and value.address and value.problem is None:
            keys["email"].add(value.address)
            if value.domain not in FREE_MAIL:
                keys["domain"].add(value.domain)
    for raw in rec.links:
        link = check_link(raw)
        if link and link.kind == "website":
            keys["domain"].add(link.host)
    return keys


def merge(records: list[Record]) -> list[tuple[list[Record], list[str]]]:
    """Group records that are the same business. Two records merge when
      - they share a usable phone number, e-mail address or own domain AND their names match (names_match), or
      - their normalised name and city are equal.
    A domain held by 3+ records is a chain / directory host (eligibility rules, CHAIN_MIN_BUSINESSES) and links nothing.
    Returns (members, reasons) per unique business, primary (lowest business id) first."""
    by_id = {r.business_id: r for r in records}
    union = _Union(by_id, {r.business_id: _record_keys(r)["phone"] for r in records})
    reasons: dict[int, set[str]] = defaultdict(set)
    index: dict[tuple[str, str], list[int]] = defaultdict(list)
    for rec in records:
        for kind, values in _record_keys(rec).items():
            for value in values:
                index[(kind, value)].append(rec.business_id)
        key = name_key(rec.name)
        if key and city_key(rec.city):
            index[("name_city", f"{key}|{city_key(rec.city)}")].append(rec.business_id)
    for rec in records:
        if rec.merged_into in by_id:
            union.union(rec.business_id, rec.merged_into)
            reasons[rec.business_id].add("merged_before")
            reasons[rec.merged_into].add("merged_before")
    def same_business(kind: str, a: int, b: int) -> bool:
        if kind != "name_city":
            return names_match(by_id[a].name, by_id[b].name)
        # Same name in the same city, unless the two (already merged) groups both list phone numbers and share none:
        # two 'IndianOil' pumps in Navsari are two dealers, also when a third record without a phone has the same
        # name. Keeping records apart is the safer mistake (one extra call, nothing lost).
        pa, pb = union.phones[union.find(a)], union.phones[union.find(b)]
        return not (pa and pb and not pa & pb)

    # Contact keys first, name + city last (its phone check needs the groups the keys built).
    for (kind, _value), ids in sorted(index.items(), key=lambda item: item[0][0] == "name_city"):
        ids = sorted(set(ids))
        if len(ids) < 2 or (kind == "domain" and len(ids) >= CHAIN_MIN_BUSINESSES):
            continue
        if len(ids) > MAX_PAIRWISE:
            continue             # a value on this many records is a directory's, never one business (and n^2 slow)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if same_business(kind, a, b):
                    union.union(a, b)
                    reasons[a].add(kind)
                    reasons[b].add(kind)
    clusters: dict[int, list[int]] = defaultdict(list)
    for business_id in sorted(by_id):
        clusters[union.find(business_id)].append(business_id)
    out = []
    for root in sorted(clusters):
        ids = clusters[root]
        why = sorted({r for i in ids for r in reasons[i]}) if len(ids) > 1 else []
        out.append(([by_id[i] for i in ids], why))
    return out


def email_hash(address: str) -> str:
    """The shared hash of docs/spec/email-engine-v2-contracts.md: sha256_hex(email.strip().lower())."""
    return hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Shared:
    """Values listed by more than one unique business (after merging)."""
    phones: frozenset = frozenset()            # keys listed by 2+ unique businesses
    emails: frozenset = frozenset()
    set_aside_phones: frozenset = frozenset()  # listed by SET_ASIDE_MIN_UNRELATED+ unrelated names
    set_aside_emails: frozenset = frozenset()


def classify(members: list[Record], merge_reasons: list[str], facts: Facts,
             shared: Shared = Shared()) -> UniqueBusiness:
    """One unique business -> its channel states and its contact group (docs/contact-groups.md)."""
    primary = members[0]
    dnc = any(m.dnc_logged for m in members) or any(
        facts.dnc.mentions(v) for m in members for v in (*m.phones, *m.emails, *m.links))
    contacted = any(m.contacted for m in members)
    problems: list[str] = []

    phones: dict[str, PhoneValue] = {}
    bad_phones: list[str] = []
    for raw in (p for m in members for p in m.phones):
        value = check_phone(raw)
        if value is None:
            continue
        if value.key and value.key in facts.dnc.phones:
            dnc = True
        if value.problem:
            bad_phones.append(f"{value.raw} ({value.problem})")
            problems.append(f"phone {value.problem}")
        elif value.key in shared.set_aside_phones:
            bad_phones.append(f"{value.display} ({P_SHARED_UNRELATED})")
            problems.append(f"phone {P_SHARED_UNRELATED}")
        else:
            phones.setdefault(value.key, value)
            if value.key in shared.phones:
                problems.append(f"phone {NOTE_SHARED}")

    emails: dict[str, str] = {}               # address -> state (available | unverified)
    bad_emails: list[str] = []
    suppressed = False
    for raw in (e for m in members for e in m.emails):
        value = check_email(raw)
        if value is None:
            continue
        if value.address and (value.address in facts.dnc.emails or facts.dnc.blocks_domain(value.domain)):
            dnc = True
        address = value.address
        if address and (address in facts.suppressed_emails or value.domain in facts.suppressed_domains
                        or email_hash(address) in facts.suppressed_hashes):
            suppressed = True
            bad_emails.append(f"(address hidden) ({P_SUPPRESSED})")      # they asked to stop: never written out
            problems.append(f"email {P_SUPPRESSED}")
            continue
        if value.problem:
            bad_emails.append(f"{value.raw} ({value.problem})")
            problems.append(f"email {value.problem}")
            continue
        verdict = facts.verification.get(address)
        if verdict == "invalid":
            bad_emails.append(f"{address} ({P_VERIFIER_INVALID})")
            problems.append(f"email {P_VERIFIER_INVALID}")
            continue
        if address in shared.set_aside_emails:
            bad_emails.append(f"{address} ({P_SHARED_UNRELATED})")
            problems.append(f"email {P_SHARED_UNRELATED}")
            continue
        if address in shared.emails:
            problems.append(f"email {NOTE_SHARED}")
        state = AVAILABLE if verdict == "valid" else UNVERIFIED
        if emails.get(address) != AVAILABLE:
            emails[address] = state

    socials: dict[str, str] = {}
    others: dict[str, str] = {}
    for raw in (u for m in members for u in m.links):
        link = check_link(raw)
        if link is None:
            continue
        if facts.dnc.blocks_domain(link.host) and link.kind == "website":
            dnc = True
        if link.kind in ("social", "messaging"):
            socials.setdefault(link.url.rstrip("/").lower(), f"{link.platform}={link.url}")
        else:
            others.setdefault(link.url.rstrip("/").lower(), link.url)

    def channel_state(usable: bool, unusable: bool, present_state: str = AVAILABLE) -> str:
        if dnc and (usable or unusable):
            return DO_NOT_CONTACT
        if usable:
            return present_state
        return INVALID if unusable else MISSING

    phone_state = channel_state(bool(phones), bool(bad_phones))
    if not emails:
        email_state = channel_state(False, bool(bad_emails))
        if email_state == INVALID and suppressed:
            email_state = SUPPRESSED
    else:
        email_state = channel_state(True, False, AVAILABLE if AVAILABLE in emails.values() else UNVERIFIED)
    social_state = channel_state(bool(socials or others), False)

    if dnc:
        group = Group.NONE
    elif phones and emails:
        group = Group.PHONE_AND_EMAIL
    elif phones:
        group = Group.PHONE_ONLY
    elif emails:
        group = Group.EMAIL_ONLY
    elif socials or others:
        group = Group.SOCIAL_OTHER_ONLY
    else:
        group = Group.NONE

    states = [f"phone:{phone_state}", f"email:{email_state}", f"social:{social_state}"]
    if len(members) > 1:
        states.append(DUPLICATE)
    if contacted:
        states.append(PREVIOUSLY_CONTACTED)
    if suppressed:
        states.append(SUPPRESSED)
    if dnc:
        states.append(DO_NOT_CONTACT)

    # A do-not-contact business keeps its row (nothing is thrown away) but no contact value leaves with it.
    return UniqueBusiness(
        id=primary.business_id,
        members=[m.business_id for m in members],
        merge_reasons=merge_reasons,
        name=primary.name,
        category=next((m.category for m in members if m.category), ""),
        city=next((m.city for m in members if m.city), ""),
        group=group,
        phone_state=phone_state,
        email_state=email_state,
        social_state=social_state,
        states=states,
        phones=[] if dnc else [v.display for v in phones.values()],
        emails=[] if dnc else list(emails),
        socials=[] if dnc else list(socials.values()),
        other_links=[] if dnc else list(others.values()),
        unusable_phones=[] if dnc else list(dict.fromkeys(bad_phones)),
        unusable_emails=[] if dnc else list(dict.fromkeys(bad_emails)),
        problems=sorted(set(problems)),
        sources=sorted({s for m in members for s in m.sources}),
        source_records=sum(m.source_count for m in members),
        dnc=dnc,
        contacted=contacted,
        suppressed=suppressed,
    )


def shared_values(clusters: list[tuple[list[Record], list[str]]]) -> Shared:
    """Phones and e-mails listed by more than one unique business. 2+ owners: usable, with a note. 5+ owners whose names
    do not share a first word: set aside (SET_ASIDE_MIN_UNRELATED). One brand's branches ('HDFC Securities - Maroli',
    '... - Navsari') share a first word and keep the value."""
    phone_owners: dict[str, list[str]] = defaultdict(list)
    email_owners: dict[str, list[str]] = defaultdict(list)
    for members, _ in clusters:
        keys = {"phone": set(), "email": set()}
        for m in members:
            for kind, values in _record_keys(m).items():
                if kind in keys:
                    keys[kind] |= values
        for value in keys["phone"]:
            phone_owners[value].append(members[0].name)
        for value in keys["email"]:
            email_owners[value].append(members[0].name)

    def split(owners: dict[str, list[str]]) -> tuple[frozenset, frozenset]:
        many = {v for v, names in owners.items() if len(names) > 1}
        unrelated = {v for v in many if len(owners[v]) >= SET_ASIDE_MIN_UNRELATED
                     and len({(name_tokens(n) or ("",))[0] for n in owners[v]}) > 1}
        return frozenset(many), frozenset(unrelated)

    phones, set_aside_phones = split(phone_owners)
    emails, set_aside_emails = split(email_owners)
    return Shared(phones, emails, set_aside_phones, set_aside_emails)


def build(records: list[Record], facts: Facts) -> tuple[list[UniqueBusiness], list[Record]]:
    """All records -> (unique businesses, records set aside as personal data). Personal records are neither merged
    nor grouped nor exported; they are only counted."""
    personal = [r for r in records if looks_personal(r.name, r.category)]
    personal_ids = {r.business_id for r in personal}
    clusters = merge([r for r in records if r.business_id not in personal_ids])
    shared = shared_values(clusters)
    return [classify(members, why, facts, shared) for members, why in clusters], personal

