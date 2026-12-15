"""Cheap ranking before spending page loads on profiles: does the post look like a small
business selling something? (Qwen does the real scoring later.)"""

from __future__ import annotations

import re

from .models import Candidate

ORDER_CUES = (
    "dm to order", "dm for order", "dm us", "dm for price", "message me", "order now", "orders open",
    "taking orders", "now taking", "pre-order", "preorder", "pre order", "link in bio", "whatsapp",
    "book now", "bookings open", "booking", "appointment", "menu", "price", "₹", "rs.", "$", "£", "€",
    "available", "shop", "collection", "new arrival", "restock", "delivery", "deliver", "contact",
    "call us", "visit us", "order", "enquir", "inquir", "customi", "made to order", "handmade",
    "homemade", "home baker", "boutique", "studio", "salon", "catering", "now open", "open today",
    "sale", "offer", "discount", "slots", "commission", "for sale",
)
NAME_CUES = (
    "bakery", "bake", "cake", "boutique", "studio", "salon", "cafe", "café", "kitchen", "store",
    "shop", "co.", " co", "design", "jewel", "decor", "event", "florist", "flower", "catering",
    "creation", "craft", "handmade", "food", "treat", "sweet", "cookie", "atelier", "cloth", "wear",
    "fashion", "beauty", "nail", "makeup", "spa", "fitness", "tattoo", "photo", "clinic", "tailor",
    "print", "gift", "candle", "soap",
)
AGENCY_CUES = ("agency", "white label", "white-label", "digital marketing", "social media manag",
               "web design", "branding studio", "marketing studio", "seo")


def _latin_share(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 1.0
    ok = sum(1 for ch in letters if ch.isascii() or "ऀ" <= ch <= "ॿ")
    return ok / len(letters)


def rank(c: Candidate) -> int:
    # a Facebook search card has no post: its one-line snippet (category, address) is the text
    text = (c.postText or c.bio or "").lower()
    name = f"{c.displayName} {c.handle} {c.platformCategory}".lower()
    points = 0
    points += 2 * min(5, sum(1 for cue in ORDER_CUES if cue in text))
    points += 3 * min(2, sum(1 for cue in NAME_CUES if cue in name))
    # agencies are partners, not customers (14 Dec): do not spend profile loads on them
    points -= 6 * min(1, sum(1 for cue in AGENCY_CUES if cue in text or cue in name))
    if _latin_share(c.postText + c.displayName) < 0.6:
        points -= 12  # we write in English / Roman Hindi; skip posts in other scripts
    if c.isPrivate:
        points -= 50
    if len(text) < 20:
        points -= 4
    if re.search(r"\b(giveaway|meme|politic|election|crypto|forex|onlyfans)\b", text):
        points -= 8
    return points


# Job ads and recruiter posts are not leads (LinkedIn run 7ed7: most rows scored 0-20 were these).
# They are dropped before scoring; the raw file still keeps them.
JOB_AD_RE = re.compile(
    r"we['’]?re hiring|we are hiring|now hiring|urgent(ly)? hiring|#hiring|#jobs?\b|#vacanc|"
    r"job opening|job opportunit|vacanc(y|ies)|apply now|apply here|how to apply|"
    r"(send|share|drop) (your |us your )?(cv|resume)|walk-?in interview|open (position|role)s?\b|"
    r"positions? available|join our team|role paying|job description|internship|"
    r"\bsalary\b|\bctc\b|years of experience required",
    re.IGNORECASE)
RECRUITER_RE = re.compile(
    r"\b(recruiter|recruitment|talent acquisition|staffing|human resources|hr (manager|executive|"
    r"generalist|business partner))\b", re.IGNORECASE)


def job_ad_reason(c: Candidate) -> str:
    """Return why this looks like a job ad / recruiter post, or "" when it does not."""
    m = JOB_AD_RE.search(c.postText or "")
    if m:
        return f"job ad: '{m.group(0)}'"
    m = RECRUITER_RE.search(c.headline or "")
    if m:
        return f"recruiter headline: '{m.group(0)}'"
    return ""


# Agencies, marketers, web designers and white-label pitches are partners or competitors, not customers
# (Director review of 14 Dec: 28 of 49 LinkedIn drafts were these). They get category "partner" and a
# score below 60, so they never count as a customer draft.
PARTNER_CATEGORY = "partner"
PARTNER_SCORE_CAP = 40
_PARTNER_WORDS = (
    r"agenc(y|ies)|marketing|marketer|advertising|web ?design|web ?develop|website (design|develop|build)|"
    r"wordpress|shopify (developer|expert|partner)|white[- ]?label|\bseo\b|\bppc\b|lead generation|"
    r"branding (agency|studio|consultant)|digital (agency|solutions|services|growth|presence partner)|"
    r"social media (manag|market|agency|strateg)|it (services|solutions|company)|software (company|house|"
    r"development)|app develop"
)
PARTNER_PROFILE_RE = re.compile(_PARTNER_WORDS, re.IGNORECASE)
# in a post (customers write about their own trade, so only clear agency / web-shop wording counts)
PARTNER_POST_RE = re.compile(
    r"white[- ]?label|our (digital |marketing |design |web )?agency|we are an? (digital |marketing |"
    r"creative |design |web )*agency|we (build|design|develop) websites|web development services|"
    r"website (design|development) services|digital marketing services|seo services",
    re.IGNORECASE)
# a draft that pitches reselling is a partner pitch, whatever the account says
PARTNER_PITCH_RE = re.compile(r"white[- ]?label|resell", re.IGNORECASE)


def partner_reason(*, category: str = "", profile: str = "", post: str = "", draft: str = "") -> str:
    """Why this lead is an agency / marketer / web-design / white-label partner, or "" for a customer.
    profile = display name + handle + headline + bio; category = the model's category."""
    for label, rx, text in (("category", PARTNER_PROFILE_RE, category),
                            ("profile", PARTNER_PROFILE_RE, profile),
                            ("post", PARTNER_POST_RE, post),
                            ("draft", PARTNER_PITCH_RE, draft)):
        m = rx.search(text or "")
        if m:
            return f"{label}: '{m.group(0)}'"
    return ""
