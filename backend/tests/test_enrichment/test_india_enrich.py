"""
India lead enrichment (scripts/india_enrich.py).

Only what the business's own fetched pages show, each with the page URL; nothing guessed. Rows without an own
website are labelled needs_website. The checkpoint makes a re-run visit nothing twice. A local HTTP server
stands in for business websites (the `serve` fixture of test_site_visit switches the SSRF guard off for it);
no external host is contacted.
"""

import csv
import json
import time

import pytest

from backend.app.engines.enrichment.discovery import DiscoveredContact
from backend.app.engines.enrichment.site_visit import SiteVisit
from backend.tests.test_enrichment import test_site_visit
from backend.tests.test_enrichment.test_site_visit import HTML, ROBOTS_OPEN, TEXT
from scripts import india_enrich as ie

serve = test_site_visit.serve   # local HTTP server fixture with the SSRF guard off for loopback only
INPUT_FIELDS = ["name", "category", "address", "city", "state", "pincode", "lat", "lon", "phone", "website",
                "socials", "source"]


def read_parts(folder):
    rows = []
    for part in sorted(folder.glob("part-*.csv")):
        with open(part, encoding="utf-8-sig", newline="") as handle:
            rows += list(csv.DictReader(handle))
    return rows


def write_input(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=INPUT_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({f: row.get(f, "") for f in INPUT_FIELDS})


# ---------- which rows need a website (the sales lead) ----------

def test_rows_without_an_own_website_are_the_sales_leads():
    assert ie.pick_website([""]) == (None, "no_website")
    assert ie.pick_website(["  "]) == (None, "no_website")
    assert ie.pick_website(["https://www.facebook.com/glowsalon"]) == (None, "social_only")
    assert ie.pick_website(["wa.me/919000000021"]) == (None, "social_only")
    assert ie.pick_website(["https://www.justdial.com/Surat/Glow-Salon"]) == (None, "listing_only")
    assert ie.pick_website(["https://maps.google.co.in/?cid=123"]) == (None, "listing_only")
    assert ie.pick_website(['["https://instagram.com/glow", "glowsalon.in"]']) == ("https://glowsalon.in", "")
    assert ie.pick_website(["http://glowsalon.in/"]) == ("http://glowsalon.in", "")


def test_site_status_marks_dead_domains_parked_pages_and_social_redirects():
    base = {"listed_url": "https://glow.in"}
    assert ie.site_status({**base, "outcome": "ok", "final_url": "https://www.glow.in/home"}) == ("live", "")
    assert ie.site_status({**base, "outcome": "ok", "final_url": "https://glowgroup.com/"}) == ("redirect", "")
    assert ie.site_status({**base, "outcome": "failed", "note": ie.NO_DNS_NOTE}) == ("dead", "domain_not_resolving")
    assert ie.site_status({**base, "outcome": "failed", "note": "timeout"}) == ("dead", "")
    assert ie.site_status({**base, "outcome": "failed", "note": ie.PARKED_NOTE}) == ("parked", "parked_page")
    assert ie.site_status({**base, "outcome": "social"}) == ("redirects_to_social", "site_redirects_to_social")
    assert ie.site_status({**base, "outcome": "protected"}) == ("protected", "")
    assert ie.site_status({**base, "outcome": "robots_blocked"}) == ("robots_blocked", "")


def test_domain_key_groups_one_business_but_not_a_site_builder():
    assert ie.domain_key("https://stores.amaron.in/surat") == "amaron.in"
    assert ie.domain_key("https://www.abc.co.in") == "abc.co.in"
    assert ie.domain_key("https://glow.wixsite.com/salon") == "glow.wixsite.com"
    assert ie.domain_key("https://glow.godaddysites.com") == "glow.godaddysites.com"


# ---------- phones ----------

def test_text_phones_need_a_prefix_or_a_phone_word():
    signals = ie.PageSignals()
    signals.read("""<html><body><p>Call us: 90000 00021</p><p>Order no 9000000022</p>
        <p>+91 261 234 5678</p><p>Fax: 0261-2345679</p><p>Pin 396445, since 12-05-2024</p>
        <p>Mobile: 9999999999 / 9876543210</p><a href="tel:+91-90000-00007">ring</a></body></html>""",
                 "https://glow.in/contact")
    assert set(signals.phones) == {"+919000000021", "+912612345678", "+919000000007"}
    assert signals.phones["+919000000007"]["method"] == "tel_link"
    first = signals.phones["+919000000021"]
    assert (first["method"], first["detail"], first["source_url"]) == ("visible_text", "mobile",
                                                                       "https://glow.in/contact")
    assert "90000 00021" in first["excerpt"]
    assert signals.phones["+912612345678"]["detail"] == "landline"


def test_a_time_after_a_number_is_not_glued_onto_it():
    signals = ie.PageSignals()
    # seen on a real page in the 2026-12-03 sample: the hour "8" was read as a 12th digit (+91180026668688)
    signals.read("<p>India Post Helpline: 18002666868 8:00 AM - 8:00 PM</p>", "https://glow.in/")
    assert set(signals.phones) == {"+9118002666868"}
    assert signals.phones["+9118002666868"]["detail"] == "toll_free"


def test_numbers_in_scripts_comments_and_head_are_not_read():
    signals = ie.PageSignals()
    signals.read('<head><title>Call 90000 00021</title></head><script>var t = "+91 90000 00021";</script>'
                 '<!-- tel: +91 90000 00007 --><p>Hello</p>', "https://glow.in/")
    assert signals.phones == {}


def test_the_india_mobile_export_columns_are_read():
    # header of IN_mobile_places_part01_of_03.csv (scripts/india_mobile_export.py, 2026-12-03)
    header = ("mobile,other_mobiles,landlines,name,category,address,city,state,state_from,pincode,pincode_from,lat,"
              "lon,website,facebook,instagram,linkedin,tiktok,youtube,twitter,whatsapp,linktree,emails,"
              "online_presence,confidence,source,overture_id").split(",")
    cols = ie.Columns.of(header)
    row = {"mobile": "+919000000021", "other_mobiles": "+919000000007; +919000000008", "landlines": "02612345678",
           "city": "(city not given)", "state": "(state not given)", "website": "http://20mcc.in/"}
    assert ie.row_website(row, cols) == ("http://20mcc.in", "")
    assert ie.input_phones(row, cols) == {"+919000000021", "+919000000007", "+919000000008", "+912612345678"}
    assert ie.row_priority({**row, "city": "Navsari"}, cols) == 0 and ie.row_priority(row, cols) == 2


# ---------- WhatsApp ----------

def test_whatsapp_links_need_the_full_number():
    signals = ie.PageSignals()
    signals.read('<a href="https://wa.me/919000000021?text=Hi">WA</a>'
                 '<a href="https://api.whatsapp.com/send?phone=919000000007&amp;text=hello">chat</a>'
                 '<a href="https://wa.me/9000000020">10 digits: no country code</a>'
                 '<a href="https://chat.whatsapp.com/AbCdEf123">group invite</a>'
                 '<a href="https://wa.me/message/ABCDEF123">short link</a>', "https://glow.in/")
    assert set(signals.whatsapp) == {"+919000000021", "+919000000007", "https://wa.me/message/ABCDEF123"}
    assert signals.whatsapp["+919000000021"]["method"] == "whatsapp_link"


# ---------- socials ----------

@pytest.mark.parametrize("url, expected", [
    ("https://www.facebook.com/GlowSalonNavsari/", ("facebook", "https://www.facebook.com/GlowSalonNavsari")),
    ("https://m.facebook.com/profile.php?id=10001234", ("facebook", "https://www.facebook.com/profile.php?id=10001234")),
    ("https://www.facebook.com/sharer/sharer.php?u=https://glow.in", None),
    ("https://www.facebook.com/", None),
    ("https://facebook.com/wix", None),
    ("https://www.instagram.com/glow.salon/?hl=en", ("instagram", "https://www.instagram.com/glow.salon")),
    ("https://www.instagram.com/p/C1abcDEF/", None),
    ("https://in.linkedin.com/company/glow-salon/about", ("linkedin", "https://www.linkedin.com/company/glow-salon")),
    ("https://www.linkedin.com/shareArticle?url=x", None),
    ("https://www.youtube.com/@GlowSalon", ("youtube", "https://www.youtube.com/@GlowSalon")),
    ("https://www.youtube.com/channel/UC123abc", ("youtube", "https://www.youtube.com/channel/UC123abc")),
    ("https://www.youtube.com/watch?v=abc", None),
    ("https://youtu.be/abc", None),
    ("https://twitter.com/intent/tweet?text=x", None),
    ("https://x.com/glowsalon", ("twitter", "https://x.com/glowsalon")),
])
def test_social_profile_links_vs_share_post_video_and_template_links(url, expected):
    assert ie.social_profile(url) == expected


def test_json_ld_same_as_telephone_and_date_modified():
    signals = ie.PageSignals()
    signals.read('<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":'
                 '"HairSalon","telephone":"+91 90000 00021","sameAs":["https://www.instagram.com/glow.salon",'
                 '"https://www.facebook.com/sharer.php"]},{"@type":"WebPage","dateModified":"2023-04-05T10:00:00'
                 '+05:30"}]}</script>', "https://glow.in/")
    assert signals.phones["+919000000021"]["method"] == "json_ld_telephone"
    assert list(signals.socials) == ["https://www.instagram.com/glow.salon"]
    assert signals.socials["https://www.instagram.com/glow.salon"]["method"] == "json_ld_sameAs"
    assert signals.modified == "2023-04-05"


# ---------- site hints ----------

def test_tech_generator_copyright_and_modified_hints():
    signals = ie.PageSignals()
    signals.read('<html><head><meta name="generator" content="WordPress 5.2.4">'
                 '<meta property="og:updated_time" content="2021-06-01T00:00:00+00:00">'
                 '<link rel="stylesheet" href="/wp-content/themes/x/style.css"></head>'
                 '<body><footer>Copyright &copy; 2018 - 2021 Glow Salon</footer></body></html>', "https://glow.in/")
    assert "wordpress" in signals.tech
    assert signals.generator == "WordPress 5.2.4"
    assert signals.copyright_year == 2021
    assert signals.modified == "2021-06-01"
    wix = ie.PageSignals()
    wix.read('<img src="https://static.wixstatic.com/media/x.jpg"><p>© 2024 by Glow</p>', "https://glow.in/")
    assert wix.tech == {"wix"} and wix.copyright_year == 2024


# ---------- visits: own pages only, robots, nothing invented ----------

HOME = (b'<html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
        b'<link href="/wp-content/themes/glow/style.css" rel="stylesheet"></head><body>'
        b'<p>Glow Salon, Navsari. Call: 90000 00021</p>'
        b'<a href="https://www.facebook.com/GlowSalonNavsari">fb</a>'
        b'<a href="https://www.facebook.com/sharer/sharer.php?u=x">share</a>'
        b'<a href="https://wa.me/919000000021">WhatsApp</a>'
        b'<footer>&copy; 2019 Glow Salon</footer></body></html>')
CONTACT = (b'<html><body><p>Write to <a href="mailto:owner@glowsalon.in">us</a></p>'
           b'<p>Mobile: 90000 00007</p></body></html>')


async def test_visit_reads_the_own_pages_and_keeps_each_source(serve):
    host, hits = serve({"/robots.txt": ROBOTS_OPEN, "/": (200, HTML, HOME), "/contact": (200, HTML, CONTACT)})
    record = await ie.enrich_site(f"http://{host}")
    assert (record["outcome"], record["has_viewport"], record["has_https"]) == ("ok", True, False)
    assert [(e["value"], e["source_url"]) for e in record["emails"]] == [("owner@glowsalon.in",
                                                                          f"http://{host}/contact")]
    home = record["final_url"]   # the homepage URL as the server answered it
    assert home.rstrip("/") == f"http://{host}"
    assert {p["value"]: p["source_url"] for p in record["phones"]} == {
        "+919000000021": home, "+919000000007": f"http://{host}/contact"}
    assert [w["value"] for w in record["whatsapp"]] == ["+919000000021"]
    assert [s["value"] for s in record["socials"]] == ["https://www.facebook.com/GlowSalonNavsari"]
    assert record["tech"] == ["wordpress"] and record["copyright_year"] == 2019
    assert hits == ["/robots.txt", "/", "/contact"]   # stops at the first page with an email


async def test_robots_disallow_means_no_page_is_read(serve):
    host, hits = serve({"/robots.txt": (200, TEXT, b"User-agent: *\nDisallow: /\n"),
                        "/": (200, HTML, b"<p>Call: 90000 00021</p>")})
    record = await ie.enrich_site(f"http://{host}")
    assert record["outcome"] == "robots_blocked" and record["phones"] == [] and hits == ["/robots.txt"]


async def test_a_site_without_contacts_gets_none_invented(serve):
    host, _ = serve({"/robots.txt": ROBOTS_OPEN,
                     "/": (200, HTML, b"<html><body>Glow Salon, Navsari. Open daily.</body></html>")})
    record = await ie.enrich_site(f"http://{host}")
    assert record["outcome"] == "ok"
    assert record["emails"] == record["phones"] == record["whatsapp"] == record["socials"] == []


def test_contacts_read_on_another_host_are_dropped():
    visit = SiteVisit(listed_url="https://glow.in", outcome="ok", final_url="https://www.glow.in/")
    visit.contacts = [DiscoveredContact(email="owner@glow.in", source_url="https://www.glow.in/contact"),
                      DiscoveredContact(email="sales@agency.com", source_url="https://agency.com/contact"),
                      DiscoveredContact(email="x@glow.in", source_url=None)]
    signals = ie.PageSignals()
    signals.read('<a href="tel:+919000000021">c</a>', "https://agency.com/contact")
    record = ie.build_record("https://glow.in", visit, signals)
    assert [e["value"] for e in record["emails"]] == ["owner@glow.in"]
    assert record["phones"] == []
    assert record["dropped_other_host"] == {"email": 2, "phone": 1}


# ---------- input, checkpoint, outputs ----------

def test_ready_txt_lists_files_relative_absolute_and_globbed(tmp_path):
    (tmp_path / "parts").mkdir()
    for name in ("a.csv", "b.csv"):
        (tmp_path / "parts" / name).write_text("name,website\n", encoding="utf-8")
    other = tmp_path / "other.csv"
    other.write_text("name,website\n", encoding="utf-8")
    ready = tmp_path / "READY.txt"
    ready.write_text(f"# India mobile export\nparts/*.csv\n\n{other}\n", encoding="utf-8")
    assert ie.ready_files(ready) == [tmp_path / "parts" / "a.csv", tmp_path / "parts" / "b.csv", other]
    ready.write_text("missing.csv\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        ie.ready_files(ready)


def test_plan_puts_the_founder_area_first_and_caps_a_chain_domain(tmp_path):
    source = tmp_path / "in.csv"
    write_input(source, [
        {"name": "Pune shop", "city": "Pune", "state": "Maharashtra", "website": "https://punestore.in"},
        {"name": "Chain 1", "city": "Delhi", "state": "Delhi", "website": "https://stores.chain.in/1"},
        {"name": "Chain 2", "city": "Delhi", "state": "Delhi", "website": "https://stores.chain.in/2"},
        {"name": "Chain 3", "city": "Delhi", "state": "Delhi", "website": "https://stores.chain.in/3"},
        {"name": "Glow", "city": "Navsari", "state": "Gujarat", "website": "glow.in"},
        {"name": "Rajkot", "city": "Rajkot", "state": "Gujarat", "website": "https://rajkotshop.com"},
        {"name": "No site", "city": "Surat", "state": "Gujarat", "website": ""},
    ])
    plan = ie.make_plan([source])
    assert (plan.rows, plan.rows_needing_website) == (7, 1)
    todo = plan.todo(done={"https://rajkotshop.com"}, max_per_domain=2)
    assert todo == [("glow.in", ["https://glow.in"]), ("punestore.in", ["https://punestore.in"]),
                    ("chain.in", ["https://stores.chain.in/1", "https://stores.chain.in/2"])]
    assert plan.capped(2) == {"https://stores.chain.in/3"}


def test_a_half_written_checkpoint_line_is_skipped(tmp_path):
    checkpoint = tmp_path / "visits.jsonl"
    checkpoint.write_text(json.dumps({"listed_url": "https://glow.in", "outcome": "ok"}) + "\n"
                          + '{"listed_url": "https://half', encoding="utf-8")
    assert ie.load_done(checkpoint) == {"https://glow.in"}


async def test_run_writes_parts_evidence_summary_and_resume_visits_nothing_twice(serve, tmp_path):
    host, hits = serve({"/robots.txt": ROBOTS_OPEN, "/": (200, HTML, HOME), "/contact": (200, HTML, CONTACT)})
    source = tmp_path / "india_mobile_part1.csv"
    write_input(source, [
        {"name": "No site", "city": "Navsari", "state": "Gujarat", "phone": "+919000000014", "website": ""},
        {"name": "FB only", "city": "Surat", "state": "Gujarat", "phone": "+919000000015",
         "website": "https://www.facebook.com/fbonly"},
        {"name": "Glow Salon", "city": "Navsari", "state": "Gujarat", "phone": "+91 90000 00021",
         "website": f"http://{host}"},
        {"name": "Glow Salon branch", "city": "Surat", "state": "Gujarat", "phone": "+919000000016",
         "website": f"http://{host}/"},
    ])
    out = tmp_path / "enriched"
    out.mkdir()

    async def run_once():
        plan = ie.make_plan([source])
        todo = plan.todo(ie.load_done(out / "visits.jsonl"), ie.MAX_PER_DOMAIN)
        stats = {"sites": 0, "rows": 0, "start": time.monotonic()}
        stopped = await ie.visit_with_limits(todo, out, 4, 5, plan.rows_per_url, stats, 0, 0)
        return plan, todo, stats, stopped

    plan, todo, stats, stopped = await run_once()
    assert stopped is None and len(todo) == 1 and (stats["sites"], stats["rows"]) == (1, 2)
    summary = ie.write_outputs([source], plan, out, ie.MAX_PER_DOMAIN, part_rows=1)

    needs = read_parts(out / "needs_website")
    assert [(r["name"], r["needs_website"], r["needs_website_reason"]) for r in needs] == [
        ("No site", "yes", "no_website"), ("FB only", "yes", "social_only")]
    assert len(list((out / "needs_website").glob("part-*.csv"))) == 2   # part_rows=1
    sites = read_parts(out / "with_website")
    assert [r["name"] for r in sites] == ["Glow Salon", "Glow Salon branch"]
    glow, branch = sites
    assert (glow["needs_website"], glow["site_status"], glow["site_https"], glow["site_mobile_friendly_hint"]) \
        == ("no", "live", "no", "yes")
    assert glow["found_emails"] == "owner@glowsalon.in"
    assert glow["found_phones"] == "+919000000021; +919000000007"
    assert glow["found_extra_phones"] == "+919000000007"   # the listed phone is not "extra"
    assert branch["found_extra_phones"] == "+919000000007; +919000000021"
    assert glow["found_whatsapp"] == "+919000000021"
    assert glow["found_facebook"] == "https://www.facebook.com/GlowSalonNavsari"
    assert (glow["site_tech"], glow["site_copyright_year"], glow["source_file"]) == ("wordpress", "2019",
                                                                                    source.name)
    evidence = read_parts(out / "evidence")
    home = glow["site_final_url"]
    assert {(e["kind"], e["value"], e["source_url"]) for e in evidence} == {
        ("email", "owner@glowsalon.in", f"http://{host}/contact"),
        ("phone", "+919000000021", home),
        ("phone", "+919000000007", f"http://{host}/contact"),
        ("whatsapp", "+919000000021", home),
        ("facebook", "https://www.facebook.com/GlowSalonNavsari", home)}
    assert all(e["source_url"] for e in evidence)
    assert summary["rows"] == 4 and summary["rows_needs_website"] == 2
    assert summary["needs_website_reasons"] == {"no_website": 1, "social_only": 1}
    assert summary["rows_by_site_status"]["live"] == 2 and summary["rows_with_found_email"] == 2
    assert summary["sites_visited"] == 1 and not (out / "_index.sqlite").exists()

    requests_before = len(hits)
    plan, todo, stats, stopped = await run_once()   # resume: everything is in the checkpoint
    assert todo == [] and stats["sites"] == 0 and len(hits) == requests_before
    again = ie.write_outputs([source], plan, out, ie.MAX_PER_DOMAIN, part_rows=1)
    assert again["rows_by_site_status"] == summary["rows_by_site_status"]


def test_unvisited_rows_are_pending_or_over_the_domain_cap(tmp_path):
    source = tmp_path / "in.csv"
    write_input(source, [{"name": f"Store {n}", "website": f"https://stores.chain.in/{n}"} for n in range(3)])
    out = tmp_path / "out"
    out.mkdir()
    plan = ie.make_plan([source])
    summary = ie.write_outputs([source], plan, out, max_per_domain=2)
    assert [r["site_status"] for r in read_parts(out / "with_website")] == ["pending", "pending", "domain_cap"]
    assert summary["websites_over_domain_cap"] == 1 and summary["rows_visited"] == 0


async def test_shared_ssl_client_has_the_site_visit_client_settings(tmp_path):
    # The run swaps site_visit.new_client for one with a shared SSL context (speed); nothing else may differ,
    # above all not the SSRF guard hook. The swap is undone after the run.
    from backend.app.engines.enrichment import site_visit

    async with site_visit.new_client(7) as theirs, ie.new_client_shared_ssl(7) as ours:
        assert ours.timeout == theirs.timeout
        assert (ours.follow_redirects, ours.max_redirects) == (theirs.follow_redirects, theirs.max_redirects)
        assert ours.headers["User-Agent"] == theirs.headers["User-Agent"] == site_visit.USER_AGENT
        assert ours.headers["Accept"] == theirs.headers["Accept"]
        assert ours.event_hooks == theirs.event_hooks == {"request": [site_visit._guard], "response": []}
    before = site_visit.new_client
    await ie.run_visits([], tmp_path, 1, 1, None, {"sites": 0, "rows": 0, "start": 0})
    assert site_visit.new_client is before
