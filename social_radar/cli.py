"""Command line: python -m social_radar <run|score|import|stub-server|probe> ..."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PLATFORMS_READY = ("instagram", "threads", "linkedin", "facebook", "x")


def _ports(values: list[str]) -> dict[str, int]:
    out = {}
    for v in values:
        name, _, port = v.partition("=")
        out[name.strip()] = int(port)
    return out


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="python -m social_radar")
    sub = parser.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="collect + score + write drafts")
    r.add_argument("--platforms", default="instagram,threads",
                   help=f"comma list from {','.join(PLATFORMS_READY)}")
    r.add_argument("--max-loads", type=int, default=40,
                   help="page loads per platform in this rolling hour (never more than 40)")
    r.add_argument("--searches", action="append", default=[],
                   help="platform=N search pages (rest of the budget goes to profiles)")
    r.add_argument("--min-score", type=int, default=60)
    r.add_argument("--queries-file")
    r.add_argument("--port", action="append", default=[], help="platform=port, e.g. facebook=9446")
    r.add_argument("--no-website-check", action="store_true")
    r.add_argument("--max-drafts", type=int, default=0,
                   help="stop loading pages once this many drafts >= min-score are kept (0 = no target)")
    r.add_argument("--country", default="", help="keep only drafts whose data states this country")
    r.add_argument("--no-website", action="store_true",
                   help="skip accounts that link a working website of their own")

    s = sub.add_parser("score", help="score a raw-<runId>.jsonl again (after Qwen was offline)")
    s.add_argument("--raw", required=True)
    s.add_argument("--min-score", type=int, default=60)

    i = sub.add_parser("import", help="POST drafts to <site>/api/marketing/import")
    i.add_argument("--url", required=True, help="site base URL, e.g. https://siteblitz.in")
    i.add_argument("--file", required=True)
    i.add_argument("--dry-run", action="store_true", help="print the payload, send nothing")

    st = sub.add_parser("stub-server", help="local stand-in for /api/marketing/import (127.0.0.1)")
    st.add_argument("--port", type=int, default=8813)

    p = sub.add_parser("probe", help="load one page and save the JSON it fetched (developer tool)")
    p.add_argument("--platform", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--scrolls", type=int, default=0)
    p.add_argument("--capture", action="append", default=[],
                   help="regex of response URLs to save (repeatable)")
    p.add_argument("--port", type=int)

    args = parser.parse_args(argv)

    if args.cmd == "run":
        from .pipeline import load_queries, run

        platforms = [x.strip() for x in args.platforms.split(",") if x.strip()]
        bad = [x for x in platforms if x not in PLATFORMS_READY]
        if bad:
            parser.error(f"no collector for {bad}")
        searches = {"instagram": 8, "threads": 12, "linkedin": 40, "facebook": 8, "x": 40}
        searches.update(_ports(args.searches))
        summary = asyncio.run(run(platforms, load_queries(args.queries_file),
                                  max_loads=min(40, args.max_loads), search_loads=searches,
                                  min_score=args.min_score, ports=_ports(args.port),
                                  check_sites=not args.no_website_check,
                                  max_drafts=max(0, args.max_drafts), country=args.country.strip(),
                                  no_website=args.no_website))
        print(json.dumps(summary, indent=1, ensure_ascii=False))
        return 0

    if args.cmd == "score":
        from .pipeline import rescore

        summary = asyncio.run(rescore(Path(args.raw), min_score=args.min_score))
        print(json.dumps(summary, indent=1, ensure_ascii=False))
        return 0

    if args.cmd == "import":
        from .config import load_secrets
        from .importer import run_import

        return run_import(args.url, Path(args.file), load_secrets().import_key, dry_run=args.dry_run)

    if args.cmd == "stub-server":
        from .config import OUT_DIR, load_secrets
        from .stub_server import make_server

        key = load_secrets().import_key
        if not key:
            print("set MARKETING_IMPORT_KEY in social_radar/.env first")
            return 1
        server = make_server(args.port, key, OUT_DIR / "stub-received.jsonl")
        print(f"stub listening on http://127.0.0.1:{args.port}/api/marketing/import (Ctrl+C stops)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.cmd == "probe":
        from .probe import probe

        folder = asyncio.run(probe(args.platform, args.url, args.scrolls,
                                   args.capture or [r"graphql|/api/|voyager"], args.port))
        print(folder)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
