"""Threads: search results and profiles come in the JSON the page embeds for itself
(<script type="application/json">, Relay prefetch) plus its /graphql responses."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ..models import (
    Candidate,
    clean_text,
    iter_html_json,
    iter_json_documents,
    public_email_from,
    ts_to_iso,
    walk,
)

PLATFORM = "threads"
CAPTURE_PATTERNS = [r"threads\.(com|net)/(api/graphql|graphql/query)"]


def search_url(query: str) -> str:
    return f"https://www.threads.com/search?q={quote(query)}&serp_type=default"


def profile_url(handle: str) -> str:
    return f"https://www.threads.com/@{handle}"


def post_url(handle: str, code: str) -> str:
    return f"https://www.threads.com/@{handle}/post/{code}"


def _docs(html: str, bodies: list[str]):
    yield from iter_html_json(html)
    for body in bodies:
        yield from iter_json_documents(body)


def _posts(html: str, bodies: list[str]):
    for doc in _docs(html, bodies):
        for node in walk(doc):
            items = node.get("thread_items")
            if isinstance(items, list):
                for item in items:
                    post = (item or {}).get("post") if isinstance(item, dict) else None
                    if isinstance(post, dict):
                        yield post


def parse_search(html: str, bodies: list[str], query: str = "", found_at: str = "") -> list[Candidate]:
    out: list[Candidate] = []
    seen: set[str] = set()
    for post in _posts(html, bodies):
        user = post.get("user") or {}
        handle = user.get("username")
        code = post.get("code")
        if not handle or not code:
            continue
        url = post_url(handle, code)
        if url in seen:
            continue
        seen.add(url)
        caption = (post.get("caption") or {}).get("text") if isinstance(post.get("caption"), dict) else ""
        out.append(Candidate(
            platform=PLATFORM,
            handle=handle,
            displayName=clean_text(user.get("full_name") or handle, 200),
            profileUrl=profile_url(handle),
            postUrl=url,
            postText=clean_text(caption or ""),
            postedAt=ts_to_iso(post.get("taken_at")),
            isVerified=bool(user.get("is_verified")),
            isPrivate=bool(user.get("text_post_app_is_private")),
            sourceQuery=query,
            foundAt=found_at,
        ))
    return out


def parse_profile(html: str, bodies: list[str], handle: str) -> dict[str, Any] | None:
    user: dict[str, Any] | None = None
    for doc in _docs(html, bodies):
        for node in walk(doc):
            if node.get("username") == handle and "biography" in node and "follower_count" in node:
                user = node
                break
        if user is not None:
            break
    if user is None:
        return None
    recent = [p for p in parse_search(html, bodies) if p.handle == handle][:6]
    links = [str(b.get("url")) for b in (user.get("bio_links") or []) if isinstance(b, dict) and b.get("url")]
    bio = clean_text(user.get("biography") or "", 1000)
    return {
        "displayName": clean_text(user.get("full_name") or handle, 200),
        "bio": bio,
        "website": links[0] if links else "",
        "bioLinks": links,
        "followers": user.get("follower_count"),
        "isVerified": user.get("is_verified"),
        "isPrivate": user.get("text_post_app_is_private"),
        "publicEmail": public_email_from(bio),
        "recentPosts": [{"postUrl": p.postUrl, "postText": p.postText, "postedAt": p.postedAt}
                        for p in recent],
    }
