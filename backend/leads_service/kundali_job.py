"""
The Qwen scan job for Lead Profiles (order KUND-1214). See scripts/kundali_scan.py for the command line.

Which leads, in this order, at most 50 per run:
  1. the oids in --oids-file (one per line): leads a person assigned or is about to assign in the panel
     (the panel's lead export has the oid column);
  2. leads already sent to the website (push_hot's ledger): they are on the panel's call list and can be assigned any time,
     best hot rank first;
  3. the remaining hot lead folders by hot rank: the next ones push_hot sends.
Only leads with a hot lead folder (lead.json) can be scanned. A lead is done when its kundali.json was built from the same
inputs (lead.json, old page, photos); a later change of those makes it due again.

Never scanned: a lead on the do-not-contact list (the same push.DoNotContact push_hot honours; with a real run a missing
or unreadable list stops the run before anything is sent), and a lead whose evidence still holds one of its stored numbers,
e-mails or its website host after masking (skipped and not picked again until its data changes).

Resume: every finished lead is written at once (kundali.json + the index), so a stop (Ctrl-C, crash, power cut) loses at
most the lead in flight. The same command continues with the next due lead. A lead whose scan failed 3 times is written
without a scan (its profile shows the stored facts and says the scan is missing) and is not retried unless asked.
Two copies never run together (lock file with the pid). The model server is checked before the first lead; two failed
requests in a row stop the run (the server went away) and nothing more is sent. A lead whose inputs cannot be written
(a stored contact value is still in them) counts as a failure of that lead; the run goes on with the next one.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

import httpx

from backend.leads_service import kundali, push

MAX_PER_RUN = 50
MAX_FAILURES = 3
STOP_AFTER_FAILURES_IN_A_ROW = 2


def state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "SiteBlitzLeadGen" / "data"


# ---------------------------------------------------------------- single copy

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # never os.kill(pid, 0) on Windows: it TERMINATES the process
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        try:
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        finally:
            k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class AlreadyRunning(RuntimeError):
    pass


class Lock:
    """A pid file created exclusively. A file left by a dead process is taken over."""

    def __init__(self, path: Path):
        self.path = path
        self.held = False

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    other = int(self.path.read_text(encoding="ascii").strip() or "0")
                except (OSError, ValueError):
                    other = 0
                if other and pid_alive(other):
                    raise AlreadyRunning(f"another scan is running (pid {other})") from None
                self.path.unlink(missing_ok=True)  # stale: its process is gone
                continue
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write(str(os.getpid()))
            self.held = True
            return self
        raise AlreadyRunning("could not take the scan lock")

    def __exit__(self, *exc) -> None:
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False


# ---------------------------------------------------------------- state

class State:
    """Failure counts per lead and the last run's summary (no names, no numbers)."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except ValueError:
            self.data = {}
        self.data.setdefault("failures", {})

    def failures(self, oid: str) -> int:
        return int(self.data["failures"].get(oid, 0))

    def failed(self, oid: str) -> int:
        n = self.failures(oid) + 1
        self.data["failures"][oid] = n
        self.save()
        return n

    def clear(self, oid: str) -> None:
        if self.data["failures"].pop(oid, None) is not None:
            self.save()

    def block(self, oid: str, ihash: str) -> None:
        """Not picked again while its inputs hash stays the same (a contact value the mask cannot hide)."""
        self.data.setdefault("blocked", {})[oid] = ihash
        self.save()

    def is_blocked(self, oid: str, ihash: str) -> bool:
        return self.data.get("blocked", {}).get(oid) == ihash

    def save(self) -> None:
        kundali.write_json_atomic(self.path, self.data)


# ---------------------------------------------------------------- which leads

def read_oids_file(path: Optional[Path]) -> list[str]:
    if not path:
        return []
    out = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        oid = line.split("#", 1)[0].strip().strip(",;\"'")
        if oid and oid.lower() not in ("oid", "overture_id") and oid not in out:
            out.append(oid)
    return out


def ledger_oids(ledger: Optional[Path]) -> list[str]:
    """Leads already on the website, best hot rank first. Read-only; no ledger = none."""
    if not ledger or not ledger.is_file():
        return []
    con = sqlite3.connect(f"file:{ledger.as_posix()}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute("SELECT oid FROM pushed ORDER BY hot_rank, oid")]
    except sqlite3.Error:
        return []
    finally:
        con.close()


def ranked_folders(root: Path) -> list[str]:
    """Hot lead folders by hot rank, from the fetcher's hot_leads.csv; folders the CSV does not list come last."""
    order: list[tuple[int, str]] = []
    csv_path = root / "hot_leads.csv"
    if csv_path.is_file():
        with open(csv_path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                oid = (row.get("overture_id") or row.get("folder") or "").strip()
                try:
                    rank = int(row.get("hot_rank") or 10**9)
                except ValueError:
                    rank = 10**9
                if oid:
                    order.append((rank, oid))
    seen = {oid for _, oid in order}
    try:
        rest = sorted(e.name for e in os.scandir(root) if e.is_dir() and e.name not in seen)
    except OSError:
        rest = []
    return [oid for _, oid in sorted(order)] + rest


@dataclass
class Pick:
    oid: str
    why: str           # "assigned list", "on the website", "hot rank"
    failures: int


def due_leads(root: Path, *, oids_file: Optional[Path], ledger: Optional[Path], state: State, limit: int,
              dnc: push.DoNotContact, retry_failed: bool = False, skipped_dnc: Optional[list] = None) -> Iterator[Pick]:
    seen: set[str] = set()
    sources = (("assigned list", read_oids_file(oids_file)), ("on the website", ledger_oids(ledger)), ("hot rank", None))
    given = 0
    for why, oids in sources:
        for oid in (oids if oids is not None else ranked_folders(root)):
            if given >= limit:
                return
            if oid in seen or not kundali_safe(oid):
                continue
            seen.add(oid)
            folder = root / oid
            if not (folder / "lead.json").is_file():
                continue
            try:
                lead = json.loads((folder / "lead.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(lead, dict) or kundali.dnc_hit(dnc, lead):
                # do-not-contact: never sent to the model, never given a profile (review RV-KUND-1214 B3)
                if skipped_dnc is not None and isinstance(lead, dict):
                    skipped_dnc.append(oid)
                continue
            if not retry_failed and state.is_blocked(oid, kundali.inputs_hash(folder)):
                continue
            fails = state.failures(oid)
            if fails >= MAX_FAILURES and not retry_failed:
                if is_done(folder):
                    continue
            elif is_done(folder, need_scan=True):
                continue
            given += 1
            yield Pick(oid, why, fails)


def kundali_safe(oid: str) -> bool:
    import re
    return bool(re.fullmatch(r"[\w.\-]{1,100}", oid)) and oid not in (".", "..")


def is_done(folder: Path, need_scan: bool = False) -> bool:
    p = folder / kundali.INPUTS_FILE
    if not p.is_file():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if data.get("v") != kundali.VERSION or data.get("inputs_hash") != kundali.inputs_hash(folder):
        return False
    return bool(data.get("scan")) if need_scan else True


# ---------------------------------------------------------------- the run

@dataclass
class JobResult:
    picked: int = 0
    scanned: int = 0
    written_without_scan: int = 0
    failed: int = 0
    skipped_dnc: int = 0          # on the do-not-contact list
    skipped_leak: int = 0         # a stored contact value still in the evidence: nothing sent
    not_written: int = 0          # inputs refused by the leak check at write time
    status: str = "ok"
    lines: list = field(default_factory=list)


def run_job(root: Path, *, max_leads: int = MAX_PER_RUN, oids_file: Optional[Path] = None, ledger: Optional[Path] = None,
            dry_run: bool = False, retry_failed: bool = False, model: str = kundali.MODEL, state_path: Optional[Path] = None,
            lock_path: Optional[Path] = None, transport: Optional[httpx.BaseTransport] = None,
            server: Optional[tuple[str, str]] = None, log: Callable[[str], None] = print,
            dnc: Optional[push.DoNotContact] = None) -> JobResult:
    """`dnc`: the do-not-contact list; None = the two files push_hot reads, where a real run stops (push.DncError, nothing
    sent) if either is missing or unreadable."""
    res = JobResult()
    max_leads = max(1, min(int(max_leads), MAX_PER_RUN))
    state = State(state_path or state_dir() / "kundali_scan_state.json")
    if dnc is None:
        dnc = push.DoNotContact.load(*kundali.default_dnc_paths(), strict=not dry_run)
        for problem in dnc.problems + dnc.bad_lines:
            log(f"do-not-contact list: {problem}")
    skipped_dnc: list = []
    picks = list(due_leads(root, oids_file=oids_file, ledger=ledger, state=state, limit=max_leads, dnc=dnc,
                           retry_failed=retry_failed, skipped_dnc=skipped_dnc))
    res.picked = len(picks)
    res.skipped_dnc = len(skipped_dnc)
    if skipped_dnc:
        log(f"skipped {len(skipped_dnc)} do-not-contact lead(s): not scanned, no profile")
    if dry_run:
        for i, p in enumerate(picks, 1):
            log(f"[{i}/{len(picks)}] would scan {p.oid[:8]} ({p.why}{', failed before: ' + str(p.failures) if p.failures else ''})")
        res.status = "dry-run"
        return res
    if not picks:
        log("nothing is due: every chosen lead already has a profile from its current data")
        return res
    with Lock(lock_path or state_dir() / "kundali_scan.lock"):
        url, key = server or kundali.model_server()
        in_a_row = 0
        with httpx.Client(transport=transport, follow_redirects=False) as client:
            kundali.check_model(client, url, key, model)   # raises ModelOffline: nothing sent, nothing written
            log(f"model server ok ({model}); scanning {len(picks)} lead(s), at most {MAX_PER_RUN} per run")
            for i, p in enumerate(picks, 1):
                folder = root / p.oid
                lead, old_text, rating = kundali.read_folder(folder)
                evidence = kundali.evidence_of(lead, old_text)
                ihash = kundali.inputs_hash(folder)
                # fail closed (review RV-KUND-1214 B1): a stored number, e-mail or the website host survived the mask in
                # the evidence, or (round 2, N-a) a stored number or e-mail is in the facts kundali.json would hold, so
                # the write would be refused anyway. Nothing is sent; the lead is not picked again until its data
                # changes. Only the oid is logged.
                leak_in = ("its evidence still holds" if kundali.contact_leaks(evidence, lead, hosts=True)
                           else "the facts to be written still hold"
                           if kundali.contact_leaks(kundali.stored_part(lead, old_text, rating), lead) else None)
                if leak_in:
                    res.skipped_leak += 1
                    state.block(p.oid, ihash)
                    log(f"[{i}/{len(picks)}] {p.oid}: skipped, {leak_in} a stored contact value (nothing sent)")
                    continue

                def save(record: Optional[dict], error: Optional[str], count: bool = True) -> bool:
                    # a ValueError here is the leak check refusing the inputs (review RV-KUND-1214 B2): one lead's
                    # failure, never the end of the run. Only the oid is logged, never the value.
                    try:
                        write(root, folder, record, error)
                        return True
                    except ValueError:
                        res.not_written += 1
                        n = state.failed(p.oid) if count else state.failures(p.oid)
                        log(f"[{i}/{len(picks)}] {p.oid}: not written (a stored contact value is still in its inputs), "
                            f"failure {n} of {MAX_FAILURES}")
                        return False

                def without_scan(error: str) -> None:
                    # still worth a profile: the stored facts without a scan, marked as such
                    if save(None, error, count=False):
                        res.written_without_scan += 1
                    else:
                        state.block(p.oid, ihash)      # cannot be written at all: not picked again until its data changes

                try:
                    record = kundali.scan(client, url, key, folder, lead, evidence, model)
                except (httpx.HTTPError, ValueError) as exc:
                    res.failed += 1
                    n = state.failed(p.oid)
                    why = type(exc).__name__ if isinstance(exc, httpx.HTTPError) else str(exc)[:120]
                    network = isinstance(exc, httpx.HTTPError) or "HTTP 5" in str(exc)
                    in_a_row = in_a_row + 1 if network else 0
                    log(f"[{i}/{len(picks)}] {p.oid[:8]}: scan failed ({why}), failure {n} of {MAX_FAILURES}")
                    if isinstance(exc, kundali.ModelRefused):
                        # the server's own reason, already masked and without the key (kundali.answer_for_log)
                        log(f"[{i}/{len(picks)}] {p.oid[:8]}: the model server's answer: {exc.body or '(empty)'}")
                    if n >= MAX_FAILURES:
                        without_scan(f"the model scan failed {n} times ({why})")
                    if in_a_row >= STOP_AFTER_FAILURES_IN_A_ROW:
                        res.status = "model_server_stopped_answering"
                        log("two requests in a row failed: stopping. Run the same command again to continue.")
                        break
                    continue
                in_a_row = 0
                if not save(record, None):
                    n = state.failures(p.oid)
                    if n >= MAX_FAILURES:
                        without_scan(f"the scan could not be kept {n} times (the leak check refused it)")
                    continue
                state.clear(p.oid)
                res.scanned += 1
                a = record.get("answer") or {}
                items = sum(len(a.get(k) or []) for k in ("website_problems", "strengths_to_mention", "likely_customer_questions"))
                log(f"[{i}/{len(picks)}] {p.oid[:8]} ({p.why}): {items} items, {record['wall_ms'] / 1000:.1f} s, "
                    f"{record.get('prompt_tokens')} + {record.get('answer_tokens')} tokens")
    return res


def write(root: Path, folder: Path, record: Optional[dict], error: Optional[str]) -> None:
    inputs = kundali.build_inputs(folder, record, error)
    kundali.write_json_atomic(folder / kundali.INPUTS_FILE, inputs)
    kundali.update_index(root, folder.name, inputs["inputs_hash"])
