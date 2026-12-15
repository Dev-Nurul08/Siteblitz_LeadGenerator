"""LinkedIn content search (posts).

LinkedIn's new search page is server-driven: the result cards arrive in the page's own
React Server Components stream (the document response), and only the first few cards are
rendered while the window is minimized. The parser reads:
- the rendered text (author, headline, post text) split on the "Feed post" headings,
- the author's profile / company link from the page's anchors,
- the post id (urn:li:activity) from the document stream, mapped by order and checked
  against the post's age ("51m", "3h", "2d"): a mismatch drops the post link.
Profiles are never visited: LinkedIn shows a visit to the member ("who viewed your profile").
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import unescape
from urllib.parse import quote, urlsplit

from ..models import Candidate, clean_text

PLATFORM = "linkedin"
CAPTURE_PATTERNS = [r"linkedin\.com/search/results/content"]

_AGE = re.compile(r"^(\d+)\s*(s|m|h|d|w|mo|yr)\b")
_ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S | re.I)
_HREF = re.compile(r'href="([^"]+)"')
_ARIA = re.compile(r'aria-label="([^"]+)"')
_TAG = re.compile(r"<[^>]+>")
_URN = re.compile(r"reactionState-urn:li:activity:(\d+)")
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "mo": 2_592_000, "yr": 31_536_000}


def search_url(query: str) -> str:
    return ("https://www.linkedin.com/search/results/content/?keywords="
            f"{quote(query)}&sortBy=%22date_posted%22")


def _profile_links(html: str) -> list[tuple[str, str]]:
    """(label, url) for every member / company link on the page."""
    out = []
    for attrs, inner in _ANCHOR.findall(html or ""):
        href = _HREF.search(attrs)
        if not href:
            continue
        url = unescape(href.group(1))
        if not re.match(r"https://www\.linkedin\.com/(in|company)/[^/?#]+", url):
            continue
        url = re.sub(r"[?#].*$", "", url)
        if not url.endswith("/"):
            url += "/"
        label = clean_text(unescape(_TAG.sub(" ", inner)), 300)
        aria = _ARIA.search(attrs)
        if aria:
            out.append((unescape(aria.group(1)), url))
        if label:
            out.append((label, url))
    return out


def _find_profile(author: str, links: list[tuple[str, str]]) -> str:
    want = author.lower().strip()
    for label, url in links:
        low = label.lower()
        if low == want or low.startswith(want + " ") or low.startswith(want + "•") or f"view {want}" in low:
            return url
    return ""


def _activity_ids(bodies: list[str]) -> list[str]:
    seen: list[str] = []
    for body in bodies:
        for m in _URN.finditer(body or ""):
            if m.group(1) not in seen:
                seen.append(m.group(1))
    return seen


def activity_time(activity_id: str) -> datetime:
    """LinkedIn activity ids carry their creation time in the top 41 bits (ms since epoch)."""
    return datetime.fromtimestamp((int(activity_id) >> 22) / 1000, UTC)


def _age_seconds(line: str) -> int | None:
    m = _AGE.match(line)
    if not m:
        return None
    return int(m.group(1)) * _UNIT_S[m.group(2)]


def _age_unit(line: str) -> int:
    m = _AGE.match(line)
    return _UNIT_S[m.group(2)] if m else 0


def _age_matches(age_line: str, posted: datetime, now: datetime) -> bool:
    age_s = _age_seconds(age_line)
    if age_s is None:
        return False
    real = (now - posted).total_seconds()
    # "1h" means 60-119 minutes: allow one unit above the label plus a 10-minute margin
    return age_s - 120 <= real <= age_s + _age_unit(age_line) + 600


def _split_cards(text: str) -> list[list[str]]:
    body = text.split("\nAre these results helpful?")[0]
    cards = []
    for block in body.split("\nFeed post\n")[1:]:
        lines = [ln.strip().replace("​", "") for ln in block.split("\n")]
        cards.append([ln for ln in lines if ln])
    return cards


def parse_search(html: str, bodies: list[str], query: str = "", found_at: str = "",
                 text: str = "", now: datetime | None = None) -> list[Candidate]:
    now = now or datetime.now(UTC)
    links = _profile_links(html)
    cards = _split_cards(text)
    ids = _activity_ids(bodies)
    out: list[Candidate] = []
    for index, lines in enumerate(cards):
        if len(lines) < 3 or any(ln == "Promoted" for ln in lines[:5]):
            continue
        author = lines[0]
        i, headline = 1, ""
        if lines[i].startswith("•"):  # member card: " • 3rd+" then the headline
            i += 1
            if i < len(lines) and _age_seconds(lines[i]) is None:
                headline = lines[i]
                i += 1
        age_line = next((ln for ln in lines[i:i + 3] if _age_seconds(ln) is not None), "")
        if age_line:
            i = lines.index(age_line, i) + 1
        while i < len(lines) and lines[i] in ("Follow", "Connect", "Following", "Message"):
            i += 1
        rest = lines[i:]
        if "… more" in rest:
            rest = rest[:rest.index("… more")]
        post_text = clean_text("\n".join(rest), 3000)
        profile = _find_profile(author, links)
        if not profile or not post_text:
            continue
        slug = urlsplit(profile).path.strip("/").split("/")[-1]
        post_url, posted_at = "", ""
        if len(ids) == len(cards):
            posted = activity_time(ids[index])
            if _age_matches(age_line, posted, now):
                post_url = f"https://www.linkedin.com/feed/update/urn:li:activity:{ids[index]}/"
                posted_at = posted.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        out.append(Candidate(
            platform=PLATFORM,
            handle=slug,
            displayName=author[:200],
            profileUrl=profile,
            postUrl=post_url,
            postText=post_text,
            postedAt=posted_at,
            headline=headline[:300],
            sourceQuery=query,
            foundAt=found_at,
            enriched=True,
        ))
    return out
