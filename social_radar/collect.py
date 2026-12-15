"""Per-platform collection: search pages, then profile pages of the best-looking accounts,
all through SafeSession (own tab, <= 40 loads/hour, 8-20 s waits, stop on any warning)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .browse import SafeSession
from .cdp import PageResult
from .models import Candidate
from .platforms import facebook, instagram, linkedin, threads, x
from .prefilter import rank
from .safety import BudgetExhausted, PlatformBlocked, RunLog, utc_now_iso


@dataclass
class Adapter:
    platform: str
    capture_patterns: list[str]
    search_url: Callable[[str], str]
    profile_url: Callable[[str], str] | None  # None = never visit profiles (LinkedIn)
    needs_html: bool

    def parse_search(self, html: str, result: PageResult, query: str, found_at: str,
                     state: dict[str, Any] | None = None) -> list[Candidate]:
        bodies = [r.body for r in result.responses]
        if self.platform == "instagram":
            return instagram.parse_search(bodies, query, found_at)
        if self.platform == "threads":
            return threads.parse_search(html, bodies, query, found_at)
        if self.platform == "linkedin":
            return linkedin.parse_search(html, bodies, query, found_at,
                                         text=(state or {}).get("text", ""))
        if self.platform == "facebook":
            return facebook.parse_search(html, bodies, query, found_at)
        if self.platform == "x":
            return x.parse_search(bodies, query, found_at)
        return []

    def parse_profile(self, html: str, result: PageResult, handle: str,
                      state: dict[str, Any] | None = None) -> dict[str, Any] | None:
        bodies = [r.body for r in result.responses]
        if self.platform == "facebook":
            return facebook.parse_profile(html, bodies, handle, text=(state or {}).get("text", ""))
        if self.platform == "instagram":
            return instagram.parse_profile(bodies, handle)
        if self.platform == "threads":
            return threads.parse_profile(html, bodies, handle)
        return None


ADAPTERS: dict[str, Adapter] = {
    "instagram": Adapter("instagram", instagram.CAPTURE_PATTERNS, instagram.search_url,
                         instagram.profile_url, needs_html=False),
    "threads": Adapter("threads", threads.CAPTURE_PATTERNS, threads.search_url, threads.profile_url,
                       needs_html=True),
    "linkedin": Adapter("linkedin", linkedin.CAPTURE_PATTERNS, linkedin.search_url, None,
                        needs_html=True),
    "facebook": Adapter("facebook", facebook.CAPTURE_PATTERNS, facebook.search_url,
                        facebook.profile_url, needs_html=True),
    # X search results carry the author's bio, link and followers: no profile visits needed
    "x": Adapter("x", x.CAPTURE_PATTERNS, x.search_url, None, needs_html=False),
}


def merge_profile(c: Candidate, info: dict[str, Any]) -> None:
    for key in ("displayName", "bio", "website", "bioLinks", "followers", "isBusiness", "isVerified",
                "isPrivate", "platformCategory", "city", "publicEmail"):
        value = info.get(key)
        if value not in (None, "", []):
            setattr(c, key, value)
    if not c.postText and info.get("recentPosts"):
        first = info["recentPosts"][0]
        c.postUrl, c.postText, c.postedAt = first["postUrl"], first["postText"], first["postedAt"]
    c.enriched = True


async def collect_platform(platform: str, queries: list[str], *, port: int, runlog: RunLog,
                           max_loads: int, search_loads: int, skip_accounts: set[str],
                           on_candidate: Callable[[Candidate], None],
                           should_stop: Callable[[], bool] = lambda: False,
                           ) -> tuple[list[Candidate], str]:
    """Return (candidates, stop_reason). Never raises for a block: it stops and reports.
    should_stop() is asked before every page load (e.g. the run's draft target was reached)."""
    adapter = ADAPTERS[platform]
    found: dict[str, Candidate] = {}
    stop_reason = "done"
    try:
        async with SafeSession(platform=platform, port=port, runlog=runlog,
                               capture_patterns=adapter.capture_patterns,
                               max_loads=max_loads) as session:
            # 1. searches
            for query in queries[:search_loads]:
                if session.remaining_loads() <= 0 or should_stop():
                    break
                result, state = await session.load(adapter.search_url(query))
                html = await session.tab.html() if adapter.needs_html else ""
                new = 0
                for cand in adapter.parse_search(html, result, query, utc_now_iso(), state):
                    key = cand.handle.lower()
                    if key in found or f"{platform}|account|{key}" in skip_accounts:
                        continue
                    found[key] = cand
                    new += 1
                    if adapter.profile_url is None:
                        # the search card is all we read on this platform: keep it now, so a
                        # later stop does not lose it
                        cand.enriched = True
                        on_candidate(cand)
                runlog.note(platform, "search read", query=query, new_accounts=new,
                            json_responses=len(result.responses))
            # 2. profiles of the best-ranked accounts (not on LinkedIn: a visit is shown to the member)
            if adapter.profile_url is not None:
                ranked = sorted(found.values(), key=rank, reverse=True)
                for cand in ranked:
                    if session.remaining_loads() <= 0 or should_stop():
                        break
                    if rank(cand) < 2:
                        break
                    result, state = await session.load(adapter.profile_url(cand.handle))
                    html = await session.tab.html() if adapter.needs_html else ""
                    info = adapter.parse_profile(html, result, cand.handle, state)
                    if info is None:
                        runlog.note(platform, "profile data not found", handle=cand.handle)
                        continue
                    merge_profile(cand, info)
                    on_candidate(cand)
        if should_stop():
            stop_reason = "draft target reached"
    except PlatformBlocked as exc:
        stop_reason = f"stopped: {exc.reason}"
    except BudgetExhausted as exc:
        stop_reason = f"budget: {exc}"
    except (OSError, asyncio.TimeoutError) as exc:
        stop_reason = f"browser error: {type(exc).__name__}: {exc}"
        runlog.note(platform, "browser error", error=str(exc))
    return list(found.values()), stop_reason
