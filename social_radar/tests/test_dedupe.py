"""Dedupe key: platform + (postUrl or profileUrl); one draft per account; nothing repeated
from earlier runs."""

from social_radar.contract import dedupe, dedupe_key, normalize_url
from social_radar.export import read_jsonl, seen_keys, write_csv, write_jsonl


def rec(platform="instagram", handle="a", post="", kind="dm"):
    r = {"platform": platform, "handle": handle, "kind": kind,
         "profileUrl": f"https://www.instagram.com/{handle}/"}
    if post:
        r["postUrl"] = post
    return r


def test_key_uses_post_url_first_then_profile():
    assert dedupe_key(rec(post="https://www.instagram.com/p/X1/")) == "instagram|https://instagram.com/p/x1"
    assert dedupe_key(rec()) == "instagram|https://instagram.com/a"


def test_normalize_url_ignores_case_www_query_slash_and_threads_domain():
    assert normalize_url("https://WWW.Instagram.com/p/X1/?utm=1#c") == "https://instagram.com/p/x1"
    assert normalize_url("https://www.threads.net/@a/post/B") == normalize_url("https://www.threads.com/@a/post/B/")


def test_dedupe_same_post_and_same_account():
    records = [
        rec(handle="a", post="https://www.instagram.com/p/X1/", kind="comment"),
        rec(handle="a", post="https://www.instagram.com/p/X1/?igsh=2", kind="comment"),  # same post
        rec(handle="a", post="https://www.instagram.com/p/X2/", kind="comment"),  # same account
        rec(handle="b"),
        rec(platform="threads", handle="a"),  # other platform is another lead
    ]
    kept = dedupe(records)
    assert [(r["platform"], r["handle"]) for r in kept] == [("instagram", "a"), ("instagram", "b"), ("threads", "a")]
    assert len(dedupe(records, one_per_account=False)) == 4


def test_dedupe_skips_keys_from_earlier_runs(tmp_path):
    old = [rec(handle="a", post="https://www.instagram.com/p/X1/", kind="comment")]
    write_jsonl(tmp_path / "drafts-old.jsonl", old)
    keys = seen_keys(tmp_path)
    assert "instagram|account|a" in keys
    new = [rec(handle="a", post="https://www.instagram.com/p/X1/", kind="comment"), rec(handle="c")]
    assert [r["handle"] for r in dedupe(new, seen_keys=keys)] == ["c"]
    assert seen_keys(tmp_path, exclude=tmp_path / "drafts-old.jsonl") == set()


def test_jsonl_and_csv_roundtrip(tmp_path):
    rows = [{"platform": "instagram", "handle": "a", "reasons": ["x", "y"], "followups": ["f1"],
             "draft": "Hello, \"quoted\", comma"}]
    write_jsonl(tmp_path / "d.jsonl", rows)
    assert read_jsonl(tmp_path / "d.jsonl") == rows
    write_csv(tmp_path / "d.csv", rows)
    text = (tmp_path / "d.csv").read_text(encoding="utf-8-sig")
    assert "x | y" in text and '"Hello, ""quoted"", comma"' in text
