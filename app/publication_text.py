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


def extract_publication_pdf(data: bytes, query: str, max_chars: int = 12000) -> tuple[str, bool, int]:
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
                text = doc[index].get_text("text") or ""
            except (RuntimeError, ValueError):
                truncated = True
                continue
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
