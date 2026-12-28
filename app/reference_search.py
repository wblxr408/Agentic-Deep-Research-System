"""Public discovery indexes. Only independently retrieved pages can become evidence."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
import time
from urllib.parse import quote, urljoin, urlsplit

import httpx

from app.security.egress import EgressSecurityError, validate_egress_url
from app.web_focus import source_site


def _public_link(value, *, from_comment=False):
    from app.wide_web_crawler import canonicalize_url, _is_sensitive_url, _LOW_VALUE_DOMAINS

    if not isinstance(value, str):
        return None
    if value.startswith("http://"):
        value = "https://" + value[7:]
    if not value.startswith("https://"):
        return None
    canonical = canonicalize_url(value)
    if not canonical:
        return None
    url, host = canonical
    parsed = urlsplit(url)
    if _is_sensitive_url(url) or parsed.port not in (None, 443):
        return None
    if from_comment:
        if (parsed.query or parsed.path == "/" or source_site(host) in _LOW_VALUE_DOMAINS
                or host in {"news.ycombinator.com", "bit.ly", "t.co", "tinyurl.com", "web.archive.org",
                            "youtu.be", "youtube.com", "reddit.com", "grnh.se"}
                or re.search(r"/(?:login|logout|signup|jobs|careers|unsubscribe|redirect)(?:/|$)", parsed.path, re.I)):
            return None
    try:
        validate_egress_url(url, resolve=False)
    except EgressSecurityError:
        return None
    return url


async def _index_page(client, endpoint, params, timeout, field, *, compact_params=None):
    from app.wide_web_crawler import _charge_extra_request, _pinned_get_bounded

    cap = 1024 * 1024
    deadline = time.monotonic() + timeout
    while True:
        status, _, _, raw, _ = await _pinned_get_bounded(
            client, endpoint, params=params, max_bytes=cap, pdf_max_bytes=cap, timeout=timeout,
        )
        if status != 200:
            raise RuntimeError(f"http_{status}")
        try:
            data = json.loads(raw)
            break
        except (json.JSONDecodeError, UnicodeDecodeError):
            # An index can repeat long abstracts. Drop those optional fields
            # only for a clipped page, within the original request and time limits.
            timeout = deadline - time.monotonic()
            if compact_params is None or len(raw) != cap or timeout <= 0:
                raise
            del raw
            params, compact_params = compact_params, None
            await _charge_extra_request()
    header = data.get('header') if isinstance(data, dict) else None
    if field is not None and isinstance(data, dict):
        data = data.get(field)
    if not isinstance(data, list):
        raise ValueError("invalid_reference_index")
    rows = [row for row in data[:100] if isinstance(row, dict)]
    return rows, header if isinstance(header, dict) else {}


async def _index(client, endpoint, params, timeout, field):
    rows, _ = await _index_page(client, endpoint, params, timeout, field)
    return rows


_doaj_next = 0.0


async def search_doaj(client, query, facet, wave, timeout):
    """Use only full-text links, never an index record or an abstract as a read."""
    from app.wide_web_crawler import _make_lead

    # DOAJ permits two requests per second. Reserve a slot in this worker
    # before yielding so requests from concurrent searches stay spaced.
    global _doaj_next
    plain = " ".join(re.findall(r"[\w-]+", query))[:120]
    if not plain:
        return []
    now = time.monotonic()
    start = max(now, _doaj_next)
    _doaj_next = start + 0.55
    if start > now:
        await asyncio.sleep(start - now)
    rows = await _index(client, "https://doaj.org/api/search/articles/" + quote(plain, safe=""),
                        {"pageSize": 50}, timeout, "results")
    out = []
    for row in rows:
        record = row.get("bibjson")
        if not isinstance(record, dict) or not isinstance(record.get("link"), list):
            continue
        for entry in record["link"][:10]:
            if not isinstance(entry, dict) or entry.get("type") != "fulltext":
                continue
            url = _public_link(entry.get("url"))
            if not url:
                continue
            lead = _make_lead(raw_url=url, title=record.get("title") or "",
                              snippet=record.get("abstract") or "", engine="doaj",
                              query=query, wave=wave, facet=facet, published_at=str(record.get("year") or ""))
            if lead:
                out.append(lead)
                break
    return out


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a" and len(self.links) < 8:
            self.links.append(dict(attrs).get("href"))


async def search_hn_references(client, query, facet, wave, timeout):
    """Find off-site references in exact-match discussions. Discard all comment prose."""
    from app.wide_web_crawler import _make_lead

    params = {
        "query": query, "tags": "comment", "hitsPerPage": 100, "typoTolerance": "false",
        "queryType": "prefixNone", "restrictSearchableAttributes": "comment_text",
        "attributesToRetrieve": "objectID,comment_text", "attributesToHighlight": "",
    }
    match = re.search(r" ((?:19|20)\d\d)-((?:19|20)\d\d)$", query)
    if match and match[1] <= match[2]:
        low = int(datetime(int(match[1]), 1, 1, tzinfo=timezone.utc).timestamp())
        high = int(datetime(int(match[2]) + 1, 1, 1, tzinfo=timezone.utc).timestamp())
        params.update(query=query[:match.start()], numericFilters=f"created_at_i>={low},created_at_i<{high}")
    rows = await _index(client, "https://hn.algolia.com/api/v1/search", params, timeout, "hits")
    out = []
    seen = set()
    for row in rows:
        ref = str(row.get("objectID") or "")
        text = row.get("comment_text")
        if not ref.isdecimal() or not isinstance(text, str) or "href=" not in text:
            continue
        parsed = _Links()
        parsed.feed(text[:20000])
        for value in parsed.links:
            url = _public_link(value, from_comment=True)
            if not url or url in seen:
                continue
            seen.add(url)
            lead = _make_lead(raw_url=url, title="", snippet="", engine="hn_references",
                              query=query, wave=wave, facet=facet,
                              metadata={"parent_url": f"https://news.ycombinator.com/item?id={ref}", "hop": 1})
            if lead:
                out.append(lead)
            if len(out) >= 40:
                return out
    return out


# The index routes are fixed, never obtained from a model, result or user URL.
# A route is used only for an explicitly requested publisher.
_PUBLISHERS = {
    "tencent": ("cloud.tencent.com", "/document"),
    "google": ("research.google", "/sitemap_main.xml"),
    "meta": ("engineering.fb.com", "/wp-json/wp/v2/search"),
    "nvidia": ("docs.nvidia.com", "/networking/networking-bsp-sitemap.xml"),
}
_ALIASES = {"谷歌": "google", "英伟达": "nvidia", "腾讯": "tencent", "腾讯云": "tencent"}


def publisher_query(query):
    names = [_ALIASES.get(w, w) for w in re.findall(r"[\w-]+", query.casefold())]
    for name in names:
        if name in _PUBLISHERS and len(names) > 1:
            terms = [w for w in names if w != name]
            if name == "nvidia":
                # NVIDIA publishes the switch manuals separately from the
                # Network Operator installation profiles. Use one index per query.
                words = set(re.findall("[a-z0-9]+", " ".join(terms)))
                if (words & {"ethernet", "cumulus", "switch", "switches", "roce", "telemetry", "buffer", "qos"}
                        and not words & {"kubernetes", "k8s", "operator", "sriov"}):
                    return ("docs.nvidia.com", "/networking-ethernet-software/sitemap.xml"), terms
            return _PUBLISHERS[name], terms
    return None


def _sitemap_entries(raw, terms):
    from collections import Counter
    from app.wide_web_crawler import _safe_xml_fromstring

    root = _safe_xml_fromstring(raw)
    if root is None:
        return []
    wanted = set(re.findall("[a-z0-9]+", " ".join(terms)))
    matches = {}
    for entry in root.findall("{*}url")[:50000]:
        loc = (entry.findtext("{*}loc") or "").strip()
        slug = loc.rstrip("/").rsplit("/", 1)[-1].lower()
        if len(slug) > 256:
            continue
        parts = re.findall("[a-z0-9]+", slug)
        hits = wanted.intersection(parts)
        if not hits:
            continue
        # The same chapter can appear in dozens of releases. A version
        # number ranks equivalent leads, never establishes publication time.
        release = re.match(
            r"^(https://docs\.nvidia\.com/(?:networking-ethernet-software/[a-z-]+-|networking/display/kubernetes))"
            r"(\d{2,6})/", loc)
        key = (release[1], loc[release.end():]) if release else loc
        version = int(release[2]) if release else 0
        if key not in matches or version > matches[key][0]:
            matches[key] = (version, loc, " ".join(parts), hits)

    # A common broad term can fill all 30 slots in sitemap order before
    # the first specialist result. Prefer overlap, then rarer query terms.
    counts = Counter(word for *_, hits in matches.values() for word in hits)
    ranked = sorted(matches.values(), key=lambda row: (
        -len(row[3]), min(counts[word] for word in row[3]), -row[0],
    ))
    return [(loc, title) for _, loc, title, _ in ranked]


def _cloud_product(raw, terms):
    """Resolve the requested technology in the public product directory."""
    from bs4 import BeautifulSoup

    families = {"rdma": "高性能网络", "roce": "高性能网络", "hpc": "高性能计算",
                "kubernetes": "容器服务", "k8s": "容器服务", "vpc": "私有网络"}
    labels = [*terms, *(families[t] for t in terms if t in families)]
    roots = BeautifulSoup(raw, "html.parser").select('a[href^="/document/product/"]')
    for term in labels:
        for row in roots:
            name = row.get_text(" ", strip=True)
            if term in name.casefold() and re.fullmatch(r"/document/product/[0-9]+", row["href"]):
                return row["href"], name[:90]
    return None


def _cloud_chapters(raw, root, name, terms):
    """Decode the published table of contents as inert JSON, never execute script."""
    from bs4 import BeautifulSoup

    prefix = "window.__staticRouterHydrationData = JSON.parse("
    soup = BeautifulSoup(raw, "html.parser")
    for node in soup.select("script"):
        text = node.get_text().strip()
        if not text.startswith(prefix):
            continue
        try:
            encoded, _ = json.JSONDecoder().raw_decode(text[len(prefix):])
            pending = json.loads(encoded)["loaderData"]["product"]["data"]["sidebar"]["catalogue"]["list"]
        except (KeyError, TypeError, ValueError, RecursionError):
            continue
        if not isinstance(pending, list):
            continue
        links = []
        while pending:
            item = pending.pop()
            if not isinstance(item, dict):
                continue
            if item.get("type") == "directory" and isinstance(item.get("children"), list):
                pending.extend(item["children"])
                continue
            title, path = item.get("title"), item.get("link")
            if (item.get("type") != "page" or not isinstance(title, str) or not isinstance(path, str)
                    or not re.fullmatch(re.escape(root) + r"/[0-9]+", path)):
                continue
            # Mere membership in the product catalogue cannot establish
            # relevance. Prioritize exact terms and technical documentation.
            if any(term in title.casefold() for term in terms):
                rank = 0
            elif re.search("诊断|排障|架构|监控|性能测试|实践|配置说明|安装|部署", title):
                rank = 1
            elif re.search("产品概述|工作原理|应用场景|产品优势|技术限制|健康检查", title):
                rank = 2
            else:
                continue
            links.append((rank, path, name + " " + title[:120]))
        return [(path, title) for _, path, title in sorted(links)[:8]]
    return []


async def search_publisher(client, query, facet, wave, timeout):
    """Search a named team's own public article list. The list is discovery only."""
    from app.wide_web_crawler import _make_lead, _pinned_get_bounded

    route = publisher_query(query)
    if not route:
        return []
    (host, path), terms = route
    endpoint = "https://" + host + path
    kind = "publisher"
    if path.endswith(".xml"):
        status, _, _, raw, _ = await _pinned_get_bounded(
            client, endpoint, max_bytes=4_000_000, timeout=timeout,
        )
        if status != 200:
            raise RuntimeError(f"http_{status}")
        entries = await asyncio.to_thread(_sitemap_entries, raw, terms)
    elif path == "/document":
        from app.wide_web_crawler import _charge_extra_request

        deadline = time.monotonic() + timeout
        status, _, _, raw, _ = await _pinned_get_bounded(client, endpoint, max_bytes=1_500_000, timeout=timeout)
        if status != 200:
            raise RuntimeError(f"http_{status}")
        product = await asyncio.to_thread(_cloud_product, raw, terms)
        if not product:
            return []
        root, name = product
        endpoint = "https://" + host + root
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        await _charge_extra_request()
        status, _, _, raw, _ = await _pinned_get_bounded(client, endpoint, max_bytes=1_500_000, timeout=remaining)
        if status != 200:
            raise RuntimeError(f"http_{status}")
        entries = [("https://" + host + route, title) for route, title in
                   await asyncio.to_thread(_cloud_chapters, raw, root, name, terms)]
        kind = "documentation"
    else:
        rows = await _index(client, endpoint, {"search": " ".join(terms), "per_page": 30}, timeout, None)
        entries = [(row.get("url"), row.get("title")) for row in rows]
    out = []
    for value, title in entries:
        url = _public_link(value)
        if not url or urlsplit(url).hostname != host:
            continue
        lead = _make_lead(raw_url=url, title=title or "", snippet="", engine="publisher", query=query,
                          wave=wave, facet=facet, metadata={"source_kind": kind, "index_url": endpoint})
        if lead:
            out.append(lead)
        if len(out) >= 30:
            break
    return out


def _standard_title(title):
    """Match expanded titles and drafts only when the written initials agree."""
    words = title.split()
    key = []
    for word in words:
        match = re.fullmatch(r"\(([A-Z]{2,10})\)", word)
        if match and len(key) >= len(match[1]):
            initials = "".join(w[0] for w in key[-len(match[1]):])
            if initials.upper() == match[1]:
                key[-len(match[1]):] = [match[1]]
                continue
        key.append(word)
    return " ".join(key).casefold()


async def search_ietf(client, query, facet, wave, timeout):
    """Use IETF identifiers to retrieve the actual RFC or versioned Internet-Draft."""
    from app.wide_web_crawler import _make_lead

    rows = await _index(client, "https://datatracker.ietf.org/api/v1/doc/document/", {
        "title__icontains": query, "type__in": "draft,rfc", "format": "json", "limit": 60,
    }, timeout, "objects")
    results = []
    used = set()
    for row in sorted(rows, key=lambda v: not str(v.get("name")).startswith("rfc")):
        name = str(row.get("name") or "")
        title = str(row.get("title") or "").strip()
        rev = str(row.get("rev") or "")
        title_key = _standard_title(title)
        if not title or title_key in used or not re.search(
                r"(?<!\w)" + re.escape(query) + r"(?!\w)", title, re.I):
            continue
        if re.fullmatch(r"rfc\d+", name):
            kind = "rfc"
        elif re.fullmatch(r"draft-[a-z0-9-]{2,120}", name) and re.fullmatch(r"\d{2,3}", rev):
            kind = "internet_draft"
            name += "-" + rev
        else:
            continue
        lead = _make_lead(raw_url="https://datatracker.ietf.org/doc/html/" + name, title=title,
                          snippet=row.get("abstract") or "", engine="ietf", query=query, wave=wave,
                          facet=facet, metadata={"source_kind": kind})
        if lead:
            results.append(lead)
            used.add(title_key)
        if len(results) >= 15:
            break
    return results


async def search_opencompute(client, query, facet, wave, timeout):
    """Use contributions and original documents, excluding organization directories."""
    from app.wide_web_crawler import _make_lead

    host = "www.opencompute.org"
    rows = await _index(client, "https://" + host + "/wp-json/wp/v2/search",
                        {"search": query, "per_page": 50}, timeout, None)
    out = []
    for row in rows:
        url = _public_link(row.get("url"))
        if not url or urlsplit(url).hostname != host:
            continue
        path = urlsplit(url).path
        if not path.startswith(("/contributions/ref/", "/documents/")):
            continue
        title = row.get("title") or ""
        lead = _make_lead(raw_url=url, title=title, snippet="", engine="opencompute",
                          query=query, facet=facet, wave=wave, metadata={"source_kind": "contribution"})
        if lead:
            out.append(lead)
    return out


# Industry reporting is useful for tracking down deployments. Preserve
# attribution as reporting and never substitute the search excerpt for a body.
_REPORTING_SITES = {
    "networkworld": "www.networkworld.com",
    "servethehome": "www.servethehome.com",
    "eenews": "www.eenewseurope.com",
    "semiengineering": "semiengineering.com",
}


def _press_search(engine, host):
    async def search(client, query, facet, wave, timeout):
        from app.wide_web_crawler import _make_lead

        match = re.search(r" ((?:19|20)\d\d)-((?:19|20)\d\d)$", query)
        params = {"search": query, "per_page": 25, "_fields": "title,link,excerpt,date"}
        if match and match[1] <= match[2]:
            params.update(search=query[:match.start()], after=match[1] + "-01-01T00:00:00Z",
                          before=str(int(match[2]) + 1) + "-01-01T00:00:00Z")
        rows = await _index(client, "https://" + host + "/wp-json/wp/v2/posts", params, timeout, None)
        out = []
        for row in rows:
            url = _public_link(row.get("link"))
            if not url or urlsplit(url).hostname != host:
                continue
            date = str(row.get("date") or "")
            if "after" in params and not (params["after"][:10] <= date[:10] < params["before"][:10]):
                continue
            title, excerpt = row.get("title"), row.get("excerpt")
            if not isinstance(title, dict) or not title.get("rendered"):
                continue
            snippet = excerpt.get("rendered", "") if isinstance(excerpt, dict) else ""
            # WordPress substring search can match RoCE inside "process".
            # Retain articles whose title/excerpt independently identifies
            # networking, even when the queried phrase occurs only in the body.
            summary = f'{title["rendered"]} {snippet or ""}'
            if not (re.search(r"\b" + re.escape(params["search"]) + r"\b", summary, re.I)
                    or re.search(r"\b(?:networks?|networking|ethernet|fabric|switch(?:es|ing)?|"
                                 r"interconnects?|infiniband|rdma|roce|nic|congestion|telemetry)\b", summary, re.I)):
                continue
            lead = _make_lead(
                raw_url=url, title=title["rendered"], snippet=snippet,
                engine=engine, query=query, wave=wave, facet=facet, published_at=date,
                metadata={"source_kind": "industry_reporting"},
            )
            if lead:
                out.append(lead)
        return out

    return search


PRESS_ENGINES = {engine: _press_search(engine, host) for engine, host in _REPORTING_SITES.items()}


def _program_links(raw, endpoint, year, engine, terms):
    """Read individual session records. A program or abstract is never evidence."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw, "html.parser")
    venue = urlsplit(endpoint)
    if engine == "nsdi":
        records = soup.select("article.node-paper h2 a[href]")
    else:
        records = soup.select("td")
    for node in records:
        if engine == "nsdi":
            link = node
            title = node.get_text(" ", strip=True)
            summary = node.find_parent("article").get_text(" ", strip=True)
            prefix = f"/conference/nsdi{year % 100:02d}/presentation/"
            kind = "conference_paper"
        else:
            link = node.select_one('a[href^="papers/"][href$=".pdf"]')
            if link is None:
                link = node.select_one('a[href^="slides/"][href$=".pdf"]')
            if link is None:
                continue
            summary = node.get_text(" ", strip=True)
            title = summary.split("[", 1)[0].strip()
            folder = link["href"].split("/", 1)[0]
            prefix = f"/events/apnet{year}/{folder}/"
            kind = "conference_paper" if folder == "papers" else "conference_slides"
        if not terms.intersection(re.findall(r"[a-z0-9]+", title.lower())):
            continue
        url = _public_link(urljoin(endpoint, link["href"]))
        if not url:
            continue
        target = urlsplit(url)
        if (target.netloc != venue.netloc or not target.path.startswith(prefix)
                or target.query or target.fragment):
            continue
        yield url, title, summary[:700], kind


def _program_search(engine):
    async def search(client, query, facet, wave, timeout):
        from app.wide_web_crawler import (
            _BudgetExhausted, _charge_extra_request, _make_lead, _pinned_get_bounded, _provider_budget,
        )

        period = re.search(r" (20\d{2})-(20\d{2})$", query)
        if not period or facet != "network_programs":
            return []
        terms = set(re.findall(r"[a-z0-9]+", query[:period.start()].lower())) - {"control", "data"}
        start, end = int(period[1]), min(int(period[2]), datetime.now(timezone.utc).year)
        deadline = time.monotonic() + timeout
        rows = []
        # Only two recent programs per venue. Each additional GET needs its
        # own dispatch receipt, even if the earlier program had no results.
        for year in range(end, max(start - 1, end - 2), -1):
            endpoint = (f"https://www.usenix.org/conference/nsdi{year % 100:02d}/technical-sessions"
                        if engine == "nsdi" else f"https://conferences.sigcomm.org/events/apnet{year}/apnetprogram.php")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                if year != end:
                    await _charge_extra_request()
                async with asyncio.timeout(remaining):
                    status, _, _, raw, _ = await _pinned_get_bounded(
                        client, endpoint, max_bytes=1_000_000, pdf_max_bytes=1_000_000, timeout=remaining)
                    if status != 200:
                        raise RuntimeError(f"http_{status}")
                    links = await asyncio.to_thread(
                        list, _program_links(raw, endpoint, year, engine, terms))
            except _BudgetExhausted:
                break
            except (TimeoutError, httpx.HTTPError, ValueError, RuntimeError) as exc:
                reason = str(exc) if str(exc).startswith("http_") else type(exc).__name__
                if (budget := _provider_budget.get()) is not None:
                    budget.provider_errors[f"{engine}:{reason}"] += 1
                    if reason == "http_429":
                        budget.throttled.add(engine)
                if reason == "http_429":
                    break
                continue
            for url, title, summary, kind in links:
                lead = _make_lead(raw_url=url, title=title, snippet=summary, engine=engine,
                                  query=query, wave=wave, facet=facet, published_at=str(year),
                                  metadata={"source_kind": kind, "index_url": endpoint})
                if lead:
                    rows.append(lead)
        return rows
    return search


PROGRAM_ENGINES = {name: _program_search(name) for name in ("nsdi", "apnet")}


def _repository_copy(instances):
    """Prefer a direct original from an open institutional repository, once per work."""
    if not isinstance(instances, list):
        return None
    best = None
    best_rank = -1
    for entry in instances[:30]:
        if not isinstance(entry, dict) or not isinstance(entry.get("urls"), list):
            continue
        right = entry.get("accessRight")
        if not isinstance(right, dict) or right.get("label") != "OPEN":
            continue
        for value in entry["urls"][:12]:
            url = _public_link(value)
            if not url:
                continue
            parts = urlsplit(url)
            site = source_site(parts.hostname)
            # These are catalog records, or covered already by direct adapters.
            if site in {"doi.org", "dblp.org", "lens.org", "doaj.org", "arxiv.org", "openaire.eu"}:
                continue
            path = parts.path.lower()
            direct = path.endswith(".pdf") or "/pdf/" in path or "/bitstream/" in path
            rank = 2 * int(direct) + int(site not in {"acm.org", "ieee.org", "handle.net"})
            if rank > best_rank:
                best_rank, best = rank, url
    return best


async def _openaire_page(client, endpoint, params, timeout):
    compact = {**params, "select": params["select"].removesuffix(",descriptions")}
    return await _index_page(client, endpoint, params, timeout, "results", compact_params=compact)


async def search_openaire(client, query, facet, wave, timeout):
    """Prefer repositories over repeated preprint, aggregator and DOI links."""
    from app.wide_web_crawler import (
        _BudgetExhausted, _charge_extra_request, _make_lead, _provider_budget,
    )

    endpoint = "https://api.openaire.eu/graph/v4/research-products"
    params = {
        "search": query, "filter": "type:publication", "page_size": 100,
        "select": "mainTitle,publicationDate,instances.urls,instances.accessRight,descriptions",
    }
    period = re.search(r" ((?:19|20)\d\d)-((?:19|20)\d\d)$", query)
    if period and period[1] <= period[2]:
        params["search"] = query[:period.start()]
        params["filter"] += f",fromPublicationYear:{period[1]},toPublicationYear:{period[2]}"
    if wave >= 3:
        # Search deeper in *open* results. V4's filter uses the human label,
        # but each individual copy still needs its own OPEN access right.
        params["filter"] += ",accessRight:Open Access"
    deadline = time.monotonic() + timeout
    rows, header = await _openaire_page(client, endpoint, params, timeout)
    # Follow a full page only while the index reports more results. Failure
    # part way through must not discard the copies we have already found.
    found = header.get("numFound")
    budget = _provider_budget.get()
    for page in range(2, min(wave, 3) + 1):
        remaining = deadline - time.monotonic()
        if (len(rows) != (page - 1) * params["page_size"] or not isinstance(found, int)
                or found <= len(rows) or remaining < 0.5
                or (budget and (budget.exhausted or "openaire" in budget.throttled))):
            break
        try:
            async with asyncio.timeout(remaining):
                await _charge_extra_request()
                extra, _ = await _openaire_page(client, endpoint, {**params, "page": page}, remaining)
                rows.extend(extra)
        except _BudgetExhausted:
            break
        except (EgressSecurityError, TimeoutError, httpx.HTTPError, ValueError, RuntimeError) as exc:
            if budget:
                reason = str(exc) if str(exc).startswith("http_") else type(exc).__name__
                budget.provider_errors[f"openaire:{reason}"] += 1
                if reason == "http_429":
                    budget.throttled.add("openaire")
            break
    out = []
    for row in rows:
        url = _repository_copy(row.get("instances"))
        if not url or not row.get("mainTitle"):
            continue
        details = row.get("descriptions")
        snippet = details[0] if isinstance(details, list) and details else ""
        lead = _make_lead(
            raw_url=url, title=row["mainTitle"], snippet=snippet, engine="openaire",
            query=query, wave=wave, facet=facet, published_at=str(row.get("publicationDate") or ""),
            metadata={"source_kind": "repository"},
        )
        if lead:
            out.append(lead)
    return out
