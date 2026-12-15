"""A minimal Chrome DevTools Protocol client for the owner's logged-in browsers.

Why hand-written and not Scrapling/Playwright: the radar must prove in code and in a test
that it can only navigate, scroll and read. Here every outgoing message goes through
``safety.CallGuard.check`` - one choke point with an allowlist - and the client only ever
touches the one tab it opened itself (Playwright's connect_over_cdp attaches to every
open tab of the owner). It needs nothing beyond ``websockets`` and ``httpx``.

Sign-in discovery for the brief was done with Scrapling's browser_open (cdp_url,
new_context=false); see README.md.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from websockets.asyncio.client import connect as ws_connect

from .safety import FORBIDDEN_PORTS, READ_SCRIPTS, ActionNotAllowed, CallGuard, RunLog

MAX_BODY_BYTES = 6_000_000


@dataclass
class CapturedResponse:
    url: str
    status: int
    mime: str
    body: str


@dataclass
class PageResult:
    url: str
    status: int | None
    responses: list[CapturedResponse] = field(default_factory=list)
    api_statuses: list[int] = field(default_factory=list)


class CdpError(RuntimeError):
    pass


class OwnTab:
    """One tab this run opens in a logged-in browser, closes again at the end."""

    def __init__(self, *, port: int, platform: str, runlog: RunLog,
                 capture_patterns: list[str], timeout_s: float = 45.0) -> None:
        if port in FORBIDDEN_PORTS:
            raise ActionNotAllowed(f"port {port} is never used by the radar")
        self.port = port
        self.platform = platform
        self.runlog = runlog
        self.guard = CallGuard(platform=platform)
        self.capture_res = [re.compile(p) for p in capture_patterns]
        self.timeout_s = timeout_s
        self._ws = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self.target_id: str | None = None
        self.session_id: str | None = None
        self._load_event = asyncio.Event()
        self._main_frame: str | None = None
        self._main_status: int | None = None
        self._requests: dict[str, dict[str, Any]] = {}
        self._body_tasks: list[asyncio.Task] = []
        self._captured: list[CapturedResponse] = []
        self._api_statuses: list[int] = []
        self._inflight = 0
        self._last_activity = 0.0

    # ---- low level -------------------------------------------------------------------

    async def _send(self, method: str, params: dict[str, Any] | None = None,
                    *, session: bool = True) -> dict[str, Any]:
        try:
            self.guard.check(method, params)
        except ActionNotAllowed as exc:
            self.runlog.refused(self.platform, method, str(exc))
            raise
        self._next_id += 1
        msg: dict[str, Any] = {"id": self._next_id, "method": method, "params": params or {}}
        if session and self.session_id:
            msg["sessionId"] = self.session_id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[self._next_id] = fut
        assert self._ws is not None
        await self._ws.send(json.dumps(msg))
        try:
            reply = await asyncio.wait_for(fut, timeout=self.timeout_s)
        finally:
            self._pending.pop(msg["id"], None)
        if "error" in reply:
            raise CdpError(f"{method}: {reply['error']}")
        return reply.get("result", {})

    async def _read_loop(self) -> None:
        assert self._ws is not None
        async for raw in self._ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self._pending.get(msg["id"])
                if fut and not fut.done():
                    fut.set_result(msg)
                continue
            if msg.get("sessionId") != self.session_id:
                continue  # events of other tabs are none of our business
            self._on_event(msg.get("method", ""), msg.get("params", {}))

    def _on_event(self, method: str, p: dict[str, Any]) -> None:
        loop = asyncio.get_running_loop()
        if method == "Page.loadEventFired":
            self._load_event.set()
        elif method == "Network.requestWillBeSent":
            self._inflight += 1
            self._last_activity = loop.time()
        elif method == "Network.responseReceived":
            resp = p.get("response", {})
            rid = p.get("requestId")
            status = int(resp.get("status") or 0)
            if p.get("type") == "Document" and p.get("frameId") == self._main_frame:
                self._main_status = status
            if p.get("type") in ("XHR", "Fetch"):
                self._api_statuses.append(status)
                if status in (403, 429):
                    self.runlog.note(self.platform, f"API answered HTTP {status}",
                                     url=resp.get("url", "")[:200])
            self._requests[rid] = {"url": resp.get("url", ""), "status": status,
                                   "mime": resp.get("mimeType", ""), "type": p.get("type")}
            self._last_activity = loop.time()
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self._inflight = max(0, self._inflight - 1)
            self._last_activity = loop.time()
            rid = p.get("requestId")
            info = self._requests.get(rid)
            if method == "Network.loadingFinished" and info and self._wanted(info):
                self._body_tasks.append(asyncio.create_task(self._grab_body(rid, info)))

    def _wanted(self, info: dict[str, Any]) -> bool:
        if info["type"] not in ("XHR", "Fetch", "Document"):
            return False
        return any(r.search(info["url"]) for r in self.capture_res)

    async def _grab_body(self, rid: str, info: dict[str, Any]) -> None:
        try:
            res = await self._send("Network.getResponseBody", {"requestId": rid})
        except (CdpError, asyncio.TimeoutError):
            return
        body = res.get("body", "")
        if res.get("base64Encoded"):
            try:
                body = base64.b64decode(body).decode("utf-8", "replace")
            except ValueError:
                return
        if len(body) > MAX_BODY_BYTES:
            body = body[:MAX_BODY_BYTES]
        self._captured.append(CapturedResponse(info["url"], info["status"], info["mime"], body))

    # ---- public: open / navigate / scroll / read / close -----------------------------

    async def open(self) -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            info = (await client.get(f"http://127.0.0.1:{self.port}/json/version")).json()
        self._ws = await ws_connect(info["webSocketDebuggerUrl"], max_size=64 * 1024 * 1024,
                                    ping_interval=None, open_timeout=15)
        self._reader = asyncio.create_task(self._read_loop())
        # background=True: do not steal focus from the owner's tabs.
        res = await self._send("Target.createTarget", {"url": "about:blank", "background": True},
                               session=False)
        self.target_id = res["targetId"]
        self.guard.own_targets.add(self.target_id)
        self.runlog.action(self.platform, "open_tab", port=self.port, target=self.target_id[:8])
        res = await self._send("Target.attachToTarget",
                               {"targetId": self.target_id, "flatten": True}, session=False)
        self.session_id = res["sessionId"]
        await self._send("Page.enable")
        await self._send("Network.enable", {"maxTotalBufferSize": 50_000_000,
                                            "maxResourceBufferSize": 10_000_000})
        await self.minimize()

    async def minimize(self) -> None:
        try:
            win = await self._send("Browser.getWindowForTarget", {"targetId": self.target_id},
                                   session=False)
            if win.get("bounds", {}).get("windowState") != "minimized":
                await self._send("Browser.setWindowBounds",
                                 {"windowId": win["windowId"], "bounds": {"windowState": "minimized"}},
                                 session=False)
                self.runlog.action(self.platform, "minimize_window")
        except CdpError:
            pass

    async def _settle(self, quiet_s: float = 2.5, max_s: float = 15.0) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        while loop.time() - start < max_s:
            await asyncio.sleep(0.5)
            if loop.time() - self._last_activity >= quiet_s:
                break
        if self._body_tasks:
            await asyncio.wait(self._body_tasks, timeout=15)

    def _take_captured(self) -> tuple[list[CapturedResponse], list[int]]:
        captured, self._captured = self._captured, []
        statuses, self._api_statuses = self._api_statuses, []
        self._body_tasks = [t for t in self._body_tasks if not t.done()]
        return captured, statuses

    async def navigate(self, url: str) -> PageResult:
        self._take_captured()
        self._load_event.clear()
        self._main_status = None
        self._last_activity = asyncio.get_running_loop().time()
        res = await self._send("Page.navigate", {"url": url})
        self._main_frame = res.get("frameId")
        self.runlog.action(self.platform, "navigate", url=url)
        try:
            await asyncio.wait_for(self._load_event.wait(), timeout=40)
        except asyncio.TimeoutError:
            self.runlog.note(self.platform, "load event timeout", url=url)
        await self._settle()
        captured, statuses = self._take_captured()
        return PageResult(url=url, status=self._main_status, responses=captured,
                          api_statuses=statuses)

    async def scroll(self) -> PageResult:
        self._take_captured()
        self._last_activity = asyncio.get_running_loop().time()
        await self._send("Runtime.evaluate", {"expression": READ_SCRIPTS["scroll"],
                                              "returnByValue": True})
        self.runlog.action(self.platform, "scroll")
        await self._settle()
        captured, statuses = self._take_captured()
        return PageResult(url="", status=None, responses=captured, api_statuses=statuses)

    async def _eval(self, name: str) -> Any:
        res = await self._send("Runtime.evaluate", {"expression": READ_SCRIPTS[name],
                                                    "returnByValue": True})
        self.runlog.action(self.platform, "read", what=name)
        return res.get("result", {}).get("value")

    async def state(self) -> dict[str, Any]:
        raw = await self._eval("page_state")
        try:
            return json.loads(raw or "{}")
        except ValueError:
            return {}

    async def html(self) -> str:
        return str(await self._eval("page_html") or "")

    async def anchors(self) -> list[list[str]]:
        raw = await self._eval("anchors")
        try:
            return json.loads(raw or "[]")
        except ValueError:
            return []

    async def close(self) -> None:
        try:
            if self.target_id and self._ws is not None:
                await self._send("Target.closeTarget", {"targetId": self.target_id}, session=False)
                self.runlog.action(self.platform, "close_tab", target=self.target_id[:8])
        finally:
            for t in self._body_tasks:
                t.cancel()
            if self._ws is not None:
                await self._ws.close()
            if self._reader is not None:
                self._reader.cancel()
