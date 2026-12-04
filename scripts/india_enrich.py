"""
India lead enrichment: visit the own website of every India mobile-number lead once and add what its pages show.

Input   <india>/READY.txt lists the India lead CSV files, one path per line (written by the India mobile export;
        columns name, category, address, city, state, pincode, lat, lon, phone, website, socials, source).
        Relative paths are read from the READY.txt folder; a folder or a *.csv glob is expanded; .csv.gz and .zip
        (of CSVs) are read too. --input FILE ... reads files directly instead (samples, tests).
Visit   `site_visit.visit_site`, the crawler of the email finder (robots.txt, then the homepage and /contact,
        /contact-us, /contactus, /about until a page shows an email; 2 MB per page, 5 redirects, SSRF guard on
        every hop) with a 10 s limit per GET. One site at a time per registrable domain (1 s apart), --parallel
        (32) domains at once; Navsari + Surat first, then the rest of Gujarat, then India. At most
        --max-per-domain (20) sites of one domain: chain store-locator pages are not SiteBlitz leads.
        --min-free-mb (500) stops cleanly when free RAM runs low, --max-minutes on time.
Resume  <out>/visits.jsonl is the checkpoint (one line per visited website). Running the same command again
        skips every website already in it, then rewrites the CSV parts and the summary.
Found   only what a fetched page of the business's own site shows, each with that page's URL (evidence CSV):
          emails     ContactDiscoveryEngine._extract_from_html (mailto, visible text, Cloudflare-decoded)
          phones     tel: links, JSON-LD "telephone", and visible-text numbers that `phonenumbers` accepts as
                     valid AND that are written with +91 / 0 or follow a phone word (call, mob, tel, ...)
          whatsapp   wa.me / api.whatsapp.com / web.whatsapp.com / whatsapp:// links that carry a full number
          socials    Facebook / Instagram / LinkedIn / YouTube / X profile links and JSON-LD sameAs; share,
                     intent, post, video and template-default links are not profiles
          site       status, HTTPS, viewport tag (the mobile-friendly hint), CMS / site builder, <meta generator>,
                     newest copyright year, newest dateModified / modified_time date
        A contact found on a page of another host (a contact page that redirected away) is dropped, as in the
        email finder. Nothing is guessed: no address or number is ever built from a name or domain (CLAUDE.md).
Labels  needs_website=yes is the SiteBlitz sales lead: the row lists no own website (no_website, social_only,
        listing_only) or the visit showed it has none (site_redirects_to_social, site_redirects_to_listing,
        domain_not_resolving after one retry, parked_page).
        site_status: live | redirect (homepage lands on another domain) | dead (see site_note) | parked |
        protected (bot wall / 401 / 403 / 429: the site exists) | robots_blocked | redirects_to_social |
        redirects_to_listing | blocked_private_address | error | pending (not visited yet) | domain_cap.
Output  <out>/needs_website/part-NNNN.csv  rows with needs_website=yes
        <out>/with_website/part-NNNN.csv   the other rows, with what the visit found
        <out>/evidence/part-NNNN.csv       one line per email / phone / WhatsApp / social, with its source page
        <out>/summary.json                 counts; <out>/runs.jsonl one line per run (sites, rows, rows/hour)
The output holds business contact data, so it stays outside the repository.

Usage:  python scripts/india_enrich.py [--max-minutes 110] [--parallel 32] [--out DIR]   (READY.txt input)
        python scripts/india_enrich.py --input sample.csv --out E:/SiteBlitz-World-Business-Data/_work/x
        python scripts/india_enrich.py --write-only        (CSV parts + summary from the checkpoint, no visits)
"""

import argparse
import asyncio
import csv
import gzip
import html as htmllib
import io
import json
import re
import sqlite3
import sys
import time
import traceback
import zipfile
from collections import Counter, defaultdict, deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
import phonenumbers
import tldextract
from phonenumbers import Leniency, PhoneNumberFormat, PhoneNumberType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app.engines.discovery.overture import social_platform  # noqa: E402
from backend.app.engines.enrichment import site_visit  # noqa: E402
from backend.app.engines.enrichment.discovery import NOT_PARSED, ContactDiscoveryEngine, text_window  # noqa: E402
from backend.app.engines.enrichment.site_visit import visit_site  # noqa: E402
from backend.app.engines.intelligence.checks import is_listing  # noqa: E402
from scripts.email_finder import FREE_MAIL, host_of, normal_url  # noqa: E402
from scripts.pool_e1 import _memory_low, free_ram_mb  # noqa: E402

INDIA = Path("E:/SiteBlitz-World-Business-Data/india")
DEFAULT_READY = INDIA / "READY.txt"
DEFAULT_OUT = INDIA / "enriched"
TIMEOUT_SECONDS = 10.0
# 48 domains at once (was 32, 2026-12-04): at 32 the event loop used ~56% of one core and the workers mostly waited
# on dead-DNS lookups (27% of sites) and 10 s timeouts. 48 keeps the loop below one core. Politeness is unchanged:
# each domain is still visited one site at a time with DOMAIN_DELAY_SECONDS between sites, same robots.txt and UA.
PARALLEL = 48
MAX_PER_DOMAIN = 20
DOMAIN_DELAY_SECONDS = 1.0
RAMP_SECONDS = 0.25          # worker N starts N x 0.25 s after the first
RETRY_DELAY_SECONDS = 2.0
PART_ROWS = 100_000          # rows per CSV part (Excel opens 1,048,576; smaller parts open faster)
PROGRESS_EVERY = 50          # sites
# site_visit's notes (kept in step with its wording)
NO_DNS_NOTE = "Domain has no DNS record"
UNREACHABLE_TIMEOUT_NOTE = "Site unreachable (timeout)"   # robots.txt, the first request to the site, timed out
PARKED_NOTE = "Parked / coming-soon page"

ADDED_FIELDS = ["source_file", "needs_website", "needs_website_reason", "website_checked", "site_status",
                "site_note", "site_http_status", "site_final_url", "site_https", "site_mobile_friendly_hint",
                "site_tech", "site_generator", "site_copyright_year", "site_modified_hint", "found_emails",
                "found_phones", "found_extra_phones", "found_whatsapp", "found_facebook", "found_instagram",
                "found_linkedin", "found_youtube", "found_twitter", "evidence_count", "site_visited_at"]
EVIDENCE_FIELDS = ["website_checked", "kind", "value", "source_url", "method", "detail", "excerpt"]
SOCIAL_KINDS = ("facebook", "instagram", "linkedin", "youtube", "twitter")

# Directory / map pages are not an own website: checks.is_listing plus the world extract's LISTING pattern
# (scripts/world_extract.py) and two Indian B2B directories.
EXTRA_LISTING = re.compile(r"(^|\.)(google\.[a-z.]+|yelp\.[a-z.]+|booking\.com|foursquare\.com|tripadvisor\.[a-z.]+"
                           r"|tradeindia\.com|exportersindia\.com|magicpin\.in)$")
# Site-builder hosts where every subdomain is a different business. Politeness is per business there, otherwise
# thousands of sites would queue behind one worker. (blogspot.com, wixsite.com, ... are already PSL private
# suffixes, so tldextract keeps their subdomain.)
SHARED_HOSTING = {"godaddysites.com", "mystrikingly.com", "webflow.io", "square.site", "ueniweb.com", "site123.me",
                  "yolasite.com", "webnode.page", "zohosites.in", "zohosites.com", "mydukaan.io", "jimdosite.com",
                  "weebly.com", "wordpress.com", "netlify.app", "vercel.app", "github.io", "myshopify.com",
                  "000webhostapp.com", "business.site", "wixsite.com", "blogspot.com", "carrd.co", "web.app"}
_TLD = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)

# ---------------------------------------------------------------- phones
PHONE_WORDS = ("phone", "ph.", "ph:", "ph ", "tel", "call", "mob", "mobile", "cell", "contact", "whatsapp",
               "helpline", "landline", "reach us", "enquiry", "inquiry", "appointment", "m:",
               "p:", "t:", "☎", "📞", "📱", "✆", "फोन", "मोबाइल", "संपर्क", "ફોન", "મોબાઇલ", "સંપર્ક")
PHONE_TYPES = {PhoneNumberType.MOBILE: "mobile", PhoneNumberType.FIXED_LINE: "landline",
               PhoneNumberType.FIXED_LINE_OR_MOBILE: "mobile_or_landline", PhoneNumberType.TOLL_FREE: "toll_free"}
TEXT_SCAN_CHARS = 300_000    # visible text read for numbers: the head and the tail (footer) of a very long page
PHONES_PER_PAGE = 10         # a page listing more numbers is a directory, not one business's contact block
MAX_WORD_GAP = 20            # characters allowed between a phone word and the number ("Call us today at ...")

# ---------------------------------------------------------------- WhatsApp (idea: Aaziko phone.js)
WA_NUMBER = re.compile(r"(?<![a-z0-9-])(?:wa\.me/(?:c/)?|(?:api|web)\.whatsapp\.com/send/?\?(?:[^#\s]*&)?phone="
                       r"|whatsapp://send/?\?(?:[^#\s]*&)?phone=)\+?([\d\s-]{6,20})", re.I)
WA_MESSAGE = re.compile(r"^https?://wa\.me/message/([A-Za-z0-9]+)", re.I)

# ---------------------------------------------------------------- socials (stop lists: idea from Aaziko finder.py)
FACEBOOK_HOST = re.compile(r"^(?:[a-z]{2}-[a-z]{2}\.|www\.|m\.|web\.|mbasic\.|business\.)?(?:facebook|fb)\.com$")
FACEBOOK_STOP = {"sharer", "sharer.php", "share", "share.php", "dialog", "plugins", "tr", "l.php", "login",
                 "login.php", "hashtag", "watch", "events", "groups", "photo.php", "photo", "photos", "story.php",
                 "permalink.php", "posts", "reel", "reels", "help", "policies", "privacy", "legal", "home.php",
                 "ads", "business", "gaming", "marketplace", "media", "video.php", "videos", "v", "notes", "search",
                 "recover", "r.php", "pg", "watchparty", "fundraisers", "stories", "messages"}
INSTAGRAM_HOST = re.compile(r"^(?:www\.|m\.)?instagram\.com$")
INSTAGRAM_STOP = {"p", "reel", "reels", "tv", "explore", "stories", "accounts", "about", "developer", "legal",
                  "direct", "web", "share", "s"}
LINKEDIN_HOST = re.compile(r"^(?:[a-z]{2,3}\.|www\.)?linkedin\.com$")
LINKEDIN_KINDS = {"company", "in", "school", "showcase"}
YOUTUBE_HOST = re.compile(r"^(?:www\.|m\.)?youtube\.com$")
TWITTER_HOST = re.compile(r"^(?:www\.|mobile\.)?(?:twitter|x)\.com$")
TWITTER_STOP = {"intent", "share", "home", "hashtag", "search", "i", "login", "signup", "explore", "settings",
                "privacy", "tos", "about", "account", "notifications", "messages"}
# Theme / builder default accounts left in templates: not the business's profile.
TEMPLATE_HANDLES = {"wix", "wixcom", "wordpress", "wordpressdotcom", "envato", "themeforest", "elementor",
                    "godaddy", "shopify", "squarespace", "webflow", "facebook", "instagram", "twitter", "x",
                    "youtube", "linkedin", "google", "zoho", "hostinger", "bluehost", "templatemonster", "colorlib",
                    "themeisle", "yourpage", "username", "yourusername", "your-page", "yourcompany", "yourhandle",
                    "yourname", "pages", "profile", "home", "meta", "metaforbusiness", "strikingly", "weebly",
                    "jimdo", "creativemarket", "themefisher", "templatemo", "w3layouts", "freepik", "dukaan",
                    "mydukaan", "site123", "zyro", "ueni", "example", "company", "channel", "user", "#"}
SOCIALS_PER_PLATFORM = 5

# ---------------------------------------------------------------- site hints
# (name, markers in the lower-cased raw page) - CMS idea from Aaziko content_parser._platform
TECH_MARKERS = (
    ("wordpress", ("/wp-content/", "/wp-includes/", 'content="wordpress')),
    ("woocommerce", ("woocommerce",)),
    ("elementor", ("elementor-",)),
    ("wix", ("static.wixstatic.com", "wix.com website builder", "_wixcssimports", ".wixsite.com")),
    ("shopify", ("cdn.shopify.com", "shopify.theme")),
    ("squarespace", ("static1.squarespace.com", "squarespace-cdn.com")),
    ("webflow", ("data-wf-page", "webflow.js", "assets.website-files.com")),
    ("godaddy_builder", ("img1.wsimg.com", "go daddy website builder", "godaddy website builder")),
    ("blogger", ("www.blogger.com/static", 'content="blogger"', "content='blogger'")),
    ("joomla", ('content="joomla', "/media/jui/", "/components/com_")),
    ("drupal", ("drupal.settings", "/sites/default/files", 'content="drupal')),
    ("magento", ("mage/cookies", "/static/version", "magento")),
    ("weebly", ("editmysite.com", "weebly.com")),
    ("zoho_sites", ("zohositescontent", "sites.zoho", "zohosites")),
    ("jimdo", ("jimdo",)),
    ("strikingly", ("strikingly",)),
    ("hostinger_builder", ("zyrosite", "zyro.com")),
    ("site123", ("site123",)),
    ("dukaan", ("mydukaan", "dukaan.app")),
    ("nextjs", ("/_next/static", "__next_data__")),
    ("nuxt", ("/_nuxt/", "__nuxt")),
    ("angular", ("ng-version=",)),
    ("gatsby", ("___gatsby",)),
)
LD_JSON = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script\s*>", re.I | re.S)
META_TAG = re.compile(r"<meta\b[^>]*>", re.I)
ATTR = re.compile(r"""([a-zA-Z:._-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
HREF = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>"']+))""", re.I)
HIDDEN_BLOCKS = re.compile(r"<(head|noscript|template|svg|iframe|textarea|object|select)\b.*?</\1\s*>",
                           re.I | re.S)
TAG = re.compile(r"<[^>]+>")
COPYRIGHT = re.compile(r"(?:©|\(c\)|copyright)[^0-9]{0,30}?((?:19|20)\d{2})(?:\s*[-–—]\s*((?:19|20)\d{2}))?",
                       re.I)
ISO_DATE = re.compile(r"((?:19|20)\d{2})-(\d{2})-(\d{2})")
MODIFIED_META = {"article:modified_time", "og:updated_time", "last-modified", "dcterms.modified", "revised",
                 "date.modified"}
SCAN_CHARS = 1_500_000       # raw page characters read for hints (the fetch already stops at 2 MB)


def utc_now() -> str:
    # UTC with the offset written out (CLAUDE.md: SQLite drops offsets, so times are stored in UTC)
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# =============================================================== input rows

@dataclass
class Columns:
    website: list = field(default_factory=list)
    phone: list = field(default_factory=list)
    city: Optional[str] = None
    state: Optional[str] = None

    @classmethod
    def of(cls, fieldnames: list) -> "Columns":
        lower = {(name or "").strip().lower(): name for name in fieldnames or []}

        def pick(*names):
            return [lower[n] for n in names if n in lower]

        return cls(website=pick("website", "websites", "url", "web", "site"),
                   phone=pick("phone", "phones", "mobile", "other_mobiles", "landlines", "phone_e164", "mobile_e164",
                              "phone_number"),
                   city=(pick("city", "town", "locality") or [None])[0],
                   state=(pick("state", "region") or [None])[0])


def ready_files(ready: Path) -> list[Path]:
    """The CSV files READY.txt lists (one per line; '#' comments; a folder or a glob is expanded)."""
    files: list[Path] = []
    for raw in ready.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip().strip('"')
        if not line or line.startswith("#"):
            continue
        candidates = [line] + [line.split(sep)[0].strip().strip('"') for sep in ("\t", ",", "|") if sep in line]
        for text in candidates:
            path = Path(text)
            if not path.is_absolute():
                path = ready.parent / path
            if any(ch in path.name for ch in "*?"):
                matches = sorted(path.parent.glob(path.name))
                if matches:
                    files += matches
                    break
            elif path.is_dir():
                files += sorted(p for p in path.iterdir() if p.name.lower().endswith((".csv", ".csv.gz", ".zip")))
                break
            elif path.is_file():
                files.append(path)
                break
        else:
            raise SystemExit(f"READY.txt lists a file that does not exist: {line}")
    return files


@contextmanager
def _text(path: Path):
    if path.name.lower().endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
            yield handle
    else:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            yield handle


def iter_rows(files: list[Path]) -> Iterator[tuple[str, dict, Columns]]:
    """(source label, row, column map) for every row of every file, streamed (never all in memory)."""
    for path in files:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                for member in sorted(n for n in archive.namelist() if n.lower().endswith(".csv")):
                    with archive.open(member) as raw:
                        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
                        cols = Columns.of(reader.fieldnames)
                        for row in reader:
                            yield f"{path.name}/{member}", row, cols
        else:
            with _text(path) as handle:
                reader = csv.DictReader(handle)
                cols = Columns.of(reader.fieldnames)
                for row in reader:
                    yield path.name, row, cols


def header_of(files: list[Path]) -> list[str]:
    """Every input column, in first-seen order (the files may differ a little)."""
    names: list[str] = []
    for path in files:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                for member in sorted(n for n in archive.namelist() if n.lower().endswith(".csv")):
                    with archive.open(member) as raw:
                        first = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="").readline()
                        names += [n for n in next(csv.reader([first]), []) if n not in names]
        else:
            with _text(path) as handle:
                names += [n for n in next(csv.reader(handle), []) if n not in names]
    return [n for n in names if n is not None]


def url_tokens(value: str) -> list[str]:
    """Web addresses in a field that may hold one URL, a list ("a; b", JSON-like ["a","b"]) or nothing."""
    return [t for t in re.findall(r"[^\s;,|\[\]\"'<>]+", value or "")
            if "." in t and re.search(r"[a-z]", t, re.I)]


def listing_host(url: str) -> bool:
    return is_listing(url) or bool(EXTRA_LISTING.search(host_of(url)))


def pick_website(values: list[str]) -> tuple[Optional[str], str]:
    """(own website URL, "") or (None, needs_website_reason)."""
    kinds = set()
    for value in values:
        for token in url_tokens(value):
            url = normal_url(token.strip().rstrip("/.").strip())
            host = host_of(url)
            if not host or "." not in host:
                continue
            if social_platform(url):
                kinds.add("social_only")
            elif listing_host(url):
                kinds.add("listing_only")
            else:
                return url, ""
    for reason in ("social_only", "listing_only"):
        if reason in kinds:
            return None, reason
    return None, "no_website"


def row_website(row: dict, cols: Columns) -> tuple[Optional[str], str]:
    return pick_website([row.get(c) or "" for c in cols.website])


def row_priority(row: dict, cols: Columns) -> int:
    city = (row.get(cols.city) or "").lower() if cols.city else ""
    state = (row.get(cols.state) or "").strip().lower() if cols.state else ""
    if "navsari" in city or "surat" in city:
        return 0   # founder area first (CLAUDE.md)
    if "gujarat" in state or state in ("gj", "in-gj"):
        return 1
    return 2


def domain_key(url: str) -> str:
    """Registrable domain (politeness unit); the full host on shared site-builder hosting and for IPs."""
    host = host_of(url)
    parts = _TLD(host)
    registered = getattr(parts, "top_domain_under_public_suffix", None)
    if registered is None:   # tldextract < 5.3
        registered = parts.registered_domain
    if not registered or registered in SHARED_HOSTING:
        return host
    return registered


@dataclass
class Plan:
    domains: dict                 # domain -> distinct URLs in input order
    priority: dict                # domain -> 0 (Navsari / Surat) | 1 (Gujarat) | 2
    rows_per_url: Counter
    rows: int = 0
    rows_needing_website: int = 0

    def capped(self, max_per_domain: int) -> set:
        return {u for urls in self.domains.values() for u in urls[max_per_domain:]}

    def todo(self, done: set, max_per_domain: int) -> list[tuple[str, list[str]]]:
        order = sorted(self.domains, key=lambda d: self.priority[d])   # stable: input order inside a group
        todo = []
        for domain in order:
            urls = [u for u in self.domains[domain][:max_per_domain] if u not in done]
            if urls:
                todo.append((domain, urls))
        return todo


def make_plan(files: list[Path]) -> Plan:
    plan = Plan(domains=defaultdict(list), priority={}, rows_per_url=Counter())
    seen: set = set()
    for _, row, cols in iter_rows(files):
        plan.rows += 1
        url, _ = row_website(row, cols)
        if not url:
            plan.rows_needing_website += 1
            continue
        plan.rows_per_url[url] += 1
        domain = domain_key(url)
        plan.priority[domain] = min(plan.priority.get(domain, 9), row_priority(row, cols))
        if url not in seen:
            seen.add(url)
            plan.domains[domain].append(url)
    return plan


# =============================================================== page signals

def placeholder_number(national: str) -> bool:
    """9999999999, 9898989898, 9876543210, 1234567890: demo numbers in templates, not a business's number."""
    return (len(set(national)) <= 2 or national in "012345678901234567890"
            or national in "98765432109876543210")


def phone_e164(raw: str, region: Optional[str] = "IN") -> Optional[tuple[str, str]]:
    """(+E.164, mobile | landline | ...) when `phonenumbers` accepts the number as valid, else None."""
    text = (raw or "").strip()
    if text.startswith("00"):
        text = "+" + text[2:]
    try:
        number = phonenumbers.parse(text, region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number) or placeholder_number(str(number.national_number)):
        return None
    kind = PHONE_TYPES.get(phonenumbers.number_type(number), "other")
    return phonenumbers.format_number(number, PhoneNumberFormat.E164), kind


def input_phones(row: dict, cols: Columns) -> set:
    found = set()
    for column in cols.phone:
        value = row.get(column) or ""
        for part in re.split(r"\s*(?:[/,;|]|\bor\b|\n)\s*", value):
            parsed = phone_e164(part)
            if parsed:
                found.add(parsed[0])
    return found


def social_profile(url: str) -> Optional[tuple[str, str]]:
    """(platform, normalised profile URL) for a profile link; None for share / post / video / template links."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url.lstrip('/')}")
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    segments = [unquote(s) for s in parsed.path.split("/") if s]
    first = segments[0].lower() if segments else ""
    if FACEBOOK_HOST.match(host):
        if first == "profile.php":
            ids = parse_qs(parsed.query).get("id")
            return ("facebook", f"https://www.facebook.com/profile.php?id={ids[0]}") if ids and ids[0].isdigit() \
                else None
        if first == "pages" and len(segments) >= 2:
            return "facebook", "https://www.facebook.com/" + "/".join(segments[:3])
        if first == "people" and len(segments) >= 3:
            return "facebook", "https://www.facebook.com/" + "/".join(segments[:3])
        if not first or first in FACEBOOK_STOP or first in TEMPLATE_HANDLES \
                or not re.fullmatch(r"[A-Za-z0-9.\-_]{2,80}", segments[0]):
            return None
        return "facebook", f"https://www.facebook.com/{segments[0]}"
    if INSTAGRAM_HOST.match(host):
        if not first or first in INSTAGRAM_STOP or first in TEMPLATE_HANDLES \
                or not re.fullmatch(r"[A-Za-z0-9._]{1,30}", segments[0]):
            return None
        return "instagram", f"https://www.instagram.com/{segments[0]}"
    if LINKEDIN_HOST.match(host):
        if first not in LINKEDIN_KINDS or len(segments) < 2 or segments[1].lower() in TEMPLATE_HANDLES:
            return None
        return "linkedin", f"https://www.linkedin.com/{first}/{segments[1]}"
    if YOUTUBE_HOST.match(host):
        if first.startswith("@") and len(first) > 1 and first[1:] not in TEMPLATE_HANDLES:
            return "youtube", f"https://www.youtube.com/{segments[0]}"
        if first in ("channel", "c", "user") and len(segments) >= 2 and segments[1].lower() not in TEMPLATE_HANDLES:
            return "youtube", f"https://www.youtube.com/{first}/{segments[1]}"
        return None
    if TWITTER_HOST.match(host):
        if not first or first in TWITTER_STOP or first in TEMPLATE_HANDLES \
                or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", segments[0]):
            return None
        return "twitter", f"https://x.com/{segments[0]}"
    return None


def latest_date(current: Optional[str], value: str) -> Optional[str]:
    match = ISO_DATE.search(value or "")
    if not match:
        return current
    year = int(match.group(1))
    if not (1995 <= year <= datetime.now(timezone.utc).year + 1):
        return current
    found = match.group(0)
    return found if current is None or found > current else current


def _walk_json(node, depth: int = 0) -> Iterator[dict]:
    if depth > 6:
        return
    if isinstance(node, dict):
        yield node
        for value in node.values():
            if isinstance(value, (dict, list)):
                yield from _walk_json(value, depth + 1)
    elif isinstance(node, list):
        for item in node[:50]:
            yield from _walk_json(item, depth + 1)


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


class PageSignals:
    """Phones, WhatsApp links, social profiles and site hints read from the pages of one visit.

    `read()` runs inside the extract callback of `visit_site`, so it sees exactly the pages the visit fetched
    (robots.txt allowed, own site) and keeps nothing of the page body after it returns.
    """

    def __init__(self):
        self.phones: dict = {}       # E.164 -> evidence
        self.whatsapp: dict = {}     # E.164 or wa.me/message link -> evidence
        self.socials: dict = {}      # profile URL -> evidence
        self.tech: set = set()
        self.generator: Optional[str] = None
        self.copyright_year: Optional[int] = None
        self.modified: Optional[str] = None

    def _add(self, store: dict, value: str, source_url: str, method: str, detail: str = "",
             excerpt: Optional[str] = None) -> None:
        store.setdefault(value, {"value": value, "source_url": source_url, "method": method, "detail": detail,
                                 "excerpt": excerpt})

    def _phone(self, raw: str, source_url: str, method: str, excerpt: Optional[str] = None,
               region: Optional[str] = "IN") -> None:
        parsed = phone_e164(raw, region)
        if parsed:
            self._add(self.phones, parsed[0], source_url, method, parsed[1], excerpt)

    def _social(self, url: str, source_url: str, method: str) -> None:
        found = social_profile(url)
        if found:
            platform, profile = found
            if sum(1 for s in self.socials.values() if s["detail"] == platform) < SOCIALS_PER_PLATFORM:
                self._add(self.socials, profile, source_url, method, platform)

    def _whatsapp(self, href: str, source_url: str) -> bool:
        message = WA_MESSAGE.match(href)
        if message:
            self._add(self.whatsapp, f"https://wa.me/message/{message.group(1)}", source_url,
                      "whatsapp_message_link")
            return True
        number = WA_NUMBER.search(href)
        if not number:
            return False
        digits = re.sub(r"\D", "", number.group(1))
        # wa.me needs the full international number; a 10-digit link does not open a chat, so it is not kept
        parsed = phone_e164("+" + digits, None) if len(digits) > 10 else None
        if parsed:
            self._add(self.whatsapp, parsed[0], source_url, "whatsapp_link", parsed[1])
        return True

    def read(self, html: str, source_url: str) -> None:
        raw = (html or "")[:SCAN_CHARS]
        low = raw.lower()
        self.tech.update(name for name, markers in TECH_MARKERS if any(m in low for m in markers))
        del low
        for tag in META_TAG.findall(raw)[:400]:
            attrs = {m.group(1).lower(): htmllib.unescape(m.group(2) or m.group(3) or m.group(4) or "")
                     for m in ATTR.finditer(tag)}
            name = (attrs.get("name") or attrs.get("property") or attrs.get("itemprop") or "").lower()
            if name == "generator" and attrs.get("content") and not self.generator:
                self.generator = attrs["content"].strip()[:80]
            elif name in MODIFIED_META or name == "datemodified":
                self.modified = latest_date(self.modified, attrs.get("content") or "")
        for block in LD_JSON.findall(raw)[:10]:
            try:
                data = json.loads(block[:200_000])
            except ValueError:
                continue
            for node in _walk_json(data):
                for phone in _as_list(node.get("telephone"))[:5]:
                    if isinstance(phone, str):
                        self._phone(phone, source_url, "json_ld_telephone")
                for link in _as_list(node.get("sameAs"))[:20]:
                    if isinstance(link, str):
                        self._social(link, source_url, "json_ld_sameAs")
                if isinstance(node.get("dateModified"), str):
                    self.modified = latest_date(self.modified, node["dateModified"])

        body = NOT_PARSED.sub(" ", raw)   # scripts, styles and comments are not what a visitor sees
        del raw
        for match in HREF.finditer(body):
            href = htmllib.unescape(match.group(1) or match.group(2) or match.group(3) or "").strip()
            if not href:
                continue
            if href.lower().startswith("tel:"):
                self._phone(unquote(href[4:]).split("?")[0], source_url, "tel_link")
                continue
            if self._whatsapp(unquote(href), source_url):
                continue
            if "." in href and ("//" in href[:8] or href.startswith(("www.", "facebook.", "instagram."))):
                self._social(urljoin(source_url, href) if href.startswith("//") else href, source_url, "link")

        text = " ".join(htmllib.unescape(TAG.sub(" ", HIDDEN_BLOCKS.sub(" ", body))).split())
        del body
        if len(text) > TEXT_SCAN_CHARS:
            text = text[: TEXT_SCAN_CHARS * 2 // 3] + " " + text[-TEXT_SCAN_CHARS // 3:]
        page_numbers, previous_end = 0, 0
        for match in phonenumbers.PhoneNumberMatcher(text, "IN", leniency=Leniency.VALID, max_tries=500):
            if page_numbers >= PHONES_PER_PAGE:
                break
            raw_number = match.raw_string.strip()
            # only the text since the previous number: "Call: 98250 12345, Order no 9825012346" must not lend
            # the first number's "Call" to the order number
            before = text[max(previous_end, match.start - 40): match.start].lower()
            previous_end = match.end
            if "fax" in before[-15:]:
                continue
            explicit = raw_number.lstrip("(").startswith(("+", "0")) or bool(re.match(r"\(?91[\s.)-]", raw_number))
            word_end = max((before.rfind(w) + len(w) for w in PHONE_WORDS if w in before), default=-1)
            near_word = word_end >= 0 and len(before) - word_end <= MAX_WORD_GAP
            if not explicit and not near_word:
                continue   # a bare 10-digit run (order no., ID, price) is not taken as a phone
            value = phonenumbers.format_number(match.number, PhoneNumberFormat.E164)
            groups = [g for g in re.split(r"[\s\-./]+", raw_number) if g]
            if len(groups) > 1 and (len(re.sub(r"\D", "", groups[-1])) <= 2 or text[match.end:match.end + 1] == ":"):
                # "Helpline: 18002666868 8:00 AM" matched as one number with the hour glued on: keep only what is
                # left without that last group, and only if that alone is a valid number
                trimmed = raw_number[: raw_number.rfind(groups[-1])].rstrip(" -./")
                parsed = phone_e164(trimmed)
                if not parsed:
                    continue
                value = parsed[0]
            page_numbers += 1
            self._phone(value, source_url, "visible_text", text_window(text, raw_number), region=None)
        for match in COPYRIGHT.finditer(text):
            years = [int(y) for y in match.groups() if y]
            years = [y for y in years if 1995 <= y <= datetime.now(timezone.utc).year]
            if years:
                self.copyright_year = max(years + ([self.copyright_year] if self.copyright_year else []))


# =============================================================== visiting

ENGINE = ContactDiscoveryEngine()


def site_status(record: dict) -> tuple[str, str]:
    """(site_status, needs_website_reason or "") for one visit record."""
    outcome, note = record.get("outcome"), record.get("note") or ""
    if outcome == "ok":
        listed = record["listed_url"]
        same = host_of(record.get("final_url") or listed) == host_of(listed)
        return ("live" if same else "redirect"), ""
    if outcome == "social":
        return "redirects_to_social", "site_redirects_to_social"
    if outcome == "listing":
        return "redirects_to_listing", "site_redirects_to_listing"
    if outcome == "failed":
        if note == PARKED_NOTE:
            return "parked", "parked_page"
        if note == NO_DNS_NOTE:
            return "dead", "domain_not_resolving"
        return "dead", ""
    if outcome == "blocked":
        return "blocked_private_address", ""
    return outcome or "error", ""   # protected | robots_blocked | error


def build_record(url: str, visit, signals: PageSignals) -> dict:
    own = {host_of(url), host_of(visit.final_url or url)}
    dropped = Counter()

    def keep(items: list[dict], kind: str) -> list[dict]:
        kept = []
        for item in items:
            if item.get("source_url") and host_of(item["source_url"]) in own:
                kept.append(item)
            else:
                dropped[kind] += 1   # a page on another host is not the business's own publication
        return kept

    emails = keep([{"value": c.email, "source_url": c.source_url, "method": c.source_method,
                    "detail": "free_mail" if c.email.split("@", 1)[1] in FREE_MAIL else "",
                    "excerpt": c.excerpt} for c in visit.contacts], "email")
    return {
        "listed_url": url, "outcome": visit.outcome, "note": visit.note, "http_status": visit.http_status,
        "final_url": visit.final_url, "has_https": visit.has_https, "has_viewport": visit.has_viewport,
        "robots": visit.robots, "requests": visit.requests, "pages": visit.pages,
        "emails": emails,
        "phones": keep(list(signals.phones.values()), "phone"),
        "whatsapp": keep(list(signals.whatsapp.values()), "whatsapp"),
        "socials": keep(list(signals.socials.values()), "social"),
        "tech": sorted(signals.tech), "generator": signals.generator,
        "copyright_year": signals.copyright_year, "modified_hint": signals.modified,
        "dropped_other_host": dict(dropped), "visited_at": utc_now(),
    }


async def enrich_site(url: str, timeout: float = TIMEOUT_SECONDS) -> dict:
    for attempt in (1, 2):
        signals = PageSignals()

        def extract(html: str, source_url: str) -> list:
            signals.read(html, source_url)
            return ENGINE._extract_from_html(html, source_url)

        visit = await visit_site(url, extract, timeout=timeout)
        if attempt == 2 or not (visit.outcome == "failed" and visit.note in (NO_DNS_NOTE, UNREACHABLE_TIMEOUT_NOTE)):
            break
        # One retry: under load the local resolver can fail or stall a lookup that works a moment later.
        # "domain_not_resolving" marks the row as a sales lead, so it must be a real answer, and a site whose
        # first request stalled would otherwise be reported dead with nothing read.
        await asyncio.sleep(RETRY_DELAY_SECONDS)
    record = build_record(url, visit, signals)
    record["attempts"] = attempt
    return record


def load_done(path: Path) -> set:
    """Listed URLs already in the checkpoint. A half-written last line (killed process) is skipped."""
    done = set()
    if path.exists():
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    done.add(json.loads(line)["listed_url"])
                except (ValueError, KeyError):
                    continue
    return done


# visit_site opens a new httpx client per site, and httpx builds a new SSL context for each one (CA bundle load,
# ~0.5 s with the event loop blocked on this PC). At 32 sites in parallel that starved every other request: in the
# 2026-12-03 sample run 32 of 112 sites "timed out" that answered in ~1 s when re-checked one by one. The client
# below has site_visit.new_client's settings with one shared SSL context (httpx's own default, built once).
SHARED_SSL = httpx.create_ssl_context()


def new_client_shared_ssl(timeout: float = site_visit.TIMEOUT_SECONDS) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        max_redirects=site_visit.MAX_REDIRECTS,
        headers={"User-Agent": site_visit.USER_AGENT,
                 "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"},
        event_hooks={"request": [site_visit._guard]},   # the SSRF guard on every hop, as in site_visit
        verify=SHARED_SSL,
    )


async def run_visits(todo: list[tuple[str, list[str]]], out: Path, parallel: int, timeout: float,
                     rows_per_url: Counter, stats: dict, domain_delay: float = DOMAIN_DELAY_SECONDS) -> None:
    queue = deque(todo)
    total = sum(len(urls) for _, urls in todo)
    # DNS lookups (the SSRF guard's and the connection's) run in the default thread pool; a quarter of the India
    # sample's domains no longer resolve and those lookups are slow, so the pool gets room for every worker.
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=max(32, parallel * 3)))
    original_client = site_visit.new_client
    site_visit.new_client = new_client_shared_ssl
    try:
        await _visit_queue(queue, total, out, parallel, timeout, rows_per_url, stats, domain_delay)
    finally:
        site_visit.new_client = original_client


async def _visit_queue(queue: deque, total: int, out: Path, parallel: int, timeout: float, rows_per_url: Counter,
                       stats: dict, domain_delay: float) -> None:
    errors_shown = 0
    with open(out / "visits.jsonl", "a", encoding="utf-8") as sink:

        async def worker(index: int) -> None:
            nonlocal errors_shown
            # Staggered start: 32 workers opening their first site at the same instant sent ~64 cold DNS lookups
            # at once, and every one of those first sites "timed out" (2026-12-03 sample, lines 0-31).
            await asyncio.sleep(index * RAMP_SECONDS)
            while queue:
                domain, urls = queue.popleft()
                for position, url in enumerate(urls):   # one site of a domain at a time
                    if position:
                        await asyncio.sleep(domain_delay)
                    try:
                        record = await enrich_site(url, timeout)
                    except Exception as exc:   # one broken page must not end a multi-hour run
                        record = {"listed_url": url, "outcome": "error", "note": f"{type(exc).__name__}: "
                                  f"{str(exc)[:160]}", "visited_at": utc_now()}
                        if errors_shown < 5:
                            errors_shown += 1
                            traceback.print_exc()
                    record["domain"] = domain
                    # written and flushed with no await in between: a cancelled run never leaves half a line
                    sink.write(json.dumps(record, ensure_ascii=False) + "\n")
                    sink.flush()
                    stats["sites"] += 1
                    stats["rows"] += rows_per_url.get(url, 1)
                    if stats["sites"] % PROGRESS_EVERY == 0 or stats["sites"] == total:
                        hours = max((time.monotonic() - stats["start"]) / 3600, 1e-9)
                        print(f"{stats['sites']}/{total} sites, {stats['rows']} rows, "
                              f"{stats['sites'] / hours:.0f} sites/h, {stats['rows'] / hours:.0f} rows/h, "
                              f"free RAM {free_ram_mb()} MB", flush=True)

        await asyncio.gather(*(worker(index) for index in range(max(1, parallel))))


async def visit_with_limits(todo, out: Path, parallel: int, timeout: float, rows_per_url: Counter, stats: dict,
                            max_minutes: float, min_free_mb: int) -> Optional[str]:
    """Why the run stopped early (time_limit / low_memory), or None when every site was visited."""
    visit = asyncio.ensure_future(run_visits(todo, out, parallel, timeout, rows_per_url, stats))
    guard = asyncio.ensure_future(_memory_low(min_free_mb)) if min_free_mb else None
    waiting = {visit} | ({guard} if guard else set())
    finished, pending = await asyncio.wait(waiting, timeout=max_minutes * 60 if max_minutes else None,
                                           return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    if visit in finished:
        visit.result()   # re-raise a crash instead of hiding it
        return None
    return "low_memory" if guard in finished else "time_limit"


# =============================================================== outputs

class PartWriter:
    """CSV parts of `part_rows` rows each: <folder>/part-0001.csv, part-0002.csv, ..."""

    def __init__(self, folder: Path, fieldnames: list, part_rows: int):
        self.folder, self.fieldnames, self.part_rows = folder, fieldnames, part_rows
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("part-*.csv"):   # rebuilt from the checkpoint every time
            old.unlink()
        self.handle, self.writer, self.part, self.in_part, self.rows = None, None, 0, 0, 0

    def write(self, row: dict) -> None:
        if self.writer is None or self.in_part >= self.part_rows:
            self.close()
            self.part += 1
            self.handle = open(self.folder / f"part-{self.part:04d}.csv", "w", newline="", encoding="utf-8-sig")
            self.writer = csv.DictWriter(self.handle, fieldnames=self.fieldnames, extrasaction="ignore")
            self.writer.writeheader()
            self.in_part = 0
        self.writer.writerow(row)
        self.in_part += 1
        self.rows += 1

    def close(self) -> None:
        if self.handle:
            self.handle.close()
            self.handle = None


def _yes_no(value) -> str:
    return "" if value is None else ("yes" if value else "no")


def site_fields(record: dict) -> dict:
    status, reason = site_status(record)
    socials = defaultdict(list)
    for item in record.get("socials") or []:
        socials[item["detail"]].append(item["value"])
    evidence = sum(len(record.get(k) or []) for k in ("emails", "phones", "whatsapp", "socials"))
    return {
        "site_status": status, "needs_website_reason": reason, "site_note": record.get("note") or "",
        "site_http_status": record.get("http_status") or "", "site_final_url": record.get("final_url") or "",
        "site_https": _yes_no(record.get("has_https")),
        "site_mobile_friendly_hint": _yes_no(record.get("has_viewport")),
        "site_tech": ";".join(record.get("tech") or []), "site_generator": record.get("generator") or "",
        "site_copyright_year": record.get("copyright_year") or "",
        "site_modified_hint": record.get("modified_hint") or "",
        "found_emails": "; ".join(e["value"] for e in record.get("emails") or []),
        "found_phones": "; ".join(p["value"] for p in record.get("phones") or []),
        "found_whatsapp": "; ".join(w["value"] for w in record.get("whatsapp") or []),
        **{f"found_{kind}": "; ".join(socials.get(kind, [])) for kind in SOCIAL_KINDS},
        "evidence_count": evidence, "site_visited_at": record.get("visited_at") or "",
    }


def build_index(out: Path, part_rows: int) -> tuple[sqlite3.Connection, dict]:
    """Checkpoint -> an on-disk SQLite lookup (listed URL -> output fields) + evidence parts + site counts.

    A dict of every visit would hold hundreds of MB for India; this PC often has < 1 GB free (CLAUDE.md).
    """
    index_path = out / "_index.sqlite"
    index_path.unlink(missing_ok=True)
    db = sqlite3.connect(index_path)
    db.execute("CREATE TABLE site (url TEXT PRIMARY KEY, fields TEXT)")
    evidence = PartWriter(out / "evidence", EVIDENCE_FIELDS, part_rows)
    counts = Counter()
    latest_line: dict = {}
    path = out / "visits.jsonl"
    if path.exists():
        # The newest line of a URL wins (a URL is visited once, but a re-visit after a reset may be appended).
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle):
                try:
                    latest_line[json.loads(line)["listed_url"]] = number
                except (ValueError, KeyError):
                    counts["checkpoint_lines_unreadable"] += 1
        with open(path, encoding="utf-8") as handle:
            batch = []
            for number, line in enumerate(handle):
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if latest_line.get(record.get("listed_url")) != number:
                    continue
                fields = site_fields(record)
                batch.append((record["listed_url"], json.dumps(fields, ensure_ascii=False)))
                counts["sites_visited"] += 1
                counts[f"sites_status_{fields['site_status']}"] += 1
                counts["requests"] += record.get("requests") or 0
                for kind in ("emails", "phones", "whatsapp", "socials"):
                    items = record.get(kind) or []
                    counts[f"sites_with_{kind}"] += bool(items)
                    counts[f"evidence_{kind}"] += len(items)
                    for item in items:
                        evidence.write({"website_checked": record["listed_url"],
                                        "kind": item["detail"] if kind == "socials" else kind.rstrip("s"),
                                        **{k: item.get(k) or "" for k in ("value", "source_url", "method",
                                                                          "detail", "excerpt")}})
                for kind, n in (record.get("dropped_other_host") or {}).items():
                    counts[f"dropped_other_host_{kind}"] += n
                if fields["site_status"] in ("live", "redirect"):
                    counts["live_sites_without_https"] += record.get("has_https") is False
                    counts["live_sites_without_viewport"] += record.get("has_viewport") is False
                    for name in record.get("tech") or []:
                        counts[f"tech_{name}"] += 1
                    year = record.get("copyright_year")
                    if year:
                        bucket = "<=2019" if year <= 2019 else ("2020-2022" if year <= 2022 else ">=2023")
                        counts[f"copyright_year_{bucket}"] += 1
                if len(batch) >= 5000:
                    db.executemany("INSERT OR REPLACE INTO site VALUES (?, ?)", batch)
                    batch.clear()
            db.executemany("INSERT OR REPLACE INTO site VALUES (?, ?)", batch)
    db.commit()
    evidence.close()
    latest_line.clear()
    return db, counts


def write_outputs(files: list[Path], plan: Plan, out: Path, max_per_domain: int,
                  part_rows: int = PART_ROWS) -> dict:
    db, site_counts = build_index(out, part_rows)
    capped = plan.capped(max_per_domain)
    header = header_of(files)
    fieldnames = header + [f if f not in header else f"enr_{f}" for f in ADDED_FIELDS]
    rename = {f: (f if f not in header else f"enr_{f}") for f in ADDED_FIELDS}
    needs = PartWriter(out / "needs_website", fieldnames, part_rows)
    with_site = PartWriter(out / "with_website", fieldnames, part_rows)
    totals, reasons, statuses = Counter(), Counter(), Counter()
    blank = {f: "" for f in ADDED_FIELDS}
    for label, row, cols in iter_rows(files):
        totals["rows"] += 1
        added = dict(blank, source_file=label)
        url, reason = row_website(row, cols)
        if url:
            added["website_checked"] = url
            found = db.execute("SELECT fields FROM site WHERE url = ?", (url,)).fetchone()
            if found:
                added.update(json.loads(found[0]))
                reason = added["needs_website_reason"]
                mine = set(filter(None, added["found_phones"].split("; ")))
                added["found_extra_phones"] = "; ".join(sorted(mine - input_phones(row, cols)))
            else:
                added["site_status"] = "domain_cap" if url in capped else "pending"
        added["needs_website"] = "yes" if reason else "no"
        added["needs_website_reason"] = reason
        statuses[added["site_status"] or "no_site_listed"] += 1
        if reason:
            reasons[reason] += 1
        if added["site_status"] not in ("", "pending", "domain_cap"):
            totals["rows_visited"] += 1
            for name in ("found_emails", "found_extra_phones", "found_whatsapp"):
                totals[f"rows_with_{name[6:]}"] += bool(added[name])
            totals["rows_with_any_social"] += any(added[f"found_{k}"] for k in SOCIAL_KINDS)
        output = dict(row)
        output.update({rename[k]: v for k, v in added.items()})
        (needs if reason else with_site).write(output)
    needs.close()
    with_site.close()
    db.close()
    (out / "_index.sqlite").unlink(missing_ok=True)

    runs = []
    if (out / "runs.jsonl").exists():
        runs = [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()]
    summary = {
        "written_at": utc_now(),
        "input_files": [str(f) for f in files],
        "rows": totals["rows"],
        "rows_needs_website": needs.rows,
        "needs_website_reasons": dict(reasons.most_common()),
        "rows_with_website_part": with_site.rows,
        "rows_by_site_status": dict(statuses.most_common()),
        "rows_visited": totals["rows_visited"],
        "rows_with_found_email": totals["rows_with_emails"],
        "rows_with_extra_phone": totals["rows_with_extra_phones"],
        "rows_with_whatsapp": totals["rows_with_whatsapp"],
        "rows_with_any_social": totals["rows_with_any_social"],
        "unique_websites": sum(len(u) for u in plan.domains.values()),
        "domains": len(plan.domains),
        "websites_over_domain_cap": len(capped),
        **{k: site_counts[k] for k in sorted(site_counts)},
        "parts": {"needs_website": needs.part, "with_website": with_site.part},
        "runs": len(runs),
        "last_run": runs[-1] if runs else None,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


# =============================================================== main

def wait_for(ready: Path, minutes: float) -> None:
    deadline = time.monotonic() + minutes * 60
    while not ready.exists() and time.monotonic() < deadline:
        print(f"{time.strftime('%H:%M:%S')} waiting for {ready}", flush=True)
        time.sleep(60)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--ready", type=Path, default=DEFAULT_READY, help="READY.txt listing the input CSVs")
    parser.add_argument("--input", type=Path, nargs="+", help="CSV files instead of READY.txt")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--parallel", type=int, default=PARALLEL, help="domains visited at once")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS, help="seconds per page GET")
    parser.add_argument("--max-per-domain", type=int, default=MAX_PER_DOMAIN)
    parser.add_argument("--max-sites", type=int, default=0, help="visit at most N sites in this run")
    parser.add_argument("--max-minutes", type=float, default=0, help="stop visiting after N minutes")
    parser.add_argument("--min-free-mb", type=int, default=500, help="stop cleanly below this much free RAM")
    parser.add_argument("--part-rows", type=int, default=PART_ROWS)
    parser.add_argument("--write-only", action="store_true", help="outputs from the checkpoint, no visits")
    parser.add_argument("--wait-ready-minutes", type=float, default=0,
                        help="wait up to N minutes for READY.txt to appear")
    args = parser.parse_args()

    if args.input:
        files = args.input
    else:
        if args.wait_ready_minutes:
            wait_for(args.ready, args.wait_ready_minutes)
        if not args.ready.exists():
            raise SystemExit(f"{args.ready} does not exist yet (the India mobile export writes it)")
        files = ready_files(args.ready)
    args.out.mkdir(parents=True, exist_ok=True)

    plan = make_plan(files)
    done = load_done(args.out / "visits.jsonl")
    todo = plan.todo(done, args.max_per_domain)
    if args.max_sites:
        kept, left = [], args.max_sites
        for domain, urls in todo:
            if left <= 0:
                break
            kept.append((domain, urls[:left]))
            left -= len(kept[-1][1])
        todo = kept
    sites = sum(len(urls) for _, urls in todo)
    print(f"{plan.rows} rows, {plan.rows_needing_website} without an own website, "
          f"{sum(len(u) for u in plan.domains.values())} websites on {len(plan.domains)} domains, "
          f"{len(done)} already visited, {sites} to visit now, free RAM {free_ram_mb()} MB", flush=True)

    if not args.write_only and todo:
        stats = {"sites": 0, "rows": 0, "start": time.monotonic()}
        started = utc_now()
        stopped = asyncio.run(visit_with_limits(todo, args.out, args.parallel, args.timeout, plan.rows_per_url,
                                                stats, args.max_minutes, args.min_free_mb))
        hours = max((time.monotonic() - stats["start"]) / 3600, 1e-9)
        run = {"started_at": started, "ended_at": utc_now(), "minutes": round(hours * 60, 1),
               "sites_visited": stats["sites"], "rows_covered": stats["rows"],
               "sites_per_hour": round(stats["sites"] / hours), "rows_per_hour": round(stats["rows"] / hours),
               "stopped": stopped, "parallel": args.parallel, "timeout_s": args.timeout,
               "free_ram_mb_end": free_ram_mb()}
        with open(args.out / "runs.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(run) + "\n")
        print(json.dumps(run), flush=True)

    summary = write_outputs(files, plan, args.out, args.max_per_domain, args.part_rows)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
