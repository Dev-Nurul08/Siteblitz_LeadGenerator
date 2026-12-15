"""X (x.com, CDP 9444): search results and profiles come from the site's own GraphQL JSON
(SearchTimeline, UserByScreenName). Read only: no likes, follows, posts or DMs."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote

from ..models import Candidate, clean_text, iter_json_documents, public_email_from, walk

PLATFORM = "x"
CAPTURE_PATTERNS = [r"x\.com/i/api/graphql/[^/]+/(SearchTimeline|UserByScreenName|UserTweets)"]


def search_url(query: str) -> str:
    return f"https://x.com/search?q={quote(query)}&src=typed_query&f=live"


def profile_url(handle: str) -> str:
    return f"https://x.com/{handle}"


def post_url(handle: str, tweet_id: str) -> str:
    return f"https://x.com/{handle}/status/{tweet_id}"


def _x_time(value: str) -> str:
    # "Sun Dec 14 06:10:31 +0000 2026"
    try:
        return datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y").strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ""


def _user_fields(user: dict[str, Any]) -> dict[str, Any]:
    """X moved name / screen_name / location out of `legacy` in 2025: read both layouts."""
    legacy = user.get("legacy") or {}
    core = user.get("core") or {}
    loc = user.get("location")
    urls = ((legacy.get("entities") or {}).get("url") or {}).get("urls") or []
    desc_urls = ((legacy.get("entities") or {}).get("description") or {}).get("urls") or []
    prof = (user.get("professional") or {}).get("category") or []
    return {
        "handle": core.get("screen_name") or legacy.get("screen_name") or "",
        "displayName": core.get("name") or legacy.get("name") or "",
        "bio": clean_text(legacy.get("description") or (user.get("profile_bio") or {}).get("description") or "",
                          600),
        "website": next((u.get("expanded_url") for u in urls if u.get("expanded_url")), ""),
        "bioLinks": [u["expanded_url"] for u in desc_urls if u.get("expanded_url")],
        "followers": legacy.get("followers_count"),
        "isVerified": bool(user.get("is_blue_verified") or legacy.get("verified")),
        "isPrivate": bool(legacy.get("protected") or (user.get("privacy") or {}).get("protected")),
        "platformCategory": (prof[0] or {}).get("name", "") if prof else "",
        "locationText": (loc.get("location") if isinstance(loc, dict) else "") or legacy.get("location") or "",
    }


def _tweets(doc: Any):
    for node in walk(doc):
        if node.get("__typename") == "Tweet" and isinstance(node.get("legacy"), dict) \
                and "full_text" in node["legacy"]:
            user = (((node.get("core") or {}).get("user_results") or {}).get("result")) or {}
            yield node, user


def parse_search(bodies: list[str], query: str = "", found_at: str = "") -> list[Candidate]:
    out: dict[str, Candidate] = {}
    for body in bodies:
        for doc in iter_json_documents(body):
            for tweet, user in _tweets(doc):
                f = _user_fields(user)
                handle = f["handle"]
                if not handle or handle.lower() in out:
                    continue
                legacy = tweet["legacy"]
                text = (((tweet.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result")
                        or {}).get("text") or legacy.get("full_text") or ""
                if legacy.get("retweeted_status_result") or text.startswith("RT @"):
                    continue
                tid = tweet.get("rest_id") or legacy.get("id_str") or ""
                bio = f["bio"] + (f"\nLocation: {f['locationText']}" if f["locationText"] else "")
                out[handle.lower()] = Candidate(
                    platform=PLATFORM, handle=handle, displayName=f["displayName"] or handle,
                    profileUrl=profile_url(handle), postUrl=post_url(handle, tid) if tid else "",
                    postText=clean_text(text, 1000), postedAt=_x_time(legacy.get("created_at", "")),
                    bio=bio.strip(), website=f["website"] or "", bioLinks=f["bioLinks"],
                    followers=f["followers"], isVerified=f["isVerified"], isPrivate=f["isPrivate"],
                    platformCategory=f["platformCategory"], publicEmail=public_email_from(f["bio"]),
                    sourceQuery=query, foundAt=found_at, enriched=True)
    return list(out.values())
