r"""
Qwen scan for Lead Profiles (order KUND-1214): at most 50 leads per run, resumable, one copy at a time.

    .venv\Scripts\python.exe scripts\kundali_scan.py --dry-run                     which leads are due (no network, no writes)
    .venv\Scripts\python.exe scripts\kundali_scan.py                               scan up to 50 due leads
    .venv\Scripts\python.exe scripts\kundali_scan.py --oids-file assigned.txt      the panel's assigned leads first

Order: the --oids-file list (assigned or about to be assigned in the panel), then the leads already on the website
(push_hot's ledger), then the remaining hot lead folders by hot rank. Do-not-contact leads (the same list push_hot honours:
--dnc-file and the opt_outs table of --leads-db) are never scanned. Phones, e-mails and web addresses are masked before
anything is sent to the model server, and a lead whose evidence still holds one of its stored contact values is skipped. Each finished lead is written at once (<hot dir>\<oid>\kundali.json + kundali_index.json), so after a
stop the same command continues. push_hot and the Leads API carry these inputs to the website.
Model server: AAZIKO_OLLAMA_URL + AAZIKO_OLLAMA_API_KEY (environment or ~/.claude-os/secrets/aaziko-ollama.env); the key is
never printed. Exit codes: 0 ok, 3 the server stopped answering mid-run, 4 model server offline, 5 another copy runs,
6 the do-not-contact list is missing or unreadable (nothing sent).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.leads_service import kundali, kundali_job, push  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max", type=int, default=kundali_job.MAX_PER_RUN, dest="max_leads",
                    help=f"most leads in this run (1-{kundali_job.MAX_PER_RUN}, default {kundali_job.MAX_PER_RUN})")
    ap.add_argument("--oids-file", type=Path, help="oids to scan first, one per line (the panel's assigned leads)")
    ap.add_argument("--hot-dir", type=Path, default=kundali.hot_dir(), help="the hot lead folders (default: LEADS_HOT_DIR or %(default)s)")
    ap.add_argument("--ledger", type=Path, default=push.local_dir() / "data" / "push_hot_ledger.db",
                    help="push_hot's ledger: leads already on the website (read only)")
    ap.add_argument("--dry-run", action="store_true", help="only list the due leads")
    ap.add_argument("--retry-failed", action="store_true", help="also retry leads whose scan failed 3 times")
    ap.add_argument("--model", default=kundali.MODEL)
    ap.add_argument("--dnc-file", type=Path, default=push.local_dir() / "do-not-contact.txt",
                    help="the do-not-contact file push_hot reads (default %(default)s)")
    ap.add_argument("--leads-db", type=Path, default=None,
                    help="the workflow database whose opt_outs table is honoured (default: siteblitz_leads.db in this "
                         "checkout, else in the main checkout)")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not 1 <= a.max_leads <= kundali_job.MAX_PER_RUN:
        ap.error(f"--max must be 1-{kundali_job.MAX_PER_RUN}")
    if not a.hot_dir.is_dir():
        print(f"STOPPED: the hot lead folder {a.hot_dir} does not exist", file=sys.stderr)
        return 2
    leads_db = a.leads_db or kundali.default_dnc_paths()[0]
    try:
        # a real run on a missing or unreadable list stops here, before anything is sent (push_hot does the same for --send)
        dnc = push.DoNotContact.load(leads_db, a.dnc_file, strict=not a.dry_run)
    except push.DncError as exc:
        print(f"STOPPED, nothing was sent: {exc}", file=sys.stderr)
        return 6
    for problem in dnc.problems + dnc.bad_lines:
        print(f"do-not-contact list: {problem}", file=sys.stderr)
    try:
        res = kundali_job.run_job(a.hot_dir, max_leads=a.max_leads, oids_file=a.oids_file, ledger=a.ledger,
                                  dry_run=a.dry_run, retry_failed=a.retry_failed, model=a.model, dnc=dnc)
    except kundali.ModelOffline as exc:
        print(f"STOPPED, nothing was sent or written: {exc}", file=sys.stderr)
        return 4
    except kundali_job.AlreadyRunning as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        return 5
    except KeyboardInterrupt:
        print("stopped by hand: finished leads are saved; run the same command again to continue", file=sys.stderr)
        return 3
    print(f"picked: {res.picked}   scanned: {res.scanned}   written without a scan: {res.written_without_scan}   "
          f"failed: {res.failed}   not written: {res.not_written}   skipped (contact in evidence): {res.skipped_leak}   "
          f"skipped (do not contact): {res.skipped_dnc}   status: {res.status}")
    return 3 if res.status == "model_server_stopped_answering" else 0


if __name__ == "__main__":
    raise SystemExit(main())
