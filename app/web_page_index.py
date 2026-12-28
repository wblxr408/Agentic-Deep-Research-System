"""Local lexical discovery over admitted public bodies in the crawl cache.

Only the crawler admits pages. The index stores small, untrusted leads and
scoped term fingerprints. It cannot return text, permissions or past receipts.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import sqlite3
from typing import TYPE_CHECKING, Iterable

from app.web_focus import source_site

if TYPE_CHECKING:
    from app.wide_web_crawler import FetchedWebPage


def install(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS web_pages (
            id INTEGER PRIMARY KEY,
            cache_key TEXT NOT NULL UNIQUE,
            scope TEXT NOT NULL, engine TEXT NOT NULL, site TEXT NOT NULL,
            lead_json TEXT NOT NULL, logical_bytes INTEGER NOT NULL,
            expires_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS web_pages_expiry ON web_pages(expires_at);
        CREATE TABLE IF NOT EXISTS web_terms (
            term BLOB NOT NULL, page_id INTEGER NOT NULL, weight INTEGER NOT NULL,
            PRIMARY KEY (term, page_id)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS web_terms_page ON web_terms(page_id);
        CREATE TRIGGER IF NOT EXISTS web_pages_deleted AFTER DELETE ON web_pages
        BEGIN
            DELETE FROM web_terms WHERE page_id=OLD.id;
        END;
        CREATE TRIGGER IF NOT EXISTS web_body_deleted AFTER DELETE ON crawl_cache_entries
        WHEN OLD.namespace='url'
        BEGIN
            DELETE FROM web_pages WHERE cache_key=OLD.cache_key;
        END;
        CREATE TRIGGER IF NOT EXISTS web_body_changed AFTER UPDATE OF payload_json ON crawl_cache_entries
        WHEN OLD.namespace='url'
        BEGIN
            DELETE FROM web_pages WHERE cache_key=OLD.cache_key;
        END;
    """)


_TOKENS = re.compile(r"[a-z][a-z0-9]{1,34}|[\u3400-\u9fff]+")
_STOP = frozenset("a an the and for with of to in by is that this on from or as are at it "
                  "was we which be have has were can how what when about between".split())


def _terms(text: str) -> Iterable[str]:
    for match in _TOKENS.finditer(text.lower()):
        word = match.group()
        if word.isascii():
            if word not in _STOP:
                yield word
        else:
            for pos in range(len(word) - 1):
                yield word[pos:pos + 2]


def _token(scope: str, word: str) -> bytes:
    return hashlib.sha256((scope + word).encode()).digest()[:16]


def public_body(url: str, payload: dict) -> bool:
    """Protect both new writes and exact-URL reads of pre-index cache rows."""
    from app.data_governance import classify_source, sensitive_url
    from app.wide_web_crawler import canonicalize_url

    try:
        final = payload.get("final_url") or url
        target = canonicalize_url(url)
        extractor = payload.get("extractor", "http_fast")
        governance = payload.get("data_governance") or {}
        if (not target or target != canonicalize_url(final) or sensitive_url(url) or sensitive_url(final)
                or payload.get("coverage", "full_text") != "full_text"
                or payload.get("status_code", 200) != 200
                or extractor not in {"http_fast", "browser_fallback", "pdf_stream", "cache_hit"}
                or not isinstance(payload.get("content"), str) or not payload["content"].strip()
                or governance.get("data_class", "public") != "public"):
            return False
        decision = classify_source(
            backend=f"wide_web:cache:{extractor}", channel="web", url=final,
            content=f"{payload.get('title') or ''}\n{payload['content']}",
            declared=payload.get("data_class"),
        )
        return decision["data_class"] == "public"
    except (ValueError, TypeError, AttributeError):
        return False


def prepare(page: FetchedWebPage, scope: str) -> tuple[str, str, dict[bytes, int]] | None:
    """Classify the complete source before indexing a bounded text sample."""
    from app.data_governance import classify_source, sensitive_url
    from app.security.egress import validate_egress_url
    from app.wide_web_crawler import canonicalize_url

    lead = page.lead
    url = lead.canonical_url
    if (lead.status != "fetched" or page.coverage != "full_text" or page.status_code != 200
            or page.integrity != "untrusted_external" or page.extractor == "snippet"
            or len(page.content) < 300 or lead.metadata.get("landing_url")
            or not lead.engine or len(lead.engine) > 64 or len(url) > 4096
            or sensitive_url(lead.url) or canonicalize_url(lead.url) != (url, lead.domain)):
        return None
    validate_egress_url(url, require_https=True, resolve=False)
    title = lead.title[:300]
    classification = classify_source(
        backend=f"wide_web:{lead.engine}:{page.extractor}", channel="web", url=url,
        content=title + "\n" + page.content, declared=lead.metadata.get("data_class"),
    )
    if classification["data_class"] != "public":
        return None

    # Weight titles higher than repeated body terms. Limit both the work per
    # page and the number of postings an arbitrary external page can create.
    weights = Counter(_terms(page.content[:16000]))
    terms = {_token(scope, word): min(count, 4) for word, count in weights.most_common(128)}
    terms.update({_token(scope, word): 5 for word in _terms(title)})
    if not terms:
        return None
    lead_json = json.dumps({
        "url": url, "domain": lead.domain, "title": title, "engine": lead.engine,
        "metadata": {"integrity": "untrusted_external", "indexed": True},
    }, ensure_ascii=False, separators=(",", ":"))
    return lead_json, source_site(lead.domain), terms


def store(conn: sqlite3.Connection, *, key: str, scope: str, page: FetchedWebPage,
          prepared: tuple[str, str, dict[bytes, int]], now: float, oldest: float,
          max_rows: int, max_bytes: int) -> bool:
    """Bind the posting to the *same* URL body under the writer transaction."""
    from app.data_governance import sensitive_url
    from app.wide_web_crawler import canonicalize_url

    lead_json, site, terms = prepared
    row = conn.execute("""
        SELECT payload_json, expires_at FROM crawl_cache_entries
        WHERE namespace='url' AND cache_key=? AND expires_at>? AND created_at>? AND created_at<=?
    """, (key, now, oldest, now)).fetchone()
    if not row:
        return False
    serialized, expiry = row
    body = json.loads(serialized)
    final_url = body.get("final_url") or ""
    if (body.get("coverage") != "full_text" or body.get("content") != page.content
            or body.get("status_code") != 200 or sensitive_url(final_url)
            or canonicalize_url(final_url) != (page.lead.canonical_url, page.lead.domain)):
        return False
    # Logical byte budget includes the referenced body and an allowance for
    # both copies of each posting in SQLite. No second copy of the body.
    cost = len(serialized.encode()) + len(lead_json.encode()) + 512 + len(terms) * 64
    if cost > max_bytes:
        return False
    conn.execute("DELETE FROM web_pages WHERE expires_at<=?", (now,))
    cursor = conn.execute("""
        INSERT INTO web_pages(cache_key,scope,engine,site,lead_json,logical_bytes,expires_at)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO NOTHING
    """, (key, scope, page.lead.engine, site, lead_json, cost, expiry))
    if cursor.rowcount:
        conn.executemany("INSERT INTO web_terms(term,page_id,weight) VALUES(?,?,?)",
                         ((word, cursor.lastrowid, weight) for word, weight in terms.items()))
    count, total = conn.execute("SELECT count(*),sum(logical_bytes) FROM web_pages").fetchone()
    if count > max_rows or total > max_bytes:
        conn.execute("""
            DELETE FROM web_pages WHERE id IN (
                SELECT id FROM (
                    SELECT id, row_number() OVER (ORDER BY id DESC) AS n,
                           sum(logical_bytes) OVER (ORDER BY id DESC) AS used
                    FROM web_pages
                ) WHERE n>? OR used>?
            )
        """, (max_rows, max_bytes))
    return True


def search(conn: sqlite3.Connection, *, query: str, scope: str, now: float, oldest: float,
           limit: int, engines: Iterable[str] | None) -> list[dict]:
    tokens = [_token(scope, word) for word in list(dict.fromkeys(_terms(query[:4096])))[:48]]
    allowed = None if engines is None else list(dict.fromkeys(engines))[:128]
    if not tokens or allowed == [] or limit <= 0:
        return []
    engine_filter = "" if allowed is None else "AND p.engine IN (" + ",".join("?" * len(allowed)) + ")"
    # Check policy, engine and both TTLs before ranking. First take the best
    # result per site, then successive rounds in relevance and freshness order.
    rows = conn.execute(f"""
        WITH matched AS (
            SELECT p.id, p.site, c.created_at, count(*) AS hits, sum(t.weight) AS score
            FROM web_terms t JOIN web_pages p ON p.id=t.page_id
            JOIN crawl_cache_entries c ON c.namespace='url' AND c.cache_key=p.cache_key
            WHERE t.term IN ({','.join('?' * len(tokens))}) AND p.scope=?
              AND c.expires_at>? AND c.created_at>? AND c.created_at<=? {engine_filter}
            GROUP BY p.id
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY site ORDER BY hits DESC, score DESC, created_at DESC, id DESC
            ) AS site_rank FROM matched
        )
        SELECT p.lead_json FROM ranked r JOIN web_pages p ON p.id=r.id
        ORDER BY site_rank, hits DESC, score DESC, created_at DESC, r.id DESC LIMIT ?
    """, (*tokens, scope, now, oldest, now, *(allowed or []), min(limit, 512)))
    return [json.loads(row[0]) for row in rows]
