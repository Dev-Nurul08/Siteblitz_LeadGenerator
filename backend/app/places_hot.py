"""
Hot leads for the India places database: the businesses with a mobile number that most likely want a website now
(tier 1) or plainly need one (tier 2), with chains, government, ATMs, places of worship and doubtful map entries
dropped. scripts/load_india_places.py rebuilds the list after every rank rebuild; scripts/hot_leads_fetch.py adds
photos, a logo and a lead.json for the best ones; backend/app/api/v1/places.py serves both. Weights and rules are
in docs/DASHBOARD.md, section "Hot leads".

Why SQL and not a Python loop: the places table has 2.6 M rows. Chains are three GROUP BYs into small side tables,
the list one INSERT ... SELECT with a window rank, swapped in one transaction (readers see the old or the new list).
Python only walks the ~1,600 distinct categories.

What the data cannot say: the Overture export has no ratings, review counts, opening hours or opening date, so
"many good reviews" and "recently opened" are not scored. Overture's confidence (how sure the map is that the place
exists as listed) stands in for "active"; the fetch step checks that the Facebook page still exists.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

HOT_VERSION = "3"   # change it with any rule or weight below: the loader then rebuilds the list once
                    # 2: franchise brand names (OYO 7837 ..., FabHotel ..., EuroKids ...) dropped
                    # 3: hotel chain brands (Mercure, ibis, Lemon Tree, Club Mahindra, ...) dropped

# Tier 1 signals: the business already tried to get online (a domain, a builder page, a social or directory page
# typed in as "website"). Points = how close it is to buying a website.
SIGNALS = {   # key -> (points, label)
    "parked_page": (40, "domain bought, parked page"),
    "domain_not_resolving": (38, "own domain lapsed (no DNS)"),
    "site_down": (36, "own website does not load"),
    "free_builder": (34, "free builder subdomain"),
    "site_redirects_to_social": (34, "website goes to a social page"),
    "social_only": (32, "a social page typed in as website"),
    "site_redirects_to_listing": (30, "website goes to a directory"),
    "listing_only": (30, "a directory page typed in as website"),
    "whatsapp_only": (28, "sells on WhatsApp, no website"),
    "no_website": (22, "no website"),   # tier 2 only
}
TIER1_SIGNALS = tuple(k for k in SIGNALS if k != "no_website")
# Free site-builder hosts (site_domain keeps the full host there): a page on one is a placeholder, not a website.
FREE_BUILDER_HOSTS = ("blogspot.com", "wixsite.com", "godaddysites.com", "business.site", "mystrikingly.com",
                      "webflow.io", "square.site", "ueniweb.com", "site123.me", "yolasite.com", "webnode.page",
                      "zohosites.in", "zohosites.com", "mydukaan.io", "jimdosite.com", "weebly.com", "wordpress.com",
                      "000webhostapp.com", "carrd.co", "web.app", "netlify.app", "vercel.app", "github.io")

# Category value: where a website pays back. Words matched anywhere in the Overture category (dental_clinic -> A).
CATEGORY_A = ("dental", "dentist", "clinic", "doctor", "hospital", "dermatolog", "physical_therapy", "physiotherap",
              "orthodont", "eye_care", "optometr", "diagnostic", "laboratory_testing", "veterinar", "medical_center",
              "ayurved", "homeopath", "naturopath", "real_estate", "home_developer", "property", "architect",
              "interior_design", "hotel", "resort", "lodging", "guest_house", "homestay", "bed_and_breakfast",
              "attorney", "law_firm", "lawyer", "legal", "accountant", "accounting", "tax_", "school", "college",
              "university", "coaching", "tutoring", "test_preparation", "education", "training", "wedding",
              "banquet", "event_venue", "manufacturer", "industrial_company")
CATEGORY_B = ("restaurant", "cafe", "bakery", "dessert", "sweet", "caterer", "food", "salon", "spa", "beauty",
              "makeup", "barber", "hair", "nail", "gym", "fitness", "yoga", "dance", "martial", "auto_dealer",
              "car_dealer", "motorcycle_dealer", "showroom", "furniture", "jewelry", "clothing", "boutique", "fashion",
              "apparel", "electronics_store", "appliance", "travel", "tour", "photograph", "printing", "event_planning",
              "party_and_event", "automotive_repair", "it_service", "computer", "software", "marketing", "insurance",
              "pharmacy", "optical", "eyewear", "building_supply", "construction", "tile", "pet")
CATEGORY_POINTS = {"A": 25, "B": 18, "other": 8}
# Never a customer: government, worship, cash machines, banks, fuel, utilities, monuments, empty category.
CATEGORY_EXCLUDED = ("government", "place_of_worship", "religious", "atms", "bank", "credit_union", "stock_and_bond",
                     "gas_station", "fueling_station", "utility", "historic_site", "landmark", "police",
                     "post_office", "public_service", "public_toilet", "library", "community_service", "non_governmental", "cemetery",
                     "bus_station", "train_station", "railway", "airport", "embassy", "military", "courthouse",
                     "political", "charity", "telecommunications", "monument", "structure_and_geography")
# Government / public names (a "school" category holds many state schools). Lower-case LIKE patterns.
EXCLUDED_NAME_LIKE = ("%govt%", "%government%", "%municipal%", "%panchayat%", "%kendriya vidyalaya%", "%navodaya%",
                      "%zilla parishad%", "%anganwadi%", "%primary health cent%", "%police%", "%post office%",
                      "% atm", "%atm %", "atm", "%nagar nigam%", "%corporation office%", "%collectorate%",
                      "%tehsil%", "%railway%", "%sarkari%")
# Franchise and chain brands whose branch names differ ("OYO 7837 Cherry City", "FabHotel Regal Inn",
# "EuroKids V V Puram"), so the same-name count misses them (seen in the first build's top 2,000). Name prefixes.
CHAIN_BRANDS = ("oyo", "fabhotel", "fab hotel", "treebo", "zostel", "eurokids", "kidzee", "apollo", "delhi public school",
                "dps", "ryan international", "podar", "vibgyor", "orchids the international", "narayana",
                "sri chaitanya", "aakash", "allen career", "fiitjee", "byju", "niit", "aptech", "jetking", "frankfinn",
                "arena animation", "maac", "lenskart", "titan", "tanishq", "kalyan jewellers", "malabar gold",
                "joyalukkas", "bata", "dr lal", "dr. lal", "thyrocare", "metropolis", "medplus", "naturals",
                "lakme", "vlcc", "green trends", "anytime fitness", "gold's gym", "golds gym", "cult", "snap fitness",
                "haldiram", "domino", "pizza hut", "kfc", "mcdonald", "subway", "burger king", "cafe coffee day",
                "starbucks", "baskin", "barbeque nation", "wow! momo", "mi store", "mi home", "samsung", "croma",
                "reliance", "jio", "airtel", "vodafone", "vi store", "dmart", "d mart", "big bazaar", "spencer",
                "more supermarket", "zudio", "pantaloons", "westside", "max fashion", "decathlon", "raymond",
                "hero ", "honda", "maruti", "hyundai", "tata ", "mahindra", "bajaj", "tvs ", "royal enfield",
                "yamaha", "suzuki", "kia ", "toyota", "muthoot", "manappuram", "lic ", "hdfc", "icici", "sbi ",
                "axis", "kotak", "bajaj", "post office", "indian oil", "bharat petroleum", "hp petrol",
                "mercure", "ibis", "novotel", "marriott", "courtyard by marriott", "fairfield by marriott", "vivanta",
                "ginger", "itc ", "welcomhotel", "fortune park", "fortune select", "fortune inn", "radisson", "hyatt",
                "hilton", "holiday inn", "crowne plaza", "lemon tree", "red fox", "sterling", "club mahindra",
                "sarovar", "royal orchid", "regenta", "country inn", "wyndham", "ramada", "howard johnson",
                "best western", "pride hotel", "clarks inn", "the fern", "mango hotels", "zone by the park",
                "the lalit", "the oberoi", "trident", "leela", "taj hotel", "the taj", "jw marriott", "four points",
                "sheraton", "westin", "novotel")
CHAIN_BRAND_LIKE = tuple(sorted({f"{b}%" if b.endswith(" ") else f"{b} %" for b in CHAIN_BRANDS}
                                | {b for b in CHAIN_BRANDS if not b.endswith(" ")}))

# Activity / trust (max 20): round(Overture confidence x 20). Below MIN_CONFIDENCE the map is not sure the place
# exists as listed (often closed or duplicate): dropped.
TRUST_MAX = 20
MIN_CONFIDENCE = 0.5
TIER2_MIN_CONFIDENCE = 0.7
# Reachability (max 15)
MOBILE, WHATSAPP, EMAIL, EXTRA_PHONE = 5, 5, 3, 2
# Chains: the same name 15+ times in India, the same Facebook page on 3+ places, or the same own domain on 3+ places.
CHAIN_NAME_MIN = 15
CHAIN_SHARED_MIN = 3

LIST_COLUMNS = ("id INTEGER PRIMARY KEY, tier INTEGER NOT NULL, hot_score INTEGER NOT NULL, signal TEXT NOT NULL, "
                "hot_reasons TEXT, state_canonical TEXT, hot_rank INTEGER NOT NULL")
SIDE_TABLES = """
CREATE TABLE IF NOT EXISTS hot_category (category TEXT PRIMARY KEY, value TEXT NOT NULL, points INTEGER NOT NULL,
                                         excluded INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS hot_lead (id INTEGER PRIMARY KEY, tier INTEGER NOT NULL, hot_score INTEGER NOT NULL,
    signal TEXT NOT NULL, hot_reasons TEXT, state_canonical TEXT, hot_rank INTEGER NOT NULL);
-- Written by scripts/hot_leads_fetch.py; kept across list rebuilds (keyed by places.id).
CREATE TABLE IF NOT EXISTS hot_lead_media (id INTEGER PRIMARY KEY, overture_id TEXT NOT NULL, folder TEXT,
    photos INTEGER NOT NULL DEFAULT 0, logo TEXT, files_json TEXT, facebook_status TEXT, site_check TEXT,
    coming_soon INTEGER NOT NULL DEFAULT 0, description TEXT, fetched_at TEXT, error TEXT);
"""


def ensure_schema(db: sqlite3.Connection) -> None:
    db.executescript(SIDE_TABLES)
    db.execute("CREATE INDEX IF NOT EXISTS ix_hot_lead_rank ON hot_lead(hot_rank)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_hot_lead_state ON hot_lead(state_canonical, tier, hot_rank)")
    db.commit()


def category_value(category: Optional[str]) -> tuple[str, int]:
    """('A' | 'B' | 'other', excluded 0/1) for an Overture category."""
    text = (category or "").lower()
    if not text or any(word in text for word in CATEGORY_EXCLUDED):
        return "other", 1
    if any(word in text for word in CATEGORY_A):
        return "A", 0
    if any(word in text for word in CATEGORY_B):
        return "B", 0
    return "other", 0


def build_categories(db: sqlite3.Connection) -> int:
    categories = [r[0] for r in db.execute("SELECT DISTINCT category FROM places")]
    db.execute("DELETE FROM hot_category")
    rows = []
    for c in categories:
        if c is None:
            continue
        value, excluded = category_value(c)
        rows.append((c, value, CATEGORY_POINTS[value], excluded))
    db.executemany("INSERT INTO hot_category(category, value, points, excluded) VALUES (?, ?, ?, ?)", rows)
    db.commit()
    return len(rows)


CHAIN_TABLES = """
CREATE TEMP TABLE IF NOT EXISTS hot_chain_name (name_key TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
CREATE TEMP TABLE IF NOT EXISTS hot_chain_facebook (facebook TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
CREATE TEMP TABLE IF NOT EXISTS hot_chain_domain (site_domain TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
CREATE TEMP TABLE IF NOT EXISTS hot_bad_domain (site_domain TEXT PRIMARY KEY) WITHOUT ROWID;
"""


def build_chains(db: sqlite3.Connection) -> dict:
    """Names, Facebook pages and own domains shared by many places (three GROUP BYs, small results). TEMP tables:
    the long scans write to the connection's temp file, so the places database is not write-locked meanwhile."""
    db.executescript(CHAIN_TABLES)
    db.execute("DELETE FROM hot_chain_name")
    db.execute("INSERT INTO hot_chain_name(name_key, n) SELECT lower(trim(name)), COUNT(*) FROM places "
               "WHERE COALESCE(trim(name), '') != '' GROUP BY 1 HAVING COUNT(*) >= ?", (CHAIN_NAME_MIN,))
    db.execute("DELETE FROM hot_chain_facebook")
    db.execute("INSERT INTO hot_chain_facebook(facebook, n) SELECT facebook, COUNT(*) FROM places "
               "WHERE COALESCE(facebook, '') != '' GROUP BY 1 HAVING COUNT(*) >= ?", (CHAIN_SHARED_MIN,))
    db.execute("DELETE FROM hot_chain_domain")
    db.execute("INSERT INTO hot_chain_domain(site_domain, n) SELECT site_domain, COUNT(*) FROM places "
               "WHERE site_domain IS NOT NULL GROUP BY 1 HAVING COUNT(*) >= ?", (CHAIN_SHARED_MIN,))
    # A typo in the listed address ("hospital.inlUD") also fails DNS but says nothing about a lapsed domain: only
    # dead domains under a real public suffix count. Python walks the distinct dead domains, not the rows.
    import tldextract

    extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)   # the bundled list, no download
    dead = [r[0] for r in db.execute("SELECT DISTINCT site_domain FROM places "
                                     "WHERE needs_website_reason = 'domain_not_resolving' AND site_domain IS NOT NULL")]
    db.execute("DELETE FROM hot_bad_domain")
    db.executemany("INSERT OR IGNORE INTO hot_bad_domain(site_domain) VALUES (?)",
                   [(d,) for d in dead if not extract(d).suffix or not extract(d).domain])
    db.commit()
    one = lambda t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731 - table names are constants
    return {"names": one("hot_chain_name"), "facebook_pages": one("hot_chain_facebook"),
            "domains": one("hot_chain_domain"), "typo_domains": one("hot_bad_domain")}


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _filled(column: str) -> str:
    return f"COALESCE(p.{column}, '') != ''"


def signal_sql() -> str:
    """The signal key of a place (NULL = no website signal), from the visit and listing columns."""
    builder = " OR ".join(f"p.site_domain LIKE {_q('%.' + h)}" for h in FREE_BUILDER_HOSTS)
    return f"""CASE
        WHEN p.needs_website_reason = 'parked_page' THEN 'parked_page'
        WHEN p.needs_website_reason = 'domain_not_resolving' THEN 'domain_not_resolving'
        WHEN p.site_status = 'dead' AND p.needs_website_reason IS NULL THEN 'site_down'
        WHEN p.site_status IN ('live', 'redirect') AND ({builder}) THEN 'free_builder'
        WHEN p.needs_website_reason IN ('site_redirects_to_social', 'social_only', 'site_redirects_to_listing',
                                        'listing_only') THEN p.needs_website_reason
        WHEN p.needs_website_reason = 'no_website' AND p.has_whatsapp = 1 THEN 'whatsapp_only'
        WHEN p.needs_website_reason = 'no_website' THEN 'no_website'
    END"""


def list_sql() -> str:
    signal_points = " ".join(f"WHEN {_q(k)} THEN {p}" for k, (p, _) in SIGNALS.items())
    signal_labels = " ".join(f"WHEN {_q(k)} THEN {_q(label)}" for k, (_, label) in SIGNALS.items())
    names = " OR ".join(f"lower(trim(p.name)) LIKE {_q(n)}" for n in (*EXCLUDED_NAME_LIKE, *CHAIN_BRAND_LIKE))
    extra_phone = f"({_filled('other_mobiles')} OR {_filled('landlines')} OR {_filled('found_extra_phones')})"
    tier1 = ", ".join(_q(s) for s in TIER1_SIGNALS)
    return f"""
    WITH c AS (
        SELECT p.id, p.confidence, {signal_sql()} AS signal, hc.value AS cat_value, hc.points AS cat_points,
               (CASE WHEN COALESCE(p.mobile, '') != '' THEN {MOBILE} ELSE 0 END
                + CASE WHEN p.has_whatsapp = 1 THEN {WHATSAPP} ELSE 0 END
                + CASE WHEN p.has_email = 1 THEN {EMAIL} ELSE 0 END
                + CASE WHEN {extra_phone} THEN {EXTRA_PHONE} ELSE 0 END) AS reach,
               CASE WHEN p.has_whatsapp = 1 THEN 'WhatsApp' END AS wa_label,
               CASE WHEN p.has_email = 1 THEN 'email' END AS email_label,
               CASE WHEN {extra_phone} THEN 'extra phone' END AS phone_label,
               COALESCE(sc.canonical, p.state) AS state_canonical
        FROM places p
        JOIN hot_category hc ON hc.category = p.category AND hc.excluded = 0
        LEFT JOIN place_state_canonical sc ON sc.state = p.state
        WHERE COALESCE(p.mobile, '') != '' AND COALESCE(trim(p.name), '') != ''
          AND COALESCE(p.confidence, 0) >= {MIN_CONFIDENCE}
          AND p.web_rank IS NULL
          AND NOT ({names})
          AND NOT EXISTS (SELECT 1 FROM hot_chain_name n WHERE n.name_key = lower(trim(p.name)))
          AND NOT EXISTS (SELECT 1 FROM hot_chain_facebook f WHERE f.facebook = p.facebook)
          AND NOT EXISTS (SELECT 1 FROM hot_chain_domain d WHERE d.site_domain = p.site_domain)
          AND NOT EXISTS (SELECT 1 FROM hot_bad_domain b WHERE b.site_domain = p.site_domain)
    ), t AS (
        SELECT c.*, CASE WHEN signal IN ({tier1}) THEN 1
                         WHEN signal = 'no_website' AND cat_value IN ('A', 'B')
                              AND confidence >= {TIER2_MIN_CONFIDENCE} THEN 2 END AS tier,
               (CASE signal {signal_points} ELSE 0 END) + cat_points
               + CAST(ROUND(MIN(confidence, 1) * {TRUST_MAX}) AS INTEGER) + reach AS hot_score
        FROM c WHERE signal IS NOT NULL
    )
    INSERT INTO temp.hot_lead_new (id, tier, hot_score, signal, hot_reasons, state_canonical, hot_rank)
    SELECT t.id, t.tier, t.hot_score, t.signal,
           concat_ws(', ', CASE t.signal {signal_labels} END,
                     CASE t.cat_value WHEN 'A' THEN 'top category for a website'
                                      WHEN 'B' THEN 'good category for a website' END,
                     'map confidence ' || CAST(ROUND(t.confidence * 100) AS INTEGER) || '%',
                     t.wa_label, t.email_label, t.phone_label),
           t.state_canonical,
           ROW_NUMBER() OVER (ORDER BY t.tier, t.hot_score DESC, t.confidence DESC, t.id)
    FROM t WHERE t.tier IS NOT NULL"""


def rebuild(db: sqlite3.Connection, log=print) -> dict:
    """Categories, chains and the whole hot list, swapped in one transaction. Needs place_state_canonical
    (places_ranking.rebuild_ranks writes it)."""
    ensure_schema(db)
    build_categories(db)
    chains = build_chains(db)
    log(f"hot leads: chains {chains}")
    # The scan fills a TEMP table (no write lock on the database for its minute or two); the swap is one short
    # transaction, so the dashboard sees the old list or the new one, never none.
    db.execute("DROP TABLE IF EXISTS temp.hot_lead_new")
    db.execute(f"CREATE TEMP TABLE hot_lead_new ({LIST_COLUMNS})")
    db.execute(list_sql())
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    db.execute("DROP TABLE IF EXISTS main.hot_lead")
    db.execute(f"CREATE TABLE main.hot_lead ({LIST_COLUMNS})")
    db.execute("INSERT INTO main.hot_lead SELECT * FROM temp.hot_lead_new ORDER BY id")
    db.execute("CREATE INDEX main.ix_hot_lead_rank ON hot_lead(hot_rank)")
    db.execute("CREATE INDEX main.ix_hot_lead_state ON hot_lead(state_canonical, tier, hot_rank)")
    db.commit()
    db.execute("DROP TABLE temp.hot_lead_new")
    tiers = dict(db.execute("SELECT tier, COUNT(*) FROM hot_lead GROUP BY tier").fetchall())
    return {"tier1": tiers.get(1, 0), "tier2": tiers.get(2, 0), "chains": chains}


def counts(db: sqlite3.Connection) -> dict:
    """Per tier, per signal and per state, plus finished leads (mobile + at least one photo)."""
    finished = db.execute("SELECT COUNT(*) FROM hot_lead h JOIN hot_lead_media m ON m.id = h.id "
                          "WHERE m.photos >= 1").fetchone()[0]
    return {
        "tiers": dict(db.execute("SELECT tier, COUNT(*) FROM hot_lead GROUP BY tier").fetchall()),
        "signals": dict(db.execute("SELECT signal, COUNT(*) FROM hot_lead GROUP BY signal ORDER BY 2 DESC").fetchall()),
        "states": [{"state": s, "tier1": t1, "tier2": t2, "finished": f} for s, t1, t2, f in db.execute(
            "SELECT h.state_canonical, SUM(h.tier = 1), SUM(h.tier = 2), SUM(COALESCE(m.photos, 0) >= 1) "
            "FROM hot_lead h LEFT JOIN hot_lead_media m ON m.id = h.id "
            "GROUP BY 1 ORDER BY 2 DESC, 3 DESC")],
        "finished": finished,
    }
