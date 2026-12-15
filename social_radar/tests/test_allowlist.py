"""The radar may only navigate, scroll and read. These tests prove the guard refuses
everything else, before anything reaches the browser."""

import asyncio
import json
import re
from pathlib import Path

import pytest

from social_radar import safety
from social_radar.browse import SafeSession
from social_radar.cdp import OwnTab, PageResult
from social_radar.safety import (
    ALLOWED_CDP_METHODS,
    FORBIDDEN_JS_PATTERNS,
    KNOWN_WRITE_METHODS,
    READ_SCRIPTS,
    ActionNotAllowed,
    BudgetExhausted,
    PageLoadBudget,
    PlatformBlocked,
    RunLog,
    check_navigation_url,
    detect_block,
    guard_cdp_call,
    human_wait_seconds,
)

PKG = Path(__file__).resolve().parents[1]
OWN = {"T-OWN"}


def call(method, params=None, platform="instagram"):
    guard_cdp_call(method, params or {}, platform=platform, own_targets=OWN)


def test_allowlist_is_exactly_the_read_only_set():
    assert ALLOWED_CDP_METHODS == {
        "Target.createTarget", "Target.attachToTarget", "Target.closeTarget", "Page.enable",
        "Page.navigate", "Network.enable", "Network.getResponseBody", "Runtime.evaluate",
        "Browser.getWindowForTarget", "Browser.setWindowBounds",
    }


@pytest.mark.parametrize("method", [m for m in KNOWN_WRITE_METHODS if "#" not in m])
def test_write_methods_are_refused(method):
    with pytest.raises(ActionNotAllowed):
        call(method, {})


@pytest.mark.parametrize("method", ["Input.dispatchMouseEvent", "Runtime.callFunctionOn", "Network.getAllCookies",
                                    "Storage.getCookies", "Page.reload", "DOM.focus", "Emulation.setUserAgentOverride"])
def test_any_method_off_the_list_is_refused(method):
    with pytest.raises(ActionNotAllowed):
        call(method, {"x": 1})


def test_only_fixed_read_scripts_may_run():
    for script in READ_SCRIPTS.values():
        call("Runtime.evaluate", {"expression": script, "returnByValue": True})
    for evil in ("document.querySelector('[aria-label=Like]').click()",
                 "fetch('/api/v1/web/likes/1/like/', {method: 'POST'})",
                 READ_SCRIPTS["scroll"] + ";document.forms[0].submit()"):
        with pytest.raises(ActionNotAllowed):
            call("Runtime.evaluate", {"expression": evil})
    with pytest.raises(ActionNotAllowed):  # no extra options such as a different context
        call("Runtime.evaluate", {"expression": READ_SCRIPTS["scroll"], "contextId": 3})


@pytest.mark.parametrize("name", sorted(READ_SCRIPTS))
def test_read_scripts_contain_no_write_code(name):
    for pattern in FORBIDDEN_JS_PATTERNS:
        assert not re.search(pattern, READ_SCRIPTS[name]), (name, pattern)


def test_tabs_only_own_and_blank():
    call("Target.createTarget", {"url": "about:blank", "background": True})
    with pytest.raises(ActionNotAllowed):
        call("Target.createTarget", {"url": "https://www.instagram.com/"})
    call("Target.closeTarget", {"targetId": "T-OWN"})
    with pytest.raises(ActionNotAllowed):
        call("Target.closeTarget", {"targetId": "OWNER-TAB"})
    with pytest.raises(ActionNotAllowed):
        call("Target.attachToTarget", {"targetId": "OWNER-TAB", "flatten": True})


def test_window_may_only_be_minimized():
    call("Browser.setWindowBounds", {"windowId": 1, "bounds": {"windowState": "minimized"}})
    with pytest.raises(ActionNotAllowed):
        call("Browser.setWindowBounds", {"windowId": 1, "bounds": {"windowState": "normal"}})


@pytest.mark.parametrize("platform,url", [
    ("instagram", "https://www.instagram.com/explore/search/keyword/?q=%23dmtoorder"),
    ("instagram", "https://www.instagram.com/test_home_bakery/"),
    ("instagram", "https://www.instagram.com/likeable_cakes/"),  # handle that starts with "like"
    ("threads", "https://www.threads.com/search?q=dm%20to%20order&serp_type=default"),
    ("threads", "https://www.threads.com/@sample_paint_kits"),
    ("linkedin", "https://www.linkedin.com/search/results/content/?keywords=agency"),
])
def test_navigation_allowed(platform, url):
    check_navigation_url(platform, url)


@pytest.mark.parametrize("platform,url", [
    ("instagram", "http://www.instagram.com/x/"),  # not https
    ("instagram", "https://evil.example/www.instagram.com/"),
    ("instagram", "https://www.instagram.com/accounts/login/"),
    ("instagram", "https://www.instagram.com/direct/inbox/"),
    ("instagram", "https://www.instagram.com/p/AAA111/like/"),
    ("threads", "https://www.threads.com/intent/post?text=hi"),
    ("threads", "https://www.threads.com/@x/post/1/repost"),
    ("x", "https://x.com/intent/like?tweet_id=1"),
    ("x", "https://x.com/compose/post"),
    ("linkedin", "https://www.linkedin.com/messaging/"),
    ("linkedin", "https://www.linkedin.com/in/someone/edit/"),
    ("facebook", "https://www.facebook.com/sharer.php?u=x"),
    ("facebook", "https://www.facebook.com/dialog/send?app_id=1"),
    ("facebook", "https://www.facebook.com/somepage?action=follow"),
    ("nope", "https://www.instagram.com/"),
])
def test_navigation_refused(platform, url):
    with pytest.raises(ActionNotAllowed):
        check_navigation_url(platform, url)


def test_source_never_names_a_write_method_outside_safety_py():
    banned = [r"Input\.", r"callFunctionOn", r"\bDOM\.", r"Storage\.", r"getCookies", r"getAllCookies",
              r"setCookie", r"Fetch\.", r"\.click\(", r"\.fill\(", r"\.type\(", r"\.press\(",
              r"browser_save_state", r"storage_state", r"9222"]
    for path in PKG.rglob("*.py"):
        if "tests" in path.parts or path.name == "safety.py":
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in banned:
            assert not re.search(pattern, text), f"{path.name} mentions {pattern}"


def test_port_9222_is_never_used(tmp_path):
    with pytest.raises(ActionNotAllowed):
        OwnTab(port=9222, platform="instagram", runlog=RunLog(tmp_path / "l.jsonl"), capture_patterns=[])


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(json.loads(msg))


async def test_refused_call_never_reaches_the_browser_and_is_logged(tmp_path):
    log = RunLog(tmp_path / "run.jsonl")
    tab = OwnTab(port=9444, platform="instagram", runlog=log, capture_patterns=[])
    tab._ws = FakeWs()
    with pytest.raises(ActionNotAllowed):
        await tab._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 1, "y": 1})
    with pytest.raises(ActionNotAllowed):
        await tab._send("Runtime.evaluate", {"expression": "document.body.click()"})
    assert tab._ws.sent == []
    assert log.refused_actions == 2
    events = [json.loads(line) for line in (tmp_path / "run.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == ["refused_action", "refused_action"]


def test_runlog_counts_write_actions(tmp_path):
    log = RunLog(tmp_path / "run.jsonl")
    for action in ("open_tab", "navigate", "scroll", "read", "close_tab"):
        log.action("instagram", action)
    assert log.summary()["write_actions"] == 0
    log.action("instagram", "like")  # anything not a read is counted, never hidden
    assert log.write_actions == 1


@pytest.mark.parametrize("kwargs,expected", [
    ({"status": 429}, "429"),
    ({"status": 403}, "403"),
    ({"api_statuses": [200, 429]}, "429"),
    ({"final_url": "https://www.instagram.com/challenge/?next=/"}, "checkpoint"),
    ({"final_url": "https://www.linkedin.com/authwall?trk=x"}, "checkpoint"),
    ({"final_url": "https://www.instagram.com/accounts/login/?next=%2F"}, "checkpoint"),
    ({"dialogs": ["Try Again Later\nWe restrict certain activity to protect our community."]}, "warning text"),
    ({"title": "Security check"}, "security check"),
    ({"top_text": "We noticed unusual activity from your account."}, "unusual activity"),
])
def test_blocks_are_detected(kwargs, expected):
    base = {"status": 200, "final_url": "https://www.instagram.com/x/", "title": "Instagram", "dialogs": [],
            "top_text": "", "api_statuses": []}
    base.update(kwargs)
    reason = detect_block(**base)
    assert reason and expected in reason.lower().replace("login/checkpoint", "checkpoint")


def test_long_results_page_mentioning_captcha_in_a_post_is_not_a_block():
    text = "Search results\n" + ("A post about cakes. " * 300) + " my captcha joke"
    assert detect_block(status=200, final_url="https://www.threads.com/search?q=x", title="Threads",
                        dialogs=[], top_text=text) is None


def test_page_load_budget_is_40_per_hour_and_cannot_be_raised(tmp_path):
    now = [1_000_000.0]
    budget = PageLoadBudget(tmp_path / "b.json", "instagram", limit=500, clock=lambda: now[0])
    assert budget.limit == 40
    for _ in range(40):
        budget.take()
    with pytest.raises(BudgetExhausted):
        budget.take()
    other = PageLoadBudget(tmp_path / "b.json", "threads", clock=lambda: now[0])
    other.take()  # separate platform, separate budget
    now[0] += 3601
    assert budget.remaining() == 40


def test_waits_are_8_to_20_seconds():
    import random

    rng = random.Random(1)
    values = [human_wait_seconds(rng) for _ in range(500)]
    assert min(values) >= 8 and max(values) <= 20


class FakeTab:
    def __init__(self, state):
        self._state = state
        self.navigated = []

    async def navigate(self, url):
        self.navigated.append(url)
        return PageResult(url=url, status=200)

    async def state(self):
        return self._state


async def test_safe_session_stops_platform_on_warning(tmp_path, monkeypatch):
    monkeypatch.setattr("social_radar.browse.OUT_DIR", tmp_path)
    log = RunLog(tmp_path / "run.jsonl")
    session = SafeSession(platform="instagram", port=9444, runlog=log, capture_patterns=[],
                          sleep=lambda s: asyncio.sleep(0))
    session.tab = FakeTab({"url": "https://www.instagram.com/x/", "title": "Instagram",
                           "dialogs": ["Try Again Later"], "text": "Try Again Later"})
    with pytest.raises(PlatformBlocked):
        await session.load("https://www.instagram.com/x/")
    assert log.blocks and log.blocks[0]["platform"] == "instagram"


async def test_safe_session_waits_before_each_load(tmp_path, monkeypatch):
    monkeypatch.setattr("social_radar.browse.OUT_DIR", tmp_path)
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    session = SafeSession(platform="threads", port=9444, runlog=RunLog(tmp_path / "r.jsonl"),
                          capture_patterns=[], sleep=fake_sleep)
    session.tab = FakeTab({"url": "https://www.threads.com/@a", "title": "Threads", "dialogs": [],
                           "text": "x" * 5000})
    await session.load("https://www.threads.com/@a")
    await session.load("https://www.threads.com/@b")
    assert len(waits) == 2 and all(8 <= w <= 20 for w in waits)


def test_safety_module_exports_documented_names():
    assert safety.MAX_LOADS_PER_HOUR == 40
    assert safety.WAIT_RANGE_S == (8.0, 20.0)
