"""Write drafts as JSON lines (the contract shape) plus a CSV copy; read them back."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .contract import ALL_FIELDS, dedupe_key


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel shows non-English names correctly
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(ALL_FIELDS))
        writer.writeheader()
        for rec in records:
            row = {k: rec.get(k, "") for k in ALL_FIELDS}
            for key in ("reasons", "followups"):
                row[key] = " | ".join(rec.get(key) or [])
            writer.writerow(row)


def seen_keys(out_dir: Path, exclude: Path | None = None) -> set[str]:
    """Dedupe keys of every earlier drafts file, so a new run never repeats a post/account."""
    keys: set[str] = set()
    for path in sorted(out_dir.glob("drafts-*.jsonl")):
        if exclude is not None and path.resolve() == exclude.resolve():
            continue
        for rec in read_jsonl(path):
            keys.add(dedupe_key(rec))
            keys.add(f"{rec.get('platform', '')}|account|{(rec.get('handle') or '').lower()}")
    return keys
