"""The shared draft contract (Lead Radar -> SiteBlitz admin), validation and dedupe.

Shape (director/briefs/_common-1214.md):
{ platform, kind, postUrl?, profileUrl, handle, displayName, businessName?, website?,
  publicEmail?, country?, city?, category, postExcerpt (<=500), postedAt?, foundAt,
  score 0-100 int, reasons[1-5], draft (<=600), followups[0-2], language, model, runId }
Dedupe key: platform + (postUrl or profileUrl).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

PLATFORMS = ("x", "threads", "instagram", "facebook", "linkedin", "email")
KINDS = ("comment", "dm", "email")
LANGUAGES = ("en", "hi-Latn", "hi")

REQUIRED = ("platform", "kind", "profileUrl", "handle", "displayName", "category", "postExcerpt",
            "foundAt", "score", "reasons", "draft", "followups", "language", "model", "runId")
OPTIONAL_STR = ("postUrl", "businessName", "website", "publicEmail", "country", "city", "postedAt")
ALL_FIELDS = REQUIRED + OPTIONAL_STR

MAX_EXCERPT = 500
MAX_DRAFT = 600
MAX_IMPORT_BATCH = 200


def _is_iso(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except (ValueError, AttributeError):
        return False


def _is_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def validate_record(rec: dict[str, Any]) -> list[str]:
    """Return a list of problems; an empty list means the record matches the contract."""
    errors: list[str] = []
    for key in REQUIRED:
        if key not in rec or rec[key] is None:
            errors.append(f"missing {key}")
    unknown = set(rec) - set(ALL_FIELDS)
    if unknown:
        errors.append(f"unknown fields {sorted(unknown)}")
    if errors:
        return errors
    if rec["platform"] not in PLATFORMS:
        errors.append("platform not allowed")
    if rec["kind"] not in KINDS:
        errors.append("kind not allowed")
    if rec["language"] not in LANGUAGES:
        errors.append("language not allowed")
    for key in ("profileUrl", "handle", "displayName", "category", "postExcerpt", "draft", "model",
                "runId", "foundAt"):
        if not isinstance(rec[key], str) or not rec[key].strip():
            errors.append(f"{key} must be a non-empty string")
    for key in OPTIONAL_STR:
        if key in rec and not isinstance(rec[key], str):
            errors.append(f"{key} must be a string")
    if isinstance(rec.get("postExcerpt"), str) and len(rec["postExcerpt"]) > MAX_EXCERPT:
        errors.append("postExcerpt longer than 500")
    if isinstance(rec.get("draft"), str) and len(rec["draft"]) > MAX_DRAFT:
        errors.append("draft longer than 600")
    score = rec.get("score")
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 100:
        errors.append("score must be an integer 0-100")
    reasons = rec.get("reasons")
    if (not isinstance(reasons, list) or not 1 <= len(reasons) <= 5
            or not all(isinstance(r, str) and r.strip() for r in reasons)):
        errors.append("reasons must be 1-5 non-empty strings")
    followups = rec.get("followups")
    if (not isinstance(followups, list) or len(followups) > 2
            or not all(isinstance(f, str) and f.strip() for f in followups)):
        errors.append("followups must be 0-2 non-empty strings")
    for key in ("profileUrl", "postUrl", "website"):
        if rec.get(key) and isinstance(rec[key], str) and not _is_url(rec[key]):
            errors.append(f"{key} is not an http(s) URL")
    for key in ("foundAt", "postedAt"):
        if rec.get(key) and isinstance(rec[key], str) and not _is_iso(rec[key]):
            errors.append(f"{key} is not an ISO date")
    if rec.get("kind") == "comment" and not rec.get("postUrl"):
        errors.append("a comment needs the postUrl it belongs to")
    if rec.get("publicEmail") and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", rec["publicEmail"]):
        errors.append("publicEmail is not an email address")
    return errors


def normalize_url(url: str) -> str:
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    host = {"threads.net": "threads.com"}.get(host, host)
    path = parts.path.rstrip("/").lower() or "/"
    return urlunsplit(("https", host, path, "", ""))


def dedupe_key(rec: dict[str, Any]) -> str:
    """platform + (postUrl or profileUrl), as the contract says."""
    return f"{rec.get('platform', '')}|{normalize_url(rec.get('postUrl') or rec.get('profileUrl') or '')}"


def account_key(rec: dict[str, Any]) -> str:
    return f"{rec.get('platform', '')}|{normalize_url(rec.get('profileUrl') or '')}"


def dedupe(records: Iterable[dict[str, Any]], seen_keys: set[str] | None = None,
           one_per_account: bool = True) -> list[dict[str, Any]]:
    """Keep the first record per dedupe key (and per account), skipping keys seen before."""
    seen = set(seen_keys or ())
    accounts: set[str] = set()
    kept: list[dict[str, Any]] = []
    for rec in records:
        key = dedupe_key(rec)
        acc = account_key(rec)
        if key in seen or (one_per_account and acc in accounts):
            continue
        seen.add(key)
        accounts.add(acc)
        kept.append(rec)
    return kept
