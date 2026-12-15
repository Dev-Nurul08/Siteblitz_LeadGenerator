"""Instagram: keyword/hashtag search (xdt_fbsearch__top_serp_graphql) and profile JSON
(data.user + the profile timeline), both read from the responses the page fetched itself."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ..models import Candidate, clean_text, iter_json_documents, public_email_from, ts_to_iso, walk

PLATFORM = "instagram"
CAPTURE_PATTERNS = [r"instagram\.com/(api/graphql|graphql/query)"]


def search_url(query: str) -> str:
    return f"https://www.instagram.com/explore/search/keyword/?q={quote(query)}"


def profile_url(handle: str) -> str:
    return f"https://www.instagram.com/{handle}/"


def post_url(code: str) -> str:
    return f"https://www.instagram.com/p/{code}/"


def _caption(item: dict[str, Any]) -> str:
    cap = item.get("caption")
    if isinstance(cap, dict):
        return str(cap.get("text") or "")
    return ""


def parse_search(bodies: list[str], query: str = "", found_at: str = "") -> list[Candidate]:
    """Every post in the search grid, with its author."""
    out: list[Candidate] = []
    seen: set[str] = set()
    for body in bodies:
        for doc in iter_json_documents(body):
            for node in walk(doc):
                serp = node.get("xdt_fbsearch__top_serp_graphql")
                if not isinstance(serp, dict):
                    continue
                for edge in serp.get("edges") or []:
                    items = ((edge or {}).get("node") or {}).get("items") or []
                    for item in items:
                        cand = _from_media(item, query, found_at)
                        if cand and cand.postUrl not in seen:
                            seen.add(cand.postUrl)
                            out.append(cand)
    return out


def _from_media(item: dict[str, Any], query: str, found_at: str) -> Candidate | None:
    if not isinstance(item, dict):
        return None
    user = item.get("user") or {}
    handle = user.get("username")
    code = item.get("code")
    if not handle or not code:
        return None
    return Candidate(
        platform=PLATFORM,
        handle=handle,
        displayName=clean_text(user.get("full_name") or handle, 200),
        profileUrl=profile_url(handle),
        postUrl=post_url(code),
        postText=clean_text(_caption(item)),
        postedAt=ts_to_iso(item.get("taken_at")),
        isVerified=bool(user.get("is_verified")),
        isPrivate=bool(user.get("is_private")),
        sourceQuery=query,
        foundAt=found_at,
    )


def parse_profile(bodies: list[str], handle: str) -> dict[str, Any] | None:
    """Bio, link in bio, followers and recent captions of ``handle``; None if not found."""
    user: dict[str, Any] | None = None
    posts: list[dict[str, str]] = []
    for body in bodies:
        for doc in iter_json_documents(body):
            for node in walk(doc):
                if (user is None and node.get("username") == handle and "biography" in node
                        and "follower_count" in node):
                    user = node
                timeline = node.get("xdt_api__v1__feed__user_timeline_graphql_connection")
                if isinstance(timeline, dict):
                    for edge in timeline.get("edges") or []:
                        media = (edge or {}).get("node") or {}
                        owner = (media.get("user") or media.get("owner") or {}).get("username")
                        if media.get("code") and (owner in (None, handle)):
                            posts.append({"postUrl": post_url(media["code"]),
                                          "postText": clean_text(_caption(media)),
                                          "postedAt": ts_to_iso(media.get("taken_at"))})
    if user is None:
        return None
    links = [str(b.get("url")) for b in (user.get("bio_links") or []) if isinstance(b, dict) and b.get("url")]
    website = str(user.get("external_url") or "") or (links[0] if links else "")
    bio = clean_text(user.get("biography") or "", 1000)
    return {
        "displayName": clean_text(user.get("full_name") or handle, 200),
        "bio": bio,
        "website": website,
        "bioLinks": links,
        "followers": user.get("follower_count"),
        "isBusiness": user.get("is_business"),
        "isVerified": user.get("is_verified"),
        "isPrivate": user.get("is_private"),
        "platformCategory": str(user.get("category") or user.get("category_name") or ""),
        "city": str(user.get("city_name") or ""),
        "publicEmail": public_email_from(bio) or str(user.get("public_email") or ""),
        "recentPosts": posts[:6],
    }
