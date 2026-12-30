"""Google-Deep-Research-scale streaming wide web crawl & fast-fetch engine (Wave-4).

Systems architecture:
  - Search producers select up to seven adapters per query, including
    relevant specialists. Fetch workers consume deduplicated leads as they arrive.
  - L1 LRU + L2 SQLite WAL persistent cache + async Singleflight (`app/crawl_cache.py`)
    for search queries (30m TTL), extracted URL bodies + ETag/Last-Modified (6h TTL),
    and 64-bit SimHash fingerprints.
  - Per-engine & per-host AIMD concurrency + Circuit Breaker + Tail-Latency Cutoff
    (`app/adaptive_concurrency.py`): sheds hung 10s engines after >=80% completion + 1.5s.
  - Real Streaming PDF Extraction (`fitz` / `pypdf` / `pdfplumber` in bounded thread pool,
    4 MB cap + `%PDF-` magic-byte verification) — stops skipping `.pdf` academic papers.
  - 64-bit Bilingual SimHash full-text near-duplicate dropping (Hamming distance <= 3) +
    1-hop outbound primary-source link snowballing (arXiv/ACL/OpenReview/GitHub/docs, <=20).
  - Uses pinned HTTP, redirect validation, XML guards, credential/egress policy,
    cooperative cancellation and untrusted external provenance.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import heapq
import html as html_lib
import io
import logging
import math
import os
import re
import time
from typing import Any, Literal
from urllib.parse import parse_qsl, quote, quote_plus, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
import zlib

from bs4 import BeautifulSoup
import httpx

from app.adaptive_concurrency import (
    AdaptiveConcurrencyRegistry,
    AIMDLimiter,
    gather_with_tail_budget,
    get_concurrency_registry,
)
from app.crawl_cache import CrawlCache, get_crawl_cache
from app.workflow_errors import check_kill_switch, refresh_kill_switches
from app.web_focus import content_matches, dated_query, requested_years, source_site
from app.engineering_search import ENGINE_MAP
from app.reference_search import (
    PRESS_ENGINES, PROGRAM_ENGINES, _public_link, publisher_query, search_doaj, search_hn_references,
    search_ietf, search_opencompute, search_openaire, search_publisher,
)
from app.security.egress import (
    EgressSecurityError,
    create_pinned_async_client,
    validate_egress_url,
)

logger = logging.getLogger(__name__)

MAX_FETCH_BYTES = 512 * 1024
MAX_PDF_FETCH_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 25
MAX_REDIRECTS = 3
MAX_BROWSER_FALLBACKS = 6
MAX_SNOWBALL_LINKS = 20
DEFAULT_PER_DOMAIN_CONCURRENCY = 2
DEFAULT_FETCH_TIMEOUT = 8.0
DEFAULT_TELEMETRY_INTERVAL_S = 0.30
DEFAULT_TELEMETRY_PAGE_STEP = 10
DEFAULT_MAX_PAGE_CHARS = 12_000
DEFAULT_SIMHASH_MAX_HAMMING = 3

_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="adrs-pdf-stream")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

class _BudgetExhausted(Exception):
    pass


@dataclass
class RequestBudget:
    """One event-loop-owned allowance for provider, page, redirect and browser calls."""

    max_total_requests: int | None = None
    deadline_monotonic: float | None = None
    used: int = 0
    provider_calls: int = 0
    query_terms: set[str] = field(default_factory=set)
    provider_errors: Counter[str] = field(default_factory=Counter)
    throttled: set[str] = field(default_factory=set)
    owner_id: str | None = None
    session_id: str | None = None
    resolver_window: AIMDLimiter | None = field(default=None, init=False, repr=False)
    _dns_outcomes: deque[str | None] = field(default_factory=lambda: deque(maxlen=12), init=False, repr=False)

    def network_slot(self):
        return self.resolver_window.acquire("resolver") if self.resolver_window else nullcontext()

    def record_dns(self, temporary_failure: str | None = None):
        """One origin cannot shrink the sweep. Never replay a failed request here."""
        window = self.resolver_window
        if window is None:
            return
        self._dns_outcomes.append(temporary_failure)
        if temporary_failure is None:
            # Only DNS availability matters here, not the provider's latency.
            window.record_success("resolver", 0)
        elif len(set(self._dns_outcomes) - {None}) >= 3:
            window.record_throttle("resolver")
            self._dns_outcomes.clear()

    async def admit(self, tool_name: str) -> None:
        await refresh_kill_switches()
        check_kill_switch(owner_id=self.owner_id, session_id=self.session_id, tool_name="wide_web_crawl")
        check_kill_switch(owner_id=self.owner_id, session_id=self.session_id, tool_name=tool_name)
        self.reserve()

    @property
    def exhausted(self) -> bool:
        return ((self.max_total_requests is not None and self.used >= self.max_total_requests)
                or (self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic))

    def reserve(self) -> None:
        if self.exhausted:
            raise _BudgetExhausted("request_budget_exhausted")
        self.used += 1


# Adapters keep their existing signatures. The first provider call is charged
# at dispatch (including custom adapters), subsequent requests at each hop.
_provider_budget: ContextVar[RequestBudget | None] = ContextVar("provider_budget", default=None)


async def _charge_extra_request() -> None:
    budget = _provider_budget.get()
    if budget is not None:
        await budget.admit("web_search")


_BINARY_SKIP_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tiff",
    ".mp4", ".webm", ".mov", ".avi", ".mkv", ".mp3", ".wav", ".ogg", ".flac",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".exe", ".dmg",
    ".msi", ".apk", ".deb", ".rpm", ".woff", ".woff2", ".ttf", ".eot", ".css",
    ".js", ".map",
})

_AUTHORITY_DOMAINS = frozenset({
    "arxiv.org", "nature.com", "science.org", "ieee.org", "acm.org",
    "dl.acm.org", "ieeexplore.ieee.org", "openreview.net", "aclanthology.org",
    "proceedings.mlr.press", "usenix.org", "springer.com", "sciencedirect.com",
    "ncbi.nlm.nih.gov", "pubmed.ncbi.nlm.nih.gov", "semanticscholar.org",
    "openalex.org", "scholar.google.com", "github.com", "huggingface.co",
    "pytorch.org", "tensorflow.org", "openai.com", "anthropic.com",
    "deepmind.google", "ai.meta.com", "research.google", "microsoft.com",
    "learn.microsoft.com", "docs.python.org", "developer.mozilla.org",
    "wikipedia.org", "en.wikipedia.org", "zh.wikipedia.org",
    "reuters.com", "bloomberg.com", "ft.com", "economist.com", "wsj.com",
    "mit.edu", "stanford.edu", "berkeley.edu", "cmu.edu", "tsinghua.edu.cn",
    "pku.edu.cn", "gov.cn", "nist.gov", "europa.eu",
})

_PRIMARY_SNOWBALL_DOMAINS = frozenset({
    "arxiv.org", "aclanthology.org", "openreview.net", "proceedings.mlr.press",
    "usenix.org", "github.com", "huggingface.co", "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov", "semanticscholar.org", "nature.com", "science.org",
    "dl.acm.org", "ieeexplore.ieee.org", "openai.com", "anthropic.com",
    "deepmind.google", "pytorch.org", "research.google",
})

_LOW_VALUE_DOMAINS = frozenset({
    "pinterest.com", "facebook.com", "instagram.com", "tiktok.com",
    "twitter.com", "x.com", "linkedin.com", "quora.com", "amazon.com",
    "ebay.com", "taobao.com", "jd.com",
})

_JS_SHELL_PATTERNS = (
    "enable javascript",
    "javascript is disabled",
    "please turn javascript on",
    "you need to enable javascript",
    "requires javascript",
    "请启用 javascript",
    "浏览器不支持 javascript",
)

_TOKEN_ASCII_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)
_TOKEN_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


LeadStatus = Literal["discovered", "queued", "fetching", "fetched", "failed", "skipped"]
ExtractorKind = Literal["http_fast", "browser_fallback", "pdf_stream", "cache_hit", "snippet"]


@dataclass
class DiscoveredWebLead:
    url: str
    canonical_url: str
    domain: str
    title: str
    snippet: str
    engine: str
    query: str
    wave: int
    score: float = 0.0
    status: LeadStatus = "discovered"
    facet: str = "general"
    published_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "canonical_url": self.canonical_url,
            "domain": self.domain,
            "title": self.title,
            "snippet": self.snippet,
            "engine": self.engine,
            "query": self.query,
            "wave": self.wave,
            "score": round(float(self.score), 4),
            "status": self.status,
            "facet": self.facet,
            "published_at": self.published_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, wave: int | None = None) -> DiscoveredWebLead | None:
        raw_url = str(data.get("url") or data.get("canonical_url") or "")
        canon = canonicalize_url(raw_url)
        if canon is None:
            return None
        canonical_url, domain = canon
        if _is_sensitive_url(raw_url) or _is_sensitive_url(canonical_url):
            return None
        return cls(
            url=_unwrap_redirect_url(raw_url),
            canonical_url=canonical_url,
            domain=domain,
            title=str(data.get("title") or domain)[:300],
            snippet=str(data.get("snippet") or "")[:800],
            engine=str(data.get("engine") or "cache"),
            query=str(data.get("query") or ""),
            wave=int(wave if wave is not None else data.get("wave", 1)),
            score=float(data.get("score") or 0.0),
            status="discovered",
            facet=str(data.get("facet") or "general"),
            published_at=data.get("published_at"),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class FetchedWebPage:
    lead: DiscoveredWebLead
    content: str
    content_chars: int
    status_code: int
    content_type: str
    fetch_ms: int
    extractor: ExtractorKind = "http_fast"
    integrity: Literal["untrusted_external"] = "untrusted_external"
    provenance_digest: str = ""
    simhash: str = ""
    etag: str | None = None
    last_modified: str | None = None

    coverage: Literal["full_text", "snippet_only"] = "full_text"

    def __post_init__(self) -> None:
        if not self.provenance_digest:
            raw = f"{self.lead.canonical_url}|{self.status_code}|{self.content[:2048]}".encode("utf-8", errors="ignore")
            self.provenance_digest = hashlib.sha256(raw).hexdigest()
        if not self.simhash and self.content:
            self.simhash = f"{compute_simhash64(self.content):016x}"

    def as_untrusted_context(self, *, limit: int = 12_000) -> str:
        from app.security.prompt_security import untrusted_context
        return untrusted_context(f"web:{self.lead.domain}", self.content, limit=limit)

    def to_dict(self, *, include_content: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "lead": self.lead.to_dict(),
            "content_chars": self.content_chars,
            "status_code": self.status_code,
            "content_type": self.content_type,
            "fetch_ms": self.fetch_ms,
            "extractor": self.extractor,
            "coverage": self.coverage,
            "integrity": self.integrity,
            "provenance_digest": self.provenance_digest,
            "simhash": self.simhash,
            "etag": self.etag,
            "last_modified": self.last_modified,
        }
        if include_content:
            payload["content"] = self.content
        return payload


@dataclass
class CrawlWaveTelemetry:
    wave: int
    max_waves: int
    phase: str
    queries_dispatched: int
    discovered_total: int
    unique_domains: int
    fetched_total: int
    failed_total: int
    reading_total: int
    top_domains: list[dict[str, Any]]
    recent_pages: list[dict[str, Any]]
    elapsed_ms: int
    engines_used: list[str] = field(default_factory=list)
    facets_covered: dict[str, int] = field(default_factory=dict)
    time_to_first_page_ms: int | None = None
    near_duplicates_dropped: int = 0
    snowball_enqueued: int = 0
    pdf_pages_extracted: int = 0
    cache_hits: int = 0
    stragglers_shed: int = 0
    circuit_open_engines: list[str] = field(default_factory=list)
    requests_dispatched: int = 0
    discovered_domains: int = 0
    candidate_records: int = 0
    provider_calls: int = 0
    provider_errors: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "wave": self.wave,
            "max_waves": self.max_waves,
            "phase": self.phase,
            "queries_dispatched": self.queries_dispatched,
            "requests_dispatched": self.requests_dispatched,
            "provider_calls": self.provider_calls,
            "provider_errors": self.provider_errors,
            "discovered_domains": self.discovered_domains,
            "candidate_records": self.candidate_records,
            "discovered_total": self.discovered_total,
            "unique_domains": self.unique_domains,
            "fetched_total": self.fetched_total,
            "failed_total": self.failed_total,
            "reading_total": self.reading_total,
            "top_domains": self.top_domains,
            "recent_pages": self.recent_pages,
            "elapsed_ms": self.elapsed_ms,
            "engines_used": self.engines_used,
            "facets_covered": self.facets_covered,
            "time_to_first_page_ms": self.time_to_first_page_ms,
            "near_duplicates_dropped": self.near_duplicates_dropped,
            "snowball_enqueued": self.snowball_enqueued,
            "pdf_pages_extracted": self.pdf_pages_extracted,
            "cache_hits": self.cache_hits,
            "stragglers_shed": self.stragglers_shed,
            "circuit_open_engines": self.circuit_open_engines,
        }


@dataclass
class WideWebCrawlResult:
    leads: list[DiscoveredWebLead]
    pages: list[FetchedWebPage]
    telemetry: CrawlWaveTelemetry
    wave_summaries: list[dict[str, Any]] = field(default_factory=list)
    failed_urls: dict[str, str] = field(default_factory=dict)

    def to_dict(self, *, include_content: bool = False) -> dict[str, Any]:
        return {
            "candidate_records": len(self.leads),
            "discovered_total": len({lead.canonical_url for lead in self.leads}),
            "fetched_total": len(self.pages),
            "failed_total": len(self.failed_urls),
            "telemetry": self.telemetry.to_dict(),
            "wave_summaries": self.wave_summaries,
            "pages": [p.to_dict(include_content=include_content) for p in self.pages],
        }


# ---------------------------------------------------------------------------
# 64-bit Bilingual SimHash & Banded Near-Duplicate Index
# ---------------------------------------------------------------------------


def _bilingual_tokens(text: str) -> list[str]:
    """Fast ASCII word + CJK bigram tokenizer for BM25 triage, title dedup & SimHash."""
    if not text:
        return []
    tokens = [t.lower() for t in _TOKEN_ASCII_RE.findall(text)]
    for run in _TOKEN_CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            for idx in range(len(run) - 1):
                tokens.append(run[idx : idx + 2])
    return tokens


# Expand one digest byte to eight 16-bit counters. Even an all-CJK input
# has at most 16,000 tokens, so additions cannot carry between counters.
_BIT_COUNTS = tuple(sum(((byte >> i) & 1) << (16 * i) for i in range(8)) for byte in range(256))


def compute_simhash64(text: str) -> int:
    """Compute a 64-bit SimHash fingerprint over bilingual ASCII+CJK tokens."""
    tokens = _bilingual_tokens(text[:16_000])
    if not tokens:
        return 0
    weights = Counter(tokens)
    counts = 0
    for token, weight in weights.items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        bits = 0
        for byte in digest:
            bits = (bits << 128) | _BIT_COUNTS[byte]
        counts += bits * weight
    fingerprint = 0
    for bit in range(64):
        if (counts & 0xffff) * 2 > len(tokens):
            fingerprint |= 1 << bit
        counts >>= 16
    return fingerprint


def hamming_distance64(a: int, b: int) -> int:
    """Fast 64-bit Hamming distance via hardware popcount (`int.bit_count`)."""
    return (a ^ b).bit_count()


def _passage_fragments(text: str):
    """Overlapping nine-token sequences in reading order, including CJK."""
    tokens = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]", text[:16_000].casefold())
    return (" ".join(tokens[i:i+9]) for i in range(len(tokens)-8))


def _passage_sample(text: str) -> frozenset[int]:
    """Shortlist possible partial copies with a bounded sample, never the final decision."""
    hashes = {zlib.crc32(fragment.encode("utf-8")) for fragment in _passage_fragments(text)}
    return frozenset(heapq.nsmallest(128, hashes)) if len(hashes) >= 96 else frozenset()


class SimHashIndex:
    """Banded SimHash plus bounded passage samples shared between crawl waves."""

    def __init__(self, max_hamming: int = DEFAULT_SIMHASH_MAX_HAMMING) -> None:
        self.max_hamming = max(0, min(12, int(max_hamming)))
        self._bands: tuple[dict[int, list[int]], ...] = (
            defaultdict(list),
            defaultdict(list),
            defaultdict(list),
            defaultdict(list),
        )
        self._all: list[int] = []
        self._passages: list[tuple[frozenset[int], str]] = []
        self.dropped = 0

    @staticmethod
    def _band_keys(fp: int) -> tuple[int, int, int, int]:
        return (
            fp & 0xFFFF,
            (fp >> 16) & 0xFFFF,
            (fp >> 32) & 0xFFFF,
            (fp >> 48) & 0xFFFF,
        )

    def is_near_duplicate(self, fp: int) -> bool:
        if fp == 0:
            return False
        if self.max_hamming <= 3:
            # Pigeonhole principle: Hamming <= 3 guarantees at least 1 of 4 16-bit bands matches exactly.
            for band_idx, band_key in enumerate(self._band_keys(fp)):
                for existing in self._bands[band_idx].get(band_key, ()):
                    if hamming_distance64(fp, existing) <= self.max_hamming:
                        return True
            return False
        return any(hamming_distance64(fp, existing) <= self.max_hamming for existing in self._all)

    def retain_bodies(self, bodies: list[str]) -> None:
        """Seed a new plan from completed reads without counting them as dropped pages."""
        for body in bodies:
            self._remember(compute_simhash64(body), body)

    def add_if_unique(self, fp: int, content: str = "") -> bool:
        if self._remember(fp, content):
            return True
        self.dropped += 1
        return False

    def _remember(self, fp: int, content: str) -> bool:
        if self.is_near_duplicate(fp):
            return False
        sample = _passage_sample(content)
        if sample:
            fragments = None
            for prior, body in self._passages:
                if len(sample & prior) < 0.65 * max(len(sample), len(prior)):
                    continue
                # Differently selected PDF pages can have different lengths.
                # Check actual text in both directions. A short quotation or
                # a shared introduction is not a duplicate document.
                if fragments is None:
                    fragments = set(_passage_fragments(content))
                other = set(_passage_fragments(body))
                shared = len(fragments & other)
                small, large = sorted((len(fragments), len(other)))
                if shared >= 0.9 * small and shared >= 0.75 * large:
                    return False
            # The crawler already holds the accepted pages. Reuse their text
            # instead of keeping full fragment sets for every document.
            self._passages.append((sample, content[:16_000]))
        if fp != 0:
            self._all.append(fp)
            for band_idx, band_key in enumerate(self._band_keys(fp)):
                self._bands[band_idx][band_key].append(fp)
        return True


# ---------------------------------------------------------------------------
# URL Normalization, Deduplication, Security Guards & Domain Authority
# ---------------------------------------------------------------------------


def _unwrap_redirect_url(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    if host.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        for k, v in parse_qsl(parsed.query, keep_blank_values=False):
            if k == "uddg" and v:
                return v
    if host == "www.google.com" and parsed.path == "/url":
        for k, v in parse_qsl(parsed.query, keep_blank_values=False):
            if k in {"q", "url"} and v.startswith(("http://", "https://")):
                return v
    return text


def canonicalize_url(raw_url: str) -> tuple[str, str] | None:
    """Normalize a web URL and return `(canonical_url, clean_domain)`, or None if invalid/binary."""
    try:
        unwrapped = _unwrap_redirect_url(raw_url)
    except ValueError:
        return None
    if not unwrapped or len(unwrapped) > 2048:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in unwrapped):
        return None
    try:
        parsed = urlsplit(unwrapped)
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host or any(ch.isspace() for ch in parsed.netloc):
        return None
    if parsed.username or parsed.password:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    netloc = host
    if port is not None and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        netloc = f"{host}:{port}"

    path = parsed.path or "/"
    lower_path = path.lower()
    for ext in _BINARY_SKIP_EXTENSIONS:
        if lower_path.endswith(ext):
            return None
    # Even parameter order, blank values and trailing slashes may select
    # different resources. Only the fragment is absent from the HTTP target.
    canonical = urlunsplit((scheme, netloc, path.replace(" ", "%20"), parsed.query.replace(" ", "%20"), ""))
    clean_domain = host[4:] if host.startswith("www.") else host
    return canonical, clean_domain


def title_shingle_signature(title: str) -> frozenset[str]:
    tokens = _bilingual_tokens(title)
    if len(tokens) <= 2:
        return frozenset(tokens)
    return frozenset(f"{tokens[i]}:{tokens[i + 1]}" for i in range(len(tokens) - 1))


def _is_near_duplicate_title(sig: frozenset[str], seen_sigs: list[frozenset[str]], threshold: float = 0.82) -> bool:
    if len(sig) < 3:
        return False
    for existing in seen_sigs:
        if abs(len(existing) - len(sig)) > max(2, int(len(sig) * 0.35)):
            continue
        inter = len(sig & existing)
        if not inter:
            continue
        union = len(sig) + len(existing) - inter
        if union > 0 and (inter / union) >= threshold:
            return True
    return False


def _domain_authority_score(domain: str, url: str) -> float:
    d = domain.lower()
    if d in _LOW_VALUE_DOMAINS or any(d.endswith("." + bad) for bad in _LOW_VALUE_DOMAINS):
        return 0.15
    if d in _AUTHORITY_DOMAINS or d.endswith(".edu") or d.endswith(".gov") or d.endswith(".edu.cn") or d.endswith(".gov.cn"):
        return 1.0
    if any(d.endswith("." + auth) for auth in _AUTHORITY_DOMAINS):
        return 0.9
    if d.startswith("docs.") or "/docs/" in url.lower() or "/research/" in url.lower() or "/paper" in url.lower():
        return 0.8
    return 0.5


def _host_creds_allowed() -> bool:
    """Gate host-level API keys/tokens per A2AB-09 multi-tenant boundary."""
    try:
        from app.model_scope import host_credentials_allowed
        return bool(host_credentials_allowed())
    except Exception:
        return False


def _is_sensitive_url(url: str) -> bool:
    try:
        from app.data_governance import sensitive_url
        return bool(sensitive_url(url))
    except Exception:
        return False


def _authorize_network_egress(
    target: str,
    network_context: dict[str, Any] | None,
    *,
    operation: Literal["search", "read"],
) -> None:
    """Enforce A2AB-12 data_governance.authorize_network when a network_context is active."""
    if network_context is None:
        return
    from app.data_governance import authorize_network
    authorize_network(target, network_context, operation=operation)


def _safe_xml_fromstring(raw: bytes) -> ET.Element | None:
    """Parse XML safely while blocking DTD/ENTITY expansion payloads (XXE/billion laughs)."""
    if not raw:
        return None
    upper_head = raw[:4096].upper()
    if b"<!DOCTYPE" in upper_head or b"<!ENTITY" in upper_head:
        raise ValueError("xml_dtd_entity_blocked")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        return None


def _check_cooperative_control(
    *,
    tool_name: str = "wide_web_search",
    owner_id: str | None = None,
    session_id: str | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> None:
    if cancel_check is not None:
        cancel_check()
    try:
        from app.execution_control import current_control
        ctrl = current_control()
        if ctrl is not None:
            ctrl.check()
    except ImportError:
        pass
    check_kill_switch(owner_id=owner_id, session_id=session_id, tool_name=tool_name)


# ---------------------------------------------------------------------------
# Fast HTML Clean-Text Extractor, Streaming PDF Extractor & 1-Hop Link Snowball
# ---------------------------------------------------------------------------


def extract_primary_outbound_links(
    raw_html: str,
    base_url: str,
    *,
    max_links: int = 8,
) -> list[tuple[str, str]]:
    """Extract high-signal outbound primary links (papers, GitHub repos, official docs) for 1-hop snowballing."""
    if not raw_html or max_links <= 0:
        return []
    try:
        soup = BeautifulSoup(raw_html[:262_144], "lxml")
    except Exception:
        soup = BeautifulSoup(raw_html[:262_144], "html.parser")
    base_canon = canonicalize_url(base_url)
    base_domain = base_canon[1] if base_canon else ""

    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        abs_url = urljoin(base_url, href)
        canon = canonicalize_url(abs_url)
        if canon is None:
            continue
        c_url, dom = canon
        if c_url in seen or _is_sensitive_url(c_url):
            continue
        try:
            validate_egress_url(c_url, resolve=False)
        except EgressSecurityError:
            continue
        lower_url = c_url.lower()
        if dom == "web.archive.org" or dom in _LOW_VALUE_DOMAINS:
            continue
        # Citation markup identifies sources at publishers outside the built-in
        # list. Network policy and relevance checks still apply at fetch time.
        cited = (dom != base_domain and lower_url.startswith("https://")
                 and anchor.find_parent("cite") is not None)
        is_primary = (
            cited or dom in _PRIMARY_SNOWBALL_DOMAINS
            or any(dom.endswith("." + pd) for pd in _PRIMARY_SNOWBALL_DOMAINS)
            or lower_url.endswith(".pdf")
            or (dom != base_domain and (dom.startswith("docs.") or "/paper" in lower_url or "/benchmark" in lower_url))
        )
        if not is_primary:
            continue
        # Skip generic GitHub nav links (/login, /features, /pricing)
        if dom == "github.com":
            parts = [p for p in urlsplit(c_url).path.split("/") if p]
            if len(parts) < 2 or parts[0].lower() in {"features", "pricing", "login", "signup", "topics", "explore", "about"}:
                continue
        label = _WHITESPACE_RE.sub(" ", anchor.get_text(" ", strip=True)).strip()[:200]
        if label.casefold() in {"edit", "edit this page", "edit on github", "source", "查看源代码", "编辑"}:
            continue
        seen.add(c_url)
        found.append((_unwrap_redirect_url(abs_url), label or dom))
        if len(found) >= max_links:
            break
    return found


_REMOVED_TAGS = ("script", "style", "noscript", "nav", "footer", "aside", "svg", "form", "iframe", "canvas", "button")


def _html_prose(raw_body: str) -> tuple[str, str | None]:
    # Use the same lxml HTML parser directly when installed. Avoid building
    # and garbage-collecting a second Python tree for each document.
    try:
        from lxml import etree

        root = etree.HTML(raw_body, parser=etree.HTMLParser(no_network=True, remove_comments=True))
        if root is None:
            return "", None
        title = root.findtext(".//title")
        for tag in list(root.iter(*_REMOVED_TAGS)):
            tag.clear(keep_tail=True)
        for hidden in root.xpath("//*[@hidden or @aria-hidden='true']"):
            hidden.clear(keep_tail=True)

        def prose(node):
            return "\n".join(t.strip() for t in node.itertext() if t.strip())

        # A repository may contain thousands of characters of directory
        # listings around an empty or one-line README. Keep only the article,
        # even when it falls below the downstream substantive-text threshold.
        if root.xpath("//*[@id='repo-content-pjax-container']"):
            documents = root.xpath(
                "//*[@id='repo-content-pjax-container']"
                "//*[contains(concat(' ', normalize-space(@class), ' '), ' markdown-body ')]"
            )
            return (prose(documents[0]) if documents else ""), title
        for selector in ("//article", "//main", "//*[@role='main']", "//*[@id='content']",
                         *[f"//*[contains(concat(' ', normalize-space(@class), ' '), ' {name} ')]"
                           for name in ("content", "post-content", "article-body")]):
            matches = root.xpath(f"({selector})[1]")
            if matches:
                content = prose(matches[0])
                if len(content) >= 200:
                    return content, title
        body = root.find("body")
        return prose(body if body is not None else root), title
    except (ImportError, ValueError):
        soup = BeautifulSoup(raw_body, "html.parser")
        title = soup.title.string if soup.title else None
        for tag in soup(_REMOVED_TAGS):
            tag.decompose()
        for tag in soup.select("[aria-hidden='true'], [hidden]"):
            tag.decompose()
        repo = soup.select_one("#repo-content-pjax-container")
        if repo is not None:
            article = repo.select_one(".markdown-body")
            return (article.get_text("\n", strip=True) if article else ""), title
        for selector in ("article", "main", "[role='main']", "#content", ".content", ".post-content", ".article-body"):
            found = soup.select_one(selector)
            if found is not None:
                content = found.get_text("\n", strip=True)
                if len(content) >= 200:
                    return content, title
        return (soup.body or soup).get_text("\n", strip=True), title


def extract_clean_web_text(
    raw_body: str,
    *,
    content_type: str = "text/html",
    max_chars: int = DEFAULT_MAX_PAGE_CHARS,
) -> tuple[str, str | None, bool]:
    """Extract clean readable prose from HTML/plain/JSON text.

    Returns `(clean_text, page_title, looks_like_js_shell)`.
    """
    ct = (content_type or "").lower()
    if not raw_body:
        return "", None, True
    if "text/plain" in ct or "text/markdown" in ct or "application/json" in ct:
        cleaned = _BLANK_LINES_RE.sub("\n\n", raw_body.strip())
        return cleaned[:max_chars], None, False

    prose, title = _html_prose(raw_body)
    page_title = _WHITESPACE_RE.sub(" ", title).strip()[:240] if title else None

    lines: list[str] = []
    seen_lines: set[str] = set()
    for raw_line in prose.splitlines():
        line = _WHITESPACE_RE.sub(" ", raw_line).strip()
        if not line:
            continue
        if len(line) <= 2 and not _TOKEN_CJK_RE.search(line):
            continue
        if len(line) > 40 and line in seen_lines:
            continue
        if len(line) > 40:
            seen_lines.add(line)
        lines.append(line)

    text = _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()
    lower_sample = text[:800].lower()
    js_shell = len(text) < 180 and any(pat in lower_sample for pat in _JS_SHELL_PATTERNS)
    if len(text) < 120 and ("<div id=\"root\"" in raw_body.lower() or "<div id=\"app\"" in raw_body.lower()):
        js_shell = True
    return text[:max_chars], page_title, js_shell


def extract_pdf_bytes_text(
    raw_bytes: bytes,
    *,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = DEFAULT_MAX_PAGE_CHARS,
) -> tuple[str, str | None]:
    """Synchronously extract text from PDF bytes (must start with `%PDF-`) using PyMuPDF / pypdf / pdfplumber."""
    if not raw_bytes or not raw_bytes.lstrip()[:5].startswith(b"%PDF-"):
        raise ValueError("invalid_pdf_magic_bytes")

    # Fast path 1: PyMuPDF (`fitz`) — C-speed PDF parser
    try:
        import pymupdf as fitz
        parts: list[str] = []
        total_chars = 0
        title: str | None = None
        with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
            meta_title = (doc.metadata or {}).get("title")
            if isinstance(meta_title, str) and meta_title.strip():
                title = meta_title.strip()[:240]
            for page_idx in range(min(len(doc), max_pages)):
                page_text = (doc[page_idx].get_text("text") or "").strip()
                if page_text:
                    parts.append(page_text)
                    total_chars += len(page_text)
                    if total_chars >= max_chars:
                        break
        cleaned = _BLANK_LINES_RE.sub("\n\n", "\n\n".join(parts)).strip()
        if cleaned:
            return cleaned[:max_chars], title
    except Exception:
        pass

    # Fallback 2: pypdf
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw_bytes))
        title = None
        if reader.metadata and getattr(reader.metadata, "title", None):
            title = str(reader.metadata.title).strip()[:240]
        parts = []
        total_chars = 0
        for page in reader.pages[:max_pages]:
            txt = (page.extract_text() or "").strip()
            if txt:
                parts.append(txt)
                total_chars += len(txt)
                if total_chars >= max_chars:
                    break
        cleaned = _BLANK_LINES_RE.sub("\n\n", "\n\n".join(parts)).strip()
        if cleaned:
            return cleaned[:max_chars], title
    except Exception:
        pass

    # Fallback 3: pdfplumber
    try:
        import pdfplumber
        parts = []
        total_chars = 0
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            for page in pdf.pages[:max_pages]:
                txt = (page.extract_text() or "").strip()
                if txt:
                    parts.append(txt)
                    total_chars += len(txt)
                    if total_chars >= max_chars:
                        break
        cleaned = _BLANK_LINES_RE.sub("\n\n", "\n\n".join(parts)).strip()
        if cleaned:
            return cleaned[:max_chars], None
    except Exception:
        pass

    raise RuntimeError("pdf_text_extraction_empty")


async def extract_pdf_bytes_text_async(
    raw_bytes: bytes,
    *,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = DEFAULT_MAX_PAGE_CHARS,
) -> tuple[str, str | None]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _PDF_EXECUTOR,
        lambda: extract_pdf_bytes_text(raw_bytes, max_pages=max_pages, max_chars=max_chars),
    )


# ---------------------------------------------------------------------------
# SSRF-Safe Async HTTP Helpers (PinnedAsyncHTTPTransport + Validated Redirects)
# ---------------------------------------------------------------------------


class _ClientLease:
    """Defer closing an owned client while another wave still needs a shared loader."""

    def __init__(self, client: httpx.AsyncClient | None, *, publication_slots: int = 1, **settings):
        self.owned = client is None
        self.client = client if client is not None else _build_crawler_client(**settings)
        self.users = 1
        self.large_publication = asyncio.Semaphore(publication_slots)
        self.publication_sites = defaultdict(asyncio.Lock)

    async def __aenter__(self):
        self.users += 1
        return self.client

    async def __aexit__(self, *exc):
        await self.release()

    async def release(self):
        self.users -= 1
        if self.owned and self.users == 0:
            await self.client.aclose()


def _build_crawler_client(timeout: float = DEFAULT_FETCH_TIMEOUT, max_connections: int = 48) -> httpx.AsyncClient:
    from app.channels import execution
    from app.channels.models import ChannelError

    def public_dns(host: str) -> list[str]:
        try:
            return execution._research_dns(host, time.monotonic() + min(4.0, timeout))
        except ChannelError as exc:
            raise EgressSecurityError("egress_dns_resolution_failed") from exc

    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=min(28, max_connections),
        keepalive_expiry=20.0,
    )
    return create_pinned_async_client(
        timeout=httpx.Timeout(connect=min(4.0, timeout), read=timeout, write=4.0, pool=4.0),
        require_https=False,
        follow_redirects=False,
        synthetic_dns_fallback=public_dns,
        research_recovery=True,
        limits=limits,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.8,text/plain;q=0.8,*/*;q=0.5",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
        },
    )


async def _pinned_get_bounded(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    max_bytes: int = MAX_FETCH_BYTES,
    pdf_max_bytes: int = MAX_PDF_FETCH_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    budget: RequestBudget | None = None,
    timeout: float = DEFAULT_FETCH_TIMEOUT,
) -> tuple[int, str, str, bytes, dict[str, str]]:
    """Perform SSRF-validated GET with hostname-preserving redirect validation & PDF-aware byte cap."""
    current_url = url
    req_params = params
    for hop in range(max_redirects + 1):
        validate_egress_url(current_url, resolve=False)
        if hop:
            if budget is not None:
                await budget.admit("web_fetch")
            else:
                await _charge_extra_request()
        async with client.stream(
            "GET",
            current_url,
            headers=headers,
            params=req_params if hop == 0 else None,
            timeout=timeout,
        ) as resp:
            if resp.status_code in {301, 302, 303, 307, 308}:
                location = resp.headers.get("location")
                if not location or hop >= max_redirects:
                    return resp.status_code, current_url, resp.headers.get("content-type", ""), b"", {}
                # Always resolve relative redirects against hostname-bearing current_url,
                # NEVER resp.url (which PinnedAsyncHTTPTransport rewrites to a pinned IP literal).
                next_url = urljoin(current_url, location)
                validate_egress_url(next_url, resolve=False)
                if _is_sensitive_url(next_url):
                    raise EgressSecurityError("egress_sensitive_redirect_blocked")
                current_url = next_url
                continue
            ct = resp.headers.get("content-type", "")
            is_pdf = "application/pdf" in ct.lower() or current_url.lower().endswith(".pdf")
            cap = pdf_max_bytes if is_pdf else max_bytes
            meta_headers = {
                k: v
                for k, v in (
                    ("source_fetched_at", datetime.now(UTC).isoformat()),
                    ("etag", resp.headers.get("etag")),
                    ("last_modified", resp.headers.get("last-modified")),
                    ("source_cache_control", resp.headers.get("cache-control")),
                    ("source_expires", resp.headers.get("expires")),
                )
                if v
            }
            # BytesIO.getvalue can share its immutable buffer on CPython.
            # Avoid holding both a bytearray and a full-size PDF copy.
            with io.BytesIO() as buf:
                async for chunk in resp.aiter_bytes(chunk_size=16384):
                    remaining = cap - buf.tell()
                    if remaining <= 0:
                        break
                    buf.write(chunk[:remaining])
                    if buf.tell() >= cap:
                        break
                return resp.status_code, current_url, ct, buf.getvalue(), meta_headers
    return 0, current_url, "", b"", {}


# ---------------------------------------------------------------------------
# Stage 1: Multi-Page Multi-Engine Concurrent Search Adapters (17 adapters)
# ---------------------------------------------------------------------------


def _normalize_query_spec(item: str | dict[str, Any]) -> tuple[str, str]:
    if isinstance(item, dict):
        return str(item.get("query") or "").strip(), str(item.get("facet") or "general").strip() or "general"
    return str(item or "").strip(), "general"


def _has_cjk(text: str) -> bool:
    return bool(_TOKEN_CJK_RE.search(text or ""))


def _make_lead(
    *,
    raw_url: str,
    title: str,
    snippet: str,
    engine: str,
    query: str,
    wave: int,
    facet: str,
    published_at: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> DiscoveredWebLead | None:
    canon = canonicalize_url(raw_url)
    if canon is None:
        return None
    canonical_url, domain = canon
    if _is_sensitive_url(raw_url) or _is_sensitive_url(canonical_url):
        return None
    clean_title = _WHITESPACE_RE.sub(" ", html_lib.unescape(_HTML_TAG_RE.sub("", str(title or "")))).strip()[:300]
    clean_snippet = _WHITESPACE_RE.sub(" ", html_lib.unescape(_HTML_TAG_RE.sub("", str(snippet or "")))).strip()[:800]
    meta = dict(metadata or {})
    if canonical_url.lower().endswith(".pdf"):
        meta["is_pdf"] = True
    return DiscoveredWebLead(
        url=_unwrap_redirect_url(raw_url),
        canonical_url=canonical_url,
        domain=domain,
        title=clean_title or domain,
        snippet=clean_snippet,
        engine=engine,
        query=query,
        wave=wave,
        facet=facet,
        published_at=published_at,
        metadata=meta,
    )


async def _search_tavily(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    api_key = os.getenv("TAVILY_API_KEY", "").strip() if _host_creds_allowed() else ""
    if not api_key:
        return []
    resp = await client.post(
        "https://api.tavily.com/search",
        json={"api_key": api_key, "query": query, "max_results": 20, "search_depth": "basic"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"http_{resp.status_code}")
    data = resp.json()
    out: list[DiscoveredWebLead] = []
    for item in data.get("results") or []:
        lead = _make_lead(
            raw_url=item.get("url", ""),
            title=item.get("title", ""),
            snippet=item.get("content", ""),
            engine="tavily",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("published_date"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_serper(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    api_key = os.getenv("SERPER_API_KEY", "").strip() if _host_creds_allowed() else ""
    if not api_key:
        return []
    resp = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "num": 30},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"http_{resp.status_code}")
    data = resp.json()
    out: list[DiscoveredWebLead] = []
    for item in data.get("organic") or []:
        lead = _make_lead(
            raw_url=item.get("link", ""),
            title=item.get("title", ""),
            snippet=item.get("snippet", ""),
            engine="serper",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("date"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_brave(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    api_key = os.getenv("BRAVE_API_KEY", "").strip() if _host_creds_allowed() else ""
    if not api_key:
        return []
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "count": 20},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for item in (data.get("web") or {}).get("results") or []:
        lead = _make_lead(
            raw_url=item.get("url", ""),
            title=item.get("title", ""),
            snippet=item.get("description", ""),
            engine="brave",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("page_age"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_exa(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    api_key = os.getenv("EXA_API_KEY", "").strip() if _host_creds_allowed() else ""
    if not api_key:
        return []
    resp = await client.post(
        "https://api.exa.ai/search",
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json={"query": query, "numResults": 25, "type": "auto"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"http_{resp.status_code}")
    data = resp.json()
    out: list[DiscoveredWebLead] = []
    for item in data.get("results") or []:
        lead = _make_lead(
            raw_url=item.get("url", ""),
            title=item.get("title", ""),
            snippet=item.get("text") or item.get("summary") or "",
            engine="exa",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("publishedDate"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_searxng(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    base_url = os.getenv("SEARXNG_URL", "").strip().rstrip("/")
    if not base_url:
        return []
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        f"{base_url}/search",
        params={"q": query, "format": "json"},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for item in (data.get("results") or [])[:35]:
        lead = _make_lead(
            raw_url=item.get("url", ""),
            title=item.get("title", ""),
            snippet=item.get("content", ""),
            engine="searxng",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("publishedDate"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_ddg_html(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://html.duckduckgo.com/html/",
        params={"q": query},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    soup = BeautifulSoup(raw.decode("utf-8", errors="ignore"), "lxml")
    out: list[DiscoveredWebLead] = []
    for block in soup.select(".result, .web-result")[:30]:
        link = block.select_one("a.result__a")
        if not link or not link.get("href"):
            continue
        snip_el = block.select_one(".result__snippet")
        lead = _make_lead(
            raw_url=str(link.get("href")),
            title=link.get_text(" ", strip=True),
            snippet=snip_el.get_text(" ", strip=True) if snip_el else "",
            engine="ddg_html",
            query=query,
            wave=wave,
            facet=facet,
        )
        if lead:
            out.append(lead)
    return out


async def _search_ddg_lite(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://lite.duckduckgo.com/lite/",
        params={"q": query},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    soup = BeautifulSoup(raw.decode("utf-8", errors="ignore"), "lxml")
    out: list[DiscoveredWebLead] = []
    links = soup.select("a.result-link")
    snippets = soup.select("td.result-snippet")
    for idx, link in enumerate(links[:30]):
        href = str(link.get("href") or "")
        snip = snippets[idx].get_text(" ", strip=True) if idx < len(snippets) else ""
        lead = _make_lead(
            raw_url=href,
            title=link.get_text(" ", strip=True),
            snippet=snip,
            engine="ddg_lite",
            query=query,
            wave=wave,
            facet=facet,
        )
        if lead:
            out.append(lead)
    return out


async def _search_bing_rss(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    out: list[DiscoveredWebLead] = []
    # Multi-page Bing RSS sweep (page 1 + page 2 offset)
    for first_offset in (1, 21):
        if first_offset != 1:
            try:
                await _charge_extra_request()
            except _BudgetExhausted:
                break
        status, _, _, raw, _ = await _pinned_get_bounded(
            client,
            "https://www.bing.com/search",
            params={"format": "rss", "q": query, "count": 20, "first": first_offset},
            timeout=timeout,
        )
        if status != 200:
            raise RuntimeError(f"http_{status}")
        if not raw:
            break
        root = _safe_xml_fromstring(raw)
        if root is None:
            break
        items = root.findall(".//item")[:20]
        if not items:
            break
        for item in items:
            lead = _make_lead(
                raw_url=item.findtext("link") or "",
                title=item.findtext("title") or "",
                snippet=item.findtext("description") or "",
                engine="bing_rss",
                query=query,
                wave=wave,
                facet=facet,
                published_at=item.findtext("pubDate"),
            )
            if lead:
                out.append(lead)
        if len(items) < 10:
            break
    return out


async def _search_google_news_rss(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    hl = "zh-CN" if _has_cjk(query) else "en-US"
    gl = "CN" if _has_cjk(query) else "US"
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://news.google.com/rss/search",
        params={"q": query, "hl": hl, "gl": gl, "ceid": f"{gl}:{hl.split('-')[0]}"},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    root = _safe_xml_fromstring(raw)
    if root is None:
        return []
    out: list[DiscoveredWebLead] = []
    for item in root.findall(".//item")[:20]:
        source_el = item.find("source")
        src_url = source_el.attrib.get("url") if source_el is not None else None
        raw_url = item.findtext("link") or src_url or ""
        lead = _make_lead(
            raw_url=raw_url,
            title=item.findtext("title") or "",
            snippet=item.findtext("description") or "",
            engine="google_news_rss",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.findtext("pubDate"),
        )
        if lead:
            out.append(lead)
    return out


async def _search_wikipedia(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    lang = "zh" if _has_cjk(query) else "en"
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        f"https://{lang}.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": 25,
            "format": "json",
            "utf8": 1,
        },
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for item in (data.get("query") or {}).get("search") or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        url = f"https://{lang}.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}"
        lead = _make_lead(
            raw_url=url,
            title=title,
            snippet=item.get("snippet", ""),
            engine="wikipedia",
            query=query,
            wave=wave,
            facet=facet,
            published_at=item.get("timestamp"),
        )
        if lead:
            out.append(lead)
    return out


def _reconstruct_inverted_abstract(inv: dict[str, list[int]] | None, max_words: int = 160) -> str:
    if not isinstance(inv, dict) or not inv:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inv.items():
        if not isinstance(idxs, list):
            continue
        for pos in idxs:
            if isinstance(pos, int) and pos < max_words:
                positions.append((pos, word))
    positions.sort()
    return " ".join(w for _, w in positions)


async def _search_openalex(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    filters = ["is_oa:true", "has_pdf_url:true"]
    if dates := re.search(r" (\d{4})-(\d{4})$", query):
        filters.extend([f"from_publication_date:{dates[1]}-01-01", f"to_publication_date:{dates[2]}-12-31"])
        query = query[:dates.start()]
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://api.openalex.org/works",
        params={"search": query, "per_page": 100, "filter": ",".join(filters),
                "select": "display_name,publication_year,locations,doi,cited_by_count"},
        max_bytes=3_000_000,
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for work in data.get("results") or []:
        primary = work.get("primary_location") or (work.get("locations") or [{}])[0]
        oa = work.get("open_access") or {}
        locations = work.get("locations") or []
        pdf = next((loc["pdf_url"] for loc in locations if loc.get("is_oa")
                    and str(loc.get("pdf_url") or "").startswith("https://")
                    and urlsplit(loc["pdf_url"]).hostname != "dl.acm.org"), None)
        url = pdf or next((loc["pdf_url"] for loc in locations if loc.get("is_oa") and loc.get("pdf_url")), "")
        if not url:
            continue
        if url.startswith("http://"):
            url = "https://" + url[7:]
        abstract = _reconstruct_inverted_abstract(work.get("abstract_inverted_index"))
        venue = ((primary.get("source") or {}).get("display_name")) or ""
        year = work.get("publication_year")
        cited = work.get("cited_by_count")
        meta_bits = [b for b in (venue, str(year) if year else "", f"cited:{cited}" if cited else "") if b]
        snippet = (f"[{' | '.join(meta_bits)}] " if meta_bits else "") + abstract
        lead = _make_lead(
            raw_url=str(url),
            title=work.get("display_name") or work.get("title") or "",
            snippet=snippet,
            engine="openalex",
            query=query,
            wave=wave,
            facet=facet,
            published_at=str(year) if year else None,
            metadata={"cited_by_count": cited, "venue": venue, "oa_url": oa.get("oa_url")},
        )
        if lead:
            out.append(lead)
    return out


async def _search_crossref(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://api.crossref.org/works",
        params={"query.title": query, "rows": 30, "select": "title,URL,DOI,is-referenced-by-count"},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for item in (data.get("message") or {}).get("items") or []:
        url = item.get("URL") or (f"https://doi.org/{item['DOI']}" if item.get("DOI") else "")
        titles = item.get("title") or []
        title = titles[0] if isinstance(titles, list) and titles else str(titles or "")
        lead = _make_lead(
            raw_url=str(url),
            title=title,
            snippet=item.get("abstract") or "",
            engine="crossref",
            query=query,
            wave=wave,
            facet=facet,
            metadata={"doi": item.get("DOI"), "cited_by_count": item.get("is-referenced-by-count")},
        )
        if lead:
            out.append(lead)
    return out


async def _search_arxiv(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://export.arxiv.org/api/query",
        params={"search_query": " AND ".join(f'all:"{term}"' for term in query.replace('"', '').split()[:6]),
                "start": 0, "max_results": 35},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    root = _safe_xml_fromstring(raw)
    if root is None:
        return []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out: list[DiscoveredWebLead] = []
    for entry in root.findall("a:entry", ns)[:40]:
        url = entry.findtext("a:id", default="", namespaces=ns)
        pdf_url = None
        for link_el in entry.findall("a:link", ns):
            if link_el.attrib.get("title") == "pdf" and link_el.attrib.get("href"):
                pdf_url = link_el.attrib["href"]
                break
        title = entry.findtext("a:title", default="", namespaces=ns)
        summary = entry.findtext("a:summary", default="", namespaces=ns)
        published = entry.findtext("a:published", default=None, namespaces=ns)
        if urlsplit(url).hostname == "arxiv.org" and urlsplit(url).path.startswith("/abs/"):
            url = "https://arxiv.org/pdf/" + urlsplit(url).path[5:]
        lead = _make_lead(
            raw_url=url,
            title=title,
            snippet=summary,
            engine="arxiv",
            query=query,
            wave=wave,
            facet=facet,
            published_at=published,
            metadata={"pdf_url": pdf_url} if pdf_url else None,
        )
        if lead:
            out.append(lead)
    return out


async def _search_semantic_scholar(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    """For wide reading ask for OA papers, keeping each landing record out of evidence."""
    from app.reference_search import _public_link

    bulk = facet in {"academic", "publication_lookup", "technical_deep_dive"}
    if bulk:
        # Exact terms avoid punctuation changing the bulk endpoint's query
        # grammar. Keep the response small by omitting long abstracts.
        words = re.findall(r"[\w]+", query)[:12]
        if not words:
            return []
        params = {"query": " +".join(words), "fields": "title,year,openAccessPdf,citationCount",
                  "openAccessPdf": ""}
        endpoint = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
    else:
        params = {"query": query, "limit": 30,
                  "fields": "title,abstract,url,year,citationCount,venue,openAccessPdf"}
        endpoint = "https://api.semanticscholar.org/graph/v1/paper/search"
    status, _, _, raw, _ = await _pinned_get_bounded(client, endpoint, params=params, timeout=timeout)
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("invalid_scholar_results")
    out: list[DiscoveredWebLead] = []
    sites = Counter()
    for paper in data["data"][:1000]:
        if not isinstance(paper, dict):
            continue
        oa = paper.get("openAccessPdf")
        oa_pdf = _public_link(oa.get("url")) if isinstance(oa, dict) else None
        raw_url = oa_pdf if bulk else (oa_pdf or paper.get("url"))
        if not raw_url:
            continue
        venue = paper.get("venue") or ""
        year = paper.get("year")
        cited = paper.get("citationCount")
        bits = [str(b) for b in (venue, year, f"cited:{cited}" if cited else "") if b]
        snippet = (f"[{' | '.join(bits)}] " if bits else "") + str(paper.get("abstract") or "")
        lead = _make_lead(
            raw_url=raw_url, title=paper.get("title") or "", snippet=snippet,
            engine="semantic_scholar", query=query, wave=wave, facet=facet,
            published_at=str(year) if year else None,
            metadata={"cited_by_count": cited, "venue": venue, "oa_pdf": oa_pdf},
        )
        if lead:
            out.append(lead)
    if not bulk:
        return out

    def rank(item):
        site = source_site(item.domain)
        sites[site] += 1
        return sites[site], not item.canonical_url.lower().endswith(".pdf")

    return sorted(out, key=rank)[:60]


async def _search_pubmed(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    """Unauthenticated NCBI PubMed E-utilities (`esearch` + `esummary`) biomedical search."""
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        params={"db": "pubmed", "term": query, "retmode": "json", "retmax": 25},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    search_data = httpx.Response(200, content=raw).json()
    pmids = (search_data.get("esearchresult") or {}).get("idlist") or []
    if not pmids:
        return []
    await _charge_extra_request()
    status2, _, _, raw2, _ = await _pinned_get_bounded(
        client,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        params={"db": "pubmed", "id": ",".join(pmids[:25]), "retmode": "json"},
        timeout=timeout,
    )
    if status2 != 200:
        raise RuntimeError(f"http_{status2}")
    if not raw2:
        return []
    summary_data = (httpx.Response(200, content=raw2).json()).get("result") or {}
    out: list[DiscoveredWebLead] = []
    for pmid in pmids[:25]:
        item = summary_data.get(str(pmid))
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        source = item.get("fulljournalname") or item.get("source") or ""
        pubdate = item.get("pubdate") or ""
        authors = ", ".join(a.get("name", "") for a in (item.get("authors") or [])[:4] if isinstance(a, dict))
        snippet = f"[{source} | {pubdate}] {authors}".strip()
        lead = _make_lead(
            raw_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            title=title,
            snippet=snippet,
            engine="pubmed",
            query=query,
            wave=wave,
            facet=facet,
            published_at=pubdate or None,
            metadata={"pmid": str(pmid), "venue": source},
        )
        if lead:
            out.append(lead)
    return out


async def _search_github(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    token = os.getenv("GITHUB_TOKEN", "").strip() if _host_creds_allowed() else ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://api.github.com/search/repositories",
        headers=headers,
        params={"q": query, "sort": "stars", "per_page": 30},
        max_bytes=1024 * 1024, timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for repo in data.get("items") or []:
        stars = repo.get("stargazers_count", 0)
        desc = repo.get("description") or ""
        lead = _make_lead(
            raw_url=repo.get("html_url", ""),
            title=f"{repo.get('full_name', '')} ({stars} stars)",
            snippet=desc,
            engine="github",
            query=query,
            wave=wave,
            facet=facet,
            published_at=repo.get("updated_at"),
            metadata={"stars": stars, "language": repo.get("language")},
        )
        if lead:
            out.append(lead)
    return out


async def _search_hn_algolia(client: httpx.AsyncClient, query: str, facet: str, wave: int, timeout: float) -> list[DiscoveredWebLead]:
    status, _, _, raw, _ = await _pinned_get_bounded(
        client,
        "https://hn.algolia.com/api/v1/search",
        params={"query": query, "tags": "story", "hitsPerPage": 40},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    if not raw:
        return []
    data = httpx.Response(200, content=raw).json()
    out: list[DiscoveredWebLead] = []
    for hit in data.get("hits") or []:
        url = hit.get("url") or (f"https://news.ycombinator.com/item?id={hit['objectID']}" if hit.get("objectID") else "")
        pts = hit.get("points") or 0
        comments = hit.get("num_comments") or 0
        lead = _make_lead(
            raw_url=url,
            title=hit.get("title") or "",
            snippet=f"HN story ({pts} pts, {comments} comments): {hit.get('story_text') or hit.get('title') or ''}",
            engine="hn_algolia",
            query=query,
            wave=wave,
            facet=facet,
            published_at=hit.get("created_at"),
            metadata={"points": pts, "comments": comments},
        )
        if lead:
            out.append(lead)
    return out


async def _publication_search(client, query, facet, wave, timeout, *, engine):
    """Collect links from the publisher's own public results, not snippets as proof."""
    ms = engine == "msresearch"
    url = ("https://www.microsoft.com/en-us/research/search/" if ms else
           "https://www.usenix.org/search/site/" + quote(query, safe=""))
    status, _, _, raw, _ = await _pinned_get_bounded(
        client, url, params={"q": query} if ms else None, timeout=timeout, max_bytes=900_000,
    )
    if status != 200:
        raise RuntimeError(f"http_{status}")
    soup = await asyncio.to_thread(BeautifulSoup, raw, "html.parser")
    result = []
    for node in soup.find_all("a", href=True):
        link = urljoin(url, node["href"])
        parsed = urlsplit(link)
        if parsed.hostname != urlsplit(url).hostname or parsed.scheme != "https":
            continue
        if ("/research/publication/" if ms else "/presentation/") not in parsed.path:
            continue
        title = node.get_text(" ", strip=True)
        if len(title) < 12:
            continue
        row = _make_lead(raw_url=link, title=title, snippet="", engine=engine,
                         query=query, wave=wave, facet=facet)
        if row:
            result.append(row)
    return result[:20]


async def _search_usenix(*args):
    return await _publication_search(*args, engine="usenix")


async def _search_msr(*args):
    return await _publication_search(*args, engine="msresearch")


_ENGINE_REGISTRY: dict[str, Callable[[httpx.AsyncClient, str, str, int, float], Awaitable[list[DiscoveredWebLead]]]] = {
    **ENGINE_MAP,
    "tavily": _search_tavily,
    "serper": _search_serper,
    "brave": _search_brave,
    "exa": _search_exa,
    "searxng": _search_searxng,
    "ddg_html": _search_ddg_html,
    "ddg_lite": _search_ddg_lite,
    "bing_rss": _search_bing_rss,
    "google_news_rss": _search_google_news_rss,
    "wikipedia": _search_wikipedia,
    "openalex": _search_openalex,
    "msresearch": _search_msr,
    "usenix": _search_usenix,
    "semantic_scholar": _search_semantic_scholar,
    "pubmed": _search_pubmed,
    "crossref": _search_crossref,
    "arxiv": _search_arxiv,
    "github": _search_github,
    "hn_algolia": _search_hn_algolia,
    "hn_references": search_hn_references,
    "doaj": search_doaj,
    "publisher": search_publisher,
    "ietf": search_ietf,
    "openaire": search_openaire,
    "opencompute": search_opencompute,
    **PRESS_ENGINES,
    **PROGRAM_ENGINES,
}


def available_search_engines() -> list[str]:
    """Return enabled public adapters and any permitted configured providers."""
    active: list[str] = []
    if _host_creds_allowed():
        if os.getenv("TAVILY_API_KEY", "").strip():
            active.append("tavily")
        if os.getenv("SERPER_API_KEY", "").strip():
            active.append("serper")
        if os.getenv("BRAVE_API_KEY", "").strip():
            active.append("brave")
        if os.getenv("EXA_API_KEY", "").strip():
            active.append("exa")
    if os.getenv("SEARXNG_URL", "").strip():
        active.append("searxng")
    active.extend([
        *ENGINE_MAP,
        "ddg_html",
        "bing_rss",
        "ddg_lite",
        "google_news_rss",
        "wikipedia",
        "openalex",
        "msresearch",
        "usenix",
        "semantic_scholar",
        "arxiv",
        "crossref",
        "pubmed",
        "github",
        "hn_algolia",
        "hn_references",
        "doaj",
        "publisher",
        "ietf",
        "openaire",
        "opencompute",
        *PRESS_ENGINES,
        *PROGRAM_ENGINES,
    ])
    return active


def _engines_for_query(query: str, facet: str, allowed: list[str], index: int) -> list[str]:
    """Select an orthogonal mix of web + specialized engines for each query without hammering any single source."""
    allowed_set = set(allowed)
    chosen: list[str] = []
    if facet == "network_programs":
        return [name for name in PROGRAM_ENGINES if name in allowed_set]
    if facet in {"official_docs", "engineering_cases", "community_critiques", "network_standards", "network_reports"}:
        if facet == "network_reports":
            docs = [*PRESS_ENGINES, "hn_references", "bing_rss", "ddg_html"]
        elif facet == "network_standards":
            docs = ["hn_references", "hn_algolia", "ietf", "opencompute", "bing_rss", "doaj", "openaire"]
        elif facet == "engineering_cases":
            docs = ["usenix", "openaire", "hn_references", "hn_algolia", "bing_rss", "github",
                    "mslearn", "stackexchange", "nvidia_forums", "ddg_html"]
        elif facet == "community_critiques":
            docs = ["github", "hn_references", "stackexchange", "nvidia_forums", "hn_algolia", "bing_rss", "ddg_html"]
        else:
            docs = ["mslearn", "nvidia_forums", "bing_rss", "hn_references", "stackexchange", "github", "ddg_html"]
        paid = [n for n in ("tavily", "serper", "brave", "exa", "searxng") if n in allowed_set]
        if publisher_query(query):
            docs.insert(0, "publisher")
        if found := [n for n in docs if n in allowed_set]:
            return (paid[:2] + found)[:7]
    if facet in {"publication_lookup", "academic", "technical_deep_dive"}:
        research = ["openaire", "doaj", "openalex", "semantic_scholar", "usenix", "arxiv",
                    "hn_references", "msresearch", "bing_rss", "ddg_html", "crossref"]
        if facet == "publication_lookup":
            research = ["usenix", "msresearch", "openalex", "crossref", "arxiv", "bing_rss", "semantic_scholar"]
        if found := [name for name in research if name in allowed_set]:
            paid_search = [name for name in ("tavily", "serper", "brave", "exa", "searxng") if name in allowed_set]
            return (paid_search[:2] + found)[:7]
    for paid in ("tavily", "serper", "brave", "exa", "searxng"):
        if paid in allowed_set:
            chosen.append(paid)
    for web_eng in ("bing_rss", "ddg_html"):
        if web_eng in allowed_set:
            chosen.append(web_eng)
    if index % 3 == 0 and "ddg_lite" in allowed_set:
        chosen.append("ddg_lite")

    fl = (facet or "").lower()
    ql = (query or "").lower()
    is_academic = any(k in fl or k in ql for k in ("paper", "academic", "benchmark", "survey", "arxiv", "论文", "学术", "评测", "基准"))
    is_bio = any(k in fl or k in ql for k in ("clinical", "medical", "biology", "drug", "protein", "health", "医学", "临床", "生物", "基因"))
    is_tech = any(k in fl or k in ql for k in ("github", "code", "docs", "official", "arch", "impl", "开源", "架构", "框架", "社区", "critique"))
    is_news = any(k in fl or k in ql for k in ("news", "recent", "trend", "industry", "report", "market", "动态", "行业", "报告", "最新", "2025", "2026"))

    generic = chosen
    chosen = []
    if is_bio and "pubmed" in allowed_set:
        chosen.append("pubmed")
    if is_tech and "github" in allowed_set:
        chosen.append("github")
    if is_news and "google_news_rss" in allowed_set:
        chosen.append("google_news_rss")
    if is_academic or index % 4 == 0:
        for eng in ("openalex", "doaj", "semantic_scholar", "arxiv", "crossref"):
            if eng in allowed_set and eng not in chosen:
                chosen.append(eng)
    if is_tech or index % 4 == 1:
        for eng in ("github", "hn_algolia"):
            if eng in allowed_set and eng not in chosen:
                chosen.append(eng)
    if is_news or index % 4 == 2:
        if "google_news_rss" in allowed_set and "google_news_rss" not in chosen:
            chosen.append("google_news_rss")
    if index < 2 and "wikipedia" in allowed_set and "wikipedia" not in chosen:
        chosen.append("wikipedia")

    # Keep up to three specialist slots even with every paid provider configured.
    mix = generic[:4] + chosen[:3] + generic[4:] + chosen[3:]
    # Restrict specialized directories to the intended facets, even when
    # the operator enables just a handful of providers.
    specialized = {"publisher", "opencompute", "ietf", *PRESS_ENGINES, *PROGRAM_ENGINES}
    return mix[:7] if mix else [e for e in allowed if e not in specialized][:3]


def deduplicate_and_cap_leads(
    leads: list[DiscoveredWebLead],
    *,
    max_per_domain: int = 5,
    max_total: int = 400,
    existing_canonical_urls: set[str] | None = None,
    existing_domain_counts: dict[str, int] | None = None,
) -> list[DiscoveredWebLead]:
    """Deduplicate by canonical URL & title-shingle similarity while enforcing per-domain caps."""
    seen_urls = set(existing_canonical_urls or ())
    domain_counts: Counter[str] = Counter(existing_domain_counts or {})
    seen_title_sigs: list[frozenset[str]] = []
    accepted: list[DiscoveredWebLead] = []

    for lead in leads:
        if len(accepted) >= max_total:
            break
        if lead.canonical_url in seen_urls:
            continue
        if domain_counts[lead.domain] >= max_per_domain:
            continue
        sig = title_shingle_signature(lead.title)
        if _is_near_duplicate_title(sig, seen_title_sigs):
            continue
        seen_urls.add(lead.canonical_url)
        domain_counts[lead.domain] += 1
        if len(sig) >= 3:
            seen_title_sigs.append(sig)
        accepted.append(lead)
    return accepted


def _build_telemetry_snapshot(
    *,
    wave: int,
    max_waves: int,
    phase: str,
    queries_dispatched: int,
    all_leads: list[DiscoveredWebLead],
    fetched_count: int,
    failed_count: int,
    reading_count: int,
    started_monotonic: float,
    recent_events: list[dict[str, Any]],
    time_to_first_page_ms: int | None = None,
    near_duplicates_dropped: int = 0,
    snowball_enqueued: int = 0,
    pdf_pages_extracted: int = 0,
    cache_hits: int = 0,
    stragglers_shed: int = 0,
    circuit_open_engines: list[str] | None = None,
    requests_dispatched: int = 0,
    request_budget: RequestBudget | None = None,
) -> CrawlWaveTelemetry:
    domain_total: Counter[str] = Counter()
    domain_fetched: Counter[str] = Counter()
    engines: set[str] = set()
    facets: Counter[str] = Counter()
    discovered_urls = set()
    for lead in all_leads:
        site = source_site(lead.domain)
        # Several catalog or redirect URLs can resolve to one paper.
        # Preserve provider activity separately from distinct destinations.
        if lead.canonical_url not in discovered_urls:
            discovered_urls.add(lead.canonical_url)
            domain_total[site] += 1
        if lead.status == "fetched":
            domain_fetched[site] += 1
        engines.add(lead.engine)
        facets[lead.facet] += 1
    top_domains = [
        {"domain": dom, "count": cnt, "fetched": domain_fetched.get(dom, 0)}
        for dom, cnt in sorted(domain_total.items(), key=lambda kv: (-domain_fetched[kv[0]], -kv[1], kv[0]))[:12]
    ]
    return CrawlWaveTelemetry(
        wave=wave,
        max_waves=max_waves,
        phase=phase,
        queries_dispatched=queries_dispatched,
        requests_dispatched=requests_dispatched,
        candidate_records=len(all_leads),
        discovered_total=len(discovered_urls),
        unique_domains=len(domain_fetched),
        discovered_domains=len(domain_total),
        provider_calls=request_budget.provider_calls if request_budget else 0,
        provider_errors=dict(request_budget.provider_errors) if request_budget else {},
        fetched_total=fetched_count,
        failed_total=failed_count,
        reading_total=reading_count,
        top_domains=top_domains,
        recent_pages=recent_events[-32:],
        elapsed_ms=int((time.monotonic() - started_monotonic) * 1000),
        engines_used=sorted(engines),
        facets_covered=dict(facets),
        time_to_first_page_ms=time_to_first_page_ms,
        near_duplicates_dropped=near_duplicates_dropped,
        snowball_enqueued=snowball_enqueued,
        pdf_pages_extracted=pdf_pages_extracted,
        cache_hits=cache_hits,
        stragglers_shed=stragglers_shed,
        circuit_open_engines=list(circuit_open_engines or ()),
    )


async def _emit_telemetry(
    callback: Callable[[dict[str, Any], bool], Any] | None,
    telemetry: CrawlWaveTelemetry,
    *,
    persist: bool = False,
) -> None:
    if callback is None:
        return
    try:
        res = callback(telemetry.to_dict(), persist)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        logger.debug("Wide web telemetry callback error", exc_info=True)


def _score_lead_online(lead: DiscoveredWebLead, query_tokens: set[str], domain_used: int, facet_used: int) -> float:
    """Fast O(1) online relevance+authority+diversity score for immediate streaming fetch prioritization."""
    text_tokens = set(_bilingual_tokens(f"{lead.title} {lead.snippet} {lead.domain}"))
    overlap = len(query_tokens & text_tokens) / max(1, len(query_tokens)) if query_tokens else 0.3
    auth = _domain_authority_score(lead.domain, lead.canonical_url)
    snippet_bonus = 0.08 if len(lead.snippet) >= 80 else 0.0
    dom_decay = 1.0 / (1.0 + 0.45 * domain_used)
    facet_boost = 0.15 / (1.0 + 0.35 * facet_used)
    return round((0.55 * overlap + 0.27 * auth + snippet_bonus) * (0.85 + 0.15 * dom_decay) + facet_boost, 4)


# ---------------------------------------------------------------------------
# Stage 1 (Backward-Compatible Bulk Search with Cache, AIMD, Circuit Breaker & Tail Cutoff)
# ---------------------------------------------------------------------------


async def _search_engine_batch(
    engine_name, query_text, facet_name, *, engine_map, lease: _ClientLease, cache, registry,
    semaphore, wave, timeout, budget, owner_scope, policy_version, check_control,
) -> tuple[list[DiscoveredWebLead], bool]:
    fn = engine_map.get(engine_name)
    if fn is None:
        return [], False
    check_control()

    async def live() -> list[dict[str, Any]]:
        async with semaphore, registry.engine_limiter.acquire(engine_name), budget.network_slot():
            check_control()
            if engine_name in budget.throttled:
                return []
            with registry.engine_breaker.probe(engine_name) as allowed:
                if not allowed:
                    return []
                started = time.monotonic()
                token = _provider_budget.set(budget)
                try:
                    async with asyncio.timeout(timeout + 1.0):
                        await budget.admit("web_search")
                        budget.provider_calls += 1
                        budget.query_terms.add(query_text.casefold())
                        found = await fn(lease.client, query_text, facet_name, wave, timeout)
                    budget.record_dns()
                    registry.record_engine_success(engine_name, (time.monotonic() - started) * 1000)
                    return [item.to_dict() for item in found]
                except (EgressSecurityError, TimeoutError, httpx.HTTPError, ValueError, RuntimeError) as exc:
                    if isinstance(exc, EgressSecurityError) and _transient_dns_error(exc):
                        budget.record_dns("index:" + engine_name)
                    reason = str(exc) if str(exc).startswith("http_") else type(exc).__name__
                    budget.provider_errors[f"{engine_name}:{getattr(exc, 'code', None) or reason}"] += 1
                    if reason == "http_429":
                        budget.throttled.add(engine_name)
                    registry.record_engine_failure(engine_name, reason=reason)
                    return []
                finally:
                    _provider_budget.reset(token)

    try:
        rows, source = await cache.get_or_fetch_search(
            engine_name, query_text, live, facet=facet_name, lease=lease,
            owner_scope=owner_scope, policy_version=policy_version,
        )
    except _BudgetExhausted:
        return [], False
    return [
        lead for row in rows if (lead := DiscoveredWebLead.from_dict(row, wave=wave)) is not None
    ], source in {"cache", "singleflight"}


async def search_wide_web_wave(
    queries: list[str] | list[dict[str, Any]],
    *,
    wave: int = 1,
    max_waves: int = 4,
    target_discovered: int = 260,
    max_per_domain: int = 5,
    search_concurrency: int = 12,
    existing_canonical_urls: set[str] | None = None,
    existing_domain_counts: dict[str, int] | None = None,
    prior_leads: list[DiscoveredWebLead] | None = None,
    prior_fetched_count: int = 0,
    prior_failed_count: int = 0,
    prior_queries_dispatched: int = 0,
    run_started_monotonic: float | None = None,
    telemetry_callback: Callable[[dict[str, Any], bool], Any] | None = None,
    client: httpx.AsyncClient | None = None,
    engines: list[str] | None = None,
    max_total_requests: int | None = None,
    deadline_monotonic: float | None = None,
    owner_scope: str | None = None,
    policy_version: str | None = None,
    owner_id: str | None = None,
    session_id: str | None = None,
    network_context: dict[str, Any] | None = None,
    cancel_check: Callable[[], None] | None = None,
    per_query_timeout: float = 8.0,
    cache: CrawlCache | None = None,
    registry: AdaptiveConcurrencyRegistry | None = None,
    tail_grace_seconds: float = 1.5,
    engine_overrides: dict[str, Callable[[httpx.AsyncClient, str, str, int, float], Awaitable[list[DiscoveredWebLead]]]] | None = None,
) -> tuple[list[DiscoveredWebLead], CrawlWaveTelemetry]:
    """Stage 1: Concurrent multi-engine fan-out search wave with cache, AIMD, circuit breaker & tail cutoff."""
    budget = RequestBudget(max_total_requests, deadline_monotonic, owner_id=owner_id, session_id=session_id)
    await refresh_kill_switches()
    owner_scope = owner_scope or owner_id
    policy_version = policy_version or (network_context or {}).get("policy_id")
    started = run_started_monotonic if run_started_monotonic is not None else time.monotonic()
    initial_terms = len(budget.query_terms)
    base_leads = list(prior_leads or ())
    normalized = [_normalize_query_spec(q) for q in queries]
    normalized = [(q, f) for q, f in normalized if q]
    if network_context is not None:
        authorized_queries: list[tuple[str, str]] = []
        for q_text, f_name in normalized:
            _authorize_network_egress(q_text, network_context, operation="search")
            authorized_queries.append((q_text, f_name))
        normalized = authorized_queries
    if not normalized:
        empty_tel = _build_telemetry_snapshot(
            wave=wave, max_waves=max_waves, phase="discovering",
            queries_dispatched=prior_queries_dispatched, requests_dispatched=budget.used, request_budget=budget,
            all_leads=base_leads, fetched_count=prior_fetched_count,
            failed_count=prior_failed_count, reading_count=0,
            started_monotonic=started, recent_events=[],
        )
        return [], empty_tel

    active_cache = cache if cache is not None else get_crawl_cache()
    active_registry = registry if registry is not None else get_concurrency_registry()
    engine_map = {**_ENGINE_REGISTRY, **(engine_overrides or {})}
    allowed_engines = list(engines) if engines is not None else available_search_engines()
    global_sem = asyncio.Semaphore(max(1, int(search_concurrency)))
    raw_leads: list[DiscoveredWebLead] = []
    cache_hits = 0
    active_client = _ClientLease(client, timeout=per_query_timeout)

    async def _run_single(engine_name: str, query_text: str, facet_name: str) -> list[DiscoveredWebLead]:
        nonlocal cache_hits
        batch, shared = await _search_engine_batch(
            engine_name, query_text, facet_name, engine_map=engine_map, lease=active_client,
            cache=active_cache, registry=active_registry, semaphore=global_sem, wave=wave,
            timeout=per_query_timeout, budget=budget, owner_scope=owner_scope, policy_version=policy_version,
            check_control=lambda: _check_cooperative_control(
                owner_id=owner_id, session_id=session_id, cancel_check=cancel_check,
            ),
        )
        cache_hits += int(shared)
        return batch

    tasks: list[asyncio.Task[list[DiscoveredWebLead]]] = []
    stragglers_shed = 0
    last_emit = time.monotonic()
    completed_batches = 0

    async def _on_batch(batch: list[DiscoveredWebLead]) -> None:
        nonlocal last_emit, completed_batches
        completed_batches += 1
        if batch:
            raw_leads.extend(batch)
        now = time.monotonic()
        if telemetry_callback is not None and (now - last_emit >= DEFAULT_TELEMETRY_INTERVAL_S or completed_batches % 8 == 0):
            preview = deduplicate_and_cap_leads(
                raw_leads,
                max_per_domain=max_per_domain,
                max_total=target_discovered,
                existing_canonical_urls=existing_canonical_urls,
                existing_domain_counts=existing_domain_counts,
            )
            combined_leads = [*base_leads, *preview]
            recent = [
                {"url": item.canonical_url, "domain": item.domain, "title": item.title, "status": item.status, "engine": item.engine, "facet": item.facet}
                for item in combined_leads[-24:]
            ]
            tel = _build_telemetry_snapshot(
                wave=wave, max_waves=max_waves, phase="discovering",
                queries_dispatched=prior_queries_dispatched + len(budget.query_terms) - initial_terms, requests_dispatched=budget.used, request_budget=budget,
                all_leads=combined_leads, fetched_count=prior_fetched_count,
                failed_count=prior_failed_count, reading_count=0,
                started_monotonic=started, recent_events=recent,
                cache_hits=cache_hits,
            )
            await _emit_telemetry(telemetry_callback, tel, persist=False)
            last_emit = now

    try:
        for idx, (query_text, facet_name) in enumerate(normalized):
            for eng in _engines_for_query(query_text, facet_name, allowed_engines, idx):
                tasks.append(asyncio.create_task(_run_single(eng, query_text, facet_name)))

        _, stragglers_shed = await gather_with_tail_budget(
            tasks,
            completion_ratio=0.80,
            tail_grace_seconds=tail_grace_seconds,
            early_stop_predicate=lambda: len(raw_leads) >= int(target_discovered * 1.4),
            on_result=_on_batch,
            cancel_check=lambda: _check_cooperative_control(owner_id=owner_id, session_id=session_id, cancel_check=cancel_check),
        )
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await active_client.release()

    deduped = deduplicate_and_cap_leads(
        raw_leads,
        max_per_domain=max_per_domain,
        max_total=target_discovered,
        existing_canonical_urls=existing_canonical_urls,
        existing_domain_counts=existing_domain_counts,
    )
    combined_final = [*base_leads, *deduped]
    recent_final = [
        {"url": item.canonical_url, "domain": item.domain, "title": item.title, "status": item.status, "engine": item.engine, "facet": item.facet}
        for item in combined_final[-32:]
    ]
    open_engines = [
        eng for eng, info in active_registry.engine_breaker.snapshot().items()
        if info.get("state") == "open"
    ]
    telemetry = _build_telemetry_snapshot(
        wave=wave, max_waves=max_waves, phase="triaging",
        queries_dispatched=prior_queries_dispatched + len(budget.query_terms) - initial_terms, requests_dispatched=budget.used, request_budget=budget,
        all_leads=combined_final, fetched_count=prior_fetched_count,
        failed_count=prior_failed_count, reading_count=0,
        started_monotonic=started, recent_events=recent_final,
        cache_hits=cache_hits, stragglers_shed=stragglers_shed,
        circuit_open_engines=open_engines,
    )
    await _emit_telemetry(telemetry_callback, telemetry, persist=False)
    return deduped, telemetry


# ---------------------------------------------------------------------------
# Stage 2: Instant BM25 + Diversity Triage & Single-URL Fetcher (HTML + PDF + Cache + SimHash)
# ---------------------------------------------------------------------------


def triage_leads(
    leads: list[DiscoveredWebLead],
    query: str,
    *,
    target_fetched_pages: int = 60,
    max_per_domain: int = 5,
    already_fetched_domains: dict[str, int] | None = None,
) -> list[DiscoveredWebLead]:
    """Rank 100-350+ discovered leads via bilingual BM25 + facet + authority + domain diversity."""
    if not leads:
        return []
    q_tokens = _bilingual_tokens(query)
    q_unique = list(dict.fromkeys(q_tokens))

    doc_tokens_list: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()
    for lead in leads:
        toks = _bilingual_tokens(f"{lead.title} {lead.title} {lead.snippet} {lead.domain}")
        counts = Counter(toks)
        doc_tokens_list.append(counts)
        doc_lens.append(max(1, len(toks)))
        for t in counts:
            df[t] += 1

    n_docs = len(leads)
    avgdl = sum(doc_lens) / max(1, n_docs)
    k1 = 1.2
    b = 0.75

    bm25_scores: list[float] = []
    for idx, counts in enumerate(doc_tokens_list):
        dl = doc_lens[idx]
        score = 0.0
        for term in q_unique:
            tf = counts.get(term, 0)
            if not tf:
                continue
            term_df = df.get(term, 0)
            idf = math.log(1.0 + (n_docs - term_df + 0.5) / (term_df + 0.5))
            score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, avgdl)))
        bm25_scores.append(score)

    max_bm25 = max(bm25_scores) if bm25_scores else 1.0
    if max_bm25 <= 0.0:
        max_bm25 = 1.0

    base_scores: list[float] = []
    for idx, lead in enumerate(leads):
        norm_bm25 = bm25_scores[idx] / max_bm25
        auth = _domain_authority_score(lead.domain, lead.canonical_url)
        snippet_bonus = 0.08 if len(lead.snippet) >= 80 else 0.0
        base = 0.62 * norm_bm25 + 0.23 * auth + snippet_bonus
        lead.score = round(base, 4)
        base_scores.append(base)

    selected: list[DiscoveredWebLead] = []
    selected_indices: set[int] = set()
    domain_used: Counter[str] = Counter(already_fetched_domains or {})
    facet_used: Counter[str] = Counter()
    budget = min(max(1, int(target_fetched_pages)), n_docs)

    # Within a (domain, facet) bucket every candidate receives the same
    # decay and boost. Their scores can only fall, so refresh stale heap
    # heads lazily instead of rescanning every remaining lead.
    buckets = defaultdict(list)
    for idx, lead in enumerate(leads):
        buckets[lead.domain, lead.facet].append(idx)
    priority = []

    def enqueue(key):
        domain, facet = key
        if buckets[key] and domain_used[domain] < max_per_domain:
            idx = buckets[key][-1]
            dom_decay = 1.0 / (1.0 + 0.45 * domain_used[domain])
            facet_boost = 0.15 / (1.0 + 0.35 * facet_used[facet])
            score = base_scores[idx] * (0.85 + 0.15 * dom_decay) + facet_boost
            heapq.heappush(priority, (-score, idx, key, domain_used[domain], facet_used[facet]))

    for key, indices in buckets.items():
        indices.sort(key=lambda i: (-base_scores[i], i), reverse=True)
        enqueue(key)
    while priority and len(selected) < budget:
        cost, best_idx, key, domains, facets = heapq.heappop(priority)
        if domains != domain_used[key[0]] or facets != facet_used[key[1]]:
            enqueue(key)
            continue
        buckets[key].pop()
        best_val = -cost
        selected_indices.add(best_idx)
        chosen = leads[best_idx]
        chosen.score = round(best_val, 4)
        chosen.status = "queued"
        domain_used[chosen.domain] += 1
        facet_used[chosen.facet] += 1
        selected.append(chosen)
        enqueue(key)

    for idx, lead in enumerate(leads):
        if idx not in selected_indices and lead.status == "discovered":
            lead.status = "skipped"
    return selected


def _transient_dns_error(error: EgressSecurityError) -> bool:
    """Limit retries to a resolver timeout or temporary transport failure."""
    import socket
    from app.channels.models import ChannelError

    if error.code != "egress_dns_resolution_failed":
        return False
    cause = error.__cause__
    if isinstance(cause, ChannelError):
        if cause.category == "timeout" and cause.diagnostics.get("stage") == "dns":
            return True
        cause = cause.__cause__
    return (isinstance(cause, (TimeoutError, ConnectionResetError))
            or isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN)


async def _fetch_and_extract_single_lead(
    lead: DiscoveredWebLead,
    *,
    active_client: _ClientLease,
    active_cache: CrawlCache,
    active_registry: AdaptiveConcurrencyRegistry,
    global_sem: asyncio.Semaphore,
    browser_sem: asyncio.Semaphore,
    browser_fallback: Callable[[str], Awaitable[str | None]] | None,
    allow_browser_fallback: bool,
    fetch_timeout: float,
    max_bytes: int,
    max_chars_per_page: int,
    url_cache: dict[str, FetchedWebPage],
    owner_id: str | None,
    session_id: str | None,
    network_context: dict[str, Any] | None,
    cancel_check: Callable[[], None] | None,
    budget: RequestBudget,
    owner_scope: str | None,
    policy_version: str | None,
    per_domain_concurrency: int,
    extraction_sem: asyncio.Semaphore,
    extract_snowball: bool = False,
    retained_urls: set[str] | None = None,
    site_limit_reached: Callable[[str], bool] | None = None,
) -> tuple[FetchedWebPage | None, str | None, list[tuple[str, str]], bool]:
    """Fetch & extract one URL (HTML or streaming PDF) via L1/L2 Singleflight cache & AIMD limiter.

    Returns `(page_or_none, error_code_or_none, snowball_links, was_cache_hit)`.
    """
    _check_cooperative_control(owner_id=owner_id, session_id=session_id, tool_name="web_fetch", cancel_check=cancel_check)

    try:
        target_url = _unwrap_redirect_url(lead.url)
        validate_egress_url(target_url, resolve=False)
        identity = canonicalize_url(target_url)
        if identity is None:
            return None, "invalid_egress_url", [], False
        canonical_url, domain = identity
        if _is_sensitive_url(target_url) or _is_sensitive_url(lead.url):
            return None, "sensitive_url_blocked", [], False
        if network_context is not None:
            _authorize_network_egress(target_url, network_context, operation="read")
    except EgressSecurityError as exc:
        return None, exc.code, [], False
    except Exception as exc:
        return None, getattr(exc, "category", type(exc).__name__), [], False

    cache_key = CrawlCache.url_cache_key(canonical_url, owner_scope=owner_scope, policy_version=policy_version)
    in_run = url_cache.get(cache_key)
    if in_run is not None:
        return in_run, None, [], True

    async def offload(fn, *args, **kwargs):
        # Limit concurrent GIL-heavy parsers independently of network permits.
        async with extraction_sem:
            return await asyncio.to_thread(fn, *args, **kwargs)

    async def _do_live_fetch() -> dict[str, Any]:
        async with (
            active_registry.host_limiter.acquire(domain, max_override=per_domain_concurrency),
            global_sem, budget.network_slot(), asyncio.timeout(fetch_timeout * 1.75),
        ):
            _check_cooperative_control(owner_id=owner_id, session_id=session_id, tool_name="web_fetch", cancel_check=cancel_check)
            with active_registry.host_breaker.probe(domain) as allowed:
                if not allowed:
                    raise RuntimeError("host_circuit_open")
                t0 = time.monotonic()
                try:
                    await budget.admit("web_fetch")
                    status_code, final_url, content_type, raw_bytes, meta_headers = await _pinned_get_bounded(
                        active_client.client, target_url, budget=budget,
                        max_bytes=2 * 1024 * 1024 if lead.engine == "nvidia_forums" else max_bytes,
                        pdf_max_bytes=MAX_PDF_FETCH_BYTES, timeout=fetch_timeout,
                    )
                except EgressSecurityError as exc:
                    if _transient_dns_error(exc):
                        budget.record_dns(source_site(domain))
                    raise
                except (httpx.HTTPError, TimeoutError, OSError) as exc:
                    active_registry.record_host_failure(domain, reason=type(exc).__name__)
                    raise
                budget.record_dns()
                fetch_ms = int((time.monotonic() - t0) * 1000)
                if status_code != 200 or not raw_bytes:
                    if status_code in {403, 429, 502, 503, 504}:
                        active_registry.record_host_failure(domain, reason=f"http_{status_code}")
                    raise RuntimeError(f"http_status_{status_code}")
                active_registry.record_host_success(domain, float(fetch_ms))

        ct_lower = content_type.lower()
        looks_pdf = ("application/pdf" in ct_lower or lead.metadata.get("is_pdf")
                     or raw_bytes.startswith(b"%PDF-"))
        extractor_used: ExtractorKind = "http_fast"
        parsed_title = None
        snowball_links = []
        extracted_pages = 0
        truncated = False
        if not looks_pdf:
            decoded = raw_bytes.decode("utf-8", errors="ignore")
            del raw_bytes
            from app.publication_text import abstract_landing_page, publication_pdf_url
            is_abstract = "html" in ct_lower and await offload(abstract_landing_page, decoded)
            link = await offload(publication_pdf_url, decoded, final_url) if (
                "html" in ct_lower and (is_abstract or lead.engine in {"usenix", "nsdi", "msresearch", "openalex", "crossref", "doaj", "semantic_scholar", "openaire"}
                                       or "citation_pdf_url" in decoded)
            ) else None
            if link and link != final_url:
                del decoded
                validate_egress_url(link, resolve=False)
                dest = canonicalize_url(link)
                if _is_sensitive_url(link) or not dest:
                    raise EgressSecurityError("egress_sensitive_publication_blocked")
                if network_context is not None:
                    _authorize_network_egress(link, network_context, operation="read")
                _check_cooperative_control(owner_id=owner_id, session_id=session_id, tool_name="web_fetch", cancel_check=cancel_check)
                # Do not occupy a second download slot waiting on the same
                # publisher. All redirects still use the pinned transport.
                async with (
                    active_client.publication_sites[source_site(dest[1])],
                    active_client.large_publication,
                    active_registry.host_limiter.acquire(dest[1], max_override=per_domain_concurrency),
                    global_sem, asyncio.timeout(fetch_timeout * 5),
                ):
                    # A different landing page may have finished while we waited.
                    # Keep the final URL check too, as the PDF can redirect.
                    if retained_urls and dest[0] in retained_urls:
                        raise RuntimeError("publication_already_read")
                    if site_limit_reached and site_limit_reached(dest[1]):
                        raise RuntimeError("publication_site_limit")
                    with active_registry.host_breaker.probe(dest[1]) as allowed:
                        if not allowed:
                            raise RuntimeError("host_circuit_open")
                        await budget.admit("web_fetch")
                        status_code, final_url, content_type, raw_bytes, meta_headers = await _pinned_get_bounded(
                            active_client.client, link, budget=budget, max_bytes=max_bytes,
                            pdf_max_bytes=32 * 1024 * 1024, timeout=fetch_timeout * 2,
                        )
                if status_code != 200 or not raw_bytes.startswith(b"%PDF-"):
                    raise RuntimeError(f"publication_unavailable_{status_code}")
                fetch_ms = int((time.monotonic() - t0) * 1000)
                looks_pdf = True
            elif is_abstract:
                raise RuntimeError("abstract_only")
            elif lead.engine == "openaire" and not re.search(
                    r'<(?:section|article)\b[^>]*(?:full[-_ ]?text|(?:id|class)=["\'][^"\']*(?:body|introduction))',
                    decoded, re.I):
                raise RuntimeError("repository_record_only")
            elif lead.engine in {"usenix", "nsdi", "msresearch", "openalex", "crossref", "doaj", "semantic_scholar", "openaire"} and (
                "citation_title" in decoded or "abstract" in decoded.lower()
            ) and "<section" not in decoded.lower():
                raise RuntimeError("abstract_only")
        if looks_pdf:
            from app.publication_text import extract_publication_pdf
            if not raw_bytes.startswith(b"%PDF-") or b"%%EOF" not in raw_bytes[-4096:]:
                raise RuntimeError("pdf_incomplete_or_invalid")
            outgoing = [] if extract_snowball else None
            clean_text, truncated, extracted_pages = await asyncio.get_running_loop().run_in_executor(
                _PDF_EXECUTOR, extract_publication_pdf, raw_bytes, lead.query, max_chars_per_page, outgoing,
            )
            for href in outgoing or ():
                if link := _public_link(href, from_comment=True):
                    snowball_links.append((link, urlsplit(link).hostname or ""))
            extractor_used = "pdf_stream"
        else:
            if extract_snowball and "html" in (ct_lower or "text/html"):
                snowball_links = await offload(extract_primary_outbound_links, decoded, final_url, max_links=12)
            from app.publication_text import contents_end
            # Look beyond a long contents list inside the bytes already fetched.
            # Retain a contiguous passage and keep the same per-page ceiling.
            prose, parsed_title, is_js_shell = await offload(
                extract_clean_web_text, decoded, content_type=content_type, max_chars=max_chars_per_page + 65536,
            )
            end = contents_end(prose)
            start = end if end and max_chars_per_page - end < 1500 else 0
            clean_text = prose[start:start + max_chars_per_page]
            truncated = bool(start) or len(prose) > max_chars_per_page
            if lead.engine == "nvidia_forums" and urlsplit(final_url).hostname == "forums.developer.nvidia.com":
                from app.engineering_search import discourse_text
                if posts := await offload(discourse_text, decoded):
                    clean_text, is_js_shell = posts[:max_chars_per_page], False
            del decoded, prose
            if is_js_shell and browser_fallback is not None and allow_browser_fallback:
                validate_egress_url(final_url, resolve=False)
                if not _is_sensitive_url(final_url):
                    async with browser_sem, active_registry.host_limiter.acquire(domain, max_override=per_domain_concurrency):
                        _check_cooperative_control(owner_id=owner_id, session_id=session_id, tool_name="browse_webpage", cancel_check=cancel_check)
                        if not budget.exhausted:
                            await budget.admit("browse_webpage")
                            try:
                                async with asyncio.timeout(15):
                                    fb_text = await browser_fallback(final_url)
                                if fb_text and len(fb_text.strip()) > len(clean_text):
                                    clean_text = fb_text.strip()[:max_chars_per_page]
                                    extractor_used = "browser_fallback"
                            except Exception:
                                pass

        # Share only the outcome of extraction. A follower uses its own
        # discovery snippet, never another query's text for this URL.
        if not clean_text or (not looks_pdf and len(clean_text) < 100 and len(lead.snippet.strip()) >= 60):
            raise RuntimeError("pdf_extraction_failed" if looks_pdf else "empty_extracted_content")
        if len(clean_text) < 300 or (not looks_pdf and is_js_shell and extractor_used != "browser_fallback"):
            raise RuntimeError("empty_extracted_content")
        if looks_pdf:
            del raw_bytes
        fingerprint = await offload(compute_simhash64, clean_text)
        return {
            "coverage": "full_text", "content": clean_text, "title": parsed_title,
            "status_code": status_code, "content_type": content_type or ("application/pdf" if looks_pdf else "text/html"),
            "fetch_ms": fetch_ms, "extractor": extractor_used, "simhash": f"{fingerprint:016x}",
            "etag": meta_headers.get("etag"), "last_modified": meta_headers.get("last_modified"),
            "source_fetched_at": meta_headers.get("source_fetched_at"),
            "source_cache_control": meta_headers.get("source_cache_control"),
            "source_expires": meta_headers.get("source_expires"),
            "snowball_links": snowball_links, "final_url": final_url,
            "truncated": truncated or len(clean_text) >= max_chars_per_page,
            "pdf_pages": extracted_pages,
        }

    try:
        cached_payload, source = await active_cache.get_or_fetch_url(
            canonical_url, _do_live_fetch, lease=active_client, owner_scope=owner_scope, policy_version=policy_version,
        )
    except EgressSecurityError as exc:
        return None, "egress_dns_temporary" if _transient_dns_error(exc) else exc.code, [], False
    except RuntimeError as exc:
        reason = str(exc)[:64]
        return None, reason, [], False
    except _BudgetExhausted:
        return None, "request_budget_exhausted", [], False
    except (TimeoutError, httpx.HTTPError, OSError, ValueError) as exc:
        return None, type(exc).__name__, [], False
    if cached_payload is None:
        return None, "fetch_failed", [], False

    # Check cached HTML too. Publication PDFs and linked full texts have
    # already gone through their own bounded fetch and extraction above.
    if not cached_payload.get("pdf_pages"):
        from app.publication_text import contents_end, publication_navigation_only
        content = cached_payload["content"]
        end = contents_end(content)
        if end and len(content) - end < 300:
            return None, "publication_contents_only", [], source in {"cache", "singleflight"}
        if "html" in str(cached_payload.get("content_type", "")).lower() and publication_navigation_only(
                content, cached_payload.get("title") or lead.title):
            return None, "publication_navigation_only", [], source in {"cache", "singleflight"}

    resolved = canonicalize_url(str(cached_payload.get("final_url") or canonical_url))
    if resolved is not None and resolved[0] != lead.canonical_url:
        lead.metadata["landing_url"] = lead.canonical_url
        lead.url = str(cached_payload["final_url"])
        lead.canonical_url, lead.domain = resolved
    for name in ("source_fetched_at", "source_cache_control", "source_expires"):
        lead.metadata[name] = cached_payload.get(name)
    lead.metadata["pdf_pages"] = int(cached_payload.get("pdf_pages") or 0)
    lead.metadata["truncated"] = bool(cached_payload.get("truncated"))
    # A discovery host may differ from the final download host. Resolve the
    # heading per consumer so even a cache hit keeps an informative catalog title.
    if not lead.title or lead.title in {domain, lead.domain} or not any(ch.isalnum() for ch in lead.title):
        title = cached_payload.get("title")
        if lead.metadata["pdf_pages"]:
            from app.publication_text import publication_heading
            title = publication_heading(cached_payload["content"])
        lead.title = str(title or lead.domain)[:300]
    was_cache = source in {"cache", "singleflight"}
    extractor_val = cached_payload.get("extractor", "http_fast")
    if extractor_val not in {"http_fast", "browser_fallback", "pdf_stream", "cache_hit"}:
        extractor_val = "http_fast"
    if not cached_payload.get("simhash"):
        fp = await offload(compute_simhash64, str(cached_payload["content"]))
        cached_payload = {**cached_payload, "simhash": f"{fp:016x}"}
    page = FetchedWebPage(
        lead=lead,
        content=str(cached_payload["content"]),
        content_chars=len(str(cached_payload["content"])),
        status_code=int(cached_payload.get("status_code") or 200),
        content_type=str(cached_payload.get("content_type") or "text/html"),
        fetch_ms=0 if was_cache else int(cached_payload.get("fetch_ms") or 0),
        extractor="cache_hit" if source == "cache" else extractor_val,
        simhash=str(cached_payload.get("simhash") or ""),
        etag=cached_payload.get("etag"),
        last_modified=cached_payload.get("last_modified"),
    )
    # The streaming path already tracks every admitted URL and keeps its
    # accepted pages. Never keep a second, unfiltered store of rejected bodies.
    if retained_urls is None:
        url_cache[cache_key] = page
    cached_snowball = cached_payload.get("snowball_links") or []
    out_snowball = [(str(u), str(lbl)) for u, lbl in cached_snowball[:12]] if extract_snowball else []
    return page, None, out_snowball, was_cache


async def triage_and_fetch_wide_web(
    leads: list[DiscoveredWebLead],
    query: str,
    *,
    wave: int = 1,
    max_waves: int = 4,
    queries_dispatched: int = 0,
    target_fetched_pages: int = 60,
    max_per_domain: int = 5,
    fetch_concurrency: int = 16,
    per_domain_concurrency: int = DEFAULT_PER_DOMAIN_CONCURRENCY,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
    max_bytes: int = MAX_FETCH_BYTES,
    max_chars_per_page: int = DEFAULT_MAX_PAGE_CHARS,
    url_cache: dict[str, FetchedWebPage] | None = None,
    browser_fallback: Callable[[str], Awaitable[str | None]] | None = None,
    max_browser_fallbacks: int = MAX_BROWSER_FALLBACKS,
    prior_leads: list[DiscoveredWebLead] | None = None,
    prior_fetched_count: int = 0,
    prior_failed_count: int = 0,
    already_fetched_domains: dict[str, int] | None = None,
    run_started_monotonic: float | None = None,
    telemetry_callback: Callable[[dict[str, Any], bool], Any] | None = None,
    client: httpx.AsyncClient | None = None,
    max_total_requests: int | None = None,
    deadline_monotonic: float | None = None,
    owner_scope: str | None = None,
    policy_version: str | None = None,
    owner_id: str | None = None,
    session_id: str | None = None,
    network_context: dict[str, Any] | None = None,
    cancel_check: Callable[[], None] | None = None,
    cache: CrawlCache | None = None,
    registry: AdaptiveConcurrencyRegistry | None = None,
    simhash_index: SimHashIndex | None = None,
) -> WideWebCrawlResult:
    """Stage 2 (backward-compatible bulk triage+fetch) with SimHash, streaming PDF, AIMD & L1/L2 cache."""
    budget = RequestBudget(max_total_requests, deadline_monotonic, owner_id=owner_id, session_id=session_id)
    await refresh_kill_switches()
    owner_scope = owner_scope or owner_id
    policy_version = policy_version or (network_context or {}).get("policy_id")
    extraction_sem = asyncio.Semaphore(1)
    started = run_started_monotonic if run_started_monotonic is not None else time.monotonic()
    telemetry_leads = [*list(prior_leads or ()), *leads] if prior_leads else leads
    selected = triage_leads(
        leads,
        query,
        target_fetched_pages=target_fetched_pages,
        max_per_domain=max_per_domain,
        already_fetched_domains=already_fetched_domains,
    )
    in_run_cache = url_cache if url_cache is not None else {}
    active_cache = cache if cache is not None else get_crawl_cache()
    active_registry = registry if registry is not None else get_concurrency_registry()
    active_simhash = simhash_index if simhash_index is not None else SimHashIndex()
    global_sem = asyncio.Semaphore(max(1, int(fetch_concurrency)))
    browser_sem = asyncio.Semaphore(2)
    browser_used = 0
    browser_budget = min(MAX_BROWSER_FALLBACKS, max(0, int(max_browser_fallbacks)))

    pages: list[FetchedWebPage] = []
    failed_urls: dict[str, str] = {}
    recent_events: list[dict[str, Any]] = []
    reading_now = 0
    completed_count = 0
    cache_hits = 0
    pdf_extracted = 0
    ttfp_ms: int | None = None
    last_emit = time.monotonic()
    emit_lock = asyncio.Lock()

    active_client = _ClientLease(
        client, timeout=fetch_timeout, max_connections=max(28, fetch_concurrency * 2),
    )

    async def _maybe_push_telemetry(*, force: bool = False, phase: str = "fetching", persist: bool = False) -> None:
        nonlocal last_emit
        if telemetry_callback is None:
            return
        now = time.monotonic()
        if not force and (now - last_emit < DEFAULT_TELEMETRY_INTERVAL_S) and (completed_count % DEFAULT_TELEMETRY_PAGE_STEP != 0):
            return
        async with emit_lock:
            now2 = time.monotonic()
            if not force and (now2 - last_emit < DEFAULT_TELEMETRY_INTERVAL_S) and (completed_count % DEFAULT_TELEMETRY_PAGE_STEP != 0):
                return
            last_emit = now2
            tel = _build_telemetry_snapshot(
                wave=wave, max_waves=max_waves, phase=phase,
                queries_dispatched=queries_dispatched, requests_dispatched=budget.used, request_budget=budget, all_leads=telemetry_leads,
                fetched_count=prior_fetched_count + len(pages),
                failed_count=prior_failed_count + len(failed_urls),
                reading_count=reading_now, started_monotonic=started,
                recent_events=recent_events, time_to_first_page_ms=ttfp_ms,
                near_duplicates_dropped=active_simhash.dropped,
                pdf_pages_extracted=pdf_extracted, cache_hits=cache_hits,
            )
            await _emit_telemetry(telemetry_callback, tel, persist=persist)

    async def _fetch_one(lead: DiscoveredWebLead, rank_index: int) -> None:
        nonlocal reading_now, completed_count, browser_used, cache_hits, pdf_extracted, ttfp_ms
        lead.status = "fetching"
        reading_now += 1
        allow_fb = browser_fallback is not None and rank_index < 12 and browser_used < browser_budget
        try:
            page, err, _, was_cache = await _fetch_and_extract_single_lead(
                lead,
                active_client=active_client,
                active_cache=active_cache,
                active_registry=active_registry,
                global_sem=global_sem,
                browser_sem=browser_sem,
                browser_fallback=browser_fallback,
                allow_browser_fallback=allow_fb,
                fetch_timeout=fetch_timeout,
                max_bytes=max_bytes,
                max_chars_per_page=max_chars_per_page,
                url_cache=in_run_cache,
                owner_id=owner_id,
                session_id=session_id,
                network_context=network_context,
                cancel_check=cancel_check,
                budget=budget, owner_scope=owner_scope, policy_version=policy_version,
                per_domain_concurrency=per_domain_concurrency, extraction_sem=extraction_sem,
                extract_snowball=False,
            )
            if page is not None:
                if page.extractor == "browser_fallback":
                    browser_used += 1
                if page.extractor == "pdf_stream":
                    pdf_extracted += int(page.lead.metadata.get("pdf_pages") or 1)
                if was_cache:
                    cache_hits += 1
                fp = int(page.simhash, 16)
                if not active_simhash.add_if_unique(fp, page.content):
                    lead.status = "skipped"
                    return
                lead.status = "fetched"
                pages.append(page)
                if ttfp_ms is None:
                    ttfp_ms = int((time.monotonic() - started) * 1000)
                recent_events.append({
                    "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                    "status": "fetched", "engine": lead.engine, "facet": lead.facet,
                    "fetch_ms": page.fetch_ms, "extractor": page.extractor,
                })
            else:
                lead.status = "failed"
                failed_urls[lead.canonical_url] = err or "fetch_failed"
                recent_events.append({
                    "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                    "status": "failed", "engine": lead.engine, "facet": lead.facet, "error": err or "fetch_failed",
                })
        finally:
            reading_now = max(0, reading_now - 1)
            completed_count += 1
            await _maybe_push_telemetry(force=False, phase="fetching", persist=False)

    tasks: list[asyncio.Task[None]] = []
    try:
        for rank_idx, lead in enumerate(selected):
            tasks.append(asyncio.create_task(_fetch_one(lead, rank_idx)))
            if (rank_idx + 1) % 8 == 0:
                # Let timers, cancellations and SQLite completions run during large admissions.
                await asyncio.sleep(0)
        if tasks:
            await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await active_client.release()

    final_tel = _build_telemetry_snapshot(
        wave=wave, max_waves=max_waves, phase="wave_complete",
        queries_dispatched=queries_dispatched, requests_dispatched=budget.used, request_budget=budget, all_leads=telemetry_leads,
        fetched_count=prior_fetched_count + len(pages),
        failed_count=prior_failed_count + len(failed_urls),
        reading_count=0, started_monotonic=started, recent_events=recent_events,
        time_to_first_page_ms=ttfp_ms, near_duplicates_dropped=active_simhash.dropped,
        pdf_pages_extracted=pdf_extracted, cache_hits=cache_hits,
    )
    await _emit_telemetry(telemetry_callback, final_tel, persist=True)
    return WideWebCrawlResult(
        leads=leads,
        pages=pages,
        telemetry=final_tel,
        wave_summaries=[final_tel.to_dict()],
        failed_urls=failed_urls,
    )


# ---------------------------------------------------------------------------
# Wave-4 Core: True Producer-Consumer Streaming Pipeline (`stream_wide_web_wave`)
# ---------------------------------------------------------------------------


async def stream_wide_web_wave(
    queries: list[str] | list[dict[str, Any]],
    query: str,
    *,
    wave: int = 1,
    max_waves: int = 4,
    target_discovered: int = 260,
    target_fetched_pages: int = 60,
    drain_on_discovery_cap: bool = False,
    max_per_domain: int = 5,
    search_concurrency: int = 12,
    fetch_concurrency: int = 20,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
    max_bytes: int = MAX_FETCH_BYTES,
    max_chars_per_page: int = DEFAULT_MAX_PAGE_CHARS,
    max_snowball_links: int = MAX_SNOWBALL_LINKS,
    tail_grace_seconds: float = 1.5,
    existing_canonical_urls: set[str] | None = None,
    existing_domain_counts: dict[str, int] | None = None,
    prior_leads: list[DiscoveredWebLead] | None = None,
    prior_fetched_count: int = 0,
    prior_failed_count: int = 0,
    prior_queries_dispatched: int = 0,
    prior_discovery_ids: set[str] | None = None,
    prior_discovered_domains: dict[str, int] | None = None,
    already_fetched_domains: dict[str, int] | None = None,
    run_started_monotonic: float | None = None,
    url_cache: dict[str, FetchedWebPage] | None = None,
    browser_fallback: Callable[[str], Awaitable[str | None]] | None = None,
    max_browser_fallbacks: int = MAX_BROWSER_FALLBACKS,
    telemetry_callback: Callable[[dict[str, Any], bool], Any] | None = None,
    client: httpx.AsyncClient | None = None,
    engines: list[str] | None = None,
    max_total_requests: int | None = None,
    deadline_monotonic: float | None = None,
    owner_scope: str | None = None,
    policy_version: str | None = None,
    per_domain_concurrency: int = DEFAULT_PER_DOMAIN_CONCURRENCY,
    _budget: RequestBudget | None = None,
    owner_id: str | None = None,
    session_id: str | None = None,
    network_context: dict[str, Any] | None = None,
    cancel_check: Callable[[], None] | None = None,
    cache: CrawlCache | None = None,
    registry: AdaptiveConcurrencyRegistry | None = None,
    simhash_index: SimHashIndex | None = None,
    engine_overrides: dict[str, Callable[[httpx.AsyncClient, str, str, int, float], Awaitable[list[DiscoveredWebLead]]]] | None = None,
) -> WideWebCrawlResult:
    """True Producer-Consumer streaming crawl wave.

    Search Producers push newly discovered leads immediately into an `asyncio.PriorityQueue`
    so AIMD-controlled Fetch Consumers begin downloading & extracting pages while slower
    engines are still returning, shedding slow tail
    stragglers, dropping SimHash near-duplicates, extracting streaming PDFs, and snowballing
    up to 20 Hop-1 primary links directly into the active fetch pipeline.
    """
    budget = _budget or RequestBudget(max_total_requests, deadline_monotonic, owner_id=owner_id, session_id=session_id)
    await refresh_kill_switches()
    owner_scope = owner_scope or owner_id
    policy_version = policy_version or (network_context or {}).get("policy_id")
    extraction_sem = asyncio.Semaphore(1)
    started = run_started_monotonic if run_started_monotonic is not None else time.monotonic()
    initial_terms = len(budget.query_terms)
    base_leads = list(prior_leads or ())
    normalized = [_normalize_query_spec(q) for q in queries]
    normalized = [(q, f) for q, f in normalized if q]
    if network_context is not None:
        for q_text, _ in normalized:
            _authorize_network_egress(q_text, network_context, operation="search")

    if not normalized:
        empty_tel = _build_telemetry_snapshot(
            wave=wave, max_waves=max_waves, phase="wave_complete",
            queries_dispatched=prior_queries_dispatched, requests_dispatched=budget.used, request_budget=budget, all_leads=base_leads,
            fetched_count=prior_fetched_count, failed_count=prior_failed_count,
            reading_count=0, started_monotonic=started, recent_events=[],
        )
        return WideWebCrawlResult(leads=[], pages=[], telemetry=empty_tel, wave_summaries=[empty_tel.to_dict()])

    active_cache = cache if cache is not None else get_crawl_cache()
    active_registry = registry if registry is not None else get_concurrency_registry()
    active_simhash = simhash_index if simhash_index is not None else SimHashIndex()
    in_run_cache = url_cache if url_cache is not None else {}
    engine_map = {**_ENGINE_REGISTRY, **(engine_overrides or {})}
    allowed_engines = list(engines) if engines is not None else available_search_engines()

    query_tokens = set(_bilingual_tokens(query))
    years = requested_years(query)

    def period_rank(lead):
        # Index dates are only retrieval hints. A paper's title page or
        # retained text must still establish any publication or deployment date.
        if not years:
            return 0
        value = str(lead.published_at or "")[:4]
        if not (len(value) == 4 and value.isascii() and value.isdigit()):
            if lead.engine != "usenix":
                return 0
            match = re.search(r"/conference/[a-z-]+(\d{2})/presentation/", lead.canonical_url, re.I)
            if not match:
                return 0
            value = "20" + match[1]
        year = int(value)
        if years[0] <= year <= years[1]:
            return 1
        # Earlier baselines are more useful than later retrospectives.
        return -1 if year < years[0] else -2

    seen_urls: set[str] = set(existing_canonical_urls or ())
    def by_site(counts):
        result = Counter()
        for host, count in (counts or {}).items():
            result[source_site(host)] += count
        return result

    discovered_domain_counts = by_site(existing_domain_counts)
    fetched_domain_counts = by_site(already_fetched_domains)
    planned_total = sum(fetched_domain_counts.values()) + target_fetched_pages
    # Keep enough room for later independent sources in hundred-page runs.
    # This is a scheduling goal only. The final wave releases every unused
    # reservation without increasing the page, request or per-site ceilings.
    large_run = planned_total > 120
    # Earlier discoveries are a scheduling hint, never a per-site quota or
    # evidence of a network failure. After two full early shares (4 each)
    # without a retained page, try two new leads before draining the rest.
    low_yield_sites = set()
    if large_run and fetched_domain_counts and prior_discovered_domains:
        low_yield_sites = {
            site for site, count in by_site(prior_discovered_domains).items()
            if count >= 8 and not fetched_domain_counts[site]
        }
    site_goal = min(80, planned_total // 2) if planned_total >= 100 else 0
    if large_run:
        # Try for a broader spread on multi-hundred page runs. Release
        # unfilled reservations at the last wave, never the per-site caps.
        site_goal = max(site_goal, min(100, planned_total * 3 // 8))
    releasing_standbys = False
    reading_sites = Counter()
    allocated = fetched_domain_counts.copy()
    # Keep every discovery in seen_urls. Only retained originals and actual
    # reads may suppress a PDF independently linked by a later landing page.
    accepted_urls = set(seen_urls)
    for lead in base_leads:
        if lead.status != "fetched":
            accepted_urls.discard(lead.canonical_url)
            accepted_urls.discard(lead.metadata.get("landing_url"))
    # A failed URL can also occur as a later successful redirect target.
    accepted_urls.update(lead.canonical_url for lead in base_leads if lead.status == "fetched")

    def site_allowance(site):
        # A preprint aggregator is useful, but extra slots in a larger
        # review should go to original publishers and engineering sources.
        return min(10, max_per_domain) if large_run and site == "arxiv.org" else max_per_domain

    def site_limit_reached(host):
        site = source_site(host)
        return fetched_domain_counts[site] >= site_allowance(site)

    enqueued_facet_counts: Counter[str] = Counter()
    seen_title_sigs: list[frozenset[str]] = []

    wave_leads: list[DiscoveredWebLead] = []
    pages: list[FetchedWebPage] = []
    failed_urls: dict[str, str] = {}
    recent_events: list[dict[str, Any]] = []

    def final_wave():
        # The minimum batch size can spend the whole remaining discovery
        # allowance early. An undersubscribed batch still has a next wave.
        return wave >= max_waves or (
            large_run and drain_on_discovery_cap and len(wave_leads) >= target_discovered
        )

    reading_now = 0
    completed_fetches = 0
    enqueued_fetches = 0
    snowball_enqueued = 0
    pdf_extracted = 0
    cache_hits = 0
    browser_used = 0
    stragglers_shed = 0
    ttfp_ms: int | None = None
    last_emit = time.monotonic()
    emit_lock = asyncio.Lock()

    browser_budget = min(MAX_BROWSER_FALLBACKS, max(0, int(max_browser_fallbacks)))
    max_fetch_attempts = max(target_fetched_pages, target_discovered)
    fetch_queue: asyncio.PriorityQueue[tuple[float, int, DiscoveredWebLead | None]] = asyncio.PriorityQueue()
    seq_counter = 0

    search_sem = asyncio.Semaphore(max(1, int(search_concurrency)))
    fetch_sem = asyncio.Semaphore(max(1, int(fetch_concurrency)))
    # Keep slow hosts on their own limiters. A separate wave window ramps
    # up on healthy downloads and backs off under sustained resource pressure.
    # A remaining read is a success target, not a connection limit. When
    # many URLs fail, keep a bounded number of alternative sites in flight.
    # The commit path rechecks both the final host and the exact page cap.
    attempts = target_fetched_pages
    if large_run:
        # On a sparse refill, a few failing hosts can occupy every slot
        # even while unrelated origins are ready. Restore at most the
        # normal 12-reader window after a low-yield wave. The per-host,
        # request, configured concurrency and acceptance caps still apply.
        low_yield = prior_failed_count >= max(40, 10 * prior_fetched_count)
        attempts = min(max_fetch_attempts, max(12 if low_yield else 4, target_fetched_pages * 3))
    ceiling = max(1, min(32, int(fetch_concurrency), attempts))
    if large_run and budget.resolver_window is None:
        # Share pressure across indexes and readers in this sweep only. The
        # original per-site, per-engine and per-wave limits still apply.
        capacity = max(1, int(search_concurrency)) + min(32, max(1, int(fetch_concurrency)))
        budget.resolver_window = AIMDLimiter(initial_limit=capacity, min_limit=min(4, capacity),
                                             max_limit=capacity, additive_step=0.25)
    window = AIMDLimiter(initial_limit=16 if large_run else ceiling, min_limit=min(12, ceiling),
                         max_limit=ceiling, fast_latency_ms=3000, slow_latency_ms=7500,
                         decrease_factor=0.85)
    browser_sem = asyncio.Semaphore(2)
    active_client = _ClientLease(
        client, timeout=fetch_timeout, max_connections=max(32, fetch_concurrency * 2),
        publication_slots=min(2, ceiling) if large_run else 1,
    )

    # Defer the tail of a stalled host, without cancelling in-flight I/O.
    # The last wave drains these original lead records within the same budget.
    draining = False
    last_read_at = time.monotonic()
    quiet_period = max(1.25 * fetch_timeout, 3 * tail_grace_seconds)
    attempted_sites = Counter()
    last_emitted_count = 0

    async def _push_telemetry(*, force: bool = False, phase: str = "fetching", persist: bool = False) -> None:
        nonlocal last_emit, last_emitted_count
        if telemetry_callback is None:
            return
        now = time.monotonic()
        if not force and (now - last_emit < DEFAULT_TELEMETRY_INTERVAL_S) and completed_fetches - last_emitted_count < DEFAULT_TELEMETRY_PAGE_STEP:
            return
        async with emit_lock:
            now2 = time.monotonic()
            if not force and (now2 - last_emit < DEFAULT_TELEMETRY_INTERVAL_S) and completed_fetches - last_emitted_count < DEFAULT_TELEMETRY_PAGE_STEP:
                return
            last_emit = now2
            last_emitted_count = completed_fetches
            del recent_events[:-32]
            all_tel_leads = [*base_leads, *wave_leads]
            open_engines = [
                eng for eng, info in active_registry.engine_breaker.snapshot().items()
                if info.get("state") == "open"
            ]
            tel = _build_telemetry_snapshot(
                wave=wave, max_waves=max_waves, phase=phase,
                queries_dispatched=prior_queries_dispatched + len(budget.query_terms) - initial_terms, requests_dispatched=budget.used, request_budget=budget,
                all_leads=all_tel_leads,
                fetched_count=prior_fetched_count + len(pages),
                failed_count=prior_failed_count + len(failed_urls),
                reading_count=reading_now, started_monotonic=started,
                recent_events=recent_events, time_to_first_page_ms=ttfp_ms,
                near_duplicates_dropped=active_simhash.dropped,
                snowball_enqueued=snowball_enqueued, pdf_pages_extracted=pdf_extracted,
                cache_hits=cache_hits, stragglers_shed=stragglers_shed,
                circuit_open_engines=open_engines,
            )
            await _emit_telemetry(telemetry_callback, tel, persist=persist)

    # Reserve only a few positions per host on the shared queue. Waiting for
    # a single site's limiter must not tie up every download worker.
    slots: Counter[str] = Counter()
    waiting = defaultdict(list)
    seen_title_sigs.extend(title_shingle_signature(l.title) for l in base_leads if l.status == "fetched")

    def submit(entry):
        host = source_site(entry[2].domain)
        if slots[host] >= max(1, per_domain_concurrency):
            heapq.heappush(waiting[host], entry)
        else:
            slots[host] += 1
            fetch_queue.put_nowait(entry)

    def _admit_lead(lead: DiscoveredWebLead, *, is_snowball: bool = False) -> bool:
        nonlocal seq_counter, enqueued_fetches, snowball_enqueued
        site = source_site(lead.domain)
        if is_snowball and (snowball_enqueued >= max_snowball_links or enqueued_fetches >= max_fetch_attempts
                            or len(pages) >= target_fetched_pages or fetched_domain_counts[site] >= site_allowance(site)):
            return False
        # A reference consumes a discovery slot too. Do not record
        # unqueueable leads as seen and silently lose them on the next wave.
        if len(wave_leads) >= target_discovered:
            return False
        if lead.canonical_url in seen_urls:
            return False
        if (discovered_domain_counts[site] >= site_allowance(site) * 3
                or fetched_domain_counts[site] >= site_allowance(site)):
            return False
        sig = title_shingle_signature(lead.title)
        if lead.title != lead.domain and _is_near_duplicate_title(sig, seen_title_sigs):
            return False

        seen_urls.add(lead.canonical_url)
        discovered_domain_counts[site] += 1
        lead.score = _score_lead_online(
            lead, query_tokens,
            domain_used=allocated[site],
            facet_used=enqueued_facet_counts[lead.facet],
        )
        # Prioritize the requested period without losing older baselines.
        if years:
            lead.score += 0.25 * period_rank(lead)
        elif lead.published_at and lead.published_at[:4].isdigit() and lead.published_at[:4] in query:
            lead.score += 0.25
        if lead.facet == "publication_lookup" and lead.query.lower() in lead.title.lower():
            lead.score += 0.5
        wave_leads.append(lead)

        if (site in low_yield_sites and allocated[site] >= 2
                and not is_snowball and lead.facet != "publication_lookup"):
            lead.status = "skipped"
            lead.metadata["standby"] = True
            return True

        # Immediately enqueue into streaming consumer queue while budget remains.
        if (
            len(pages) < target_fetched_pages
            and enqueued_fetches < max_fetch_attempts
            and fetched_domain_counts[site] < site_allowance(site)
        ):
            lead.status = "queued"
            enqueued_fetches += 1
            enqueued_facet_counts[lead.facet] += 1
            if is_snowball:
                snowball_enqueued += 1
            seq_counter += 1
            # Include outstanding jobs. At the start of a burst no site
            # has finished a read yet. Give new sites a turn before repeats.
            priority = allocated[site] - lead.score
            allocated[site] += 1
            submit((priority, seq_counter, lead))
            return True
        lead.status = "skipped"
        return True

    async def _read_with_window(lead, **kwargs):
        async with window.acquire("read"):
            result = await _fetch_and_extract_single_lead(lead, **kwargs)
            page, err, _, cached = result
            if large_run and not cached:
                if page:
                    window.record_success("read", page.fetch_ms)
                elif err in {"http_status_429", "http_status_503", "PoolTimeout"}:
                    window.record_throttle("read")
            return result

    async def _consumer_worker(worker_id: int) -> None:
        nonlocal reading_now, completed_fetches, browser_used, pdf_extracted, cache_hits, ttfp_ms, last_read_at
        while True:
            _, _, lead = await fetch_queue.get()
            site = source_site(lead.domain) if lead is not None else None
            try:
                if lead is None:
                    return
                if len(pages) >= target_fetched_pages or fetched_domain_counts[site] >= site_allowance(site):
                    lead.status = "skipped"
                    continue

                if (large_run and draining and not final_wave() and attempted_sites[site] >= 2
                        and reading_now + fetch_queue.qsize() < max(2, ceiling // 4)
                        and time.monotonic() - last_read_at >= quiet_period):
                    lead.status = "skipped"
                    lead.metadata["standby"] = True
                    lead.metadata["slow_tail"] = True
                    continue
                if not releasing_standbys and site_goal and (fetched_domain_counts[site] or reading_sites[site]):
                    # In-flight reads can still fail. Only a confirmed new
                    # site releases its reserved place to a familiar site.
                    free_slots = target_fetched_pages - len(pages) - reading_now
                    needed_sites = max(0, site_goal - len(fetched_domain_counts))
                    if needed_sites > 0 and free_slots <= needed_sites:
                        lead.status = "skipped"
                        lead.metadata["standby"] = True
                        continue
                if lead.title != lead.domain and _is_near_duplicate_title(
                        title_shingle_signature(lead.title), seen_title_sigs):
                    lead.status = "skipped"
                    continue

                lead.status = "fetching"
                reading_now += 1
                reading_sites[site] += 1
                attempted_sites[site] += 1
                allow_fb = browser_fallback is not None and browser_used < browser_budget and lead.score >= 0.45
                can_snowball = (
                    snowball_enqueued < max_snowball_links
                    and lead.engine != "snowball_hop1" and not lead.metadata.get("hop")
                    and (lead.score >= 0.25 or lead.metadata.get("is_pdf") or lead.facet == "academic")
                )
                try:
                    page, err, out_links, was_cache = await _read_with_window(
                        lead,
                        active_client=active_client,
                        active_cache=active_cache,
                        active_registry=active_registry,
                        global_sem=fetch_sem,
                        browser_sem=browser_sem,
                        browser_fallback=browser_fallback,
                        allow_browser_fallback=allow_fb,
                        fetch_timeout=fetch_timeout,
                        max_bytes=max_bytes,
                        max_chars_per_page=max_chars_per_page,
                        url_cache=in_run_cache,
                        owner_id=owner_id,
                        session_id=session_id,
                        network_context=network_context,
                        cancel_check=cancel_check,
                        budget=budget, owner_scope=owner_scope, policy_version=policy_version,
                        per_domain_concurrency=per_domain_concurrency, extraction_sem=extraction_sem,
                        extract_snowball=can_snowball, retained_urls=accepted_urls,
                        site_limit_reached=site_limit_reached,
                    )
                    if page is None and err in {"publication_site_limit", "publication_already_read"}:
                        lead.status = "skipped"
                        continue
                    # The publication PDF or redirect may be on another
                    # site. Commit against its final URL before SimHash so
                    # a refused mirror cannot suppress an eligible source.
                    if page is not None and (
                        page.lead.canonical_url in accepted_urls
                        or site_limit_reached(page.lead.domain)
                    ):
                        lead.status = "skipped"
                        continue
                    if page is not None and (page.coverage != "full_text" or page.status_code != 200
                                             or len(page.content) < 300
                                             or not content_matches(query, lead.query, page.content, title=page.lead.title)):
                        page, err = None, "not_substantive_or_irrelevant"
                    if page is not None:
                        if page.extractor == "browser_fallback":
                            browser_used += 1
                        if page.extractor == "pdf_stream":
                            pdf_extracted += int(page.lead.metadata.get("pdf_pages") or 1)
                        if was_cache:
                            cache_hits += 1
                        # A title only reserves the work once it has a
                        # readable body. Concurrent mirrors commit at most once.
                        sig = title_shingle_signature(lead.title) if lead.title != lead.domain else frozenset()
                        fp = int(page.simhash, 16)
                        if (len(pages) >= target_fetched_pages or _is_near_duplicate_title(sig, seen_title_sigs)
                                or not active_simhash.add_if_unique(fp, page.content)):
                            lead.status = "skipped"
                        else:
                            if len(sig) >= 3:
                                seen_title_sigs.append(sig)
                            lead.status = "fetched"
                            accepted_urls.add(page.lead.canonical_url)
                            final_site = source_site(page.lead.domain)
                            fetched_domain_counts[final_site] += 1
                            low_yield_sites.discard(site)
                            low_yield_sites.discard(final_site)
                            pages.append(page)
                            last_read_at = time.monotonic()
                            if ttfp_ms is None:
                                ttfp_ms = int((time.monotonic() - started) * 1000)
                            recent_events.append({
                                "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                                "status": "fetched", "engine": lead.engine, "facet": lead.facet,
                                "fetch_ms": page.fetch_ms, "extractor": page.extractor,
                            })
                            if large_run:
                                from app.evidence_selection import stream_reading_focus
                                lead.metadata["reading_focus"] = await asyncio.to_thread(
                                    stream_reading_focus, page.content, query)
                            if owner_scope and policy_version and not was_cache:
                                await active_cache.index_page(page, owner_scope=owner_scope, policy_version=policy_version)
                            # 1-hop primary-source link snowballing into the live queue.
                            if out_links and snowball_enqueued < max_snowball_links and len(pages) < target_fetched_pages:
                                # Spread the bounded reference allowance over
                                # parents and prefer as yet unrepresented hosts.
                                linked_sites = set()
                                for sb_url, sb_title in out_links:
                                    target_site = source_site(urlsplit(sb_url).hostname or "")
                                    if (not target_site or target_site == source_site(lead.domain)
                                            or target_site in linked_sites or allocated[target_site] >= 2):
                                        continue
                                    if len(linked_sites) >= 4:
                                        break
                                    if snowball_enqueued >= max_snowball_links:
                                        break
                                    sb_lead = _make_lead(
                                        raw_url=sb_url,
                                        title=sb_title,
                                        snippet=f"Primary source linked from {lead.domain}: {lead.title}",
                                        engine="snowball_hop1",
                                        query=query,
                                        wave=wave,
                                        facet="primary_snowball",
                                        metadata={"parent_url": lead.canonical_url, "hop": 1},
                                    )
                                    if sb_lead is not None and _admit_lead(sb_lead, is_snowball=True):
                                        linked_sites.add(target_site)
                    else:
                        lead.status = "failed"
                        failed_urls[lead.canonical_url] = err or "fetch_failed"
                        recent_events.append({
                            "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                            "status": "failed", "engine": lead.engine, "facet": lead.facet,
                            "error": err or "fetch_failed",
                        })
                finally:
                    reading_now = max(0, reading_now - 1)
                    reading_sites[site] -= 1
                    if not reading_sites[site]:
                        del reading_sites[site]
                    completed_fetches += 1
                    await _push_telemetry(force=False, phase="fetching", persist=False)
            finally:
                if site:
                    slots[site] -= 1
                    if waiting[site]:
                        submit(heapq.heappop(waiting[site]))
                fetch_queue.task_done()

    async def _query_index(engine_name: str, query_text: str, facet_name: str) -> list[DiscoveredWebLead]:
        nonlocal cache_hits
        batch, shared = await _search_engine_batch(
            engine_name, query_text, facet_name, engine_map=engine_map, lease=active_client,
            cache=active_cache, registry=active_registry, semaphore=search_sem, wave=wave,
            timeout=fetch_timeout, budget=budget, owner_scope=owner_scope, policy_version=policy_version,
            check_control=lambda: _check_cooperative_control(
                owner_id=owner_id, session_id=session_id, cancel_check=cancel_check,
            ),
        )
        cache_hits += int(shared)
        return batch

    # Stream an initial share per index while the others are still working.
    # Backfill unclaimed capacity after the last producer so a slow publisher
    # has a chance even when an aggregator returns hundreds of URLs at once.
    initial_share = max(1, target_discovered // 6)
    early_by_engine = Counter()
    early_by_site = Counter()
    pending: dict[str, list[DiscoveredWebLead]] = defaultdict(list)
    deferred: dict[str, list[DiscoveredWebLead]] = defaultdict(list)
    outside_period: dict[str, list[DiscoveredWebLead]] = defaultdict(list)
    prioritize_refill = bool(low_yield_sites)
    retries: dict[str, list[DiscoveredWebLead]] = defaultdict(list)
    retry_urls = set()
    reserved_urls = set()
    reserved_sites = Counter()

    def previously_seen(lead):
        if not prior_discovery_ids:
            return False
        from app.data_governance import read_identity
        return read_identity(lead.canonical_url) in prior_discovery_ids

    async def _on_producer_batch(batch: list[DiscoveredWebLead]) -> None:
        if not batch:
            return
        if years:
            batch = sorted(batch, key=period_rank, reverse=True)
        for lead in batch:
            if lead.engine in ("usenix", "msresearch") and lead.facet == "academic" and not content_matches(
                query, lead.query, lead.title, discovery=True
            ):
                continue
            # Some full-text indexes match a phrase in the article body
            # only. These still need the same independent body check.
            if lead.engine not in {"usenix", "msresearch", "hn_references", "publisher", "opencompute", *PRESS_ENGINES} and (lead.title or lead.snippet) and not content_matches(
                query, lead.query, lead.title + " " + lead.snippet, title=lead.title, discovery=True
            ):
                continue
            if lead.canonical_url in seen_urls or lead.canonical_url in reserved_urls:
                continue
            site = source_site(lead.domain)
            if (discovered_domain_counts[site] >= site_allowance(site) * 3
                    or fetched_domain_counts[site] >= site_allowance(site)):
                continue
            # A changed query can reveal a different PDF passage. Keep
            # earlier discoveries eligible after fresh, previously unseen URLs.
            if previously_seen(lead):
                if len(retry_urls) < target_discovered and lead.canonical_url not in retry_urls:
                    retries[lead.engine].append(lead)
                    retry_urls.add(lead.canonical_url)
                continue
            # Keep the bounded pending list open to independent publishers
            # even if this index starts with dozens of same-site results.
            low_priority = site in low_yield_sites and lead.facet != "publication_lookup"
            outside = period_rank(lead) < 0 and lead.facet != "publication_lookup"
            if (outside
                    or early_by_engine[lead.engine] >= initial_share
                    or early_by_site[site] >= min(2 if low_priority else 4, max_per_domain)):
                groups = deferred if low_priority else pending
                if prioritize_refill and outside:
                    groups = outside_period
                group = groups[lead.engine]
                # Different queries to one index finish at different times.
                # At capacity a new publisher may displace a duplicate site,
                # without growing the queue or promoting out-of-period leads.
                if (large_run and len(group) >= target_discovered > len(wave_leads)
                        and not allocated[site] and not reserved_sites[site]):
                    for i in range(len(group) - 1, -1, -1):
                        old = group[i]
                        other = source_site(old.domain)
                        if old.facet == "publication_lookup" or allocated[other] + reserved_sites[other] <= 1:
                            continue
                        if min(0, period_rank(old)) > min(0, period_rank(lead)):
                            continue
                        group.pop(i)
                        reserved_urls.remove(old.canonical_url)
                        reserved_sites[other] -= 1
                        break
                if len(group) < target_discovered:
                    group.append(lead)
                    reserved_urls.add(lead.canonical_url)
                    reserved_sites[site] += 1
            elif _admit_lead(lead):
                early_by_site[site] += 1
                early_by_engine[lead.engine] += 1
        await _push_telemetry(force=False, phase="discovering" if not pages else "fetching", persist=False)

    def _backfill(groups):
        # Smooth out the second round too. Prefer still-unread publishers
        # within each index. A dead or duplicate site cannot block its peers.
        for group in groups.values():
            group.sort(key=lambda lead: (
                min(0, period_rank(lead)),
                -allocated[source_site(lead.domain)],
                period_rank(lead) if years else int(bool(lead.published_at) and str(lead.published_at)[:4] in query),
                _score_lead_online(lead, query_tokens, 0, 0),
            ))
        while groups and len(wave_leads) < target_discovered:
            for engine in list(groups):
                group = groups[engine]
                while group:
                    if _admit_lead(group.pop()):
                        break
                if not group:
                    del groups[engine]
                if len(wave_leads) >= target_discovered:
                    return

    worker_count = ceiling if large_run else min(24, ceiling)
    consumers = [asyncio.create_task(_consumer_worker(i)) for i in range(worker_count)]
    # A date filter often omits institutional copies with missing or earlier
    # metadata. Keep the period-specific search first. Only a broad, under-
    # represented run may issue the original authorized query as a supplement.
    strict_period = re.search(
        r"(?:仅|只|严格)(?:限于?|检索|搜索|收录|采用|查找|选取)|"
        r"\bonly (?:search|include|use|retrieve|consider)\b|\b(?:strictly|exclusively) (?:from|between)\b",
        query, re.I,
    )

    async def _run_search_producer(engine_name, query_text, facet_name, original):
        batch = await _query_index(engine_name, query_text, facet_name)
        if (engine_name == "openaire" and facet_name == "academic" and original != query_text
                and site_goal and not strict_period and not budget.exhausted
                and engine_name not in budget.throttled and len(wave_leads) < target_discovered
                and len(pages) < target_fetched_pages):
            sparse = False
            if large_run and wave >= 3:
                # A dated search may yield only old URLs. Count fresh leads
                # after normal filtering, capped by the space left per site.
                fresh = {item.canonical_url: source_site(item.domain) for item in batch
                         if item.canonical_url not in seen_urls and item.canonical_url not in reserved_urls}
                await _on_producer_batch(batch)
                batch = []
                by_site = Counter(site for url, site in fresh.items()
                                  if url in seen_urls or url in reserved_urls)
                sites = {site for site in by_site if fetched_domain_counts[site] < site_allowance(site)}
                available = sum(min(by_site[site], site_allowance(site) - fetched_domain_counts[site])
                                for site in sites)
                # Supplement only below this query's share of the remaining
                # reading goal. The scheduler still enforces all hard limits.
                sparse = available * len(normalized) < target_fetched_pages - len(pages)
            else:
                sites = {source_site(item.domain) for item in batch}
            if sparse or len(sites.union(fetched_domain_counts)) < site_goal:
                # Release current results to readers before another index
                # request. The same breaker, cache and request budget apply.
                if batch:
                    await _on_producer_batch(batch)
                remaining = None if budget.max_total_requests is None else budget.max_total_requests - budget.used
                if (not budget.exhausted and (remaining is None or remaining > 1)
                        and len(wave_leads) < target_discovered and len(pages) < target_fetched_pages):
                    return await _query_index(engine_name, original, facet_name)
                return []
        return batch

    producers: list[asyncio.Task[list[DiscoveredWebLead]]] = []

    async def _produce_and_drain() -> None:
        nonlocal stragglers_shed, seq_counter, releasing_standbys, draining
        # These built-in indexes return venue records only. Keep
        # aggregators and custom providers eligible for other sites.
        single_site = {"arxiv": "arxiv.org", "usenix": "usenix.org",
                       "nsdi": "usenix.org", "apnet": "sigcomm.org"}
        # Apply task limits before the per-query shortlist. Otherwise a
        # throttled index or a full venue still occupies a discovery slot.
        circuits = active_registry.engine_breaker.snapshot()
        eligible = [
            name for name in allowed_engines
            if name not in budget.throttled and circuits.get(name, {}).get("state") != "open" and (
                name not in single_site or name in (engine_overrides or {})
                or not site_limit_reached(single_site[name]))
        ]
        for idx, (query_text, facet_name) in enumerate(normalized):
            for eng in _engines_for_query(query_text, facet_name, eligible, idx):
                dated = eng == "openalex" or (
                    eng == "openaire" and facet_name in {"engineering_cases", "academic", "technical_deep_dive"})
                term = dated_query(query_text, query) if dated else query_text
                producers.append(asyncio.create_task(_run_search_producer(eng, term, facet_name, query_text)))
        # A transient failure may recover while the next set of indexes
        # is running. Keep the original lead and the shared request budget.
        if large_run and wave > 1 and len(fetched_domain_counts) < site_goal:
            for lead in base_leads:
                reason = lead.metadata.pop("deferred_retry", None)
                if (reason and lead.status == "failed" and not budget.exhausted
                        and not fetched_domain_counts[source_site(lead.domain)]):
                    seq_counter += 1
                    lead.status = "queued"
                    recent_events.append({
                        "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                        "status": "queued", "engine": lead.engine, "facet": lead.facet, "retry_reason": reason,
                    })
                    submit((-lead.score, seq_counter, lead))
        if wave == 1 and owner_scope and policy_version and allowed_engines:
            # A previous read is a lead, never a completed search or a
            # trusted fact. Keep the majority of slots for current discovery.
            recall = min(256, target_discovered // 4, target_fetched_pages // 3)
            records = await active_cache.search_pages(
                query, owner_scope=owner_scope, policy_version=policy_version,
                limit=recall, engines=allowed_engines)
            for record in records[:recall]:
                lead = DiscoveredWebLead.from_dict(record, wave=wave)
                if lead and lead.engine in allowed_engines:
                    lead.query, lead.facet = normalized[0]
                    lead.metadata["indexed"] = True
                    _admit_lead(lead)
        _, stragglers_shed = await gather_with_tail_budget(
            producers, completion_ratio=0.95 if target_discovered >= 60 else 0.80,
            tail_grace_seconds=tail_grace_seconds,
            early_stop_predicate=lambda: len(wave_leads) >= target_discovered and len(pages) >= target_fetched_pages,
            on_result=_on_producer_batch,
            cancel_check=lambda: _check_cooperative_control(owner_id=owner_id, session_id=session_id, cancel_check=cancel_check),
        )
        _backfill(pending)
        _backfill(deferred)
        _backfill(outside_period)
        if len(wave_leads) < target_discovered:
            _backfill(retries)
        draining = True
        await fetch_queue.join()
        # Once fresh candidates have had their turn, give an unrepresented
        # site one more chance before spending its slot on a known site.
        # The normal worker repeats URL, DNS, quota and cancellation checks.
        if len(fetched_domain_counts) < site_goal and len(pages) < target_fetched_pages and not budget.exhausted:
            remaining = target_fetched_pages - len(pages)
            if budget.max_total_requests is not None:
                remaining = min(remaining, budget.max_total_requests - budget.used)
            retried_sites = set()
            for lead in wave_leads:
                if len(retried_sites) >= min(6, remaining):
                    break
                site = source_site(lead.domain)
                reason = failed_urls.get(lead.canonical_url)
                if (site in retried_sites or fetched_domain_counts[site] or lead.status != "failed"
                        or reason not in {"egress_dns_temporary", "ReadTimeout", "ConnectTimeout", "TimeoutError"}):
                    continue
                retried_sites.add(site)
                if large_run and not final_wave():
                    lead.metadata["deferred_retry"] = reason
                    continue
                del failed_urls[lead.canonical_url]
                lead.status = "queued"
                recent_events.append({
                    "url": lead.canonical_url, "domain": lead.domain, "title": lead.title,
                    "status": "queued", "engine": lead.engine, "facet": lead.facet, "retry_reason": reason,
                })
                seq_counter += 1
                submit((-lead.score, seq_counter, lead))
            await fetch_queue.join()
        release_remaining = final_wave()
        reserved = max(0, site_goal - len(fetched_domain_counts))
        if ((release_remaining or large_run and target_fetched_pages - len(pages) > reserved)
                and len(pages) < target_fetched_pages and not budget.exhausted):
            # Failed in-flight attempts free up places. Let workers refill
            # those now, preserving any outstanding new-site reservations.
            releasing_standbys = release_remaining or not reserved
            for lead in (*base_leads, *wave_leads):
                if lead.status != "skipped" or not lead.metadata.get("standby"):
                    continue
                site = source_site(lead.domain)
                if not release_remaining and (lead.metadata.get("slow_tail") or site in low_yield_sites):
                    continue
                del lead.metadata["standby"]
                seq_counter += 1
                lead.status = "queued"
                submit((fetched_domain_counts[site] - lead.score, seq_counter, lead))
            await fetch_queue.join()
        for _ in consumers:
            seq_counter += 1
            fetch_queue.put_nowait((1e9, seq_counter, None))

    # A dead consumer cannot be discovered by Queue.join(). Supervise the
    # coordinator alongside every worker and join all tasks before closing I/O.
    tasks = [asyncio.create_task(_produce_and_drain()), *consumers]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*producers, return_exceptions=True)
        await active_client.release()

    all_tel_leads = [*base_leads, *wave_leads]
    open_engines = [
        eng for eng, info in active_registry.engine_breaker.snapshot().items()
        if info.get("state") == "open"
    ]
    final_tel = _build_telemetry_snapshot(
        wave=wave, max_waves=max_waves, phase="wave_complete",
        queries_dispatched=prior_queries_dispatched + len(budget.query_terms) - initial_terms, requests_dispatched=budget.used, request_budget=budget,
        all_leads=all_tel_leads,
        fetched_count=prior_fetched_count + len(pages),
        failed_count=prior_failed_count + len(failed_urls),
        reading_count=0, started_monotonic=started, recent_events=recent_events,
        time_to_first_page_ms=ttfp_ms, near_duplicates_dropped=active_simhash.dropped,
        snowball_enqueued=snowball_enqueued, pdf_pages_extracted=pdf_extracted,
        cache_hits=cache_hits, stragglers_shed=stragglers_shed,
        circuit_open_engines=open_engines,
    )
    await _emit_telemetry(telemetry_callback, final_tel, persist=True)
    return WideWebCrawlResult(
        leads=wave_leads,
        pages=pages,
        telemetry=final_tel,
        wave_summaries=[final_tel.to_dict()],
        failed_urls=failed_urls,
    )


# ---------------------------------------------------------------------------
# Multi-Wave Stateful Facade (routed through `stream_wide_web_wave` by default)
# ---------------------------------------------------------------------------


def make_sse_telemetry_callback(session_id: str | None) -> Callable[[dict[str, Any], bool], Awaitable[None]] | None:
    """Build a non-blocking SSE callback emitting `web_crawl_wave` events (persist=False on live ticks)."""
    if not session_id:
        return None

    async def _callback(payload: dict[str, Any], persist: bool) -> None:
        from app.observability.sse_manager import get_sse_manager
        sse = get_sse_manager()
        await sse.publish(session_id, "web_crawl_wave", payload, persist=persist)

    return _callback


class WideWebCrawler:
    """Stateful multi-wave streaming crawl coordinator maintaining dedup, SimHash, URL cache & telemetry."""

    def __init__(
        self,
        *,
        session_id: str | None = None,
        owner_id: str | None = None,
        network_context: dict[str, Any] | None = None,
        max_waves: int = 4,
        max_per_domain: int = 5,
        search_concurrency: int = 12,
        fetch_concurrency: int = 20,
        per_domain_concurrency: int = DEFAULT_PER_DOMAIN_CONCURRENCY,
        fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
        engines: list[str] | None = None,
        max_total_requests: int | None = None,
        deadline_monotonic: float | None = None,
        owner_scope: str | None = None,
        policy_version: str | None = None,
        telemetry_callback: Callable[[dict[str, Any], bool], Any] | None = None,
        browser_fallback: Callable[[str], Awaitable[str | None]] | None = None,
        cancel_check: Callable[[], None] | None = None,
        cache: CrawlCache | None = None,
        registry: AdaptiveConcurrencyRegistry | None = None,
        simhash_max_hamming: int = DEFAULT_SIMHASH_MAX_HAMMING,
        max_snowball_links: int = MAX_SNOWBALL_LINKS,
        tail_grace_seconds: float = 1.5,
    ) -> None:
        self.session_id = session_id
        self.owner_id = owner_id
        self.owner_scope = owner_scope or owner_id
        self.policy_version = policy_version
        self.budget = RequestBudget(max_total_requests, deadline_monotonic, owner_id=owner_id, session_id=session_id)
        self.network_context = network_context
        self.max_waves = max(1, int(max_waves))
        self.max_per_domain = max(1, int(max_per_domain))
        self.search_concurrency = max(1, int(search_concurrency))
        self.fetch_concurrency = max(1, int(fetch_concurrency))
        self.per_domain_concurrency = max(1, int(per_domain_concurrency))
        self.fetch_timeout = float(fetch_timeout)
        self.engines = engines
        self.telemetry_callback = telemetry_callback or make_sse_telemetry_callback(session_id)
        self.browser_fallback = browser_fallback
        self.cancel_check = cancel_check
        self.cache = cache if cache is not None else get_crawl_cache()
        self.registry = registry if registry is not None else get_concurrency_registry()
        self.simhash_index = SimHashIndex(max_hamming=simhash_max_hamming)
        self.max_snowball_links = max(0, int(max_snowball_links))
        self.tail_grace_seconds = float(tail_grace_seconds)

        self.started_monotonic = time.monotonic()
        self.all_leads: list[DiscoveredWebLead] = []
        self.all_pages: list[FetchedWebPage] = []
        self.seen_urls: set[str] = set()
        self.retained_domains: Counter[str] = Counter()
        self.domain_counts: Counter[str] = Counter()
        self.url_cache: dict[str, FetchedWebPage] = {}
        self.failed_urls: dict[str, str] = {}
        self.wave_summaries: list[dict[str, Any]] = []
        self.prior_discovery_ids: set[str] = set()
        self.prior_discovered_domains: Counter[str] = Counter()
        self.total_queries_dispatched = 0
        self.last_wave = 0
        self.first_page_ms: int | None = None
        self.total_snowball_enqueued = 0
        self.total_pdf_extracted = 0
        self.total_cache_hits = 0
        self.total_stragglers_shed = 0

    def retain_reads(self, urls: set[str], domains: dict[str, int]) -> None:
        """Exclude accepted versions on replanning without returning or recounting them."""
        self.seen_urls.update(row[0] for url in urls if (row := canonicalize_url(url)))
        self.retained_domains = Counter(domains)

    def constrain_requests(self, max_total_requests, deadline_monotonic, owner_scope, policy_version):
        """Narrow an injected crawler's remaining allowance without resetting earlier waves."""
        if max_total_requests is not None:
            limit = self.budget.used + max_total_requests
            if self.budget.max_total_requests is None or limit < self.budget.max_total_requests:
                self.budget.max_total_requests = limit
        if deadline_monotonic is not None:
            if self.budget.deadline_monotonic is None or deadline_monotonic < self.budget.deadline_monotonic:
                self.budget.deadline_monotonic = deadline_monotonic
        if self.all_leads and ((owner_scope and owner_scope != self.owner_scope)
                               or (policy_version and policy_version != self.policy_version)):
            raise ValueError("crawler_scope_changed")
        self.owner_scope = owner_scope or self.owner_scope
        self.policy_version = policy_version or self.policy_version

    async def run_wave(
        self,
        *,
        wave: int,
        query: str,
        queries: list[str] | list[dict[str, Any]],
        target_discovered: int = 140,
        target_fetched_pages: int = 35,
        drain_on_discovery_cap: bool = False,
        client: httpx.AsyncClient | None = None,
        engine_overrides: dict[str, Callable[[httpx.AsyncClient, str, str, int, float], Awaitable[list[DiscoveredWebLead]]]] | None = None,
    ) -> WideWebCrawlResult:
        self.last_wave = wave
        prior_queries = self.total_queries_dispatched
        prior_leads_snapshot = list(self.all_leads)
        prior_fetched_count = len(self.all_pages)
        prior_failed_count = len(self.failed_urls)
        fetched_domain_counts = self.retained_domains + Counter(p.lead.domain for p in self.all_pages)

        wave_res = await stream_wide_web_wave(
            queries,
            query,
            wave=wave,
            max_waves=self.max_waves,
            target_discovered=target_discovered,
            target_fetched_pages=target_fetched_pages,
            drain_on_discovery_cap=drain_on_discovery_cap,
            max_per_domain=self.max_per_domain,
            search_concurrency=self.search_concurrency,
            fetch_concurrency=self.fetch_concurrency,
            per_domain_concurrency=self.per_domain_concurrency,
            owner_scope=self.owner_scope,
            policy_version=self.policy_version,
            _budget=self.budget,
            fetch_timeout=self.fetch_timeout,
            max_snowball_links=self.max_snowball_links,
            tail_grace_seconds=self.tail_grace_seconds,
            existing_canonical_urls=self.seen_urls,
            existing_domain_counts=dict(self.domain_counts),
            prior_leads=prior_leads_snapshot,
            prior_fetched_count=prior_fetched_count,
            prior_failed_count=prior_failed_count,
            prior_queries_dispatched=prior_queries,
            prior_discovery_ids=self.prior_discovery_ids,
            prior_discovered_domains=self.prior_discovered_domains,
            already_fetched_domains=dict(fetched_domain_counts),
            run_started_monotonic=self.started_monotonic,
            url_cache=self.url_cache,
            browser_fallback=self.browser_fallback,
            telemetry_callback=self.telemetry_callback,
            client=client,
            engines=self.engines,
            owner_id=self.owner_id,
            session_id=self.session_id,
            network_context=self.network_context,
            cancel_check=self.cancel_check,
            cache=self.cache,
            registry=self.registry,
            simhash_index=self.simhash_index,
            engine_overrides=engine_overrides,
        )

        self.total_queries_dispatched = wave_res.telemetry.queries_dispatched
        for lead in wave_res.leads:
            self.seen_urls.add(lead.canonical_url)
            if lead.metadata.get("landing_url"):
                self.seen_urls.add(lead.metadata["landing_url"])
            self.domain_counts[lead.domain] += 1
        self.all_leads.extend(wave_res.leads)
        self.all_pages.extend(wave_res.pages)
        self.failed_urls.update(wave_res.failed_urls)
        # Earlier wave snapshots preserve the attempt. The cumulative
        # view should not list a recovered original as still unavailable.
        for page in wave_res.pages:
            self.failed_urls.pop(page.lead.canonical_url, None)
        if self.first_page_ms is None and wave_res.telemetry.time_to_first_page_ms is not None:
            self.first_page_ms = wave_res.telemetry.time_to_first_page_ms
        self.total_snowball_enqueued += wave_res.telemetry.snowball_enqueued
        self.total_pdf_extracted += wave_res.telemetry.pdf_pages_extracted
        self.total_cache_hits += wave_res.telemetry.cache_hits
        self.total_stragglers_shed += wave_res.telemetry.stragglers_shed

        cum_tel = self.cumulative_telemetry(phase="wave_complete")
        self.wave_summaries.append(cum_tel.to_dict())
        return WideWebCrawlResult(
            leads=list(self.all_leads),
            pages=list(self.all_pages),
            telemetry=cum_tel,
            wave_summaries=list(self.wave_summaries),
            failed_urls=dict(self.failed_urls),
        )

    def cumulative_telemetry(self, *, phase: str = "complete") -> CrawlWaveTelemetry:
        recent = [
            {
                "url": p.lead.canonical_url,
                "domain": p.lead.domain,
                "title": p.lead.title,
                "status": p.lead.status,
                "engine": p.lead.engine,
                "facet": p.lead.facet,
                "fetch_ms": p.fetch_ms,
                "extractor": p.extractor,
            }
            for p in self.all_pages[-32:]
        ]
        if len(recent) < 16:
            extra = [
                {
                    "url": lead.canonical_url,
                    "domain": lead.domain,
                    "title": lead.title,
                    "status": lead.status,
                    "engine": lead.engine,
                    "facet": lead.facet,
                }
                for lead in self.all_leads[-(32 - len(recent)) :]
            ]
            recent = (extra + recent)[-32:]
        open_engines = [
            eng for eng, info in self.registry.engine_breaker.snapshot().items()
            if info.get("state") == "open"
        ]
        return _build_telemetry_snapshot(
            wave=self.last_wave,
            max_waves=self.max_waves,
            phase=phase,
            queries_dispatched=self.total_queries_dispatched, requests_dispatched=self.budget.used, request_budget=self.budget,
            all_leads=self.all_leads,
            fetched_count=len(self.all_pages),
            failed_count=len(self.failed_urls),
            reading_count=0,
            started_monotonic=self.started_monotonic,
            recent_events=recent,
            time_to_first_page_ms=self.first_page_ms,
            near_duplicates_dropped=self.simhash_index.dropped,
            snowball_enqueued=self.total_snowball_enqueued,
            pdf_pages_extracted=self.total_pdf_extracted,
            cache_hits=self.total_cache_hits,
            stragglers_shed=self.total_stragglers_shed,
            circuit_open_engines=open_engines,
        )

    def to_result(self) -> WideWebCrawlResult:
        return WideWebCrawlResult(
            leads=list(self.all_leads),
            pages=list(self.all_pages),
            telemetry=self.cumulative_telemetry(phase="complete"),
            wave_summaries=list(self.wave_summaries),
            failed_urls=dict(self.failed_urls),
        )
