"""Weak-website signals for the link in a profile (step 5 of the brief).

Plain HTTP GET with httpx (the project venv has no Scrapling; this is the HTTP rung of the
scraping ladder). The URL comes from a stranger's bio, so it is treated as hostile: only
http/https on ports 80/443, and every hop of a redirect must resolve to a public address
(no localhost, LAN, link-local or cloud metadata IPs - SSRF guard)."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx

LINK_IN_BIO_HOSTS = (
    "linktr.ee", "linktree.com", "beacons.ai", "bio.link", "lnk.bio", "taplink.cc", "taplink.at",
    "campsite.bio", "solo.to", "linkin.bio", "later.com", "msha.ke", "milkshake.app", "carrd.co",
    "hoo.be", "stan.store", "linkbio.co", "allmylinks.com", "koji.to", "tap.bio", "flowcode.com",
    "linkpop.com", "snipfeed.co", "url.bio", "biolinky.co", "linkr.bio", "znap.link", "heylink.me",
    "lit.link", "direct.me", "shor.by", "withkoji.com", "fourthwall.com", "bento.me", "atom.bio",
    "about.me", "contactinbio.com", "hopp.bio", "linkfly.to", "link.me", "manylink.co", "liinks.co",
)
WHATSAPP_HOSTS = ("wa.me", "api.whatsapp.com", "whatsapp.com", "chat.whatsapp.com", "wa.link")
SOCIAL_HOSTS = ("instagram.com", "facebook.com", "fb.me", "m.facebook.com", "youtube.com", "youtu.be",
                "tiktok.com", "threads.com", "threads.net", "x.com", "twitter.com", "linkedin.com",
                "pinterest.com", "t.me", "telegram.me")
MARKETPLACE_HOSTS = ("etsy.com", "amazon.", "flipkart.com", "meesho.com", "ebay.", "depop.com",
                     "shopee.", "tokopedia.com", "noon.com", "jiomart.com", "myntra.com", "zomato.com",
                     "swiggy.com", "ubereats.com", "doordash.com", "deliveroo.", "grubhub.com",
                     "fresha.com", "booksy.com", "vagaro.com", "square.site", "squareup.com",
                     "calendly.com", "forms.gle", "docs.google.com", "google.com", "g.page",
                     "maps.app.goo.gl", "goo.gl", "bit.ly", "tinyurl.com", "gumroad.com",
                     "shopmy.us", "amzn.to", "ko-fi.com", "buymeacoffee.com", "paypal.me")
FREE_BUILDER_SUFFIXES = (".wixsite.com", ".blogspot.com", ".wordpress.com", ".weebly.com",
                         ".godaddysites.com", ".business.site", ".square.site", ".carrd.co",
                         ".jimdosite.com", ".mystrikingly.com", ".webnode.page", ".myshopify.com",
                         ".company.site", ".mydukaan.io", ".dukaan.app", ".ueniweb.com",
                         ".site123.me", ".webflow.io", ".framer.website", ".netlify.app",
                         ".vercel.app", ".github.io")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/158.0.0.0 Safari/537.36")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _matches(host: str, names: tuple[str, ...]) -> bool:
    """``name`` matches the host or a parent domain; a name ending in '.' ("amazon.")
    matches that label under any public suffix (amazon.in, amazon.co.uk)."""
    for n in names:
        if n.endswith("."):
            if ("." + host).find("." + n) != -1:
                return True
        elif host == n or host.endswith("." + n):
            return True
    return False


def classify_link(url: str) -> list[str]:
    """Signals that need no request at all."""
    if not url:
        return ["no_website"]
    host = _host(url if "://" in url else "https://" + url)
    if _matches(host, LINK_IN_BIO_HOSTS):
        return ["link_in_bio_only"]
    if _matches(host, WHATSAPP_HOSTS):
        return ["whatsapp_link_only"]
    if _matches(host, SOCIAL_HOSTS):
        return ["social_link_only"]
    if _matches(host, MARKETPLACE_HOSTS):
        return ["marketplace_or_booking_link_only"]
    if host.endswith(FREE_BUILDER_SUFFIXES):
        return ["free_builder_subdomain"]
    return []


def own_site_links(links: list[str]) -> list[str]:
    return [u for u in links if u and not classify_link(u)]


class UnsafeUrl(ValueError):
    pass


def _check_public(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeUrl("only http/https")
    if parts.port not in (None, 80, 443):
        raise UnsafeUrl("only ports 80/443")
    host = parts.hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UnsafeUrl(f"dns: {exc}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise UnsafeUrl(f"non-public address {ip}")


async def check_website(url: str, timeout: float = 12.0) -> tuple[list[str], str]:
    """Return (signals, note) for an own-domain website."""
    if "://" not in url:
        url = "https://" + url
    signals: list[str] = []
    current = url
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                 headers={"User-Agent": UA, "Accept-Language": "en"}) as client:
        response = None
        for _ in range(6):  # follow redirects by hand so every hop passes the SSRF guard
            try:
                await asyncio.to_thread(_check_public, current)
                response = await client.get(current)
            except UnsafeUrl as exc:
                return ["site_unreachable"], f"not checked: {exc}"
            except httpx.HTTPError as exc:
                if current.startswith("https://"):
                    # maybe the site has no HTTPS at all
                    current = "http://" + current[len("https://"):]
                    signals.append("https_failed")
                    continue
                return [*signals, "site_unreachable"], f"{type(exc).__name__}"
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                current = urljoin(current, response.headers["location"])
                continue
            break
    if response is None:
        return [*signals, "site_unreachable"], "too many redirects"
    final = str(response.url)
    note = f"HTTP {response.status_code} at {final}"
    if response.status_code >= 400:
        return [*signals, f"site_error_{response.status_code}"], note
    if final.startswith("http://"):
        signals.append("no_https")
    final_signals = classify_link(final)
    if final_signals:
        signals.extend(s for s in final_signals if s != "no_website")
    html = response.text[:400_000] if "html" in response.headers.get("content-type", "") else ""
    if html:
        if not re.search(r"<meta[^>]+name=[\"']viewport", html, re.I):
            signals.append("no_mobile_viewport")
        years = [int(y) for y in re.findall(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d{2})",
                                            html, re.I)]
        if years and max(years) <= 2020:
            signals.append(f"old_copyright_{max(years)}")
        if len(re.sub(r"<[^>]+>", " ", html).split()) < 60:
            signals.append("very_thin_page")
        if re.search(r"(coming soon|under construction|domain (is )?for sale|parked)", html[:50_000], re.I):
            signals.append("placeholder_or_parked")
    return signals, note
