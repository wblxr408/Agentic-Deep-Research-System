"""Credential-free web discovery through the existing pinned, metered reader."""
from __future__ import annotations

import json
import re
from datetime import date
from urllib.parse import urlencode

from app.channels.models import ChannelError
from app.query_targets import (
    _FORBIDDEN_IN_UNI_NAME as _GENERIC,
    _REQUEST_PREFIX as _REQUEST,
    mask_affiliations,
)

_PUBLICATION = re.compile(r"\b(?:papers?|publications?|preprints?|doi|arxiv|journal articles?|benchmarks?|surveys?|literature|citations?)\b", re.I)
_ACADEMIC_ZH = re.compile(r"论文|文献|综述|学术|预印本|顶会|期刊|研究进展|算法|模型架构|基准评测|实验对比|推理优化|大模型|多智能体|强化学习|检索增强")
_ACADEMIC_EN = re.compile(r"\b(?:llm|rag|transformer|diffusion|quantization|benchmark|ablation|sota|clinical trial|meta-analysis|neural network|fine-tuning|multi-agent|reasoning)\b", re.I)
_JATS_TAG_RE = re.compile(r"<[^>]+>")


def is_academic_query(query: str) -> bool:
    text = str(query or "")
    return bool(_PUBLICATION.search(text) or _ACADEMIC_ZH.search(text) or _ACADEMIC_EN.search(text))
_YEAR_WINDOW = re.compile(r"(?<!\S)((?:18|19|20)\d{2})\s*[-–—]\s*((?:18|19|20)\d{2})(?!\S)")
_AFFILIATION = re.compile(r"^(?:[a-z][a-z&'.-]*\s+){1,5}?(?:university|college)\b", re.I)
_ZH_UNIVERSITY = re.compile(r"^[\u3400-\u9fff]{2,14}?(?:大学|学院)")
_GENERIC_ENGLISH = re.compile(
    r"^(?:A|An|Any|All|Best|Compare|Global|How|Local|Most|Private|Public|Research|Some|The|Top|What|Which|Why)\b",
    re.I)
_NEWS_OVERVIEW = re.compile(
    r"(?:的|在)?(?P<topic>[\u3400-\u9fffA-Za-z ]{2,48}?)(?:研究)?的?"
    r"(?:演进脉络|发展脉络|发展历程|技术演进|研究进展|研究现状)"
    r"(?P<facets>(?:[、，和与及](?:核心|主要|代表性|重点)?(?:团队|课题组|开源(?:项目|成果)?|论文))+)"
    r"(?P<papers> 论文 publications research papers)?")


def chinese_query(query):
    return bool(re.search(r"[\u3400-\u9fff]", query))


def university_query_target(query):
    """Require a single leading school, excluding requester affiliations and comparisons."""
    text = _REQUEST.sub("", mask_affiliations(query).lstrip(" ，,。；;"), count=1).lstrip('"“')
    match = _ZH_UNIVERSITY.match(text)
    if match:
        if _GENERIC.search(match.group()):
            return ""
    else:
        match = _AFFILIATION.match(text)
        if not match or _GENERIC_ENGLISH.match(text):
            return ""
        # Lowercase topic phrases such as "modern university research" are
        # insufficient to require an affiliation on every web search result.
        if not all(word[0].isupper() for word in match.group().split()[:-1]):
            return ""
    rest = text[match.end():]
    if re.search(r"大学|\b(?:university|college)\b|[和与及、，]\s*[\u3400-\u9fff]{2,14}学院", rest, re.I):
        return ""
    if re.match(r"\s+of\b", rest, re.I):
        return ""
    return match.group()


def _news_focus(school, query):
    if not school or not chinese_query(school) or not query.startswith(school):
        return None
    # Leave explicit ranges, sites, operators, exclusions and unparsed text intact.
    match = _NEWS_OVERVIEW.fullmatch(query[len(school):])
    if not match or re.search(r"仅|只|限定|排除|不含|不要|除外|必须", query):
        return None
    # Relative dates belong to the study's time scope, not headline keywords.
    topic = re.sub(r"^(?:近年来?|近期)", "", match["topic"].strip()).strip()
    facets = list(dict.fromkeys(re.findall(r"团队|课题组|开源|论文", match["facets"])))
    return (topic, facets, bool(match["papers"])) if topic else None


def public_news_query(query):
    """Condense only a recognized narrative list for the news discovery fallback."""
    school = university_query_target(query)
    scope = _news_focus(school, query)
    if not scope:
        return query
    topic, facets, papers = scope
    focus = facets[0] if len(facets) == 1 else "(" + " OR ".join(facets) + ")"
    return f'"{school}" {topic} {focus}' + (" 论文" if papers else "")


def university_result_matches(target, text, news_query=""):
    if not chinese_query(target):
        name = r"\s+".join(re.escape(word) for word in target.split())
        return bool(re.search(r"\b" + name + r"\b", text, re.I))
    if target not in text:
        return False
    scope = _news_focus(target, news_query) if news_query else None
    if not scope:
        return True
    # A school and a broad topic can also match an unrelated admissions story.
    _, facets, papers = scope
    return any(term in text for term in facets) or (papers and "论文" in text)


def web_search_backends(query, selected, *, explicit):
    from app.model_scope import host_credentials_allowed

    if not explicit and selected != ["exa-mcp"] and chinese_query(query) and "site:" not in query.casefold():
        from app.channels.openalex import supports_institution_publications
        if supports_institution_publications(query):
            # Two metered requests (institution and works) plus one web fallback.
            return ["openalex", "bing-rss"]

    # Preserve explicit provider restrictions, including a sole Exa selection:
    # the command guard will report its missing permission without making a call.
    if host_credentials_allowed() or selected == ["exa-mcp"]:
        return selected
    anonymous = [name for name in selected if name != "exa-mcp"]
    if explicit or "site:" in query.casefold():
        return anonymous
    academic = is_academic_query(query)
    if chinese_query(query):
        if academic:
            return ["openalex", "crossref", "bing-rss", "duckduckgo"]
        return ["bing-rss", "google-news-rss", "duckduckgo"]
    if academic:
        return ["openalex", "crossref", *anonymous]
    return [*anonymous, "google-news-rss"]


def _publication_date(work, first=None, last=None):
    """Extract real publication date from Crossref date fields, respecting optional year bounds."""
    for field in ("published", "published-print", "published-online", "issued"):
        published = work.get(field)
        entries = published.get("date-parts") if isinstance(published, dict) else None
        if not isinstance(entries, list) or len(entries) != 1:
            continue
        parts = entries[0]
        if not isinstance(parts, list) or not 1 <= len(parts) <= 3 or not all(type(x) is int for x in parts):
            continue
        if first is not None and last is not None and not first <= parts[0] <= last:
            return ""
        try:
            value = date(*(parts + [1, 1])[:3])
        except (ValueError, OverflowError):
            continue
        return value.isoformat()[:(4, 7, 10)[len(parts) - 1]]
    return ""


def _clean_abstract(raw: str | None, limit: int = 1200) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    cleaned = " ".join(_JATS_TAG_RE.sub(" ", raw).split())
    return cleaned[:limit]


def crossref_leads(query, limit, get):
    """Crossref /works bibliographic metadata + abstracts, citations and OA PDF links."""
    topic = _PUBLICATION.sub(" ", query).strip()
    affiliation = university_query_target(topic) if _AFFILIATION.match(topic) else ""
    params = {
        "rows": min(20, max(10, limit)),
        "select": "URL,title,author,container-title,published,issued,abstract,is-referenced-by-count,link",
    }
    if affiliation:
        params["query.affiliation"] = affiliation
        topic = topic[len(affiliation):].strip()
    windows = _YEAR_WINDOW.findall(topic)
    first = last = None
    if windows:
        first, last = map(int, windows[0])
        if len(windows) != 1 or first > last:
            raise ChannelError("empty_content")
        params["filter"] = f"from-pub-date:{first}-01-01,until-pub-date:{last}-12-31"
        params["rows"] = 20
        topic = " ".join(_YEAR_WINDOW.sub(" ", topic).split())
    if topic:
        params["query.bibliographic"] = topic
    elif not affiliation:
        raise ChannelError("empty_content")
    raw = get("https://api.crossref.org/works?" + urlencode(params))
    try:
        records = json.loads(raw)["message"]["items"]
        if not isinstance(records, list):
            raise TypeError
    except (ValueError, TypeError, KeyError):
        raise ChannelError("invalid_output") from None

    leads = []
    for work in records[:params["rows"]]:
        if not isinstance(work, dict):
            continue
        published = _publication_date(work, first, last)
        if windows and not published:
            continue
        url = work.get("URL")
        if not isinstance(url, str) or not url.startswith("https://doi.org/10."):
            continue
        title = next((t for t in work.get("title") or [] if isinstance(t, str) and t.strip()), "")
        if not title:
            continue
        authors = []
        names = []
        for author in work.get("author") or []:
            if not isinstance(author, dict):
                continue
            full = " ".join(p for p in (author.get("given"), author.get("family")) if isinstance(p, str) and p.strip())
            if full:
                authors.append(full)
            for place in author.get("affiliation") or []:
                if isinstance(place, dict) and isinstance(place.get("name"), str):
                    names.append(place["name"])
        if affiliation:
            names = [name for name in names if university_result_matches(affiliation, name)]
            if not names:
                continue
        journal = next((t for t in work.get("container-title") or [] if isinstance(t, str)), "")
        abstract = _clean_abstract(work.get("abstract"))
        cited_by = work.get("is-referenced-by-count") if isinstance(work.get("is-referenced-by-count"), int) else None
        oa_pdf = next(
            (lk.get("URL") for lk in work.get("link") or []
             if isinstance(lk, dict) and lk.get("content-type") == "application/pdf" and isinstance(lk.get("URL"), str)),
            None,
        )
        year_int = int(published[:4]) if published and published[:4].isdigit() else None
        header = " · ".join(
            part for part in (
                title,
                ", ".join(authors[:8]),
                journal,
                published,
                f"Cited by: {cited_by}" if cited_by is not None else "",
                *list(dict.fromkeys(names))[:3],
            ) if part
        )
        content = f"{header}\nAbstract: {abstract}" if abstract else header
        leads.append({
            "title": title,
            "url": url,
            "content": content,
            "metadata": {
                "source_channel": "crossref",
                "authors": authors[:12],
                "year": year_int,
                "venue": journal or None,
                "doi": url,
                "cited_by_count": cited_by,
                "oa_pdf_url": oa_pdf,
                "coverage_kind": "abstract_and_metadata" if abstract else "metadata_only",
            },
        })
    return leads
