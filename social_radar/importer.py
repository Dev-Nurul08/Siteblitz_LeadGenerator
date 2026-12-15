"""POST drafts to the SiteBlitz admin: /api/marketing/import, Bearer MARKETING_IMPORT_KEY,
body {drafts: [...]}, at most 200 per call. The key is read from social_radar/.env (gitignored)
and never printed. --dry-run prints the payload and sends nothing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .contract import MAX_IMPORT_BATCH, validate_record
from .export import read_jsonl

ENDPOINT = "/api/marketing/import"


class ImportErrorBadInput(ValueError):
    pass


def endpoint_url(site: str) -> str:
    parts = urlsplit(site.strip())
    host = parts.hostname or ""
    local = host in ("127.0.0.1", "localhost", "::1")
    # The key must never travel in clear text over the internet; plain http only for a local stub.
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise ImportErrorBadInput("--url must be https:// (http:// only for localhost)")
    return f"{parts.scheme}://{parts.netloc}{ENDPOINT}"


def load_valid(file: Path) -> tuple[list[dict[str, Any]], list[str]]:
    records = read_jsonl(file)
    good, problems = [], []
    for i, rec in enumerate(records, 1):
        errs = validate_record(rec)
        if errs:
            problems.append(f"line {i}: {'; '.join(errs)}")
        else:
            good.append(rec)
    return good, problems


def batches(records: list[dict[str, Any]], size: int = MAX_IMPORT_BATCH):
    for i in range(0, len(records), size):
        yield records[i:i + size]


def run_import(site: str, file: Path, key: str, *, dry_run: bool = False,
               transport: httpx.BaseTransport | None = None, echo=print) -> int:
    url = endpoint_url(site)
    records, problems = load_valid(file)
    for p in problems:
        echo(f"skipped (contract): {p}")
    if not records:
        echo("nothing to import")
        return 1
    if dry_run:
        for n, chunk in enumerate(batches(records), 1):
            echo(f"DRY RUN - would POST {len(chunk)} drafts to {url} (call {n}); payload:")
            echo(json.dumps({"drafts": chunk}, ensure_ascii=False, indent=1))
        return 0
    if not key:
        echo("MARKETING_IMPORT_KEY is not set in social_radar/.env")
        return 1
    failed = 0
    with httpx.Client(timeout=60, transport=transport) as client:
        for n, chunk in enumerate(batches(records), 1):
            r = client.post(url, json={"drafts": chunk},
                            headers={"Authorization": f"Bearer {key}"})
            echo(f"call {n}: {len(chunk)} drafts -> HTTP {r.status_code} {r.text[:300]}")
            if r.status_code >= 300:
                failed += 1
    return 0 if failed == 0 else 1
