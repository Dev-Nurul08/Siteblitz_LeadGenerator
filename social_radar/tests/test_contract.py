"""Every draft written must match the shared contract; the draft rules are enforced locally."""

import copy

import pytest

from social_radar.contract import validate_record
from social_radar.models import Candidate
from social_radar.pipeline import to_record
from social_radar.scorer import check_draft, looks_hindi

GOOD = {
    "platform": "instagram", "kind": "comment", "postUrl": "https://www.instagram.com/p/AAA111/",
    "profileUrl": "https://www.instagram.com/test_home_bakery/", "handle": "test_home_bakery",
    "displayName": "Test Home Bakery", "businessName": "Test Home Bakery", "country": "United Kingdom",
    "city": "Testville", "category": "bakery", "postExcerpt": "Weekly menu is up! Lemon drizzle loaf.",
    "postedAt": "2026-12-14T06:10:31Z", "foundAt": "2026-12-14T06:20:00Z", "score": 82,
    "reasons": ["Only a Linktree link in bio", "Posts a weekly menu"],
    "draft": "That lemon drizzle loaf looks lovely. If you ever want a simple online menu page, SiteBlitz can help - siteblitz.in",
    "followups": ["A small tip: a menu page people can find on Google helps.", "Hope the Christmas orders go well."],
    "language": "en", "model": "qwen3.8:27b", "runId": "20261214T0636Z-test",
}


def test_good_record_passes():
    assert validate_record(GOOD) == []


@pytest.mark.parametrize("change,needle", [
    ({"platform": "tiktok"}, "platform"),
    ({"kind": "like"}, "kind"),
    ({"language": "fr"}, "language"),
    ({"score": 101}, "score"),
    ({"score": 80.5}, "score"),
    ({"score": True}, "score"),
    ({"reasons": []}, "reasons"),
    ({"reasons": ["a", "b", "c", "d", "e", "f"]}, "reasons"),
    ({"followups": ["a", "b", "c"]}, "followups"),
    ({"draft": "x" * 601}, "draft"),
    ({"postExcerpt": "x" * 501}, "postExcerpt"),
    ({"postExcerpt": "  "}, "postExcerpt"),
    ({"profileUrl": "instagram.com/x"}, "profileUrl"),
    ({"foundAt": "yesterday"}, "foundAt"),
    ({"publicEmail": "not-an-email"}, "publicEmail"),
    ({"extra": 1}, "unknown"),
])
def test_broken_records_fail(change, needle):
    rec = copy.deepcopy(GOOD)
    rec.update(change)
    errors = validate_record(rec)
    assert errors and any(needle in e for e in errors), errors


def test_missing_required_field_fails():
    rec = copy.deepcopy(GOOD)
    del rec["runId"]
    assert validate_record(rec) == ["missing runId"]


def test_comment_needs_post_url_dm_does_not():
    rec = copy.deepcopy(GOOD)
    del rec["postUrl"]
    assert any("postUrl" in e for e in validate_record(rec))
    rec["kind"] = "dm"
    assert validate_record(rec) == []


def cand(**kw):
    base = dict(platform="instagram", handle="test_home_bakery", displayName="Test Home Bakery",
                profileUrl="https://www.instagram.com/test_home_bakery/",
                postUrl="https://www.instagram.com/p/AAA111/",
                postText="Weekly menu is up! Lemon drizzle loaf and brownies. DM to order. Testville.",
                postedAt="2026-12-14T06:10:31Z", bio="Home-baked goods in Testville",
                website="https://linktr.ee/testbakery", foundAt="2026-12-14T06:20:00Z")
    base.update(kw)
    return Candidate(**base)


def model_result(**kw):
    base = {"isBusiness": True, "score": 84, "reasons": ["Only a Linktree link", "Weekly menu with prices"],
            "category": "home bakery", "businessName": "Test Home Bakery", "country": "Narnia",
            "city": "Testville", "language": "en", "kind": "comment",
            "draft": "Your lemon drizzle loaf looks lovely. If a simple menu page would ever help, SiteBlitz can build one - siteblitz.in",
            "followups": ["Quick tip: a menu people can find on Google saves DMs.", "Hope the Christmas rush goes well."]}
    base.update(kw)
    return base


def test_to_record_matches_contract_and_drops_unstated_country():
    rec = to_record(cand(), model_result(), "run-1")
    assert validate_record(rec) == []
    assert rec["city"] == "Testville"  # stated in the data
    assert rec["country"] == "Narnia"  # kept only because a stated city backs it
    rec2 = to_record(cand(), model_result(city="Paris", country="France"), "run-1")
    assert "city" not in rec2 and "country" not in rec2  # not in the data: dropped, never invented


def test_dm_record_has_no_post_url_so_dedupe_is_per_account():
    rec = to_record(cand(), model_result(kind="dm"), "run-1")
    assert "postUrl" not in rec and rec["kind"] == "dm"
    assert rec["postExcerpt"].startswith("Weekly menu")


def test_post_excerpt_falls_back_to_bio():
    rec = to_record(cand(postText="", postUrl=""), model_result(kind="dm"), "run-1")
    assert rec["postExcerpt"] == "Home-baked goods in Testville"


@pytest.mark.parametrize("change,needle", [
    ({"draft": "Lovely lemon drizzle loaf \U0001F370 - siteblitz.in"}, "emoji"),
    ({"draft": "Lemon drizzle loaf looks great. DM me for a website. siteblitz.in"}, "banned"),
    ({"draft": "Lemon drizzle loaf! We can grow your sales by 300% - siteblitz.in"}, "banned"),
    ({"draft": "Lemon drizzle loaf looks great. We have helped 50 bakeries - siteblitz.in"}, "banned"),
    ({"draft": "Lemon drizzle loaf looks great. We often help home bakers - siteblitz.in"}, "banned"),
    ({"draft": "Lemon drizzle loaf looks great. Need a website?"}, "siteblitz.in"),
    ({"draft": "Great post, keep it up. Need a website? siteblitz.in"}, "specific"),
    ({"draft": "x" * 290 + " siteblitz.in loaf"}, "longer"),
    ({"language": "hi-Latn"}, "Roman Hindi"),
    ({"followups": ["only one"]}, "follow-ups"),
])
def test_draft_rules(change, needle):
    problems = check_draft(model_result(**change), cand(), [])
    assert problems and any(needle in p for p in problems), problems


def test_good_draft_passes_and_similar_draft_is_rejected():
    result = model_result()
    assert check_draft(result, cand(), []) == []
    problems = check_draft(result, cand(), [result["draft"].replace("lovely", "great")])
    assert any("similar" in p for p in problems)


def test_roman_hindi_only_for_hindi_posts():
    hinglish = "Aaj ka special menu hai, order ke liye message karo, bahut tasty hai aur fresh bhi"
    assert looks_hindi(hinglish)
    assert not looks_hindi("Weekly menu is up, order now for Friday collection please")
    result = model_result(language="hi-Latn",
                          draft="Aapka lemon loaf bahut accha lag raha hai. Website chahiye toh siteblitz.in")
    assert check_draft(result, cand(postText=hinglish + " lemon loaf"), []) == []


@pytest.mark.parametrize("change,reason_start", [
    (dict(cand_kw=dict(headline="Founder, Test Digital Marketing Agency")), "profile"),
    (dict(cand_kw=dict(bio="White label web design for agencies")), "profile"),
    (dict(model_kw=dict(category="marketing-agency")), "category"),
    (dict(cand_kw=dict(postText="We are a creative agency in Testville, talk to us")), "post"),
    (dict(model_kw=dict(draft="Lovely work. If you need white-label website builds you can resell, "
                              "see siteblitz.in")), "draft"),
])
def test_agencies_and_white_label_pitches_become_partners_below_60(change, reason_start):
    from social_radar.prefilter import PARTNER_SCORE_CAP, partner_reason

    c = cand(**change.get("cand_kw", {}))
    r = model_result(score=92, **change.get("model_kw", {}))
    why = partner_reason(category=r["category"], post=c.postText, draft=r["draft"],
                         profile=" ".join([c.displayName, c.handle, c.headline, c.bio]))
    assert why.startswith(reason_start)
    rec = to_record(c, r, "run-1")
    assert rec["category"] == "partner"
    assert rec["score"] == PARTNER_SCORE_CAP < 60  # never written as a customer draft
    assert validate_record(rec) == []


def test_a_business_owner_stays_a_customer():
    rec = to_record(cand(headline="Owner, Test Salon"), model_result(score=88, category="salon"), "run-1")
    assert rec["category"] == "salon" and rec["score"] == 88


def test_rank_puts_agencies_below_the_same_post_from_a_shop():
    from social_radar.prefilter import rank

    shop = cand()
    agency = cand(handle="test_growth_agency", displayName="Test Growth Agency",
                  postText=shop.postText + " Our agency does social media management too.")
    assert rank(agency) < rank(shop)
