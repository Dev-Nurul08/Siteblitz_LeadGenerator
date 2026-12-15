r"""
Build the serving copy of the hot-lead list (backend/leads_service/serve_copy.py): the finished LEAD of every hot lead,
clustered by hot_rank, so a page of the leads API is a few neighbouring disk pages instead of 100 random reads.

    .venv\Scripts\python.exe scripts\build_hot_serve.py                       (default: C:\wt\lg-data\leads_hot_serve.db, on the SSD)
    .venv\Scripts\python.exe scripts\build_hot_serve.py --out C:\wt\lg-data\leads_hot_serve.db

About 300-400 MB and a few minutes. STOP THE LEADS SERVICE FIRST (scripts\leads_api\start-leads-api.ps1 -Stop): the file is
written under a temporary name and swapped in when complete, and Windows refuses that swap while the service holds the old copy
open (the script checks this in the first second and says so). While no matching copy exists the service reads the places
database itself (slower: a name search takes seconds instead of a fraction of a second).
Run it again after each loader run (`load_india_places.py`). Set LEADS_SERVE_DB (env or leads-sync.env) when the copy is not
in the default folder. Never build it on F: (hard disk shared with the live bots).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.leads_service import serve_copy  # noqa: E402
from backend.leads_service.app import places_db_path  # noqa: E402
from backend.leads_service.push import load_env_file, local_dir  # noqa: E402
from backend.leads_service.store import Database  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    load_env_file(local_dir() / "leads-sync.env")
    ap.add_argument("--out", type=Path, default=serve_copy.default_path())
    ap.add_argument("--places-db", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        serve_copy.build(Database(a.places_db or places_db_path()), a.out)
    except serve_copy.ServeCopyInUse as exc:
        print(f"STOPPED before building anything: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
