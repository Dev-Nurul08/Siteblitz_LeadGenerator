"""Contact-group rules (docs/contact-groups.md). Numbers are built at run time so no 10-digit literal sits in the repo."""

from backend.app.engines.contact_groups import rules
from backend.app.engines.contact_groups.rules import Group, Record


def num(i: int) -> str:
    """A well-formed Indian mobile number that belongs to no test business outside this file."""
    return f"+91 76{i:03d} 48251"


def landline(i: int) -> str:
    return f"0261 27{i:03d}64"


def rec(bid: int, name: str, phones=(), emails=(), links=(), city="Surat", category="bakery", **kw) -> Record:
    return Record(business_id=bid, name=name, category=category, city=city, phones=list(phones), emails=list(emails),
                  links=list(links), sources=["csv_import"], source_count=1, **kw)


def one(records, facts=None):
    businesses, personal = rules.build(records, facts or rules.Facts())
    assert personal == []
    assert len(businesses) == 1
    return businesses[0]


# ─── values ──────────────────────────────────────────────────────────────────


def test_placeholder_phone_values():
    for raw in ["9" * 10, "+91 12345 67890", "98" * 5, "+91 98765 43210", "0" + "7" * 10]:
        value = rules.check_phone(raw)
        assert value is not None and value.problem == rules.P_PLACEHOLDER, raw


def test_phone_formats():
    mobile = rules.check_phone(num(12))
    assert (mobile.kind, mobile.problem, mobile.display) == ("in_mobile", None, num(12).replace(" ", ""))
    assert rules.check_phone("0091 76012 48251").key == mobile.key            # 0091 and +91 are the same number
    land = rules.check_phone(landline(5))
    assert (land.kind, land.problem) == ("in_landline", None)
    intl = rules.check_phone("+44 20 7123 4567")
    assert (intl.kind, intl.problem) == ("intl", None)
    assert rules.check_phone("12345").problem == rules.P_FORMAT
    assert rules.check_phone("+91 0" + "123456789").problem == rules.P_FORMAT   # 0 cannot start the ten digits
    assert rules.check_phone("   ") is None                                   # empty = missing, not invalid


def test_email_checks():
    assert rules.check_email("Info@Bakery.Test ").problem is None
    assert rules.check_email("Info@Bakery.Test ").address == "info@bakery.test"
    for typo in ["owner@gamil.com", "owner@gmai.com", "owner@gmail.con", "owner@gmil.com", "owner@yaho.com"]:
        assert rules.check_email(typo).problem == rules.P_TYPO_DOMAIN, typo
    for real in ["owner@ymail.com", "owner@y7mail.com", "owner@mail.com", "owner@gmail.com", "owner@outlook.in",
                 "info@coolline.in", "info@aon.com", "info@adoll.com"]:
        assert rules.check_email(real).problem is None, real
    assert rules.check_email("test@bakery.test").problem == rules.P_PLACEHOLDER
    assert rules.check_email("noreply@bakery.test").problem == rules.P_SYSTEM_MAILBOX
    assert rules.check_email("not an address").problem == rules.P_FORMAT


def test_link_kinds():
    assert rules.check_link("https://instagram.com/bakery.test").kind == "social"
    assert rules.check_link("https://wa.me/123").kind == "messaging"
    assert rules.check_link("https://g.page/bakery").kind == "listing"
    assert rules.check_link("https://www.indiamart.com/bakery").kind == "listing"
    assert rules.check_link("bakery.test").kind == "website"


# ─── groups ──────────────────────────────────────────────────────────────────


def test_placeholder_phone_alone_is_group_0():
    ub = one([rec(1, "Sweet Home", phones=["9" * 10])])
    assert ub.group == Group.NONE
    assert ub.phone_state == rules.INVALID
    assert ub.phones == [] and ub.unusable_phones == ["9" * 10 + " (placeholder)"]   # kept, never used


def test_phone_only_landline():
    ub = one([rec(1, "Sweet Home", phones=[landline(7)])])
    assert ub.group == Group.PHONE_ONLY and ub.phone_state == rules.AVAILABLE and ub.email_state == rules.MISSING


def test_email_only_is_group_2_unverified():
    ub = one([rec(1, "Sweet Home", emails=["hello@sweethome.test"])])
    assert ub.group == Group.EMAIL_ONLY
    assert ub.email_state == rules.UNVERIFIED and ub.phone_state == rules.MISSING
    assert ub.emails == ["hello@sweethome.test"]


def test_verified_email_is_available():
    facts = rules.Facts(verification={"hello@sweethome.test": "valid"})
    ub = one([rec(1, "Sweet Home", emails=["hello@sweethome.test"])], facts)
    assert ub.email_state == rules.AVAILABLE


def test_verifier_invalid_email_is_set_aside():
    facts = rules.Facts(verification={"hello@sweethome.test": "invalid"})
    ub = one([rec(1, "Sweet Home", emails=["hello@sweethome.test"])], facts)
    assert ub.group == Group.NONE and ub.email_state == rules.INVALID


def test_social_only_is_group_4():
    ub = one([rec(1, "Sweet Home", links=["https://instagram.com/sweethome.test"])])
    assert ub.group == Group.SOCIAL_OTHER_ONLY
    assert ub.socials == ["instagram=https://instagram.com/sweethome.test"]
    assert ub.social_state == rules.AVAILABLE


def test_website_only_is_group_4_other():
    ub = one([rec(1, "Sweet Home", links=["https://sweethome.test"])])
    assert ub.group == Group.SOCIAL_OTHER_ONLY and ub.other_links == ["https://sweethome.test"]


def test_phone_and_email_keeps_socials():
    ub = one([rec(1, "Sweet Home", phones=[num(1)], emails=["hello@sweethome.test"],
                  links=["https://facebook.com/sweethome.test", "https://sweethome.test"])])
    assert ub.group == Group.PHONE_AND_EMAIL
    assert ub.socials == ["facebook=https://facebook.com/sweethome.test"]
    assert ub.other_links == ["https://sweethome.test"]


def test_nothing_usable_is_group_0():
    ub = one([rec(1, "Sweet Home", emails=["owner@gamil.com"], phones=["12345"])])
    assert ub.group == Group.NONE
    assert (ub.phone_state, ub.email_state, ub.social_state) == (rules.INVALID, rules.INVALID, rules.MISSING)
    assert "email typo_domain" in ub.problems and "phone format" in ub.problems
    assert ub.unusable_emails == ["owner@gamil.com (typo_domain)"]            # never corrected to gmail.com


def test_no_values_at_all_is_group_0_missing():
    ub = one([rec(1, "Sweet Home")])
    assert ub.group == Group.NONE
    assert (ub.phone_state, ub.email_state, ub.social_state) == (rules.MISSING, rules.MISSING, rules.MISSING)


# ─── duplicates ──────────────────────────────────────────────────────────────


def test_duplicate_by_phone_with_matching_names_is_merged():
    businesses, _ = rules.build([
        rec(10, "Mr. Bake", phones=[num(3)]),
        rec(11, "Mr. Bake - The Live Cake Shop", phones=["0" + num(3)[4:].replace(" ", "")],
            emails=["cakes@mrbake.test"]),
    ], rules.Facts())
    assert len(businesses) == 1
    ub = businesses[0]
    assert ub.id == 10 and ub.members == [10, 11] and ub.merge_reasons == ["phone"]
    assert rules.DUPLICATE in ub.states
    assert ub.phones == [num(3).replace(" ", "")]                           # one number, written once
    assert ub.group == Group.PHONE_AND_EMAIL                                 # the duplicate's e-mail is kept


def test_shared_phone_with_different_names_is_not_merged():
    businesses, _ = rules.build([
        rec(1, "Kesar Juice Centre", phones=[num(4)]),
        rec(2, "Ashirwad Restaurant", phones=[num(4)]),
    ], rules.Facts())
    assert [b.id for b in businesses] == [1, 2]
    assert all(b.group == Group.PHONE_ONLY for b in businesses)              # 2 owners: still usable
    assert all("phone shared_with_other_businesses" in b.problems for b in businesses)


def test_phone_listed_by_five_unrelated_businesses_is_set_aside():
    names = ["Kesar Juice", "Ashirwad Restaurant", "Cookie Corner", "Diamond Diner", "Bombay Snacks"]
    businesses, _ = rules.build([rec(i, n, phones=[num(9)]) for i, n in enumerate(names, 1)], rules.Facts())
    assert len(businesses) == 5
    assert all(b.group == Group.NONE and b.phone_state == rules.INVALID for b in businesses)
    assert all("phone shared_unrelated" in b.problems for b in businesses)


def test_one_brand_branches_keep_their_shared_number():
    names = ["HDFC Securities - Maroli", "HDFC Securities - Sisodara", "HDFC Securities - Chikhli",
             "HDFC Securities - Bilimora", "HDFC Securities - Gandevi"]
    businesses, _ = rules.build([rec(i, n, phones=[num(8)]) for i, n in enumerate(names, 1)], rules.Facts())
    assert all(b.phone_state == rules.AVAILABLE for b in businesses)


def test_duplicate_by_email_and_by_own_domain():
    businesses, _ = rules.build([
        rec(1, "Coral Salon", emails=["book@coralsalon.test"]),
        rec(2, "Coral Salon Surat", emails=["book@coralsalon.test"]),
        rec(3, "Arrow", links=["https://arrow.test/store/1"]),
        rec(4, "Arrow", links=["https://www.arrow.test/store/2"], city="Navsari"),
    ], rules.Facts())
    # The salon's e-mail domain is its own domain too, so both keys link the two records.
    assert [(b.members, b.merge_reasons) for b in businesses] == [([1, 2], ["domain", "email"]), ([3, 4], ["domain"])]


def test_chain_domain_links_nothing():
    businesses, _ = rules.build([rec(i, "Angel One", links=[f"https://stockbroker.angelone.test/p{i}"],
                                     city=f"Town {i}", phones=[num(20 + i)]) for i in range(1, 4)], rules.Facts())
    assert len(businesses) == 3                                              # a host on 3+ records is a directory


def test_duplicate_by_name_and_city():
    businesses, _ = rules.build([
        rec(1, "A-ONE Hair & Beauty Studio", emails=["aone@hair.test"], city="Adajan ,Surat"),
        rec(2, "A-One Hair and Beauty Studio", links=["https://instagram.com/aone.test"], city="SURAT"),
    ], rules.Facts())
    assert len(businesses) == 1 and businesses[0].merge_reasons == ["name_city"]


def test_same_name_and_city_with_different_phones_stays_apart():
    businesses, _ = rules.build([
        rec(1, "IndianOil", phones=[num(31)], city="Navsari"),
        rec(2, "IndianOil", phones=[num(32)], city="Navsari Sub-District"),
    ], rules.Facts())
    assert len(businesses) == 2


def test_earlier_merge_is_kept():
    businesses, _ = rules.build([rec(1, "Alpha Traders", phones=[num(40)]),
                                 rec(2, "Zeta Works", phones=[num(41)], merged_into=1)], rules.Facts())
    assert len(businesses) == 1 and businesses[0].merge_reasons == ["merged_before"]


# ─── do-not-contact, suppression, history, personal data ─────────────────────


def test_dnc_phone_makes_group_0_and_exports_no_value():
    dnc = rules.DoNotContact.parse(num(5).replace("+91 ", "") + "  # asked on a call\n")
    ub = one([rec(1, "Sweet Home", phones=[num(5)], emails=["hello@sweethome.test"],
                  links=["https://instagram.com/sweethome.test"])], rules.Facts(dnc=dnc))
    assert ub.dnc and ub.group == Group.NONE
    assert (ub.phone_state, ub.email_state, ub.social_state) == (rules.DO_NOT_CONTACT,) * 3
    assert ub.phones == [] and ub.emails == [] and ub.socials == [] and ub.unusable_phones == []
    assert rules.DO_NOT_CONTACT in ub.states


def test_dnc_by_domain_and_by_contact_log():
    dnc = rules.DoNotContact.parse("sweethome.test\n")
    assert one([rec(1, "Sweet Home", phones=[num(6)], emails=["a@sweethome.test"])], rules.Facts(dnc=dnc)).dnc
    assert one([rec(1, "Sweet Home", phones=[num(6)], dnc_logged=True)]).group == Group.NONE


def test_dnc_file_is_strict():
    dnc = rules.DoNotContact.parse("# header\n\n" + num(5) + "\nowner@shop.test\nshop.test\nshop.test/contact\n"
                                   + num(5) + " 2024\n@shop.test\n")
    assert len(dnc.phones) == 1 and dnc.emails == {"owner@shop.test"} and dnc.domains == {"shop.test"}
    assert dnc.bad_lines == [6, 7, 8]                                       # line numbers only, never the text


def test_suppressed_email_leaves_phone_group():
    facts = rules.Facts(suppressed_hashes={rules.email_hash("hello@sweethome.test")})
    ub = one([rec(1, "Sweet Home", phones=[num(7)], emails=["Hello@SweetHome.test"])], facts)
    assert ub.group == Group.PHONE_ONLY and ub.email_state == rules.SUPPRESSED and ub.suppressed
    assert rules.SUPPRESSED in ub.states


def test_opt_out_domain_suppresses():
    ub = one([rec(1, "Sweet Home", emails=["a@sweethome.test"])], rules.Facts(suppressed_domains={"sweethome.test"}))
    assert ub.group == Group.NONE and ub.email_state == rules.SUPPRESSED


def test_previously_contacted_keeps_group():
    ub = one([rec(1, "Sweet Home", phones=[num(8)], contacted=True)])
    assert ub.group == Group.PHONE_ONLY and rules.PREVIOUSLY_CONTACTED in ub.states


def test_personal_record_is_set_aside_not_grouped():
    businesses, personal = rules.build([
        rec(1, "Mr. Ramesh Kumar", phones=[num(50)], category=""),
        rec(2, "Mr. Bake", phones=[num(51)], category="bakery"),
        rec(3, "Dr. Mehta Clinic", phones=[num(52)], category=""),
    ], rules.Facts())
    assert [r.business_id for r in personal] == [1]
    assert [b.id for b in businesses] == [2, 3]


def test_groups_sum_to_unique_businesses():
    records = [
        rec(1, "Alpha", phones=[num(60)]), rec(2, "Alpha", phones=[num(60)]),          # duplicate
        rec(3, "Beta", emails=["b@beta.test"]), rec(4, "Gamma", phones=[num(61)], emails=["g@gamma.test"]),
        rec(5, "Delta", links=["https://instagram.com/delta.test"]), rec(6, "Epsilon"),
    ]
    businesses, personal = rules.build(records, rules.Facts())
    groups = [b.group for b in businesses]
    assert sorted(groups) == [Group.NONE, Group.PHONE_ONLY, Group.EMAIL_ONLY, Group.PHONE_AND_EMAIL,
                              Group.SOCIAL_OTHER_ONLY]
    assert len(businesses) + sum(len(b.members) - 1 for b in businesses) + len(personal) == len(records)


# ─── review findings (fresh-eyes review, 15 Dec) ─────────────────────────────


def test_non_ascii_digits_are_read_as_digits_and_hit_dnc():
    devanagari = num(5).translate({ord(str(d)): chr(0x0966 + d) for d in range(10)})
    value = rules.check_phone(devanagari)
    assert value.key == rules.check_phone(num(5)).key and value.display.isascii()
    dnc = rules.DoNotContact.parse(num(5) + "\n")
    assert one([rec(1, "Sweet Home", phones=[devanagari])], rules.Facts(dnc=dnc)).dnc
    assert rules.check_phone("+91 ٧٦٠١٢ ٤٨٢٥١").problem == rules.P_FORMAT     # other scripts: not guessed


def test_email_in_a_link_field_is_never_a_link():
    assert rules.check_link("bad@dnc.test") is None and rules.check_link("mailto:bad@dnc.test") is None
    assert rules.check_link("https://youtube.com/@sweethome").kind == "social"   # @ in a path is fine
    dnc = rules.DoNotContact.parse("bad@dnc.test\n")
    ub = one([rec(1, "Sweet Home", phones=[num(1)], links=["mailto:bad@dnc.test"])], rules.Facts(dnc=dnc))
    assert ub.dnc and ub.other_links == [] and ub.group == Group.NONE


def test_wrapped_or_dotted_dnc_values_still_hit_dnc():
    dnc = rules.DoNotContact.parse("bad@dnc.test\nblocked.test\n+44 20 7946 0958\n")
    for emails, links, phones in [(["<bad@dnc.test>"], [], []), (["bad@dnc.test."], [], []),
                                  ([], ["https://blocked.test./contact"], []), ([], [], ["+44 (0)20 7946 0958"])]:
        ub = one([rec(1, "Sweet Home", phones=[num(1), *phones], emails=emails, links=links)], rules.Facts(dnc=dnc))
        assert ub.dnc and ub.unusable_emails == [] and ub.phones == [], (emails, links, phones)


def test_suppressed_address_is_not_exported_even_when_invalid():
    facts = rules.Facts(suppressed_emails={"noreply@sweethome.test"})
    ub = one([rec(1, "Sweet Home", phones=[num(1)], emails=["noreply@sweethome.test"])], facts)
    assert ub.suppressed and ub.email_state == rules.SUPPRESSED
    assert all("sweethome" not in v for v in ub.unusable_emails)


def test_messrs_is_not_a_person():
    businesses, personal = rules.build([rec(1, "MS Enterprises", phones=[num(70)], category=""),
                                        rec(2, "M/s Patel Traders", phones=[num(71)], category="")], rules.Facts())
    assert personal == [] and len(businesses) == 2


def test_real_provider_country_domains_are_not_typos():
    for real in ["hotmail.ca", "outlook.cz", "yahoo.cn", "protonmail.ch", "yahoo.it", "hotmail.fr"]:
        assert not rules.is_typo_domain(real), real
    for typo in ["gmail.con", "gmail.co", "gamil.com", "hotmal.com", "yaho.co.in"]:
        assert rules.is_typo_domain(typo), typo


def test_name_city_never_joins_two_different_phones_through_a_third_record():
    businesses, _ = rules.build([rec(1, "IndianOil Pump", phones=[num(81)], city="Navsari"),
                                 rec(2, "IndianOil Pump", city="Navsari"),
                                 rec(3, "IndianOil Pump", phones=[num(82)], city="Navsari")], rules.Facts())
    assert all(len(b.phones) <= 1 for b in businesses) and len(businesses) == 2


def test_toll_free_numbers_are_valid():
    value = rules.check_phone("1800 123 4567")
    assert value.problem is None and value.kind == "in_tollfree"
