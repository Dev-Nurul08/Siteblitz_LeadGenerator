r"""
Start the leads service (backend/leads_service/app.py) on 127.0.0.1:8731.

    .venv\Scripts\python.exe scripts\serve_leads_api.py            (foreground)
    scripts\leads_api\start-leads-api.ps1                          (background, pid file, log)

The key LEADS_SYNC_KEY is read from the environment or from %LOCALAPPDATA%\SiteBlitzLeadGen\leads-sync.env
(`scripts\leads_api\make-key.ps1` writes that file; the key is never printed). The service binds loopback only: the
website reaches it through a named Cloudflare tunnel (docs/LEADS-API.md), never through an open port.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from backend.leads_service.push import load_env_file, local_dir  # noqa: E402

HOST = "127.0.0.1"          # loopback only, on purpose
PORT = 8731


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--env-file", type=Path, default=local_dir() / "leads-sync.env")
    args = ap.parse_args()
    load_env_file(args.env_file)
    key = os.environ.get("LEADS_SYNC_KEY", "")
    if len(key) < 32:
        print("LEADS_SYNC_KEY is missing or shorter than 32 characters: the service will answer 503 until it is set "
              f"(env file: {args.env_file}). Run scripts\\leads_api\\make-key.ps1.", file=sys.stderr)
    from backend.leads_service.app import create_app
    # the row budget of the day lives next to the key file, so a restart does not give a leaked key a fresh budget
    def stamp(text: str) -> None:
        # flush: stdout is a file here, and a buffered line would still be missing after a kill
        print(time.strftime("%Y-%m-%dT%H:%M:%S%z"), text, flush=True)

    # on_stop: uvicorn re-raises the signal it was stopped with once it has shut down, which ends the process before any code
    # after uvicorn.run(); the app's shutdown hook is the one place that still runs. (A kill, e.g. `-Stop`, writes no line.)
    app = create_app(warm=True, budget_path=local_dir() / "leads-budget.json", on_stop=lambda: stamp("leads service stopped"))

    # access log off: the query string can carry a business name; the service writes only start / stop lines
    stamp(f"leads service starting on {HOST}:{args.port} (pid {os.getpid()})")
    uvicorn.run(app, host=HOST, port=args.port, log_level="warning", access_log=False, workers=1, timeout_keep_alive=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
