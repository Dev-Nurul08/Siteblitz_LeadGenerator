"""A safe browsing session per platform: own tab + page-load budget + random waits +
block detection after every load and scroll. Collectors only use this class."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from .cdp import OwnTab, PageResult
from .config import OUT_DIR
from .safety import (
    PageLoadBudget,
    PlatformBlocked,
    RunLog,
    detect_block,
    human_wait_seconds,
)


class SafeSession:
    def __init__(self, *, platform: str, port: int, runlog: RunLog, capture_patterns: list[str],
                 max_loads: int = 40, rng: random.Random | None = None,
                 sleep=asyncio.sleep) -> None:
        self.platform = platform
        self.runlog = runlog
        self.tab = OwnTab(port=port, platform=platform, runlog=runlog,
                          capture_patterns=capture_patterns)
        # one file per platform, so two runs on different platforms never overwrite each other
        self.budget = PageLoadBudget(OUT_DIR / f"page_load_budget-{platform}.json", platform,
                                     limit=max_loads)
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.page_errors_in_row = 0
        self.last_state: dict[str, Any] = {}

    async def __aenter__(self) -> SafeSession:
        await self.tab.open()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.tab.close()

    async def _wait(self) -> None:
        await self.sleep(human_wait_seconds(self.rng))

    def remaining_loads(self) -> int:
        return self.budget.remaining()

    async def load(self, url: str) -> tuple[PageResult, dict[str, Any]]:
        self.budget.take()  # raises BudgetExhausted when the hour's loads are used
        await self._wait()
        result = await self.tab.navigate(url)
        state = await self.tab.state()
        self.last_state = state
        self._check(result, state, url)
        return result, state

    async def scroll(self) -> tuple[PageResult, dict[str, Any]]:
        await self._wait()
        result = await self.tab.scroll()
        state = await self.tab.state()
        self.last_state = state
        self._check(result, state, state.get("url", ""))
        return result, state

    def _check(self, result: PageResult, state: dict[str, Any], url: str) -> None:
        reason = detect_block(
            status=result.status,
            final_url=state.get("url", result.url or url),
            title=state.get("title", ""),
            dialogs=state.get("dialogs", []) or [],
            top_text=state.get("text", ""),
            api_statuses=result.api_statuses,
        )
        if reason:
            self.runlog.block(self.platform, reason, state.get("url", url))
            raise PlatformBlocked(self.platform, reason, url)
        text = (state.get("text") or "")[:600].lower()
        if "something went wrong" in text or "page couldn't load" in (state.get("title") or "").lower():
            self.page_errors_in_row += 1
            self.runlog.note(self.platform, "page error shown", url=url)
            if self.page_errors_in_row >= 2:
                reason = "two page errors in a row (possible soft block)"
                self.runlog.block(self.platform, reason, url)
                raise PlatformBlocked(self.platform, reason, url)
        else:
            self.page_errors_in_row = 0
