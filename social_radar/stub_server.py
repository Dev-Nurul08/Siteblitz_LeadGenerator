"""A local stand-in for the site's POST /api/marketing/import (the real endpoint is built by
another chat). Checks the Bearer key and the contract, answers like a small import API, and
writes what it received to out/stub-received.jsonl. Listens on 127.0.0.1 only."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .contract import MAX_IMPORT_BATCH, dedupe_key, validate_record
from .importer import ENDPOINT


class _ExclusiveServer(ThreadingHTTPServer):
    # http.server sets SO_REUSEADDR, and on Windows that lets a second server bind a port that is
    # already in use (both then share its connections). Seen 14 Dec: another session's server
    # owned 8799. Without it, a port in use fails at once with OSError.
    allow_reuse_address = False


def make_server(port: int, key: str, received_file: Path | None = None) -> ThreadingHTTPServer:
    store: dict[str, dict] = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # keep test output quiet
            return

        def _reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802 (http.server API)
            if self.path != ENDPOINT:
                return self._reply(404, {"error": "not found"})
            if self.headers.get("Authorization") != f"Bearer {key}":
                return self._reply(401, {"error": "unauthorized"})
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._reply(400, {"error": "bad json"})
            drafts = payload.get("drafts")
            if not isinstance(drafts, list) or len(drafts) > MAX_IMPORT_BATCH:
                return self._reply(400, {"error": "drafts must be a list of at most 200"})
            created = duplicates = invalid = 0
            with lock:
                for d in drafts:
                    if validate_record(d):
                        invalid += 1
                        continue
                    k = dedupe_key(d)
                    if k in store:
                        duplicates += 1
                        continue
                    store[k] = d
                    created += 1
                    if received_file is not None:
                        received_file.parent.mkdir(parents=True, exist_ok=True)
                        with received_file.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
            return self._reply(200, {"created": created, "duplicates": duplicates, "invalid": invalid})

    server = _ExclusiveServer(("127.0.0.1", port), Handler)
    server.store = store  # type: ignore[attr-defined]
    return server
