"""Cleaning for display (backend/leads_service/clean.py): names, mobiles, e-mails, categories, reasons."""

import pytest

from backend.leads_service import clean


@pytest.mark.parametrize("raw,expected", [
    ("+919000012345", "+919000012345"),
    ("+91 90000 12345", "+919000012345"),
    ("91-9000012345", "+919000012345"),
    ("09000012345", "+919000012345"),
    ("9000012345", "+919000012345"),
    ("(+91) 98765-43210", "+919876543210"),
    ("5000012345", None),            # does not start 6-9
    ("900001234", None),             # nine digits: never padded
    ("90000123451", None),           # eleven digits not starting 0
    ("9999999999", None),            # one digit repeated
    ("0792345678", None),            # a landline with an STD code
    ("+14155550123", None),          # foreign
    ("", None), (None, None), ("abc", None),
])
def test_normalise_mobile(raw, expected):
    assert clean.normalise_mobile(raw) == expected


def test_mobiles_from_merges_duplicates_in_order_and_skips_junk():
    cells = ("+91 98765 43210, 9876543210", "09876543210; 9000000003", "0261 2345678", None)
    assert clean.mobiles_from(*cells) == ["+919876543210", "+919000000003"]


@pytest.mark.parametrize("cell,expected", [
    ("https://wa.me/919000054321", "+919000054321"),
    ("https://api.whatsapp.com/send?phone=919000067890&text=hi", "+919000067890"),
    ("https://wa.me/message/ABCDEF", None),
    ("https://chat.whatsapp.com/Inv1teC0de", None),
    ("+919000098765", "+919000098765"),
    ("", None), (None, None),
])
def test_whatsapp_number(cell, expected):
    assert clean.whatsapp_number(cell) == expected


def test_whatsapp_number_takes_the_first_cell_that_holds_a_number():
    assert clean.whatsapp_number("https://chat.whatsapp.com/x", "+919000043210") == "+919000043210"


def test_mask_phone_shows_only_the_last_four():
    assert clean.mask_phone("+919000012345") == "******2345"
    assert "90000" not in clean.mask_phone("+919000012345")
    assert clean.mask_phone(None) == "(none)"


@pytest.mark.parametrize("raw,expected", [
    ("SHREE GANESH STORE", "Shree Ganesh Store"),
    ("shree ganesh store", "Shree Ganesh Store"),
    ("pavan_realestate", "Pavan Realestate"),
    ("Hotel  Tirupati Galaxy", "Hotel Tirupati Galaxy"),                 # double space collapsed
    ("Mind International futuristic school", "Mind International Futuristic School"),
    ("Bank of Baroda", "Bank of Baroda"),                                 # small word stays small
    ("PRIME ROSE City School", "PRIME ROSE City School"),                 # mixed name: capital words are left alone
    ("DOMINO'S PIZZA", "Domino's Pizza"),
    ("MULTI-TECH COMPUTERS", "Multi-Tech Computers"),
    ("SBI ATM SERVICES", "SBI ATM Services"),
    ("HDFC BANK", "HDFC Bank"),
    ("A1 CONSTRUCTION", "A1 CONSTRUCTION".replace("CONSTRUCTION", "Construction")),
    ("McDonald's", "McDonald's"),
    ("iPhone Care", "iPhone Care"),
    ("Dr Anjali Dental Clinic.", "Dr Anjali Dental Clinic."),
    ("DR. ANJALI DENTAL CLINIC", "DR. Anjali Dental Clinic"),
    ("  Cure & care  ", "Cure & Care"),
    ("123", "123"),
    ("", None), (None, None), ("   ", None),
])
def test_proper_case_name(raw, expected):
    assert clean.proper_case_name(raw) == expected


def test_proper_case_name_strips_control_characters():
    assert clean.proper_case_name("Shree\x00 Store\x07") == "Shree Store"


@pytest.mark.parametrize("raw,expected", [
    ("dental_clinic", "Dental clinic"),
    ("doctors_office", "Doctor's clinic"),
    ("atms", "ATM"),
    ("beauty_salon", "Beauty salon"),
    ("indian_restaurant", "Indian restaurant"),
    ("  Resort ", "Resort"),
    ("", None), (None, None), ("!!!", None),
])
def test_plain_category(raw, expected):
    assert clean.plain_category(raw) == expected


def test_emails_are_lower_case_valid_and_merged():
    got = clean.emails_from("Info@Shop.in; INFO@shop.in", "sales@shop.in, junk@example.com, logo@2x.png, not-an-email")
    assert got == ["info@shop.in", "sales@shop.in"]


def test_emails_reject_double_dots_and_bad_domains():
    assert clean.emails_from("a..b@shop.in", "a@shop", "a@-shop.in") == []
    assert clean.valid_email("a..b@shop.in") is None
    assert clean.valid_email("a@shop") is None
    assert clean.valid_email("x@sentry.io") is None


def test_plain_reasons_signal_first_and_only_what_the_data_says():
    reasons = clean.plain_reasons("domain_not_resolving",
                                  "own domain lapsed (no DNS), top category for a website, map confidence 99%, email")
    assert reasons == [
        "The website address on its map listing does not open",
        "Type of business where a website pays back most",
        "The map is 99% sure this business exists as listed",
        "Has an email address",
    ]


def test_plain_reasons_keeps_an_unknown_phrase_instead_of_dropping_or_inventing():
    assert clean.plain_reasons("no_website", "no website, strange new reason") == [
        "No website listed on the map", "Strange new reason"]
    assert clean.plain_reasons(None, None) == []


def test_clean_url_accepts_only_http_links():
    assert clean.clean_url("https://www.facebook.com/107788164314770") == "https://www.facebook.com/107788164314770"
    assert clean.clean_url("javascript:alert(1)") is None
    assert clean.clean_url("facebook.com/x") is None
    assert clean.clean_url("") is None


def test_parked_page_phrase_with_a_comma_is_one_signal_not_two_extra_reasons():
    got = clean.plain_reasons("parked_page", "domain bought, parked page, top category for a website, map confidence 100%, email")
    assert got == ["Its website address shows only a parked or for-sale page", "Type of business where a website pays back most",
                   "The map is 100% sure this business exists as listed", "Has an email address"]
