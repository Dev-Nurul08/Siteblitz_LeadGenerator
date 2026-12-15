"""
Production dashboard: the API and the built frontend (frontend/dist) from one process, with the owner sign-in on.

    .venv\\Scripts\\python.exe scripts\\serve_dashboard.py          (the logon task runs it with pythonw.exe)
        --port 8730  --host 127.0.0.1 --host 100.71.173.21  --db <sqlite file>

Address  http://127.0.0.1:8730/ on this PC and http://desktop-ejj0kne-1.tail753754.ts.net:8730/ inside the tailnet
         (Tailscale MagicDNS of 100.71.173.21). Bound to exactly these addresses, never 0.0.0.0, never Funnel.
Sign-in  always on (create_app(require_auth=True)). The first start creates the owner account and writes the generated
         password to %LOCALAPPDATA%\\SiteBlitzLeadGen\\FIRST-PASSWORD.txt (backend.app.auth_cli init); it is not logged.
Data     <repo>\\siteblitz_leads.db unless --db is given (or DATABASE_URL is set and --db is not).
Tailscale can come up after logon or drop and return. Every 15 s the script checks each address; when one appears or
         disappears, it restarts the server (about a second) on the addresses that exist. 127.0.0.1 is always served.
Logs     %LOCALAPPDATA%\\SiteBlitzLeadGen\\logs\\dashboard.log (pythonw has no console; > 5 MB is moved to .log.1).
Exit     0 stopped (Ctrl+C), 2 the port is taken on 127.0.0.1 (already running?) or there is no built frontend.
Autostart: scripts\\dashboard\\register-dashboard-task.ps1 (Task Scheduler, at logon, no admin).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_HOSTS = ["127.0.0.1", "100.71.173.21"]
DEFAULT_PORT = 8730
CHECK_SECONDS = 15


def log(message: str) -> None:
    print(f"{datetime.now().isoformat(timespec='seconds')} serve_dashboard {message}", flush=True)


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "SiteBlitzLeadGen" / "logs"


def redirect_output() -> None:
    """pythonw.exe gives no stdout/stderr; uvicorn, structlog and print all need one."""
    from backend.app.auth import ensure_dir  # not mkdir: Store Python would hide the folder in its package cache

    folder = log_dir()
    ensure_dir(folder)
    path = folder / "dashboard.log"
    if path.exists() and path.stat().st_size > 5_000_000:
        os.replace(path, path.with_suffix(".log.1"))
    handle = open(path, "a", encoding="utf-8", errors="backslashreplace", buffering=1)
    sys.stdout = sys.stderr = handle


def address_exists(host: str) -> bool:
    """True when this PC currently has the address (a bind to a free port on it works)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, 0))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def bind(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Windows: no other process may bind the same address+port while this one holds it (SO_REUSEADDR would allow it).
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind((host, port))
    sock.listen(2048)
    return sock


class PortTaken(Exception):
    pass


async def serve(app, hosts: list[str], port: int) -> None:
    import uvicorn

    while True:
        present = [h for h in hosts if h == "127.0.0.1" or address_exists(h)]
        sockets, served = [], []
        for host in hosts:
            if host not in present:
                log(f"address {host} not present (Tailscale down?) - serving without it, checking every {CHECK_SECONDS} s")
                continue
            try:
                sockets.append(bind(host, port))
                served.append(host)
            except OSError as exc:
                if host == "127.0.0.1":
                    for s in sockets:
                        s.close()
                    raise PortTaken(f"{host}:{port} is taken ({exc}) - is the dashboard already running?") from exc
                # Another program holds the port on this address: serve the others; retried on the next change.
                log(f"could not bind {host}:{port} ({exc}) - serving without it")
        config = uvicorn.Config(
            app,
            proxy_headers=False,  # nothing sits in front: the sign-in limiter must see the real client address
            server_header=False,
            access_log=True,
            timeout_graceful_shutdown=5,
        )
        server = uvicorn.Server(config)
        restart = {"wanted": False}

        async def watch() -> None:
            while not server.should_exit:
                await asyncio.sleep(CHECK_SECONDS)
                now_present = [h for h in hosts if h == "127.0.0.1" or address_exists(h)]
                if now_present != present:
                    log(f"addresses changed: {present} -> {now_present} - restarting")
                    restart["wanted"] = True
                    server.should_exit = True

        log(f"serving http://{'/'.join(served)}:{port}/")
        watcher = asyncio.create_task(watch())
        try:
            await server.serve(sockets=sockets)
        finally:
            watcher.cancel()
            for s in sockets:
                try:
                    s.close()
                except OSError:
                    pass
        if not restart["wanted"]:
            log("stopped")
            return
        await asyncio.sleep(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", action="append", help=f"address to serve on (repeat); default {DEFAULT_HOSTS}")
    parser.add_argument("--db", help="SQLite database file (default <repo>/siteblitz_leads.db)")
    parser.add_argument("--console", action="store_true", help="log to the console instead of the log file")
    args = parser.parse_args(argv)
    hosts = args.host or DEFAULT_HOSTS
    if "0.0.0.0" in hosts:
        parser.error("0.0.0.0 would expose the dashboard on every network: name the addresses")

    os.chdir(REPO)
    sys.path.insert(0, str(REPO))
    if sys.stdout is None or not args.console:
        redirect_output()

    if args.db or "DATABASE_URL" not in os.environ:
        db = Path(args.db or REPO / "siteblitz_leads.db").resolve().as_posix()
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db}"
        os.environ["DATABASE_URL_SYNC"] = f"sqlite:///{db}"
    os.environ["AUTH_REQUIRED"] = "true"

    dist = REPO / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        log(f"no built frontend at {dist} - run `npm run build` in frontend/ first")
        return 2

    from backend.app.auth_cli import main as auth_cli

    auth_cli(["init"])  # creates the owner account once; never prints the password

    from backend.app.main import create_app

    app = create_app(require_auth=True, frontend_dist=str(dist))
    log(f"start pid={os.getpid()} db={os.environ['DATABASE_URL']} hosts={hosts} port={args.port}")
    try:
        asyncio.run(serve(app, hosts, args.port))
    except PortTaken as exc:
        log(str(exc))
        return 2
    except KeyboardInterrupt:
        log("stopped (Ctrl+C)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
