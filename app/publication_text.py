"""Local paper discovery and page-preserving selection. No network or model calls."""
from __future__ import annotations

import re
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup, SoupStrainer

from app.evidence_selection import _terms

_MAX_PDF_BYTES = 32 * 1024 * 1024
_MAX_PAGES = 25
_MAX_CHARS_PER_PAGE = 48_000
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_NON_PAPER = re.compile(
    r"(?<![a-z])(?:slides?|slidesets?|posters?|presentations?|talks?|videos?|supp(?:lement(?:al|ary)?)?"
    r"|appendi(?:x|ces)|brochure|agenda|program|bios?)(?![a-z])|海报|幻灯片|演示稿|补充材料", re.I,
)
_PAPER = re.compile(r"\b(?:paper|article|full[\s_-]*text|manuscript|preprint)\b|论文|全文", re.I)
_RESULTS = re.compile(
    r"\b(?:evaluat(?:ion|ed)|measurements?|experiments?|results?|benchmarks?|ablation|testbed)\b"
    r"|实验|评估|测试|结果", re.I,
)
_CONCLUSION = re.compile(r"\b(?:conclusions?|limitations?|discussion|we conclude)\b|结论|局限|讨论", re.I)
_REFERENCES = re.compile(r"(?im)^[ \t]*(?:\d+\.?\s*)?(?:references|bibliography|参考文献)[ \t]*$")


def _candidate_url(base: str, href: str) -> str | None:
    if (not href or href.startswith("#") or len(href) > 4096 or "\\" in href
            or _CONTROLS.search(href) or any(c in href for c in "\r\n\t")):
        return None
    try:
        url = urldefrag(urljoin(base, href)).url
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.port == 0 or url == urldefrag(base).url):
            return None
        if _NON_PAPER.search(unquote(parts.path + " " + parts.query)):
            return None
    except ValueError:
        return None
    return url


_ABSTRACT_HEADING = re.compile(
    r"<h[1-6]\b[^>]*>\s*(?:<[^>]{1,120}>\s*){0,3}(?:abstract|摘要)\s*[:：]?\s*<", re.I,
)
_BODY_SECTION = re.compile(
    r'<(?:section|article|div)\b[^>]*(?:full[-_ ]?text|(?:id|class)=["\'][^"\']*(?:article[-_ ]?body|introduction))'
    r'|<h[1-6]\b[^>]*>\s*(?:<[^>]{1,120}>\s*){0,3}(?:[1-9][.\s]+)?'
    r'(?:introduction|materials and methods|methods|引言|正文|方法)\b', re.I,
)


_ACCOUNT_MENU = re.compile(
    r"^(?:change (?:username/)?password|payment options|order history|view purchased documents|"
    r"purchase details|profile information|manage subscription|account settings|billing information|"
    r"更改密码|修改密码|支付方式|已购文献|订单记录|个人信息|账户设置)$", re.I)
_LEGAL_FOOTER = re.compile(
    r"(?:\ball rights reserved\b|\bterms (?:of use|and conditions)\b|\bprivacy (?:policy|notice)\b|"
    r"\bcopyright\b|[©®]|版权所有|隐私政策|使用条款)", re.I)


_CONTENTS_HEADING = re.compile(r"(?im)^[ \t]*(?:table of contents|目[ \t]*录)[ \t]*[:：]?[ \t]*$")
_CONTENTS_LEADERS = re.compile(r"(?:\.[ \t]?){6,}|…{4,}")


def contents_end(text: str) -> int:
    """Locate a dense front-matter index without treating an ordinary heading as one."""
    heading = _CONTENTS_HEADING.search(text, 0, 10000)
    if not heading:
        return 0
    end = heading.end()
    rows = 0
    for run in _CONTENTS_LEADERS.finditer(text, end):
        if run.start() - end > 600:
            break
        if run.start() < end:
            continue
        boundary = text.find("\n", run.end())
        end = len(text) if boundary < 0 else boundary + 1
        rows += 1
    if rows < 8:
        return 0
    # Some formats put the last page number and page footer on their
    # own lines. Start at a genuine chapter if it follows the leaders.
    start = re.search(r"(?im)^[ \t]*(?:1?\.?[ \t]*)?(?:introduction|overview|引言|概述)[ \t]*$",
                      text[end:end + 600])
    return end + start.start() if start else end


def publication_navigation_only(text: str, title: str | None) -> bool:
    """A matching title and a long account menu are not publication content."""
    if not _LEGAL_FOOTER.search(text):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len({line.casefold() for line in lines if _ACCOUNT_MENU.fullmatch(line)}) < 2:
        return False
    heading = (title or "").strip().casefold()
    # Exclude isolated menu labels and legal notices before applying the
    # same minimum as a normal page. Keep articles from the same publisher.
    body = [line for line in lines if len(line) >= 32 and not _LEGAL_FOOTER.search(line)
            and not _ACCOUNT_MENU.fullmatch(line) and line.casefold() != heading
            and not (heading and line.casefold().startswith(heading + " |"))]
    return len("\n".join(body)) < 300


def abstract_landing_page(html: str) -> bool:
    """A publication linked by a general web index can still be a catalog page."""
    return bool(_ABSTRACT_HEADING.search(html) and not _BODY_SECTION.search(html))


def publication_pdf_url(html: str, page_url: str) -> str | None:
    """Return a candidate actually linked by this page. The caller enforces network policy."""
    soup = BeautifulSoup(html[:524288], "html.parser", parse_only=SoupStrainer(["meta", "a"]))
    for tag in soup.find_all("meta", limit=128):
        if str(tag.get("name") or tag.get("property")).casefold() != "citation_pdf_url":
            continue
        url = _candidate_url(page_url, str(tag.get("content") or "").strip())
        if url:
            return url

    best_url, best_score = None, 0
    for anchor in soup.find_all("a", href=True, limit=256):
        url = _candidate_url(page_url, str(anchor["href"]).strip())
        if not url:
            continue
        icon = anchor.find("img", alt=True)
        label = " ".join([anchor.get_text(" ", strip=True)[:256], str(anchor.get("title") or ""),
                          str(anchor.get("aria-label") or ""), str(icon["alt"]) if icon else ""])
        if _NON_PAPER.search(label):
            continue
        path = unquote(urlsplit(url).path)
        pdf_link = (path.lower().endswith(".pdf") or "/pdf/" in path.lower()
                    or anchor.get("type") == "application/pdf")
        pdf_label = bool(re.search(r"\bPDF\b", label, re.I))
        if not (pdf_link or pdf_label):
            continue
        score = int(pdf_link) + 2 * int(pdf_label) + 4 * int(bool(_PAPER.search(label)))
        if score > best_score:
            best_url, best_score = url, score
    return best_url


def _selected_passages(pages: dict[int, str], query: str, limit: int) -> str:
    """Rank literal passages, pin the opening and render in original reading order."""
    terms = _terms(query)[:64]
    size = max(96, min(1100, limit // 4))
    ranked = []
    for number, text in pages.items():
        references = _REFERENCES.search(text)
        start = 0
        while start < len(text):
            # A bibliography often starts beneath the last paragraph of conclusions.
            section_end = references.start() if references and start < references.start() else len(text)
            end = min(start + size, section_end)
            if end < section_end:
                # Prefer line or sentence ends. Never join the two sides of a gap.
                floor = start + size // 2
                cut = max(text.rfind("\n", floor, end), text.rfind(". ", floor, end))
                if cut >= floor:
                    end = cut + 1
            body = text[start:end].strip()
            if body:
                folded = body.casefold()
                hits = sum(t in folded for t in terms)
                score = 3 * min(8, hits) + 5 * bool(_RESULTS.search(body)) + 6 * bool(_CONCLUSION.search(body))
                if references and references.start() <= start:
                    score -= 40
                if not ranked:
                    score = 100
                ranked.append((-score, number, start, body))
            start = end

    chosen = []
    for _, number, start, body in sorted(ranked):
        marker = f"[Page {number}]\n"
        space = limit - len(marker) - (2 if chosen else 0)
        if space < 1:
            break
        if len(body) > space and chosen:
            continue
        passage = marker + body[:space]
        limit -= len(passage) + (2 if chosen else 0)
        chosen.append((number, start, passage))
    return "\n\n".join(passage for _, _, passage in sorted(chosen))


def publication_heading(text: str) -> str | None:
    """Recover a missing catalog title only from the opening page of the document."""
    if not text.startswith("[Page 1]"):
        return None
    first = text[:2000].removeprefix("[Page 1]").split("\n[Page ", 1)[0]
    lines = [line.strip() for line in first.splitlines()
             if sum(ch.isalpha() for ch in line) >= 2]
    while lines and re.match(r"^(?:copyright\b|©\s*(?:19|20)\d\d)", lines[0], re.I):
        lines.pop(0)
    if lines and lines[0].lower().startswith("this paper is included in the proceedings"):
        # Conference covers can put the venue and sponsor above the title.
        stop = next((i for i, s in enumerate(lines) if "is sponsored by " in s.lower()), None)
        if stop is None:
            return None
        lines = lines[stop + 1:]
    if not lines or re.match(r"^(?:https?://|abstract\b|摘要|copyright\b)", lines[0], re.I):
        return None
    title = lines[0]
    if len(lines) > 1 and (re.fullmatch(r"(?:[\w-]+ ){0,3}(?:specification|technical report|user guide)",
                                         lines[1], re.I)
                          or re.search(r"(?:\b(?:of|with|for|and|the)|[:–—])$", title, re.I)):
        title += " " + lines[1]
    return " ".join(title.split())[:180]


def extract_publication_pdf(
    data: bytes, query: str, max_chars: int = 12000, outgoing: list[str] | None = None,
) -> tuple[str, bool, int]:
    """Return marked text, omission flag and count of non-empty pages extracted.

    Run on the crawler's single PDF worker. Page labels are provenance, outside
    the verbatim spans. Omitted or unreadable pages never count as a full read.
    """
    if len(data) > _MAX_PDF_BYTES:
        raise ValueError("pdf_too_large")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise ValueError("invalid_pdf_magic_bytes")
    import pymupdf

    pages = {}
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise RuntimeError("pdf_password_required")
        truncated = len(doc) > _MAX_PAGES
        for index in range(min(len(doc), _MAX_PAGES)):
            try:
                page = doc[index]
                text = page.get_text("text") or ""
            except (RuntimeError, ValueError):
                truncated = True
                continue
            if outgoing is not None and len(outgoing) < 48:
                # Extract URI annotations during the same pass. Do not open
                # attachments or execute PDF actions. Network policy is applied
                # by the caller, separately from literal text extraction.
                try:
                    for link in page.get_links()[:96]:
                        uri = link.get("uri")
                        if (link.get("kind") == pymupdf.LINK_URI and isinstance(uri, str)
                                and len(uri) <= 2048 and uri not in outgoing):
                            outgoing.append(uri)
                            if len(outgoing) >= 48:
                                break
                except (RuntimeError, ValueError, TypeError):
                    pass
            if len(text) > _MAX_CHARS_PER_PAGE:
                truncated = True
            body = _CONTROLS.sub(" ", text[:_MAX_CHARS_PER_PAGE]).strip()
            if body:
                pages[index + 1] = body
            else:
                truncated = True
    if not pages:
        raise RuntimeError("pdf_text_extraction_empty")
    full = "\n\n".join(f"[Page {n}]\n{body}" for n, body in pages.items())
    if len(full) <= max_chars:
        return full, truncated, len(pages)
    return _selected_passages(pages, query, max_chars), True, len(pages)
