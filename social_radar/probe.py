"""Developer probe: load one page (plus optional scrolls) through the safe session and save
the JSON the page fetched, so parsers can be written and tested against real shapes.
Output: out/probe/<platform>-<time>/ (gitignored)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from .browse import SafeSession
from .config import DEFAULT_PORTS, OUT_DIR
from .safety import RunLog


async def probe(platform: str, url: str, scrolls: int, capture: list[str], port: int | None) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = OUT_DIR / "probe" / f"{platform}-{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    runlog = RunLog(folder / "run.log.jsonl")
    index = []
    n = 0
    async with SafeSession(platform=platform, port=port or DEFAULT_PORTS[platform],
                           runlog=runlog, capture_patterns=capture) as session:
        result, state = await session.load(url)
        batches = [("load", result, state)]
        for _ in range(scrolls):
            r, s = await session.scroll()
            batches.append(("scroll", r, s))
        html = await session.tab.html()
        (folder / "page.html").write_text(html, encoding="utf-8")
        for step, res, st in batches:
            (folder / f"state-{step}-{n}.json").write_text(json.dumps(st, ensure_ascii=False, indent=1),
                                                         encoding="utf-8")
            for resp in res.responses:
                n += 1
                name = f"{n:03d}.txt"
                (folder / name).write_text(resp.body, encoding="utf-8")
                index.append({"file": name, "step": step, "url": resp.url, "status": resp.status,
                              "mime": resp.mime, "bytes": len(resp.body)})
    (folder / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    runlog.summary()
    return str(folder)
