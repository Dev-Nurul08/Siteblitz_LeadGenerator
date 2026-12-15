r"""
Send the best hot leads to the SiteBlitz website (POST /api/sync/leads). DRY-RUN unless --send.

    .venv\Scripts\python.exe scripts\push_hot.py --max 2000                               (dry-run: counts, a sample, no network)
    .venv\Scripts\python.exe scripts\push_hot.py --max 2000 --web-url https://... --send  (really sends)

Order: hot_rank with a fair spread over states (every state's best lead, then every state's second, ...).
Skips: no phone and no e-mail, do-not-contact / opted-out, suppressed on the website (asked fresh before the send),
same mobile as a better lead, already sent with the same data. Run the same command again to continue.
Keys: LEADS_SYNC_KEY (environment or %LOCALAPPDATA%\SiteBlitzLeadGen\leads-sync.env), OUTREACH_API_KEY +
OUTREACH_PUBLIC_BASE_URL (the project's .env). A key is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.leads_service import kundali, push, serve_copy  # noqa: E402
from backend.leads_service.app import places_db_path  # noqa: E402
from backend.leads_service.store import Database  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--send", action="store_true", help="really send (default: dry-run)")
    ap.add_argument("--max", type=int, default=1000, dest="max_leads", help="most leads to send in this run (default 1000)")
    ap.add_argument("--batch-size", type=int, default=200, help="rows per request (1-500, default 200)")
    ap.add_argument("--web-url", default=os.environ.get("LEADS_WEB_URL"), help="website origin, e.g. https://siteblitz.in")
    ap.add_argument("--state", help="only this official state name")
    ap.add_argument("--tier", type=int, choices=(1, 2), help="only tier 1 or 2")
    ap.add_argument("--places-db", type=Path, default=None)
    ap.add_argument("--ledger", type=Path, default=push.local_dir() / "data" / "push_hot_ledger.db")
    ap.add_argument("--env-file", type=Path, default=push.local_dir() / "leads-sync.env")
    ap.add_argument("--dnc-file", type=Path, default=push.local_dir() / "do-not-contact.txt")
    ap.add_argument("--leads-db", type=Path, default=None,
                    help="the workflow database whose opt_outs table is honoured (default: siteblitz_leads.db in this "
                         "checkout, else in the main checkout)")
    ap.add_argument("--accept-no-web-suppression", action="store_true",
                    help="OWNER DECISION ONLY: send even though the website's suppression list cannot be asked "
                         "(local opt-outs and the do-not-contact file still apply)")
    ap.add_argument("--hot-dir", type=Path, default=kundali.hot_dir(),
                    help="hot lead folders whose kundali.json (Lead Profile inputs) travel with the lead (default %(default)s)")
    ap.add_argument("--no-profiles", action="store_true", help="send leads without their Lead Profile inputs")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # business names are not always ASCII; a Windows console is not UTF-8
    if a.max_leads < 1:
        ap.error("--max must be 1 or more")

    push.load_env_file(a.env_file)
    # the project's .env (git-ignored) carries the website's suppression-check key and base URL
    for env in (ROOT / ".env", Path(os.environ.get("SITEBLITZ_MAIN_CHECKOUT", r"E:\House\E\tmp\Siteblitz_LeadGenerator")) / ".env"):
        push.load_env_file(env)       # a worktree has no .env of its own: the main checkout's is read, never copied
    db = Database(a.places_db or places_db_path())
    ledger = push.Ledger(a.ledger) if a.send or a.ledger.is_file() else None
    # a worktree has no siteblitz_leads.db of its own: look in the main checkout too, never settle for "no file = no opt-outs"
    main_checkout = Path(os.environ.get("SITEBLITZ_MAIN_CHECKOUT", r"E:\House\E\tmp\Siteblitz_LeadGenerator"))
    leads_db = a.leads_db or next((p for p in (ROOT / "siteblitz_leads.db", main_checkout / "siteblitz_leads.db") if p.is_file()),
                                  ROOT / "siteblitz_leads.db")
    try:
        # with --send a missing or unreadable opt-out source stops here, before anything leaves this PC
        dnc = push.DoNotContact.load(leads_db, a.dnc_file, strict=a.send)
    except push.DncError as exc:
        if ledger:
            ledger.close()
        print(f"STOPPED, nothing was sent: {exc}", file=sys.stderr)
        return 2
    try:
        res = push.run(db, ledger, dnc, send=a.send, max_leads=a.max_leads, batch_size=a.batch_size, web_url=a.web_url,
                       sync_key=os.environ.get("LEADS_SYNC_KEY"), outreach_key=os.environ.get("OUTREACH_API_KEY"),
                       outreach_url=os.environ.get("OUTREACH_PUBLIC_BASE_URL"), state=a.state, tier=a.tier,
                       allow_no_web_suppression=a.accept_no_web_suppression, serve_path=serve_copy.default_path(),
                       profiles=None if a.no_profiles or not a.hot_dir.is_dir() else kundali.ProfileStore(a.hot_dir, dnc=dnc).get)
    finally:
        if ledger:
            ledger.close()
    summary = {"mode": "send" if a.send else "dry-run", "considered": res.considered,
               "sent": res.sent if a.send else 0, "would_send": res.would_send, "batches": res.batches,
               "skipped": res.skipped, "status": res.status, "per_state": dict(sorted(res.per_state.items(), key=lambda kv: -kv[1])),
               "sample": res.sample}
    if a.json:
        print(json.dumps(summary, indent=1, ensure_ascii=False))
    else:
        print(f"mode: {summary['mode']}   considered: {res.considered}   {'sent' if a.send else 'would send'}: "
              f"{res.sent if a.send else res.would_send}   status: {res.status}")
        print("skipped:", json.dumps(res.skipped))
        print("per state:", json.dumps(summary["per_state"], ensure_ascii=False))
        for s in res.sample:
            print("  sample:", json.dumps(s, ensure_ascii=False))
    return 0 if res.status in ("ok", "website_storage_full") else 3


if __name__ == "__main__":
    raise SystemExit(main())
