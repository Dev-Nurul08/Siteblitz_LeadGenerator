"""Data shapes: a Candidate (what a collector read) and helpers shared by the parsers."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class Candidate:
    platform: str
    handle: str
    displayName: str
    profileUrl: str
    postUrl: str = ""
    postText: str = ""
    postedAt: str = ""
    bio: str = ""
    website: str = ""
    bioLinks: list[str] = field(default_factory=list)
    followers: int | None = None
    isBusiness: bool | None = None
    isVerified: bool | None = None
    isPrivate: bool | None = None
    platformCategory: str = ""
    city: str = ""
    publicEmail: str = ""
    headline: str = ""  # LinkedIn author headline
    sourceQuery: str = ""
    foundAt: str = ""
    enriched: bool = False  # profile page was read
    websiteSignals: list[str] = field(default_factory=list)
    websiteNote: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Candidate:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def ts_to_iso(ts: Any) -> str:
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if value > 10_000_000_000:  # milliseconds
        value //= 1000
    return datetime.fromtimestamp(value, UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iter_json_documents(body: str):
    """Yield every JSON value in a response body. Meta's GraphQL can stream several JSON
    objects separated by newlines and Facebook prefixes ``for (;;);``."""
    text = (body or "").strip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    if not text:
        return
    try:
        yield json.loads(text)
        return
    except ValueError:
        pass
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("for (;;);"):
            line = line[len("for (;;);"):]
        if not line or line[0] not in "[{":
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue


_SCRIPT_JSON = re.compile(r"<script[^>]*type=\"application/json\"[^>]*>(.*?)</script>", re.S)


def iter_html_json(html: str):
    """Yield the JSON the page embedded for itself (<script type="application/json">)."""
    for match in _SCRIPT_JSON.finditer(html or ""):
        chunk = match.group(1).strip()
        if not chunk:
            continue
        try:
            yield json.loads(chunk)
        except ValueError:
            continue


def walk(obj: Any):
    """Depth-first walk over every dict inside a JSON value."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        # children are pushed in reverse so they come out in page order
        if isinstance(cur, dict):
            yield cur
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}\b")


def public_email_from(text: str) -> str:
    """An email address the account itself shows in its public bio (never guessed)."""
    match = EMAIL_RE.search(text or "")
    return match.group(0) if match else ""


def clean_text(text: str, limit: int = 2000) -> str:
    text = re.sub(r"[ \t]+", " ", (text or "").replace("\r", ""))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit]
