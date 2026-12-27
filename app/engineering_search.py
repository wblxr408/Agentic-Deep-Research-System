"""Credential-free engineering discovery. Snippets are leads, never proof of a claim."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

_stack_retry_after = 0.0


async def _request(client, endpoint, params, timeout):
    from app.wide_web_crawler import _pinned_get_bounded

    status, _, _, raw, _ = await _pinned_get_bounded(
        client, endpoint, params=params, timeout=timeout, max_bytes=768 * 1024,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid_engineering_search_response")
    return data


def _rows(data, field):
    items = data.get(field)
    if not isinstance(items, list):
        raise ValueError("missing_engineering_search_results")
    return (it for it in items[:50] if isinstance(it, dict))


def _origin_url(url, host):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.netloc.lower() == host and parsed.path.startswith("/"):
        return parsed
    return None


async def _mslearn(client, query, facet, wave, timeout):
    from app.wide_web_crawler import _make_lead

    data = await _request(client, "https://learn.microsoft.com/api/search",
                          {"search": query, "locale": "en-us", "$top": 20}, timeout)
    out = []
    for item in _rows(data, "results"):
        page = _origin_url(item.get("url"), "learn.microsoft.com")
        if not page or "/answers/" in page.path.lower() or not item.get("title"):
            continue
        lead = _make_lead(raw_url=item["url"], title=item["title"], snippet=item.get("description"),
                          engine="mslearn", query=query, wave=wave, facet=facet,
                          metadata={"source_kind": "documentation", "modified_at": item.get("lastUpdatedDate")})
        if lead:
            out.append(lead)
    return out


async def _nvidia_forums(client, query, facet, wave, timeout):
    from app.wide_web_crawler import _make_lead

    origin = "https://forums.developer.nvidia.com"
    data = await _request(client, origin + "/search.json", {"q": query}, timeout)
    snippets = {p["topic_id"]: p.get("blurb") for p in _rows(data, "posts")
                if type(p.get("topic_id")) is int}
    out = []
    for item in _rows(data, "topics"):
        topic = item.get("id")
        if (type(topic) is not int or topic <= 0 or not item.get("title")
                or item.get("visible") is False or item.get("archetype", "regular") != "regular"):
            continue
        slug = item.get("slug")
        route = f"{slug}/{topic}" if isinstance(slug, str) and re.fullmatch(r"[\w-]+", slug) else str(topic)
        lead = _make_lead(raw_url=f"{origin}/t/{route}", title=item["title"], snippet=snippets.get(topic),
                          engine="nvidia_forums", query=query, wave=wave, facet=facet,
                          published_at=item.get("created_at"), metadata={"source_kind": "community"})
        if lead:
            out.append(lead)
    return out


async def _stackexchange(client, query, facet, wave, timeout):
    from app.wide_web_crawler import _make_lead

    global _stack_retry_after
    if time.monotonic() < _stack_retry_after:
        raise RuntimeError("http_429")
    site = "serverfault" if facet in {"engineering_cases", "community_critiques", "industry_reports"} else "stackoverflow"
    data = await _request(client, "https://api.stackexchange.com/2.3/search/advanced",
                          {"title": query, "site": site, "sort": "relevance", "pagesize": 20}, timeout)
    backoff = data.get("backoff")
    if isinstance(backoff, int) and backoff > 0:
        _stack_retry_after = max(_stack_retry_after, time.monotonic() + backoff)
    if data.get("quota_remaining") == 0:
        _stack_retry_after = max(_stack_retry_after, time.monotonic() + 86400)
    out = []
    for item in _rows(data, "items"):
        page = _origin_url(item.get("link"), site + ".com")
        if not page or not re.match(r"^/questions/\d+(?:/|$)", page.path) or not item.get("title"):
            continue
        created = item.get("creation_date")
        when = (datetime.fromtimestamp(created, tz=timezone.utc).isoformat()
                if type(created) is int and 0 < created <= time.time() else None)
        tags = item.get("tags") or []
        lead = _make_lead(raw_url=item["link"], title=item["title"],
                          snippet=" ".join(tag for tag in tags if isinstance(tag, str)) if isinstance(tags, list) else "",
                          engine="stackexchange", query=query, wave=wave, facet=facet, published_at=when,
                          metadata={"source_kind": "community", "site": site, "answer_count": item.get("answer_count")})
        if lead:
            out.append(lead)
    return out


ENGINE_MAP = {"mslearn": _mslearn, "nvidia_forums": _nvidia_forums, "stackexchange": _stackexchange}


def discourse_text(html: str) -> str:
    """Extract the ordered, public non-JS transcript of a Discourse topic."""
    if not html or "crawler-post" not in html:
        return ""
    from bs4 import BeautifulSoup, ParserRejectedMarkup

    try:
        page = BeautifulSoup(html, "html.parser")
        for node in page.select(
            'script, style, template, [hidden], [aria-hidden="true" i], '
            'button, form, aside.onebox, nav, footer'
        ):
            node.decompose()
        posts = []
        for post in page.select("noscript .crawler-post .post"):
            for block in post.select("p, li, br, pre, h1, h2, h3, h4, blockquote, tr"):
                block.insert_after("\n")
            lines = (" ".join(line.split()) for line in post.get_text().splitlines())
            text = "\n".join(line for line in lines if line)
            if text:
                posts.append(text)
        return "\n\n".join(posts)
    except (ParserRejectedMarkup, TypeError, ValueError, RecursionError):
        return ""
