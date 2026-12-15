"""Facebook (Meta browser on CDP 9446): page search results and page profiles come in the JSON
the page embeds for itself (<script type="application/json">). Read only: a page visit is not
shown to the page owner; nothing is followed, liked or messaged."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlsplit

from ..models import Candidate, clean_text, iter_html_json, iter_json_documents, public_email_from, walk

PLATFORM = "facebook"
CAPTURE_PATTERNS = [r"facebook\.com/api/graphql"]
_FOLLOWERS_RE = re.compile(r"([\d.,]+)\s*([KkMm]?)\s+followers?")


def search_url(query: str) -> str:
    return f"https://www.facebook.com/search/pages/?q={quote(query)}"


def profile_url(handle: str) -> str:
    # handle is the page's own path: a vanity name, or "profile.php?id=<n>"
    return f"https://www.facebook.com/{handle}"


def handle_from_url(url: str) -> str:
    parts = urlsplit(url or "")
    if "facebook.com" not in parts.netloc:
        return ""
    path = parts.path.strip("/")
    if path == "profile.php":
        m = re.search(r"(?:^|&)id=(\d+)", parts.query)
        return f"profile.php?id={m.group(1)}" if m else ""
    if not path or "/" in path:
        return ""
    return path


def parse_followers(text: str) -> int | None:
    m = _FOLLOWERS_RE.search(text or "")
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    mult = {"k": 1_000, "m": 1_000_000}.get(m.group(2).lower(), 1)
    return int(num * mult)


def _docs(html: str, bodies: list[str]):
    yield from iter_html_json(html)
    for body in bodies:
        yield from iter_json_documents(body)


def parse_search(html: str, bodies: list[str], query: str = "", found_at: str = "") -> list[Candidate]:
    """One candidate per page in the results (pages only; people are skipped)."""
    out: dict[str, Candidate] = {}
    for doc in _docs(html, bodies):
        for node in walk(doc):
            snippet = node.get("primary_snippet_text_with_entities")
            name = node.get("profile_name_with_possible_nickname")
            if not isinstance(snippet, dict) or not isinstance(name, str):
                continue
            role = (node.get("logging_model") or {}).get("module_role", "")
            if role and role != "ENTITY_PAGES":
                continue
            url = ""
            for value in node.values():
                if isinstance(value, dict) and isinstance(value.get("url"), str) and value.get("name"):
                    url = value["url"]
                    break
            handle = handle_from_url(url)
            if not handle or handle in out:
                continue
            text = clean_text(snippet.get("text") or "", 500)
            parts = [p.strip() for p in text.split("·")]
            category = parts[0] if parts and "follower" not in parts[0] else ""
            out[handle] = Candidate(
                platform=PLATFORM, handle=handle, displayName=clean_text(name, 200),
                profileUrl=profile_url(handle), bio=text, followers=parse_followers(text),
                platformCategory=category, isBusiness=True,
                sourceQuery=query, foundAt=found_at)
    return list(out.values())


_NAV_LINES = {"message", "follow", "following", "search", "more", "all", "about", "followers", "photos",
              "mentions", "reviews", "videos", "reels", "events", "check-ins", "community", "like", "liked"}
_PHONE_RE = re.compile(r"\+?\d[\d \-]{7,}\d")
_EXT_LINK_RE = re.compile(r'href="https://l\.facebook\.com/l\.php\?u=([^"&]+)')
_DOMAIN_LINE_RE = re.compile(r"^(https?://)?([a-z0-9-]+\.)+[a-z]{2,}(/\S*)?$", re.IGNORECASE)
_MAP_HOSTS = ("bing.com", "google.com/maps", "maps.google", "goo.gl/maps", "maps.app.goo.gl")
_POST_END = ("comment as ", "all reactions", "like", "comment", "share", "write a comment", "see translation")
# Facebook writes a post's date and its "Sponsored" label as one obfuscated letter per line (each with
# U+034F after it), and a reel's song credit as "﻿<title>" + "· <artist>" lines. Neither is the
# owner's own words, and a draft built on them talks about a song or noise (seen 14 Dec, run 7e58).
_INVISIBLE_RE = re.compile(r"[͏​-‍⁠﻿]")
_WORD_RE = re.compile(r"[^\W\d_]{2,}")


def clean_post_text(text: str) -> str:
    """The owner's own words in a page post, or "" when only date letters / a song credit is left."""
    kept: list[str] = []
    song = ""
    in_credit = False
    for raw in (text or "").split("\n"):
        line = _INVISIBLE_RE.sub("", raw).strip()
        if raw.lstrip().startswith("﻿"):
            song, in_credit = line, True
            continue
        if in_credit and line.startswith("·"):
            continue
        in_credit = False
        if len(line) <= 1:
            continue
        kept.append(line)
    joined = " ".join(kept)
    if len(_WORD_RE.findall(joined)) < 3:
        return ""
    if song and joined.casefold().strip(" .…") == song.casefold():
        return ""  # the caption only repeats the song title
    return clean_text("\n".join(kept), 1000)


def _external_links(html: str) -> list[str]:
    from urllib.parse import unquote, urlsplit, urlunsplit

    out: list[str] = []
    for raw in _EXT_LINK_RE.findall(html or ""):
        url = unquote(raw)
        if any(h in url for h in _MAP_HOSTS):
            continue
        parts = urlsplit(url)
        # drop Facebook's click id and the signed token it adds to WhatsApp buttons (a JWT tied to
        # the signed-in viewer, flagged by gitleaks); keep the rest of the address as the page wrote it
        query = "&".join(q for q in parts.query.split("&")
                         if q and not q.startswith(("fbclid=", "token=")))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
        if url not in out:
            out.append(url)
    return out


def parse_profile(html: str, bodies: list[str], handle: str, text: str = "") -> dict[str, Any] | None:
    """Read a page from its rendered text (intro, details, latest post) and its outgoing links."""
    lines = [ln.strip() for ln in (text or "").split("\n")]
    lines = [ln for ln in lines if ln and ln != "Facebook"]
    low = [ln.lower() for ln in lines]
    f_idx = next((i for i, ln in enumerate(low) if "followers" in ln or ln.endswith(" likes")), None)
    if f_idx is None:
        return None
    info: dict[str, Any] = {"followers": parse_followers(lines[f_idx])}
    # intro text + category: the lines between the action buttons and the tab row ("More" / "All")
    i = f_idx + 1
    while i < len(lines) and low[i] in _NAV_LINES:
        i += 1
    head: list[str] = []
    while i < len(lines) and low[i] not in _NAV_LINES and low[i] != "details":
        head.append(lines[i])
        i += 1
    if head:
        info["platformCategory"] = head[-1][:80] if len(head[-1]) <= 60 else ""
        intro = head[:-1] if info["platformCategory"] else head
    else:
        intro = []
    # details block ("Details" / "Intro" ... "Posts"): address, hours, rating, links
    details: list[str] = []
    if "details" in low or "intro" in low:
        d = low.index("details") if "details" in low else low.index("intro")
        end = low.index("posts", d) if "posts" in low[d:] else len(lines)
        for ln in lines[d + 1:end]:
            if (ln.lower() in ("links", "contact info", "messenger,") or _PHONE_RE.fullmatch(ln)
                    or len(ln) <= 1):  # one-character lines are icon glyphs
                continue
            details.append(_PHONE_RE.sub("", ln).strip())
    links = _external_links(html)
    for ln in details:
        if _DOMAIN_LINE_RE.match(ln) and not any(ln.lower().rstrip("/") in u.lower() for u in links):
            links.append(ln if ln.startswith("http") else f"https://{ln}")
    from ..website_check import own_site_links

    own = own_site_links(links)
    info["website"] = own[0] if own else ""
    info["bioLinks"] = [u for u in links if u != info["website"]]
    bio = clean_text("\n".join(intro + [ln for ln in details if not _DOMAIN_LINE_RE.match(ln)]), 600)
    info["bio"] = bio
    info["publicEmail"] = public_email_from(bio)
    # latest post: after "Posts" the post body follows a lone "·" (its date is obfuscated)
    if "posts" in low and "no posts available" not in low:
        p = low.index("posts")
        try:
            dot = lines.index("·", p)
        except ValueError:
            dot = -1
        body: list[str] = []
        for ln in lines[dot + 1:] if dot >= 0 else []:
            l2 = ln.lower()
            if l2.startswith(_POST_END) or ln.startswith("+") or ln.isdigit():
                break
            body.append(ln.removesuffix("See more").removesuffix("…").strip())
        post = clean_post_text("\n".join(b for b in body if b))
        if post:
            info["recentPosts"] = [{"postUrl": "", "postText": post, "postedAt": ""}]
    return info
