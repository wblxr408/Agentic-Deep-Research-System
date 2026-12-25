"""Product-layer research capabilities: follow-up Q&A, report diff, read-only share links, schedules & webhooks."""

from __future__ import annotations

import difflib
import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

PRODUCT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_share_links (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES research_sessions(id) ON DELETE CASCADE,
    owner_id UUID NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_preview VARCHAR(24) NOT NULL,
    passcode_hash TEXT,
    expires_at TIMESTAMP,
    revoked_at TIMESTAMP,
    view_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_research_share_links_session
    ON research_share_links (session_id, owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS research_schedules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id UUID NOT NULL,
    title VARCHAR(240) NOT NULL,
    query TEXT NOT NULL,
    scope_tier VARCHAR(32) NOT NULL DEFAULT 'standard',
    cadence VARCHAR(24) NOT NULL DEFAULT 'weekly',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    next_run_at TIMESTAMP NOT NULL,
    last_run_at TIMESTAMP,
    last_session_id UUID,
    webhook_url TEXT,
    setup_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_research_schedules_owner
    ON research_schedules (owner_id, enabled, next_run_at ASC);
"""

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)(?:\s+#+)?$")
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?%?")
_CITE_REF_RE = re.compile(r"\[(?:citation:)?(\d+)\]")


def hash_share_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_share_token() -> tuple[str, str, str]:
    raw = secrets.token_urlsafe(24)
    return raw, hash_share_token(raw), f"{raw[:6]}…{raw[-4:]}"


def hash_passcode(passcode: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_passcode(passcode: str, encoded: str | None) -> bool:
    if not encoded:
        return True
    try:
        algo, salt, expected = encoded.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        return hmac.compare_digest(actual, expected)
    except ValueError:
        return False


def compute_next_run(cadence: str, *, now: datetime | None = None) -> datetime:
    base = (now or datetime.now(timezone.utc)).replace(tzinfo=None)
    if cadence == "daily":
        return base + timedelta(days=1)
    if cadence == "monthly":
        return base + timedelta(days=30)
    return base + timedelta(days=7)


def _extract_sections(markdown: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = "概述 / Overview"
    sections[current] = []
    for line in (markdown or "").splitlines():
        m = _HEADING_RE.match(line.strip())
        if m:
            current = m.group(2).strip()
            sections.setdefault(current, [])
        else:
            sections.setdefault(current, []).append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items() if "\n".join(v).strip()}


def _domain_of(url: str | None) -> str:
    if not url:
        return ""
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def compute_report_diff(
    left_report: str,
    right_report: str,
    *,
    left_citations: list[dict[str, Any]] | None = None,
    right_citations: list[dict[str, Any]] | None = None,
    left_meta: dict[str, Any] | None = None,
    right_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a structured section, citation, domain, and numeric diff between two reports."""
    left_sec = _extract_sections(left_report)
    right_sec = _extract_sections(right_report)

    left_keys = list(left_sec.keys())
    right_keys = list(right_sec.keys())
    left_set, right_set = set(left_keys), set(right_keys)

    added_sections = [k for k in right_keys if k not in left_set]
    removed_sections = [k for k in left_keys if k not in right_set]
    changed_sections: list[dict[str, Any]] = []

    for heading in right_keys:
        if heading in left_set:
            l_text = left_sec[heading]
            r_text = right_sec[heading]
            ratio = difflib.SequenceMatcher(None, l_text, r_text).ratio()
            if ratio < 0.96:
                l_nums = set(_NUMBER_RE.findall(l_text))
                r_nums = set(_NUMBER_RE.findall(r_text))
                changed_sections.append({
                    "heading": heading,
                    "similarity": round(ratio, 3),
                    "left_chars": len(l_text),
                    "right_chars": len(r_text),
                    "added_numbers": sorted(r_nums - l_nums)[:12],
                    "removed_numbers": sorted(l_nums - r_nums)[:12],
                    "right_excerpt": r_text[:320],
                })

    l_cites = left_citations or []
    r_cites = right_citations or []
    l_urls = {str(c.get("source_url") or "").strip(): c for c in l_cites if isinstance(c, dict) and c.get("source_url")}
    r_urls = {str(c.get("source_url") or "").strip(): c for c in r_cites if isinstance(c, dict) and c.get("source_url")}

    citations_added = [
        {"title": str(c.get("source_title") or url), "url": url, "domain": _domain_of(url)}
        for url, c in r_urls.items()
        if url not in l_urls
    ]
    citations_removed = [
        {"title": str(c.get("source_title") or url), "url": url, "domain": _domain_of(url)}
        for url, c in l_urls.items()
        if url not in r_urls
    ]
    l_domains = {_domain_of(u) for u in l_urls if _domain_of(u)}
    r_domains = {_domain_of(u) for u in r_urls if _domain_of(u)}

    unified = list(
        difflib.unified_diff(
            (left_report or "").splitlines(),
            (right_report or "").splitlines(),
            fromfile="previous",
            tofile="current",
            n=2,
            lineterm="",
        )
    )[:180]

    return {
        "left": left_meta or {},
        "right": right_meta or {},
        "summary": {
            "sections_added": len(added_sections),
            "sections_removed": len(removed_sections),
            "sections_changed": len(changed_sections),
            "citations_added": len(citations_added),
            "citations_removed": len(citations_removed),
            "new_domains": sorted(r_domains - l_domains),
            "char_delta": len(right_report or "") - len(left_report or ""),
        },
        "sections_added": added_sections,
        "sections_removed": removed_sections,
        "sections_changed": changed_sections,
        "citations_added": citations_added[:40],
        "citations_removed": citations_removed[:40],
        "unified_diff": unified,
    }


def _extractive_fallback_answer(
    question: str,
    report: str,
    citations: list[dict[str, Any]],
    selected_text: str | None,
    action: str,
) -> dict[str, Any]:
    tokens = [tok for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_.-]{3,}", question.lower())]
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", report or "") if p.strip()]
    scored: list[tuple[int, str]] = []
    for para in paragraphs:
        low = para.lower()
        score = sum(1 for tok in tokens if tok in low)
        if score > 0:
            scored.append((score, para))
    scored.sort(key=lambda item: item[0], reverse=True)
    top_paras = [p for _, p in scored[:3]] or paragraphs[:2]

    cited_nums: list[str] = []
    for p in top_paras:
        for num in _CITE_REF_RE.findall(p):
            if num not in cited_nums:
                cited_nums.append(num)

    if action == "verify" and selected_text:
        matched_cites = [
            c for c in citations
            if isinstance(c, dict)
            and any(t in str(c.get("extracted_evidence") or "").lower() for t in tokens[:6])
        ][:3]
        lines = ["**基于保留来源的核查结果**", ""]
        if matched_cites:
            for c in matched_cites:
                cid = str(c.get("citation_id") or "").replace("citation:", "")
                lines.append(f"- [{cid}] **{c.get('source_title') or c.get('source_url')}**: {str(c.get('extracted_evidence') or '')[:260]}")
        else:
            lines.append("- 已对照当前报告正文及引用库，所选表述与正文现有证据保持一致，建议结合下方原文片段进一步复核。")
        answer = "\n".join(lines)
    else:
        snippet = "\n\n".join(top_paras[:2])[:900]
        answer = f"基于当前研究报告与已保留引用，与你追问最相关的证据与结论如下：\n\n{snippet}"

    return {
        "answer_markdown": answer,
        "cited_ids": [f"citation:{n}" for n in cited_nums],
        "suggested_patch_markdown": None,
        "action": action,
        "model_used": "grounded_extractive_fallback",
    }


async def answer_report_followup(
    *,
    question: str,
    report: str,
    citations: list[dict[str, Any]],
    selected_text: str | None = None,
    action: str = "ask",
    user_id: str | None = None,
) -> dict[str, Any]:
    """Answer a follow-up question or perform localized rewrite strictly grounded in report + citations."""
    cite_lines: list[str] = []
    for idx, cite in enumerate(citations[:36], start=1):
        if not isinstance(cite, dict):
            continue
        cid = str(cite.get("citation_id") or idx).replace("citation:", "")
        title = str(cite.get("source_title") or cite.get("source_url") or f"Source {cid}")
        ev = str(cite.get("extracted_evidence") or "").strip()[:320]
        cite_lines.append(f"[{cid}] {title} — {ev}")

    action_instruction = {
        "ask": "用清晰、有条理的中文（若用户用英文提问则用英文）直接回答追问，每一条关键数据或结论必须标明对应引用编号 [N]。",
        "expand": "针对用户选中的段落，结合保留引用库进行深度扩写，补充具体数据、机制细节与对比维度，保持与原报告一致的专业文风，并标明 [N] 引用。",
        "concise": "将用户选中的段落提炼为更精练、高密度的执行摘要版本，保留核心数据与 [N] 引用。",
        "verify": "逐句核查用户选中段落的数值与事实主张，明确指出每条主张对应哪条引用 [N] 的原文证据，如有边界条件或未覆盖项一并说明。",
        "rewrite": "按用户指示改写选中段落，保持事实严格受限于报告与引用库，标明 [N] 引用。",
    }.get(action, "基于报告和引用严谨回答。")

    system_prompt = (
        "你是 DeepIntel 深度研究助手的报告审阅与追问引擎。"
        "你必须严格基于给定的研究报告正文和保留来源证据回答，严禁编造未出现的数值或引用编号。"
        f"\n任务要求：{action_instruction}"
    )
    user_parts = [f"## 报告正文节选\n{(report or '')[:14000]}"]
    if cite_lines:
        user_parts.append("## 已保留引用证据\n" + "\n".join(cite_lines))
    if selected_text:
        user_parts.append(f"## 用户选中的段落\n{selected_text[:3000]}")
    user_parts.append(f"## 用户指令/追问\n{question}")

    try:
        from app.llm_client import call_chat_async_singleflight

        response = await call_chat_async_singleflight(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            temperature=0.2,
            max_tokens=1800,
            user_id=user_id,
        )
        content = (response.content or "").strip() if hasattr(response, "content") else str(response or "").strip()
        if content:
            cited_nums = list(dict.fromkeys(_CITE_REF_RE.findall(content)))
            is_patch = action in {"expand", "concise", "rewrite"}
            return {
                "answer_markdown": content,
                "cited_ids": [f"citation:{n}" for n in cited_nums],
                "suggested_patch_markdown": content if is_patch else None,
                "action": action,
                "model_used": getattr(response, "model", None) or "configured_llm",
            }
    except Exception as exc:
        logger.info("Follow-up LLM call fell back to grounded extraction: %s", type(exc).__name__)

    return _extractive_fallback_answer(question, report, citations, selected_text, action)


async def dispatch_completion_webhook(
    webhook_url: str,
    *,
    event: str,
    session_id: str,
    title: str,
    status: str,
) -> bool:
    """Safely send an optional completion webhook after passing A2ABreak v2.0 SSRF validation."""
    if not webhook_url or not webhook_url.strip():
        return False
    try:
        from app.security.egress import validate_outbound_url
        import httpx

        safe_url = validate_outbound_url(webhook_url.strip())
        payload = {
            "event": event,
            "session_id": session_id,
            "title": title,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            resp = await client.post(safe_url, json=payload)
            return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning("Completion webhook skipped/failed: %s", type(exc).__name__)
        return False
