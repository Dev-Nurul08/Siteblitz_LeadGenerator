"""
Photos, logo and a lead.json for the best hot leads (backend/app/places_hot.py ranks them; rules in docs/DASHBOARD.md
"Hot leads"), then hot_leads.csv / hot_leads.xlsx and COUNT.txt.

Sources, politest first (one request at a time per source, at least SOURCE_GAP seconds apart, the crawler's UA):
  1. Facebook page picture: graph.facebook.com/<page id>/picture (redirect=0, no token: the documented public
     endpoint for a Page's profile picture). is_silhouette = no real picture; an error = the page is gone, which
     also flags a closed business. Only numeric page ids work without a token.
  2. The business's own page when it still loads (free builder subdomains, a live site): og:image / twitter:image,
     logo and large <img>, meta description, headings, "coming soon" text. robots.txt is read first.
  3. The Wayback Machine (archive.org) for a lapsed, parked or dead own domain: the newest snapshot that is not a
     parking page; the same fields from it, images through the archive (im_). That is often the business's old
     site: photos, logo, description and services to build the new one from.
  Not used: Instagram, Facebook pages themselves, Google Maps, Justdial (robots.txt says no or a login is needed).
  Not available at all: ratings, review counts, hours (the Overture data has none; a Google Places API key would).

Where   <out>\\<overture_id>\\lead.json + the image files; <out>\\hot_leads.csv, hot_leads.xlsx; <out>\\COUNT.txt gets
        the number of finished leads (mobile + at least one photo) as a new last line after every run.
Resume  hot_lead_media in the places database remembers who was fetched; a re-run takes the next unfetched leads.
Usage   .venv\\Scripts\\python.exe scripts\\hot_leads_fetch.py --limit 500            (best 500 not fetched yet)
        .venv\\Scripts\\python.exe scripts\\hot_leads_fetch.py --limit 200 --tier 2
        .venv\\Scripts\\python.exe scripts\\hot_leads_fetch.py --export-only
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html as htmllib
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import places_hot as hot  # noqa: E402
from backend.app.engines.enrichment.site_visit import USER_AGENT  # noqa: E402

OUT = Path("E:/SiteBlitz-World-Business-Data/india/hot_leads")
SOURCE_GAP = {"graph": 1.0, "fbcdn": 0.5, "archive": 1.5, "site": 1.0}   # seconds between requests per source
MAX_PHOTOS = 8          # per lead, logo included
MAX_IMAGE_BYTES = 4_000_000
MIN_IMAGE_BYTES = 2_500
MIN_IMAGE_SIDE = 150    # px; smaller is an icon or a spacer
MIN_LOGO_SIDE = 48      # a logo may be small, a favicon is not a logo
BUSY_WAIT = 30.0        # seconds to back off when archive.org answers 502/503/504
ARCHIVE_IMAGES = 5     # image requests per lead through the archive (the slowest, most limited source)
TIMEOUT = 20.0
DEADLINE = 30.0         # seconds for one whole request: a server dripping bytes must not hold a source's turn
MAX_PAGE_BYTES = 2_000_000
PARKED_WORDS = ("domain is for sale", "buy this domain", "this domain may be for sale", "parked free", "sedoparking",
                "hugedomains", "dan.com", "afternic", "domain has expired", "parkingcrew", "bodis.com",
                "is parked", "domain name is for sale", "renew this domain", "account suspended",
                "this account has been suspended", "default web site page", "index of /", "domain for sale",
                "request price", "make an offer", "is available for purchase", "inquire about this domain")
# Words too common in business names to prove a page is about this business.
GENERIC_NAME_WORDS = {"hotel", "hotels", "school", "schools", "hospital", "clinic", "resort", "resorts", "academy",
                      "english", "medium", "high", "public", "private", "international", "dental", "centre", "center",
                      "india", "indian", "services", "service", "restaurant", "classes", "group", "multispeciality",
                      "multispecialty", "speciality", "super", "care", "health", "home", "house", "palace", "residency",
                      "inn", "lodge", "and", "the", "with", "shop", "store", "studio", "salon", "institute", "college",
                      "senior", "secondary", "convent", "memorial", "trust", "society", "limited", "private", "pvt",
                      "ltd", "enterprises", "traders", "agency", "developers", "builders", "realty", "realtors"}
COMING_SOON = re.compile(r"coming soon|under construction|launching soon|site is under|website is under|"
                         r"under maintenance|we.re launching|stay tuned", re.I)
FB_ID = re.compile(r"facebook\.com/(?:profile\.php\?id=|pages/[^/]+/|p/[^/?#]*-)?(\d{6,20})(?:[/?#]|$)", re.I)
META = re.compile(r"<meta\b[^>]*>", re.I)
LINK = re.compile(r"<link\b[^>]*>", re.I)
IMG = re.compile(r"<img\b[^>]*>", re.I)
ATTR = re.compile(r"""([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
TITLE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)
HEADING = re.compile(r"<h[1-3][^>]*>(.*?)</h[1-3]\s*>", re.I | re.S)
TAG = re.compile(r"<[^>]+>")
LIVE_SIGNALS = ("free_builder", "listing_only", "site_redirects_to_listing")   # their page may still load
ARCHIVE_SIGNALS = ("domain_not_resolving", "parked_page", "site_down", "free_builder")


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


class Fetched:
    """A response read with a byte cap and a total deadline (httpx's timeout is per read, not per request)."""

    def __init__(self, status_code: int, headers, content: bytes, url: str) -> None:
        self.status_code, self.headers, self.content, self.url = status_code, headers, content, url

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


def bounded_get(client: httpx.Client, url: str, max_bytes: int, **kw) -> Fetched:
    started = time.monotonic()
    chunks, size = [], 0
    with client.stream("GET", url, **kw) as r:
        for chunk in r.iter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size > max_bytes:
                raise httpx.ReadError(f"over {max_bytes} bytes")
            if time.monotonic() - started > DEADLINE:
                raise httpx.ReadTimeout(f"over {DEADLINE} s")
        return Fetched(r.status_code, r.headers, b"".join(chunks), str(r.url))


class Gate:
    """At most one request at a time per source, SOURCE_GAP seconds apart."""

    def __init__(self) -> None:
        self.locks = {k: threading.Lock() for k in SOURCE_GAP}
        self.last = {k: 0.0 for k in SOURCE_GAP}

    def get(self, client: httpx.Client, source: str, url: str, max_bytes: int = MAX_PAGE_BYTES, **kw) -> Fetched:
        with self.locks[source]:
            for attempt in range(3):
                wait = self.last[source] + SOURCE_GAP[source] - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                try:
                    r = bounded_get(client, url, max_bytes, **kw)
                finally:
                    self.last[source] = time.monotonic()
                if source == "archive" and r.status_code == 429:
                    raise RateLimited(url)   # browser-scraping rule 7: stop and tell the owner, never push on
                if source == "archive" and r.status_code in (502, 503, 504) and attempt < 2:
                    time.sleep(BUSY_WAIT)   # archive.org overloaded: back off, then try once more
                    continue
                return r
            return r


class RateLimited(Exception):
    """archive.org answered 429: the whole run stops."""


GATE = Gate()
STOP = threading.Event()
_ROBOTS: dict[str, Optional[RobotFileParser]] = {}
_ROBOTS_LOCK = threading.Lock()


def attrs(tag: str) -> dict:
    return {m.group(1).lower(): htmllib.unescape(m.group(2) or m.group(3) or m.group(4) or "") for m in ATTR.finditer(tag)}


def text_of(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(TAG.sub(" ", fragment))).strip()


def robots_allows(client: httpx.Client, url: str) -> bool:
    parts = urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}"
    with _ROBOTS_LOCK:
        known = _ROBOTS.get(base)
    if known is None:
        # Fetched outside the lock: one slow robots.txt must not stop the other workers.
        known = RobotFileParser()
        try:
            r = GATE.get(client, "site", base + "/robots.txt")
            if r.status_code in (401, 403):
                known.disallow_all = True
            elif r.status_code >= 400:
                known.allow_all = True
            else:
                known.parse(r.text.splitlines())
        except (httpx.HTTPError, UnicodeError):
            known.allow_all = True   # no robots.txt reachable: the crawler treats it the same way
        with _ROBOTS_LOCK:
            _ROBOTS[base] = known
    return known.can_fetch(USER_AGENT, url)


def page_fields(page: str, base_url: str) -> dict:
    """og/twitter image, logo, other images, description, title, headings from one HTML page."""
    out = {"images": [], "logo": None, "description": None, "title": None, "headings": []}
    metas = [attrs(t) for t in META.findall(page)]
    for m in metas:
        key = (m.get("property") or m.get("name") or "").lower()
        if key in ("og:image", "og:image:url", "twitter:image") and m.get("content"):
            out["images"].append(urljoin(base_url, m["content"]))
        if key in ("description", "og:description") and m.get("content") and not out["description"]:
            out["description"] = text_of(m["content"])[:600]
    for link in LINK.findall(page):
        a = attrs(link)
        if "apple-touch-icon" in (a.get("rel") or "").lower() and a.get("href") and not out["logo"]:
            out["logo"] = urljoin(base_url, a["href"])
    for tag in IMG.findall(page):
        a = attrs(tag)
        src = a.get("src") or a.get("data-src") or a.get("data-lazy-src") or ""
        if not src or src.startswith("data:") or src.lower().endswith(".svg"):
            continue
        url = urljoin(base_url, src)
        if not out["logo"] and "logo" in (src + " " + (a.get("alt") or "") + " " + (a.get("class") or "")).lower():
            out["logo"] = url
        elif url not in out["images"]:
            out["images"].append(url)
    title = TITLE.search(page)
    out["title"] = text_of(title.group(1))[:200] if title else None
    seen = set()
    for h in HEADING.findall(page):
        t = text_of(h)[:120]
        if 3 <= len(t) and t.lower() not in seen:
            seen.add(t.lower())
            out["headings"].append(t)
        if len(out["headings"]) >= 15:
            break
    return out


def about_this_business(name: str, page: str) -> bool:
    """A dropped domain is often bought by someone else: the archived page must name the business (one distinctive
    word of its name, 4+ letters; all words of 4+ letters when none is distinctive)."""
    words = re.findall(r"[a-z]{4,}", (name or "").lower())
    distinctive = [w for w in words if w not in GENERIC_NAME_WORDS] or words
    if not distinctive:
        return True
    text = page.lower()
    return any(w in text for w in distinctive)


def looks_parked(page: str) -> bool:
    low = page.lower()
    return any(w in low for w in PARKED_WORDS) or len(text_of(re.sub(r"<(script|style)\b.*?</\1\s*>", " ", page,
                                                                       flags=re.I | re.S))) < 150


class Saver:
    """Downloads images into one lead's folder: type and size checked, duplicates dropped."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.files: list[dict] = []
        self.hashes: set[str] = set()

    def save(self, client: httpx.Client, source: str, url: str, kind: str, origin: str) -> Optional[str]:
        if len(self.files) >= MAX_PHOTOS:
            return None
        url = re.sub(r"[\r\n\t]", "", url).strip()   # browsers drop line breaks inside src="..."; httpx refuses them
        try:
            r = GATE.get(client, source, url, max_bytes=MAX_IMAGE_BYTES)
        except (httpx.HTTPError, httpx.InvalidURL):   # InvalidURL is not an HTTPError
            return None
        kind_ok = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.status_code != 200 or not kind_ok.startswith("image/") or kind_ok == "image/svg+xml":
            return None
        data = r.content
        if not (MIN_IMAGE_BYTES <= len(data) <= MAX_IMAGE_BYTES):
            return None
        digest = hashlib.sha1(data).hexdigest()
        if digest in self.hashes:
            return None
        width = height = None
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                width, height = im.size
        except Exception:   # noqa: BLE001 - not an image Pillow reads: keep the bytes check only
            pass
        smallest = MIN_LOGO_SIDE if kind in ("logo", "facebook_profile") else MIN_IMAGE_SIDE
        if width and height and min(width, height) < smallest:
            return None
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(kind_ok, ".img")
        name = f"{len(self.files) + 1:02d}_{kind}{ext}"
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_bytes(data)
        self.hashes.add(digest)
        self.files.append({"file": name, "kind": kind, "source": origin, "url": url, "bytes": len(data),
                           "width": width, "height": height})
        return name


def facebook_picture(client: httpx.Client, saver: Saver, facebook: str) -> str:
    match = FB_ID.search(facebook or "")
    if not match:
        return "no_page_id"
    try:
        r = GATE.get(client, "graph", f"https://graph.facebook.com/{match.group(1)}/picture",
                     params={"type": "large", "width": 720, "height": 720, "redirect": 0})
        data = r.json()
    except (httpx.HTTPError, ValueError):
        return "error"
    if "error" in data:
        return "page_gone"
    info = data.get("data") or {}
    if info.get("is_silhouette") or not info.get("url"):
        return "no_picture"
    saved = saver.save(client, "fbcdn", info["url"], "facebook_profile", f"facebook page {match.group(1)}")
    return "picture" if saved else "picture_not_saved"


def own_site(client: httpx.Client, saver: Saver, url: str, lead: dict) -> str:
    if not url:
        return "none"
    if not robots_allows(client, url):
        return "robots_no"
    try:
        r = GATE.get(client, "site", url)
    except httpx.HTTPError:
        return "not_loading"
    if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
        return f"http_{r.status_code}"
    page = r.text
    if looks_parked(page):
        return "parked"
    fields = page_fields(page, str(r.url))
    lead["coming_soon"] = bool(COMING_SOON.search(text_of(page)[:20000]))
    merge_text(lead, fields, str(r.url), "own site")
    if fields["logo"] and robots_allows(client, fields["logo"]):
        saver.save(client, "site", fields["logo"], "logo", str(r.url))
    for img in fields["images"][:12]:
        if len(saver.files) >= MAX_PHOTOS:
            break
        if robots_allows(client, img):
            saver.save(client, "site", img, "site_image", str(r.url))
    return "loaded"


def wayback(client: httpx.Client, saver: Saver, url: str, lead: dict) -> str:
    """The newest archived copy of the site that is not a parking page (newest, then before 2023, before 2020)."""
    if not url:
        return "none"
    busy = False   # a page that failed because archive.org was down must not count as "no usable copy"
    for stamp in (None, "20221231"):
        params = {"url": url}
        if stamp:
            params["timestamp"] = stamp
        try:
            info = GATE.get(client, "archive", "https://archive.org/wayback/available", params=params).json()
        except (httpx.HTTPError, ValueError):
            return "archive_busy"   # the lookup itself failed: try this lead again next run
        snap = (info.get("archived_snapshots") or {}).get("closest") or {}
        if not snap.get("available") or str(snap.get("status")) != "200":
            if stamp is None:
                return "not_archived"
            continue
        ts, original = snap["timestamp"], snap["url"].split(snap["timestamp"] + "/", 1)[-1]
        try:
            r = GATE.get(client, "archive", f"https://web.archive.org/web/{ts}id_/{original}", follow_redirects=True)
        except httpx.HTTPError:
            busy = True
            continue
        if r.status_code >= 500:
            busy = True
            continue
        if r.status_code != 200 or looks_parked(r.text) or not about_this_business(lead["name"], r.text):
            continue
        fields = page_fields(r.text[:2_000_000], original)
        lead["archive_snapshot"] = {"url": f"https://web.archive.org/web/{ts}/{original}",
                                    "date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"}
        merge_text(lead, fields, lead["archive_snapshot"]["url"], "archived site")
        wanted = ([("logo", fields["logo"])] if fields["logo"] else []) + [("archived_image", i) for i in fields["images"]]
        tries = 0
        for kind, img in wanted:
            if len(saver.files) >= MAX_PHOTOS or tries >= ARCHIVE_IMAGES:
                break
            tries += 1
            saver.save(client, "archive", f"https://web.archive.org/web/{ts}im_/{img}",
                       "logo" if kind == "logo" else "archived_image", lead["archive_snapshot"]["url"])
        return "snapshot"
    # archive_busy is tried again by the next --add-archive run; no_usable_copy is final.
    return "archive_busy" if busy else "no_usable_copy"   # parked, someone else's site, or not loading


def merge_text(lead: dict, fields: dict, source: str, label: str) -> None:
    if fields.get("description") and not lead.get("description"):
        lead["description"] = {"text": fields["description"], "source": source, "from": label}
    if fields.get("title") and not lead.get("site_title"):
        lead["site_title"] = fields["title"]
    if fields.get("headings") and not lead.get("headings"):
        lead["headings"] = {"items": fields["headings"], "source": source}


LEAD_SQL = """
SELECT h.id, h.hot_rank, h.tier, h.hot_score, h.signal, h.hot_reasons, h.state_canonical,
       p.overture_id, p.name, p.category, p.address, p.city, p.state, p.pincode, p.lat, p.lon, p.mobile,
       p.other_mobiles, p.landlines, p.whatsapp, p.found_whatsapp, p.emails, p.found_emails, p.facebook,
       p.found_facebook, p.instagram, p.found_instagram, p.linkedin, p.youtube, p.twitter, p.linktree,
       p.website, p.website_checked, p.site_final_url, p.site_status, p.site_note, p.needs_website_reason,
       p.confidence, p.evidence_json
FROM hot_lead h JOIN places p ON p.id = h.id
"""


def lead_base(row: dict) -> dict:
    split = lambda v: [x.strip() for x in re.split(r"[;|]", v or "") if x.strip()]  # noqa: E731
    lat, lon = row["lat"], row["lon"]
    return {
        "id": row["id"], "overture_id": row["overture_id"], "hot_rank": row["hot_rank"], "tier": row["tier"],
        "hot_score": row["hot_score"], "signal": row["signal"], "reasons": row["hot_reasons"],
        "name": (row["name"] or "").strip(), "category": row["category"], "address": row["address"],
        "city": row["city"], "state": row["state_canonical"] or row["state"], "pincode": row["pincode"],
        "lat": lat, "lon": lon,
        "map_link": f"https://www.google.com/maps/search/?api=1&query={lat},{lon}" if lat and lon else None,
        "mobile": row["mobile"], "other_phones": split(row["other_mobiles"]) + split(row["landlines"]),
        "whatsapp": sorted(set(split(row["whatsapp"]) + split(row["found_whatsapp"]))),
        "emails": sorted(set(split(row["emails"]) + split(row["found_emails"]))),
        "socials": {k: v for k, v in {
            "facebook": row["facebook"] or row["found_facebook"], "instagram": row["instagram"] or row["found_instagram"],
            "linkedin": row["linkedin"], "youtube": row["youtube"], "twitter": row["twitter"],
            "linktree": row["linktree"]}.items() if v},
        "website": {"listed": row["website"] or None, "checked": row["website_checked"],
                    "status": row["site_status"], "note": row["site_note"], "reason": row["needs_website_reason"]},
        "map_confidence": row["confidence"],
        "rating": None, "review_count": None, "hours": None,
        "not_available": "Overture Maps has no ratings, reviews or opening hours; a Google Places API key would add them.",
        "source": "Overture Maps Places 2026-10-21.0 + SiteBlitz website visits",
    }


def fetch_one(client: httpx.Client, out: Path, row: dict, sources: tuple = ("facebook", "site", "archive")) -> dict:
    lead = lead_base(row)
    folder = out / row["overture_id"]
    if folder.is_dir():   # a refetch: drop the files this script saved before (NN_kind.ext only), keep anything else
        for old in folder.iterdir():
            if re.match(r"^\d{2}_[a-z_]+\.(?:jpg|png|webp|gif|img)$", old.name):
                old.unlink()
    saver = Saver(folder)
    lead["facebook_status"] = (facebook_picture(client, saver, lead["socials"].get("facebook", ""))
                               if "facebook" in sources else "skipped")
    site_url = row["site_final_url"] or row["website_checked"]
    lead["site_check"] = "skipped"
    if "site" in sources and row["signal"] in LIVE_SIGNALS and row["site_status"] in ("live", "redirect", None):
        lead["site_check"] = own_site(client, saver, site_url or row["website"], lead)
    if "archive" in sources and row["signal"] in ARCHIVE_SIGNALS and len(saver.files) < MAX_PHOTOS and lead["site_check"] != "loaded":
        lead["archive_check"] = wayback(client, saver, row["website_checked"], lead)
    lead["photos"] = saver.files
    lead["logo"] = next((f["file"] for f in saver.files if f["kind"] in ("logo", "facebook_profile")), None)
    lead["finished"] = bool(lead["mobile"]) and bool(saver.files) and lead["facebook_status"] != "page_gone"
    lead["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.json").write_text(json.dumps(lead, ensure_ascii=False, indent=2), encoding="utf-8")
    return lead


def add_archive(client: httpx.Client, out: Path, row: dict) -> Optional[dict]:
    """Add-only Wayback pass for a lead fetched before without the archive: the saved photos and lead.json fields are
    kept (nothing is deleted, unlike fetch_one's refetch), archive images are appended after them."""
    folder = out / row["overture_id"]
    path = folder / "lead.json"
    if not path.is_file():
        return None
    lead = json.loads(path.read_text(encoding="utf-8"))
    saver = Saver(folder)
    saver.files = list(lead.get("photos") or [])
    for f in saver.files:
        try:
            saver.hashes.add(hashlib.sha1((folder / f["file"]).read_bytes()).hexdigest())
        except OSError:
            pass
    if len(saver.files) >= MAX_PHOTOS or lead.get("site_check") == "loaded":
        lead["archive_check"] = "not_needed"
    else:
        lead["archive_check"] = wayback(client, saver, row["website_checked"], lead)
    lead["photos"] = saver.files
    lead["logo"] = lead.get("logo") or next((f["file"] for f in saver.files if f["kind"] in ("logo", "facebook_profile")), None)
    lead["finished"] = bool(lead["mobile"]) and bool(saver.files) and lead.get("facebook_status") != "page_gone"
    lead["archive_fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.write_text(json.dumps(lead, ensure_ascii=False, indent=2), encoding="utf-8")
    return lead


def while_locked(action, what: str, tries: int = 12):
    """Run a database write; when the hourly refresh holds the lock past the connection timeout, wait and retry
    (up to tries x timeout). The fetched files are already on disk, so nothing is lost while waiting."""
    for attempt in range(1, tries + 1):
        try:
            return action()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == tries:
                raise
            log(f"{what}: database busy (hourly refresh), retry {attempt}")


def save_media(db: sqlite3.Connection, lead: dict, out: Path) -> None:
    db.execute(
        "INSERT INTO hot_lead_media (id, overture_id, folder, photos, logo, files_json, facebook_status, site_check, "
        "coming_soon, description, fetched_at, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET overture_id = excluded.overture_id, folder = excluded.folder, "
        "photos = excluded.photos, logo = excluded.logo, files_json = excluded.files_json, "
        "facebook_status = excluded.facebook_status, site_check = excluded.site_check, "
        "coming_soon = excluded.coming_soon, description = excluded.description, fetched_at = excluded.fetched_at, "
        "error = excluded.error",
        (lead["id"], lead["overture_id"], str(out / lead["overture_id"]),
         len(lead["photos"]) if lead["finished"] else 0, lead["logo"], json.dumps(lead["photos"]),
         lead["facebook_status"], lead.get("archive_check") or lead["site_check"], int(bool(lead.get("coming_soon"))),
         (lead.get("description") or {}).get("text"), lead["fetched_at"], lead.get("error")))


EXPORT_COLUMNS = ["hot_rank", "tier", "hot_score", "finished", "photos", "signal", "reasons", "name", "category",
                  "mobile", "whatsapp", "emails", "other_phones", "address", "city", "state", "pincode", "map_link",
                  "facebook", "instagram", "website_listed", "website_status", "archive_snapshot", "description",
                  "facebook_status", "folder", "overture_id"]


def export(db: sqlite3.Connection, out: Path) -> dict:
    """hot_leads.csv / .xlsx of every fetched lead (finished first) and per-state tier counts; COUNT.txt line."""
    # From the database, not the lead.json files: E: is the crawler's busy disk (one file read ~0.5 s there).
    rows = []
    media = "m.photos, m.files_json, m.facebook_status, m.description, m.folder"
    for r in db.execute(f"{LEAD_SQL.replace('FROM hot_lead h', ', ' + media + ' FROM hot_lead h')} "
                        "JOIN hot_lead_media m ON m.id = h.id ORDER BY m.photos = 0, h.hot_rank"):
        x = lead_base(dict(r))
        files = json.loads(r["files_json"] or "[]")
        archived = next((f["source"] for f in files if f["source"].startswith("https://web.archive.org/")), None)
        rows.append({
            "hot_rank": x["hot_rank"], "tier": x["tier"], "hot_score": x["hot_score"], "finished": r["photos"] >= 1,
            "photos": len(files), "signal": x["signal"], "reasons": x["reasons"], "name": x["name"],
            "category": x["category"], "mobile": x["mobile"], "whatsapp": "; ".join(x["whatsapp"]),
            "emails": "; ".join(x["emails"]), "other_phones": "; ".join(x["other_phones"]), "address": x["address"],
            "city": x["city"], "state": x["state"], "pincode": x["pincode"], "map_link": x["map_link"],
            "facebook": x["socials"].get("facebook"), "instagram": x["socials"].get("instagram"),
            "website_listed": x["website"]["checked"], "website_status": x["website"]["status"],
            "archive_snapshot": archived, "description": r["description"], "facebook_status": r["facebook_status"],
            "folder": r["folder"], "overture_id": x["overture_id"]})
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "hot_leads.csv", "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, EXPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    counts = hot.counts(db)
    from openpyxl import Workbook

    book = Workbook(write_only=True)
    sheet = book.create_sheet("Hot leads")
    sheet.append(EXPORT_COLUMNS)
    for r in rows:
        sheet.append([r[c] for c in EXPORT_COLUMNS])
    states = book.create_sheet("Per state")
    states.append(["state", "tier 1 (tried to get online)", "tier 2 (no website, good category)", "finished (photos)"])
    for s in counts["states"]:
        states.append([s["state"], s["tier1"], s["tier2"], s["finished"]])
    signals = book.create_sheet("Per signal")
    signals.append(["signal", "places"])
    for k, v in counts["signals"].items():
        signals.append([k, v])
    tmp = out / "hot_leads.tmp.xlsx"
    book.save(tmp)
    try:
        os.replace(tmp, out / "hot_leads.xlsx")
    except PermissionError:
        log("hot_leads.xlsx is open in Excel: the new file is hot_leads.tmp.xlsx")
    with open(out / "COUNT.txt", "a", encoding="utf-8") as handle:
        handle.write(f"{counts['finished']}\n")
    return {"exported": len(rows), "finished": counts["finished"]}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--tier", type=int, choices=(1, 2))
    parser.add_argument("--state", help="one canonical state (Gujarat, ...)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--refetch", action="store_true", help="also leads fetched before")
    parser.add_argument("--export-only", action="store_true")
    parser.add_argument("--add-archive", action="store_true",
                        help="add-only Wayback pass for fetched leads whose archive was never tried (keeps photos)")
    parser.add_argument("--sources", default="facebook,site,archive",
                        help="comma list: facebook, site, archive (the archive is the slow one: run it on fewer leads)")
    args = parser.parse_args(argv)
    if args.db:
        path = args.db
    else:
        from scripts.load_india_places import default_db

        path = Path(os.environ.get("PLACES_DB") or default_db())
    # 600 s: the hourly refresh holds the write lock for minutes while it re-ranks 2.6 M rows; a save waits for it.
    db = sqlite3.connect(path, timeout=300, check_same_thread=False)
    db.row_factory = sqlite3.Row
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'hot_lead_media'").fetchone():
        while_locked(lambda: hot.ensure_schema(db), "schema")
    if not args.export_only:
        where, params = ["1 = 1"], []
        if args.add_archive:
            # Resume: wayback() records its outcome in site_check, so a finished lead drops out of this filter.
            marks = ",".join("?" * len(ARCHIVE_SIGNALS))
            where.append(f"h.signal IN ({marks}) AND EXISTS (SELECT 1 FROM hot_lead_media m WHERE m.id = h.id "
                         "AND m.site_check IN ('skipped', 'archive_busy', 'error'))")
            params.extend(ARCHIVE_SIGNALS)
        elif not args.refetch:
            where.append("NOT EXISTS (SELECT 1 FROM hot_lead_media m WHERE m.id = h.id)")
        if args.tier:
            where.append("h.tier = ?")
            params.append(args.tier)
        if args.state:
            where.append("h.state_canonical = ?")
            params.append(args.state)
        rows = [dict(r) for r in db.execute(f"{LEAD_SQL} WHERE {' AND '.join(where)} ORDER BY h.hot_rank LIMIT ?",
                                            (*params, args.limit))]
        sources = tuple(x.strip() for x in args.sources.split(",") if x.strip())
        log(f"{len(rows)} leads to fetch into {args.out} from {', '.join(sources)}")
        lock, done, finished = threading.Lock(), 0, 0
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.8"}
        with httpx.Client(headers=headers, timeout=TIMEOUT, follow_redirects=True) as client:
            def work(row: dict) -> None:
                nonlocal done, finished
                if STOP.is_set():
                    return
                try:
                    if args.add_archive:
                        lead = add_archive(client, args.out, row)
                        if lead is None:
                            return
                    else:
                        lead = fetch_one(client, args.out, row, sources)
                except RateLimited as exc:
                    log(f"archive.org answered 429 (rate limit) for {exc}: run stopped")
                    STOP.set()
                    return
                except Exception as exc:   # noqa: BLE001 - one bad lead must not stop the run
                    if args.add_archive:   # never replace a good lead.json with an error stub in add-only mode
                        log(f"add-archive {row['overture_id']}: {exc!r}"[:300])
                        return
                    lead = {**lead_base(row), "photos": [], "logo": None, "finished": False,
                            "facebook_status": "error", "site_check": "error", "error": repr(exc)[:300],
                            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                with lock:
                    def write() -> None:
                        save_media(db, lead, args.out)
                        db.commit()
                    while_locked(write, f"save {lead['overture_id']}")
                    done += 1
                    finished += int(lead["finished"])
                    if done % 25 == 0:
                        log(f"{done}/{len(rows)} fetched, {finished} finished")

            with ThreadPoolExecutor(args.workers) as pool:
                list(pool.map(work, rows))
        log(f"fetch done: {done} leads, {finished} finished")
        if STOP.is_set():
            return 3   # no export, no DONE: the owner decides how to go on after a 429
    result = export(db, args.out)
    log(f"export: {result}")
    db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
