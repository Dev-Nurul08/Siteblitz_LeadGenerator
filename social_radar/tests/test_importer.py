"""Import command against a local stub of /api/marketing/import (the site endpoint is being
built by another chat)."""

import copy
import json
import threading

import pytest

from social_radar.export import write_jsonl
from social_radar.importer import ImportErrorBadInput, endpoint_url, run_import
from social_radar.stub_server import make_server
from social_radar.tests.test_contract import GOOD

KEY = "test-key-not-a-secret"


@pytest.fixture()
def stub():
    server = make_server(0, KEY)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def records(n):
    out = []
    for i in range(n):
        r = copy.deepcopy(GOOD)
        r["postUrl"] = f"https://www.instagram.com/p/T{i}/"
        r["handle"] = f"acct{i}"
        r["profileUrl"] = f"https://www.instagram.com/acct{i}/"
        out.append(r)
    return out


def test_import_posts_in_batches_of_200_with_bearer_key(stub, tmp_path):
    server, url = stub
    write_jsonl(tmp_path / "d.jsonl", records(450))
    lines = []
    assert run_import(url, tmp_path / "d.jsonl", KEY, echo=lines.append) == 0
    calls = [line for line in lines if line.startswith("call ")]
    assert len(calls) == 3 and "200 drafts" in calls[0] and "50 drafts" in calls[2]
    assert len(server.store) == 450
    # a second import of the same file creates nothing new (dedupe on the stub side)
    lines.clear()
    run_import(url, tmp_path / "d.jsonl", KEY, echo=lines.append)
    assert all('"created": 0' in line for line in lines if line.startswith("call "))


def test_wrong_key_is_refused(stub, tmp_path):
    _server, url = stub
    write_jsonl(tmp_path / "d.jsonl", records(2))
    lines = []
    assert run_import(url, tmp_path / "d.jsonl", "wrong", echo=lines.append) == 1
    assert "401" in lines[-1]


def test_dry_run_prints_payload_sends_nothing_and_never_the_key(stub, tmp_path):
    server, url = stub
    write_jsonl(tmp_path / "d.jsonl", records(3))
    lines = []
    assert run_import(url, tmp_path / "d.jsonl", KEY, dry_run=True, echo=lines.append) == 0
    assert server.store == {}
    payload = json.loads(lines[1])
    assert len(payload["drafts"]) == 3
    assert all(KEY not in line for line in lines)


def test_invalid_lines_are_skipped(stub, tmp_path):
    server, url = stub
    bad = copy.deepcopy(GOOD)
    bad["score"] = 300
    write_jsonl(tmp_path / "d.jsonl", [bad, *records(1)])
    lines = []
    run_import(url, tmp_path / "d.jsonl", KEY, echo=lines.append)
    assert any(line.startswith("skipped (contract): line 1") for line in lines)
    assert len(server.store) == 1


def test_key_never_goes_over_plain_http_to_a_remote_host():
    with pytest.raises(ImportErrorBadInput):
        endpoint_url("http://siteblitz.in")
    assert endpoint_url("https://siteblitz.in/") == "https://siteblitz.in/api/marketing/import"
    assert endpoint_url("http://127.0.0.1:8799") == "http://127.0.0.1:8799/api/marketing/import"


def test_missing_key_stops(tmp_path):
    write_jsonl(tmp_path / "d.jsonl", records(1))
    lines = []
    assert run_import("https://siteblitz.in", tmp_path / "d.jsonl", "", echo=lines.append) == 1


def test_stub_refuses_a_port_that_is_already_in_use(stub):
    # on Windows SO_REUSEADDR would let two servers share a port and split its connections
    server, _url = stub
    with pytest.raises(OSError):
        make_server(server.server_address[1], KEY)
