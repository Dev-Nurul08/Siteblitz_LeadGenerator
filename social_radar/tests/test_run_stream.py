"""run(): scoring happens while collecting, and --max-drafts stops the page loads (fakes only:
no browser, no model, no network)."""

import asyncio

from social_radar import pipeline
from social_radar.models import Candidate


class FakeScorer:
    def __init__(self, _secrets):
        pass

    async def online(self):
        return True

    async def aclose(self):
        pass

    async def score(self, c, _earlier):
        await asyncio.sleep(0)
        return {"isBusiness": True, "score": 85, "reasons": ["Says DM to order"], "category": "bakery",
                "businessName": c.displayName, "country": "India", "city": "", "language": "en",
                "kind": "dm",
                "draft": f"Hi {c.displayName}, your cakes look lovely. If a simple menu page helps, see siteblitz.in",
                "followups": ["A short tip for later.", "A soft check-in."]}, []


def fake_cands(n, bio):
    return [Candidate(platform="instagram", handle=f"test_bakery_{i}", displayName=f"Test Bakery {i}",
                      profileUrl=f"https://www.instagram.com/test_bakery_{i}/",
                      postText="Fresh cakes daily, DM to order", bio=bio,
                      foundAt="2026-12-14T08:00:00Z") for i in range(n)]


def setup(monkeypatch, tmp_path, cands):
    loads = {"n": 0}

    async def fake_collect(platform, queries, *, on_candidate, should_stop, **_kw):
        for c in cands:
            if should_stop():
                return [], "draft target reached"
            loads["n"] += 1
            on_candidate(c)
            await asyncio.sleep(0.01)  # the scorers run between page loads
        return [], "done"

    monkeypatch.setattr(pipeline, "OUT_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "Scorer", FakeScorer)
    monkeypatch.setattr(pipeline, "load_secrets", lambda: None)
    monkeypatch.setattr(pipeline, "collect_platform", fake_collect)
    return loads


def go(**kw):
    return asyncio.run(pipeline.run(["instagram"], {"instagram": ["#test"]}, max_loads=40,
                                    search_loads={}, min_score=60, ports={}, check_sites=False, **kw))


def test_draft_target_stops_collecting_and_writes_exactly_the_target(monkeypatch, tmp_path):
    loads = setup(monkeypatch, tmp_path, fake_cands(30, "Home bakery in Testpur, India"))
    summary = go(max_drafts=5)
    assert summary["drafts_written"] == 5
    assert loads["n"] < 30  # stopped loading pages early
    assert summary["write_actions"] == 0


def test_country_filter_keeps_only_leads_whose_data_states_it(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path, fake_cands(6, "Home bakery in Testpur"))  # no country in the data
    summary = go(max_drafts=5, country="India")
    assert summary["drafts_written"] == 0
    assert summary["per_platform"]["instagram"]["skipped"] == {"country not stated as India": 6}


def test_no_website_filter_skips_accounts_with_a_working_own_site():
    c = fake_cands(1, "Home bakery")[0]
    c.website, c.websiteSignals = "https://testbakery.example/", ["own_website_ok"]
    assert pipeline.has_working_own_site(c)
    c.websiteSignals = ["site_unreachable"]
    assert not pipeline.has_working_own_site(c)  # a dead site is no website
    c.website, c.websiteSignals = "https://linktr.ee/testbakery", ["link_in_bio_only"]
    assert not pipeline.has_working_own_site(c)
