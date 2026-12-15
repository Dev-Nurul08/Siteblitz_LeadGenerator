"""Hard safety rules for the radar: what the browser may do, how often, and when to stop.

The radar only navigates, scrolls and reads. That is enforced in one place:
``guard_cdp_call`` is called for every Chrome DevTools Protocol message the client sends,
and refuses anything that is not on ``ALLOWED_CDP_METHODS``. JavaScript may only be one
of the fixed ``READ_SCRIPTS``; tabs may only be closed if this run opened them; navigation
is limited to the platform's own hosts and never to an action URL (like/follow/share/...).
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

FORBIDDEN_PORTS = frozenset({9222})  # 9222 is the owner's ChatGPT review browser


class ActionNotAllowed(RuntimeError):
    """A browser command outside the read-only allowlist was attempted."""


class PlatformBlocked(RuntimeError):
    """The platform showed a CAPTCHA, 403/429, an 'unusual activity' page or another warning."""

    def __init__(self, platform: str, reason: str, url: str = "") -> None:
        super().__init__(f"{platform}: {reason} ({url})")
        self.platform = platform
        self.reason = reason
        self.url = url


class BudgetExhausted(RuntimeError):
    """The per-platform page-load budget for the rolling hour is used up."""


# --------------------------------------------------------------------------------------
# 1. Allowlist of browser actions
# --------------------------------------------------------------------------------------

# The only DevTools methods the client may send. Each one either opens/closes OUR tab,
# loads a page, or reads something. Nothing here can click, type, submit or read cookies.
ALLOWED_CDP_METHODS: frozenset[str] = frozenset(
    {
        "Target.createTarget",  # open our own new tab (about:blank only)
        "Target.attachToTarget",  # talk to that tab
        "Target.closeTarget",  # close it again (only tabs this run opened)
        "Page.enable",  # receive load events
        "Page.navigate",  # load a URL on the platform's own host
        "Network.enable",  # see the JSON the page itself fetches
        "Network.getResponseBody",  # read that JSON
        "Runtime.evaluate",  # only the fixed READ_SCRIPTS below
        "Browser.getWindowForTarget",  # find our tab's window ...
        "Browser.setWindowBounds",  # ... to keep it minimized (windowState only)
    }
)

# Methods that must never be sent; listed so the tests can prove the guard refuses them.
KNOWN_WRITE_METHODS: tuple[str, ...] = (
    "Input.dispatchMouseEvent",
    "Input.dispatchKeyEvent",
    "Input.insertText",
    "Input.dispatchTouchEvent",
    "Runtime.callFunctionOn",
    "Runtime.compileScript",
    "DOM.setAttributeValue",
    "DOM.focus",
    "DOM.setFileInputFiles",
    "Network.getCookies",
    "Network.getAllCookies",
    "Network.setCookie",
    "Network.setExtraHTTPHeaders",
    "Storage.getCookies",
    "Storage.getStorageKeyForFrame",
    "Fetch.enable",
    "Fetch.fulfillRequest",
    "Page.reload",
    "Page.addScriptToEvaluateOnNewDocument",
    "Target.closeTarget#foreign",  # pseudo: closing a tab we did not open (tested separately)
)

# The only JavaScript the radar runs in a page. Each one reads, or scrolls the window.
READ_SCRIPTS: Mapping[str, str] = MappingProxyType(
    {
        "scroll": "window.scrollBy(0, Math.round(window.innerHeight * 0.9)); true",
        "page_state": (
            "JSON.stringify({"
            "url: String(document.location), "
            "title: document.title, "
            "visibility: document.visibilityState, "
            "text: (document.body ? document.body.innerText : '').slice(0, 40000), "
            "dialogs: Array.from(document.querySelectorAll('[role=dialog],[role=alertdialog],[role=alert]'))"
            ".map(function (d) { return (d.innerText || '').slice(0, 600); }).slice(0, 6)"
            "})"
        ),
        "page_html": "document.documentElement ? document.documentElement.outerHTML.slice(0, 4000000) : ''",
        "anchors": (
            "JSON.stringify(Array.from(document.querySelectorAll('a[href]')).slice(0, 4000)"
            ".map(function (a) { return [a.getAttribute('href'), (a.innerText || '').slice(0, 300)]; }))"
        ),
    }
)
_READ_SCRIPT_VALUES = frozenset(READ_SCRIPTS.values())

# Words that would mean a script changes the page or talks to the network. The tests scan
# READ_SCRIPTS for these; the guard only accepts the exact strings above anyway.
FORBIDDEN_JS_PATTERNS: tuple[str, ...] = (
    r"\.click\s*\(",
    r"\.submit\s*\(",
    r"dispatchEvent",
    r"\.focus\s*\(",
    r"\bfetch\s*\(",
    r"XMLHttpRequest",
    r"sendBeacon",
    r"\.value\s*=",
    r"setAttribute",
    r"document\.cookie",
    r"localStorage",
    r"sessionStorage",
    r"innerHTML\s*=",
    r"location\.(assign|replace|reload)",
    r"location(\.href)?\s*=(?!=)",
    r"window\.open\s*\(",
    r"postMessage",
    r"KeyboardEvent|MouseEvent|PointerEvent",
)

# Per-platform hosts a navigation may go to.
PLATFORM_HOSTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "instagram": ("www.instagram.com",),
        "threads": ("www.threads.com", "www.threads.net"),
        "linkedin": ("www.linkedin.com",),
        "facebook": ("www.facebook.com",),
        "x": ("x.com",),
    }
)

# URL parts that belong to an action (or a login/logout page) - never navigated to.
FORBIDDEN_URL_PATTERNS: tuple[str, ...] = (
    # a whole path segment that names an action, a login/logout page or settings
    r"(^|/)(intent|share|sharer(\.php)?|like|likes|follow|unfollow|comment|comments/add|reply|repost|"
    r"messages|messaging|direct|compose|composer|send|invite|connect|login|logout|accounts|checkpoint|"
    r"challenge|settings|ads|dialog|edit)(/|$|\?)",
    r"[?&](action|intent)=",
)


def check_navigation_url(platform: str, url: str) -> None:
    """Raise ActionNotAllowed unless ``url`` is a plain https page on the platform's host."""
    parts = urlsplit(url)
    hosts = PLATFORM_HOSTS.get(platform)
    if hosts is None:
        raise ActionNotAllowed(f"unknown platform {platform!r}")
    if parts.scheme != "https" or parts.hostname not in hosts:
        raise ActionNotAllowed(f"navigation outside {platform}'s hosts: {url}")
    path_and_query = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    for pattern in FORBIDDEN_URL_PATTERNS:
        if re.search(pattern, path_and_query, flags=re.IGNORECASE):
            raise ActionNotAllowed(f"navigation to an action/login URL refused: {url}")


@dataclass
class CallGuard:
    """Checks every CDP message. One per browser connection."""

    platform: str
    own_targets: set[str] = field(default_factory=set)
    refused: int = 0

    def check(self, method: str, params: Mapping[str, Any] | None) -> None:
        params = params or {}
        try:
            guard_cdp_call(method, params, platform=self.platform, own_targets=self.own_targets)
        except ActionNotAllowed:
            self.refused += 1
            raise


def guard_cdp_call(
    method: str, params: Mapping[str, Any], *, platform: str, own_targets: set[str]
) -> None:
    """The single choke point: raise ActionNotAllowed for anything but navigate/scroll/read."""
    if method not in ALLOWED_CDP_METHODS:
        raise ActionNotAllowed(f"CDP method not on the read-only allowlist: {method}")
    if method == "Runtime.evaluate":
        if params.get("expression") not in _READ_SCRIPT_VALUES:
            raise ActionNotAllowed("Runtime.evaluate only runs the fixed READ_SCRIPTS")
        extra = set(params) - {"expression", "returnByValue", "awaitPromise", "timeout"}
        if extra:
            raise ActionNotAllowed(f"Runtime.evaluate with unexpected options: {sorted(extra)}")
    elif method == "Target.createTarget":
        if params.get("url") != "about:blank":
            raise ActionNotAllowed("a new tab must start as about:blank")
    elif method == "Target.closeTarget":
        if params.get("targetId") not in own_targets:
            raise ActionNotAllowed("refusing to close a tab this run did not open")
    elif method == "Target.attachToTarget":
        if params.get("targetId") not in own_targets:
            raise ActionNotAllowed("refusing to attach to a tab this run did not open")
    elif method == "Page.navigate":
        check_navigation_url(platform, str(params.get("url", "")))
    elif method == "Browser.setWindowBounds":
        if params.get("bounds") != {"windowState": "minimized"}:
            raise ActionNotAllowed("window bounds may only be set to minimized")


# --------------------------------------------------------------------------------------
# 2. Rate limit: at most N page loads per platform per rolling hour, random 8-20 s waits
# --------------------------------------------------------------------------------------

MAX_LOADS_PER_HOUR = 40
WAIT_RANGE_S = (8.0, 20.0)


class PageLoadBudget:
    """Rolling one-hour page-load counter per platform, kept on disk so that separate runs
    inside the same hour share one budget."""

    def __init__(self, state_file: Path, platform: str, limit: int = MAX_LOADS_PER_HOUR,
                 clock=time.time) -> None:
        self.state_file = state_file
        self.platform = platform
        self.limit = min(limit, MAX_LOADS_PER_HOUR)  # a caller can lower it, never raise it
        self.clock = clock

    def _load(self) -> dict[str, list[float]]:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}

    def _recent(self, data: dict[str, list[float]]) -> list[float]:
        now = self.clock()
        return [t for t in data.get(self.platform, []) if now - t < 3600]

    def remaining(self) -> int:
        return max(0, self.limit - len(self._recent(self._load())))

    def take(self) -> None:
        data = self._load()
        recent = self._recent(data)
        if len(recent) >= self.limit:
            raise BudgetExhausted(f"{self.platform}: {self.limit} page loads used in the last hour")
        recent.append(self.clock())
        data[self.platform] = recent
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(data), encoding="utf-8")


def human_wait_seconds(rng: random.Random | None = None) -> float:
    rng = rng or random
    return rng.uniform(*WAIT_RANGE_S)


# --------------------------------------------------------------------------------------
# 3. Block / warning detection
# --------------------------------------------------------------------------------------

# Phrases that mean the platform is warning us. Matched in the title, dialogs, alerts and
# the top of the page. A false stop is the safe failure, so the list is generous.
WARNING_PHRASES: tuple[str, ...] = (
    "unusual activity",
    "suspicious activity",
    "automated behavior",
    "automated behaviour",
    "we restrict certain activity",
    "try again later",
    "please wait a few minutes",
    "temporarily blocked",
    "temporarily restricted",
    "action blocked",
    "you've been blocked",
    "you have been blocked",
    "account has been restricted",
    "your account has been",
    "confirm it's you",
    "confirm it is you",
    "confirm you're human",
    "verify you're human",
    "verify you are human",
    "security check",
    "captcha",
    "rate limit",
    "too many requests",
    "access denied",
    "let's do a quick security check",
    "we've detected",
    "we have detected",
    "help us confirm",
    "commercial use limit",
    "you've reached the",
    "restricted your account",
)

BLOCK_URL_PATTERNS: tuple[str, ...] = (
    r"/checkpoint",
    r"/challenge",
    r"captcha",
    r"/authwall",
    r"/login",
    r"/accounts/login",
    r"/suspended",
    r"/uas/",
)


def detect_block(*, status: int | None, final_url: str, title: str, dialogs: list[str],
                 top_text: str, api_statuses: list[int] | None = None) -> str | None:
    """Return a reason string when the page is a block or warning, else None."""
    if status in (403, 429):
        return f"HTTP {status} on the page"
    for code in api_statuses or []:
        if code == 429:
            return "HTTP 429 from the platform's API"
    path = urlsplit(final_url).path + "?" + urlsplit(final_url).query
    for pattern in BLOCK_URL_PATTERNS:
        if re.search(pattern, path, flags=re.IGNORECASE):
            return f"redirected to a login/checkpoint page ({final_url})"
    # A warning page is short; a results page is long and its posts may contain any words,
    # so the body text is only searched in full when the page is short.
    body = top_text if len(top_text or "") < 4000 else (top_text or "")[:400]
    haystacks = [title, *dialogs, body]
    for hay in haystacks:
        low = (hay or "").lower()
        for phrase in WARNING_PHRASES:
            if phrase in low:
                return f"warning text on the page: {phrase!r}"
    return None


# --------------------------------------------------------------------------------------
# 4. Run log: every browser action, every block; the summary counts write actions
# --------------------------------------------------------------------------------------

READ_ACTIONS = frozenset(
    {"open_tab", "navigate", "scroll", "read", "close_tab", "minimize_window",
     "http_get_website", "qwen_call"}
)


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class RunLog:
    """JSON-lines log of one run. ``write_actions`` in the summary counts every action
    that was not a read; the CDP guard makes that number 0 by construction, and every
    refused attempt is logged as ``refused_action``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.counts: dict[str, int] = {}
        self.write_actions = 0
        self.refused_actions = 0
        self.blocks: list[dict[str, str]] = []
        self.page_loads: dict[str, int] = {}

    def _emit(self, record: dict[str, Any]) -> None:
        record = {"at": utc_now_iso(), **record}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def action(self, platform: str, action: str, **detail: Any) -> None:
        self.counts[action] = self.counts.get(action, 0) + 1
        if action not in READ_ACTIONS:
            self.write_actions += 1
        if action == "navigate":
            self.page_loads[platform] = self.page_loads.get(platform, 0) + 1
        self._emit({"event": "action", "platform": platform, "action": action, **detail})

    def refused(self, platform: str, method: str, why: str) -> None:
        self.refused_actions += 1
        self._emit({"event": "refused_action", "platform": platform, "method": method, "why": why})

    def block(self, platform: str, reason: str, url: str) -> None:
        self.blocks.append({"platform": platform, "reason": reason, "url": url})
        self._emit({"event": "platform_stopped", "platform": platform, "reason": reason, "url": url})

    def note(self, platform: str, message: str, **detail: Any) -> None:
        self._emit({"event": "note", "platform": platform, "message": message, **detail})

    def summary(self, **extra: Any) -> dict[str, Any]:
        record = {
            "event": "summary",
            "write_actions": self.write_actions,
            "refused_actions": self.refused_actions,
            "action_counts": self.counts,
            "page_loads": self.page_loads,
            "platforms_stopped": self.blocks,
            **extra,
        }
        self._emit(record)
        return record
