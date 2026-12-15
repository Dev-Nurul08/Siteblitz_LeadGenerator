"""Parsers on saved fixtures (real page shapes, stand-in accounts)."""

import json
from pathlib import Path

import pytest

from social_radar.collect import merge_profile
from social_radar.models import iter_html_json, iter_json_documents, public_email_from, ts_to_iso
from social_radar.platforms import instagram, threads
from social_radar.prefilter import rank
from social_radar.website_check import classify_link, own_site_links

FIX = Path(__file__).parent / "fixtures"


def read(name):
    return (FIX / name).read_text(encoding="utf-8")


def test_instagram_search_reads_every_post_with_author():
    cands = instagram.parse_search([read("instagram_search.json")], "#dmtoorder", "2026-12-14T06:00:00Z")
    assert [c.postUrl for c in cands] == [
        "https://www.instagram.com/p/AAA111/",
        "https://www.instagram.com/p/BBB222/",
        "https://www.instagram.com/p/CCC333/",
    ]
    first = cands[0]
    assert first.handle == "test_home_bakery"
    assert first.displayName == "Test Home Bakery"
    assert first.profileUrl == "https://www.instagram.com/test_home_bakery/"
    assert "DM to order" in first.postText
    assert first.postedAt == "2026-12-12T15:30:31Z"
    assert first.sourceQuery == "#dmtoorder" and first.foundAt == "2026-12-14T06:00:00Z"
    assert cands[1].isVerified is True


def test_instagram_profile_takes_the_target_user_not_our_own_account():
    bodies = json.loads(read("instagram_profile_bodies.json"))
    info = instagram.parse_profile(bodies, "test_home_bakery")
    assert info is not None
    assert "own bio" not in info["bio"]
    assert info["website"] == "https://linktr.ee/testbakery"
    assert info["bioLinks"] == ["https://linktr.ee/testbakery"]
    assert info["followers"] == 791
    assert info["isBusiness"] is True
    assert info["city"] == "Testville"
    assert info["publicEmail"] == "hello@testbakery.example"
    assert info["recentPosts"][0]["postUrl"] == "https://www.instagram.com/p/DDD444/"
    assert instagram.parse_profile(bodies, "someone_else") is None


def test_merge_profile_keeps_search_post_and_adds_bio():
    cand = instagram.parse_search([read("instagram_search.json")])[0]
    merge_profile(cand, instagram.parse_profile(json.loads(read("instagram_profile_bodies.json")),
                                                "test_home_bakery"))
    assert cand.enriched and cand.bio.startswith("Home-baked goods")
    assert cand.postUrl.endswith("/AAA111/")  # the post found in search stays the post


def test_threads_search_reads_embedded_page_json():
    cands = threads.parse_search(read("threads_search.html"), [], "dm to order")
    assert [c.handle for c in cands] == ["sample_paint_kits", "demo_crochet"]
    assert cands[0].postUrl == "https://www.threads.com/@sample_paint_kits/post/Th1"
    assert cands[0].profileUrl == "https://www.threads.com/@sample_paint_kits"
    assert "DM me to order" in cands[0].postText
    assert cands[0].postedAt.startswith("2026-12-14")


def test_threads_profile():
    info = threads.parse_profile(read("threads_profile.html"), [], "sample_paint_kits")
    assert info["bio"].startswith("Paint kits")
    assert info["website"] == "https://wa.me/10000000000"
    assert info["followers"] == 41
    assert info["recentPosts"][0]["postUrl"].endswith("/post/Th1")
    assert threads.parse_profile(read("threads_profile.html"), [], "nobody") is None


def test_json_helpers():
    assert list(iter_json_documents('for (;;);{"a": 1}')) == [{"a": 1}]
    assert list(iter_json_documents('{"a": 1}\n{"b": 2}\nnot json')) == [{"a": 1}, {"b": 2}]
    assert len(list(iter_html_json(read("threads_search.html")))) == 2
    assert ts_to_iso(1797089431000) == ts_to_iso(1797089431) == "2026-12-12T15:30:31Z"
    assert ts_to_iso(None) == ""
    assert public_email_from("orders: a.b@shop.example") == "a.b@shop.example"
    assert public_email_from("no email here") == ""


@pytest.mark.parametrize("url,signal", [
    ("", "no_website"),
    ("https://linktr.ee/x", "link_in_bio_only"),
    ("https://beacons.ai/x", "link_in_bio_only"),
    ("https://wa.me/10000000000", "whatsapp_link_only"),
    ("https://www.instagram.com/x", "social_link_only"),
    ("https://www.etsy.com/shop/x", "marketplace_or_booking_link_only"),
    ("https://www.amazon.in/shop/x", "marketplace_or_booking_link_only"),
    ("https://mybakery.wixsite.com/home", "free_builder_subdomain"),
])
def test_link_classes(url, signal):
    assert classify_link(url) == [signal]


def test_own_site_links():
    assert own_site_links(["https://linktr.ee/x", "https://testbakery.example/"]) == ["https://testbakery.example/"]
    assert classify_link("https://testbakery.example/") == []


def test_prefilter_prefers_selling_posts():
    cands = instagram.parse_search([read("instagram_search.json")])
    selling = cands[0]
    selling_rank = rank(selling)
    selling.postText = "nice sunset"
    assert rank(selling) < selling_rank


@pytest.mark.parametrize("text,headline,skipped", [
    ("WE'RE HIRING | Angular developer. Location: remote", "", True),
    ("We are hiring a senior sales executive, send your CV", "", True),
    ("A remote web development role paying $2,500 a month", "", True),
    ("Top recruitment tips for 2027", "Recruiter at Test Staffing", True),
    ("Fresh croissants every morning, DM to order", "Owner, Test Bakery", False),
    ("Our salon now offers bridal makeup, book a slot", "Founder, Test Salon", False),
])
def test_job_ads_and_recruiters_are_skipped_before_scoring(text, headline, skipped):
    from social_radar.models import Candidate
    from social_radar.pipeline import drop_job_ads
    from social_radar.safety import RunLog

    class Log(RunLog):
        def __init__(self):
            self.notes = []

        def note(self, platform, text, **fields):
            self.notes.append((platform, text, fields))

    c = Candidate(platform="linkedin", handle="test-owner", displayName="Test Owner",
                  profileUrl="https://www.linkedin.com/in/test-owner", postText=text,
                  headline=headline)
    log = Log()
    keep, counts = drop_job_ads([c], log)
    assert (keep == []) is skipped
    assert counts == ({"linkedin": 1} if skipped else {})
    assert bool(log.notes) is skipped


def test_linkedin_search_cards_profiles_and_checked_post_links():
    from datetime import datetime

    from social_radar.platforms import linkedin

    fx = json.loads(read("linkedin_search.json"))
    now = datetime.fromisoformat(fx["now"].replace("Z", "+00:00"))
    cands = linkedin.parse_search(fx["html"], [fx["document"]], "q", "t", text=fx["text"], now=now)
    assert [c.handle for c in cands] == ["test-agency-ltd", "jane-sample-123", "old-post-person"]
    agency, jane, old = cands
    assert agency.profileUrl == "https://www.linkedin.com/company/test-agency-ltd/"
    assert "white label web design partner" in agency.postText and "more" not in agency.postText
    assert agency.postUrl.startswith("https://www.linkedin.com/feed/update/urn:li:activity:")
    assert jane.headline == "Founder at Sample Cakes | Home baker"
    assert jane.profileUrl == "https://www.linkedin.com/in/jane-sample-123/"
    assert jane.postUrl and jane.postedAt.startswith("2026-12-14T05:03")
    # the third id is 3 days old but the card says "1h": the link is dropped, never guessed
    assert old.postUrl == "" and old.postedAt == ""
    assert all(c.enriched for c in cands)


async def test_collector_keeps_cards_read_before_a_stop(monkeypatch, tmp_path):
    """A platform stop must not lose the cards already read (LinkedIn has no profile step)."""
    from social_radar import collect
    from social_radar.cdp import PageResult
    from social_radar.models import Candidate
    from social_radar.safety import PlatformBlocked, RunLog

    calls = {"n": 0}

    class FakeSession:
        def __init__(self, **kw):
            self.tab = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        def remaining_loads(self):
            return 40

        async def load(self, url):
            calls["n"] += 1
            if calls["n"] == 2:
                raise PlatformBlocked("linkedin", "HTTP 429 on the page", url)
            return PageResult(url=url, status=200), {"text": ""}

        async def html(self):
            return ""

    card = Candidate(platform="linkedin", handle="jane-sample-123", displayName="Jane Sample",
                     profileUrl="https://www.linkedin.com/in/jane-sample-123/", postText="Need a website")
    monkeypatch.setattr(collect, "SafeSession", FakeSession)
    monkeypatch.setattr(collect.linkedin, "parse_search", lambda *a, **k: [card])
    kept = []
    cands, stop = await collect.collect_platform(
        "linkedin", ["q1", "q2", "q3"], port=9444, runlog=RunLog(tmp_path / "r.jsonl"), max_loads=40,
        search_loads=40, skip_accounts=set(), on_candidate=kept.append)
    assert stop.startswith("stopped") and calls["n"] == 2  # stopped at once, no third load
    assert [c.handle for c in kept] == ["jane-sample-123"]


def test_facebook_search_reads_pages_from_the_embedded_json():
    import json as _json

    from social_radar.platforms import facebook

    node = {"profile": {"__typename": "User", "id": "1", "url": "https://www.facebook.com/testbakery.page",
                        "name": "Test Bakery Testpur"},
            "logging_model": {"module_role": "ENTITY_PAGES"},
            "profile_name_with_possible_nickname": "Test Bakery Testpur",
            "primary_snippet_text_with_entities": {
                "text": "Bakery \u00b7 1.2 km \u00b7 Shop 1, Test Road, Testpur, Gujarat, India \u00b7 Open now "
                        "\u00b7 1.2K followers"}}
    other = dict(node, profile={"url": "https://www.facebook.com/profile.php?id=100000000000001",
                                "name": "Test Salon"},
                 profile_name_with_possible_nickname="Test Salon",
                 primary_snippet_text_with_entities={"text": "Beauty salon \u00b7 3 followers"})
    doc = {"require": [["x", {"__bbox": {"result": {"data": {"edges": [node, other]}}}}]]}
    html = f'<script type="application/json" data-sjs>{_json.dumps(doc)}</script>'
    cands = facebook.parse_search(html, [], "bakery testpur", "2026-12-14T08:00:00Z")
    assert [c.handle for c in cands] == ["testbakery.page", "profile.php?id=100000000000001"]
    assert cands[0].followers == 1200 and cands[0].platformCategory == "Bakery"
    assert cands[1].profileUrl == "https://www.facebook.com/profile.php?id=100000000000001"
    assert "Testpur" in cands[0].bio and cands[0].city == ""


def test_facebook_profile_reads_intro_details_website_and_latest_post():
    from social_radar.platforms import facebook

    text = "\n".join([
        "Number of unread notifications", "Test Bakery Testpur", "620 followers \u2022 0 following",
        "Message", "Follow", "Search", "Fresh bread and cakes in Testpur since 2001.", "Bakery",
        "More", "All", "About", "Followers", "Photos", "More", "Details", "Open now",
        "Shop 1, Test Road, Testpur, India", "Contact info", "090000 00000", "Links", "testbakery.example",
        "Posts", "Filters", "Facebook", "Test Bakery Testpur", "\u00b7",
        "Christmas plum cakes are ready, order at the counter. See more", "See translation", "+29", "9",
        "Comment as Test User"])
    html = ('<a href="https://l.facebook.com/l.php?u=http%3A%2F%2Fwww.testbakery.example%2F%3Ffbclid%3DAbC">'
            '<a href="https://l.facebook.com/l.php?u=https%3A%2F%2Fwww.bing.com%2Fmaps%3Fv%3D2">'
            '<a href="https://l.facebook.com/l.php?u=https%3A%2F%2Fapi.whatsapp.com%2Fsend%3Fphone%3D'
            '%252B919000000000%26token%3DstandInToken">')
    info = facebook.parse_profile(html, [], "testbakery.page", text=text)
    assert info["followers"] == 620 and info["platformCategory"] == "Bakery"
    assert info["website"] == "http://www.testbakery.example/"  # fbclid dropped, map link ignored
    assert info["bioLinks"] == ["https://api.whatsapp.com/send?phone=%2B919000000000"]  # viewer token dropped
    assert "Fresh bread" in info["bio"] and "Test Road" in info["bio"]
    assert "00000" not in info["bio"]  # phone numbers are not copied
    assert info["recentPosts"][0]["postText"] == "Christmas plum cakes are ready, order at the counter."
    assert info["recentPosts"][0]["postUrl"] == ""  # no post link: Facebook drafts are DMs


def test_facebook_post_drops_date_letters_and_song_credits():
    from social_radar.platforms import facebook

    letters = [ch + "͏" for ch in "Sponsored 8b6f3"]  # Facebook's obfuscated date / label
    # only date letters: no post
    assert facebook.clean_post_text("\n".join(letters + ["·"])) == ""
    # only a reel's song credit: no post
    assert facebook.clean_post_text("\n".join(["﻿Test Song Title", "· Test Artist", "·"])) == ""
    # a caption that only repeats the song title: no post
    assert facebook.clean_post_text("\n".join(
        letters + ["·", "﻿Test Song Title", "· Test Artist", "·", "Test song title", "…"])) == ""
    # the owner's own words survive, without the letters and the credit
    assert facebook.clean_post_text("\n".join(
        letters + ["·", "﻿Test Song Title", "· Test Artist", "·",
                   "Fresh cupcakes every Sunday, order by Saturday"])) == "Fresh cupcakes every Sunday, order by Saturday"
    # the same rule runs inside parse_profile
    text = "\n".join(["Test Salon Testpur", "300 followers", "Message", "Hair and skin care.", "Beauty salon",
                      "More", "All", "Details", "Testpur, India", "Posts", "·", *letters,
                      "·", "﻿Test Song Title", "· Test Artist", "·", "Like"])
    info = facebook.parse_profile("", [], "testsalon", text=text)
    assert "recentPosts" not in info and "Testpur" in info["bio"]


def test_facebook_navigation_stays_read_only():
    from social_radar.platforms import facebook
    from social_radar.safety import ActionNotAllowed, check_navigation_url

    check_navigation_url("facebook", facebook.search_url("salon testpur"))
    check_navigation_url("facebook", facebook.profile_url("profile.php?id=100000000000001"))
    for bad in ("https://www.facebook.com/messages/t/1", "https://www.facebook.com/sharer/sharer.php?u=x",
                "https://www.facebook.com/dialog/feed", "https://www.facebook.com/login/"):
        with pytest.raises(ActionNotAllowed):
            check_navigation_url("facebook", bad)


def test_x_search_reads_tweets_with_their_authors_in_both_layouts():
    import json as _json

    from social_radar.platforms import x as xp

    def tweet(tid, user, text):
        return {"__typename": "Tweet", "rest_id": tid,
                "core": {"user_results": {"result": user}},
                "legacy": {"full_text": text, "created_at": "Sun Dec 14 06:10:31 +0000 2026", "id_str": tid}}

    new_layout = {"__typename": "User", "core": {"screen_name": "testbakery_in", "name": "Test Bakery"},
                  "location": {"location": "Testpur, India"},
                  "legacy": {"description": "Home bakery. DM to order.", "followers_count": 812,
                             "entities": {"url": {"urls": [{"expanded_url": "https://linktr.ee/testbakery"}]}}}}
    old_layout = {"__typename": "User",
                  "legacy": {"screen_name": "testsalon", "name": "Test Salon", "description": "Unisex salon",
                             "followers_count": 40, "location": "Testpur"}}
    doc = {"data": {"search_by_raw_query": {"search_timeline": {"timeline": {"instructions": [{"entries": [
        {"content": {"itemContent": {"tweet_results": {"result": tweet("1001", new_layout,
                                                                      "Plum cakes ready, DM to order")}}}},
        {"content": {"itemContent": {"tweet_results": {"result": {
            "__typename": "TweetWithVisibilityResults",
            "tweet": tweet("1002", old_layout, "Bridal makeup slots open this week")}}}}},
        {"content": {"itemContent": {"tweet_results": {"result": tweet("1003", old_layout,
                                                                      "RT @someone: hello")}}}},
    ]}]}}}}}
    cands = xp.parse_search([_json.dumps(doc)], "dm to order", "2026-12-14T08:00:00Z")
    assert [c.handle for c in cands] == ["testbakery_in", "testsalon"]
    a, b = cands
    assert a.postUrl == "https://x.com/testbakery_in/status/1001" and a.postedAt == "2026-12-14T06:10:31Z"
    assert a.website == "https://linktr.ee/testbakery" and a.followers == 812
    assert "Location: Testpur, India" in a.bio  # stated location goes to the model as data
    assert b.displayName == "Test Salon" and b.postText.startswith("Bridal makeup")


def test_x_navigation_stays_read_only():
    from social_radar.platforms import x as xp
    from social_radar.safety import ActionNotAllowed, check_navigation_url

    check_navigation_url("x", xp.search_url("dm to order"))
    for bad in ("https://x.com/intent/tweet?text=hi", "https://x.com/compose/post", "https://x.com/messages",
                "https://x.com/i/flow/login", "https://x.com/testbakery_in/follow"):
        with pytest.raises(ActionNotAllowed):
            check_navigation_url("x", bad)
