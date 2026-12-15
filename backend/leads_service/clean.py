"""
Cleaning for display: what the sales team sees. Pure functions, no database, no network.

Rules (owner, 12 Dec 2026): proper-case names, valid Indian mobiles in E.164, duplicate phones merged, a category in
plain words, the reasons in plain words. Never guess a missing value: if a value cannot be made valid from what is
written, it is dropped (absent), never repaired with a made-up one.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional
from urllib.parse import parse_qs, urlparse

# --------------------------------------------------------------------------------------------------------------- phones

_NON_DIGIT = re.compile(r"\D+")
_PHONE_SPLIT = re.compile(r"[,;/|\n]+")


def normalise_mobile(raw: Optional[str]) -> Optional[str]:
    """An Indian mobile number as E.164 (+91 and ten digits starting 6-9), or None.

    Accepted spellings: +91 98765 43210, 91-98765-43210, 098765 43210, 9876543210. A landline (STD code), a foreign
    number, a short or long number, a number whose ten digits are all the same digit: None. Nothing is padded or
    completed: a 9-digit number is not a number.
    """
    if not raw:
        return None
    digits = _NON_DIGIT.sub("", str(raw))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    elif len(digits) == 13 and digits.startswith("091"):
        digits = digits[3:]
    if len(digits) != 10 or digits[0] not in "6789" or len(set(digits)) == 1:
        return None
    return "+91" + digits


def split_phones(raw: Optional[str]) -> list[str]:
    """Pieces of a cell that lists several numbers (the export separates them with , ; or /)."""
    if not raw:
        return []
    return [p.strip() for p in _PHONE_SPLIT.split(str(raw)) if p and p.strip()]


def mobiles_from(*cells: Optional[str]) -> list[str]:
    """Every valid mobile in the given cells, in the order met, each once (duplicates merged)."""
    seen: dict[str, None] = {}
    for cell in cells:
        for piece in split_phones(cell):
            number = normalise_mobile(piece)
            if number:
                seen.setdefault(number, None)
    return list(seen)


def whatsapp_number(*cells: Optional[str]) -> Optional[str]:
    """The WhatsApp mobile in a wa.me / api.whatsapp.com link or a plain number. Group and channel links hold no number."""
    for cell in cells:
        if not cell:
            continue
        text = str(cell).strip()
        number: Optional[str] = None
        if "whatsapp" in text.lower() or "wa.me" in text.lower():
            try:
                url = urlparse(text if "//" in text else "https://" + text)
            except ValueError:
                continue
            host = (url.hostname or "").lower()
            if host == "chat.whatsapp.com" or host.endswith(".chat.whatsapp.com"):
                continue
            phone = parse_qs(url.query).get("phone")
            if phone:
                number = normalise_mobile(phone[0])
            if not number and host in ("wa.me", "www.wa.me"):
                number = normalise_mobile(url.path.strip("/").split("/")[0])
        else:
            number = normalise_mobile(text)
        if number:
            return number
    return None


def mask_phone(number: Optional[str]) -> str:
    """Reports show only the last four digits."""
    return ("*" * 6 + number[-4:]) if number and len(number) >= 4 else "(none)"


# --------------------------------------------------------------------------------------------------------------- e-mail

_EMAIL = re.compile(r"^[a-z0-9][a-z0-9._%+\-]{0,63}@[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?)*\.[a-z]{2,24}$")
_EMAIL_SPLIT = re.compile(r"[,;\s|]+")
# File names and template placeholders that a web page can contain; never a mailbox.
_EMAIL_JUNK_TLD = {"png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "ico", "woff", "woff2"}
_EMAIL_JUNK_DOMAINS = {"example.com", "example.org", "domain.com", "yourdomain.com", "email.com", "sentry.io", "wixpress.com"}


def valid_email(raw: str) -> Optional[str]:
    text = raw.strip().strip("<>.,;:'\"").lower()
    if not text or len(text) > 254 or not _EMAIL.match(text) or ".." in text:
        return None
    domain = text.rsplit("@", 1)[1]
    if domain in _EMAIL_JUNK_DOMAINS or domain.rsplit(".", 1)[1] in _EMAIL_JUNK_TLD:
        return None
    return text


def emails_from(*cells: Optional[str]) -> list[str]:
    """Valid addresses of the given cells, lower case, each once, in the order met."""
    seen: dict[str, None] = {}
    for cell in cells:
        if not cell:
            continue
        for piece in _EMAIL_SPLIT.split(str(cell)):
            email = valid_email(piece) if piece else None
            if email:
                seen.setdefault(email, None)
    return list(seen)


# --------------------------------------------------------------------------------------------------------------- names

# Words that stay small inside a name ("Bank of Baroda", "Cure & Care", "Hari Om ke Sweets").
_SMALL_WORDS = {"a", "an", "and", "at", "by", "da", "de", "for", "in", "ka", "ke", "ki", "n", "of", "on", "or", "the",
                "to", "van", "von", "&", "-", "+"}
# Initialisms that read wrongly as words when a shouting name (all capitals) is converted; each is meant in capitals.
_KEEP_UPPER = {"CBSE", "ICSE", "IGCSE", "ITI", "NIIT", "AIIMS", "LLP", "OPC", "ISO", "NGO", "ENT", "BAMS", "BHMS", "MBBS",
               "ATM", "GST", "CCTV", "LED", "AC", "TV", "PG", "ICU", "IAS", "IPS", "IIT", "NEET", "JEE", "SSC", "UPSC",
               "DJ", "IT", "HR", "SBI", "LIC", "OYO", "KFC", "NH", "MG", "SH", "CA", "CS", "DR", "MR", "MRS", "MS", "PVT", "LTD"}
_VOWELS = set("AEIOUYaeiouy")
_SPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _is_upper_word(word: str) -> bool:
    letters = [c for c in word if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters)


def _is_lower_word(word: str) -> bool:
    letters = [c for c in word if c.isalpha()]
    return bool(letters) and all(c.islower() for c in letters)


def _cap_piece(piece: str) -> str:
    """Capitalise the first letter of one hyphen/apostrophe-free piece, the rest lower."""
    for i, c in enumerate(piece):
        if c.isalpha():
            return piece[:i] + c.upper() + piece[i + 1:].lower()
    return piece


def _title_token(token: str) -> str:
    # Hyphens split a token into pieces ("multi-tech" -> "Multi-Tech"); an apostrophe does not ("domino's" -> "Domino's").
    return "-".join(_cap_piece(p) for p in token.split("-"))


def proper_case_name(raw: Optional[str]) -> Optional[str]:
    """A business name in proper case, or None when nothing is left.

    - Control characters removed, runs of spaces collapsed.
    - A name written entirely in capitals ("SHREE GANESH STORE") or entirely in lower case ("pavan_realestate") is
      converted word by word; initialisms in `_KEEP_UPPER`, words of three letters or fewer without a lower-case
      letter, words without a vowel and words with digits stay in capitals ("SBI", "HDFC", "A1", "3D").
    - A mixed-case name keeps every word that has a capital inside it ("McDonald's", "iPhone", "PrimeRose") and every
      all-capital word (it may be an initialism); an all-lower-case word of the name gets a capital first letter,
      except the small words ("of", "and", "&", "ka", "ke").
    - A username-style name ("pavan_realestate", no spaces) has its underscores read as spaces.
    Nothing is added or translated.
    """
    if raw is None:
        return None
    text = _SPACE.sub(" ", _CONTROL.sub("", str(raw))).strip()
    if not text:
        return None
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return text
    if " " not in text and "_" in text:
        text = text.replace("_", " ")
    shouting = all(c.isupper() for c in letters)
    whispering = all(c.islower() for c in letters)
    out: list[str] = []
    for index, token in enumerate(text.split(" ")):
        core = token.strip(".,;:()[]\"'")
        bare = core.replace("-", "").replace("'", "").replace(".", "")
        if not bare:
            out.append(token)
            continue
        if any(ch.isdigit() for ch in bare):
            out.append(token.upper() if shouting else token)
            continue
        if bare.upper() in _KEEP_UPPER and (shouting or _is_upper_word(bare)):
            out.append(token.upper())
            continue
        if shouting:
            if len(bare) <= 3 or not (set(bare) & _VOWELS):
                out.append(token)                                  # SBI, HDFC, MRS, A.H.M
            else:
                out.append(_title_token(token))
            continue
        if _is_upper_word(bare):
            out.append(token)                                      # an initialism inside a normal name
            continue
        if _is_lower_word(bare) or whispering:
            small = bare.lower() in _SMALL_WORDS and index > 0
            out.append(token if small else _title_token(token))
            continue
        out.append(token)                                          # mixed case inside the word: written on purpose
    return " ".join(out)


# --------------------------------------------------------------------------------------------------------------- category

# Overture category ids that read badly as a plain sentence. Everything else: underscores to spaces, first letter up.
_CATEGORY_WORDS = {
    "doctors_office": "Doctor's clinic", "attorney_or_law_firm": "Lawyer / law firm", "atms": "ATM",
    "it_service_and_computer_repair": "IT services and computer repair", "it_service": "IT services",
    "beauty_salon": "Beauty salon", "hair_salon": "Hair salon", "real_estate_agent": "Real estate agent",
    "real_estate_agency": "Real estate agency", "auto_dealer": "Car dealer", "car_dealer": "Car dealer",
    "motorcycle_dealer": "Motorcycle dealer", "specialty_school": "Specialty school", "test_preparation": "Exam coaching",
    "education": "Education", "tutoring_service": "Tutoring", "private_investigation": "Private investigation",
    "dentist": "Dentist", "dental_clinic": "Dental clinic", "gym": "Gym", "spas": "Spa", "spa": "Spa",
}
_CATEGORY_CLEAN = re.compile(r"[^a-z0-9_ ]+")


def plain_category(raw: Optional[str]) -> Optional[str]:
    """`dental_clinic` -> "Dental clinic". None when the category is empty (never "Other")."""
    if not raw:
        return None
    key = _CATEGORY_CLEAN.sub("", str(raw).strip().lower())
    if not key:
        return None
    if key in _CATEGORY_WORDS:
        return _CATEGORY_WORDS[key]
    words = key.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


# --------------------------------------------------------------------------------------------------------------- reasons

# Signals of docs/DASHBOARD.md "Hot leads" in plain words. Each says only what the data shows; "does not open" means
# the crawler could not load it on the day it looked (checkedAt), not that it is gone for good.
SIGNAL_TEXT = {
    "parked_page": "Its website address shows only a parked or for-sale page",
    "domain_not_resolving": "The website address on its map listing does not open",
    "site_down": "Its website did not load when we checked",
    "free_builder": "Only a free builder page, not its own website",
    "site_redirects_to_social": "Its website link goes to a social media page",
    "social_only": "A social media page is listed as its website",
    "site_redirects_to_listing": "Its website link goes to a directory page",
    "listing_only": "A directory page is listed as its website",
    "whatsapp_only": "Sells on WhatsApp, no website",
    "no_website": "No website listed on the map",
}
NEEDS_TEXT = {k: v for k, v in SIGNAL_TEXT.items()}
_REASON_PHRASES = {
    "email": "Has an email address",
    "whatsapp": "Has WhatsApp",
    "top category for a website": "Type of business where a website pays back most",
    "good category for a website": "Type of business where a website pays back",
}
_CONF = re.compile(r"^map confidence (\d{1,3})%$")
# The two internal phrases that the signal sentence replaces.
_SIGNAL_PHRASES = {
    "domain bought, parked page", "own domain lapsed (no DNS)", "own website does not load", "free builder subdomain",
    "website goes to a social page", "a social page typed in as website", "website goes to a directory",
    "a directory page typed in as website", "sells on WhatsApp, no website", "no website",
}


def plain_reasons(signal: Optional[str], hot_reasons: Optional[str]) -> list[str]:
    """The reasons a lead is hot, one plain sentence each, signal first. Unknown phrases are kept as written, never dropped
    silently and never invented."""
    out: list[str] = []
    if signal in SIGNAL_TEXT:
        out.append(SIGNAL_TEXT[signal])
    text = (hot_reasons or "").replace("domain bought, parked page", "")   # one phrase that contains a comma
    for phrase in (p.strip() for p in text.split(",")):
        if not phrase or phrase in _SIGNAL_PHRASES:
            continue
        m = _CONF.match(phrase)
        if m:
            out.append(f"The map is {m.group(1)}% sure this business exists as listed")
        elif phrase in _REASON_PHRASES:
            out.append(_REASON_PHRASES[phrase])
        else:
            out.append(phrase[:1].upper() + phrase[1:])
    return out


def needs_reason_text(code: Optional[str]) -> Optional[str]:
    return NEEDS_TEXT.get(code or "")


# --------------------------------------------------------------------------------------------------------------- misc

def clean_text(value: Optional[str], limit: int = 300) -> Optional[str]:
    if value is None:
        return None
    text = _SPACE.sub(" ", _CONTROL.sub("", str(value))).strip()
    return text[:limit] or None


def first_nonempty(*values: Optional[str]) -> Optional[str]:
    for v in values:
        if v and str(v).strip():
            return str(v).strip()
    return None


_URL_BAD = re.compile(r"[\s\"'<>]")   # the website's link check refuses these


def clean_url(value: Optional[str], limit: int = 500) -> Optional[str]:
    """http(s) links only; everything else (javascript:, data:, a bare word) is dropped."""
    text = clean_text(value, limit + 1)
    if not text or len(text) > limit or _URL_BAD.search(text):
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return text


def unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))
