"""
Search Agent: performs web search with query expansion and deduplication.

Implements multi-query expansion and result ranking.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import asyncio
import inspect
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from uuid import NAMESPACE_URL, uuid5

from app.config import get_settings
from app.query_scale import MAX_DISCOVERED_URLS, MAX_FETCHED_PAGES, MAX_QUERY_VARIANTS
from app.graph.state import AgentType, Evidence, PlanStep, SearchResult
from app.workflow_errors import ExecutionControlSignal, check_worker_tool, refresh_kill_switches

if TYPE_CHECKING:
    from openai import OpenAI

logger = logging.getLogger(__name__)


class SearchAgent:
    """
    Handles search query execution with query rewriting and deduplication.

    Expands each plan step into multiple search queries, executes them,
    then deduplicates and ranks the results.
    """

    EXPAND_PROMPT = """Given the original research query, generate 3-5 diverse search queries covering:
1. Core facts and hard data (numbers, statistics)
2. Expert analysis and authoritative opinions
3. Latest news and developments (past 6 months)

Return JSON with a "queries" array of strings."""

    def __init__(self):
        settings = get_settings()
        self.model = settings.llm.model
        self._client: OpenAI | None = None
        self.last_channel_attempts: list[dict] = []
        self.last_fusion:dict={}

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            from app.llm_client import create_llm_client, get_llm_model
            self._client = create_llm_client()
            self.model = get_llm_model()
        return self._client

    def execute(self, plan_steps: list[PlanStep], user_query: str) -> list[SearchResult]:
        """
        Execute search for given plan steps.

        Args:
            plan_steps: Steps assigned to 'search' agent
            user_query: Original user query for context

        Returns:
            List of deduplicated SearchResult objects
        """
        logger.info(f"Search Agent: executing {len(plan_steps)} plan steps")

        all_results: list[SearchResult] = []

        for step in plan_steps:
            try:
                # Step 1: Expand the query
                expanded_queries = self._expand_query(step.target_query, user_query)

                # Step 2: Execute each expanded query
                for query in expanded_queries:
                    results = self._execute_search(query)
                    all_results.extend(results)
                    from app.execution_control import current_control
                    control = current_control()
                    if control:
                        control.event.wait(0.5)
                        control.check()
                    else:
                        time.sleep(0.5)  # Rate limiting

            except ExecutionControlSignal:
                raise
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
                logger.error(f"Search step error for '{step.target_query}': {e}")
                continue

        # Step 3: Deduplicate and rank
        deduplicated = self._deduplicate(all_results)
        ranked = self._rank_results(deduplicated, user_query)

        logger.info(f"Search Agent: {len(ranked)} unique results after ranking")
        return ranked[:15]  # Top 15 results

    def _expand_query(self, query: str, user_query: str) -> list[str]:
        """Legacy caller has no frozen expansion options; retain its query."""
        return [query]

    def _execute_search(self, query: str) -> list[SearchResult]:
        """
        Execute a single search query.

        Uses DuckDuckGo HTML search for real web results, with the Instant
        Answer API only as a supplemental fallback.
        """
        from app.execution_control import check_execution
        check_execution()
        check_worker_tool("duckduckgo_search")
        html_results = self._execute_duckduckgo_html_search(query)
        check_execution()
        if html_results:
            return html_results
        check_worker_tool("duckduckgo_search")
        return self._execute_duckduckgo_instant_answer(query)

    def _execute_duckduckgo_html_search(self, query: str) -> list[SearchResult]:
        """Fetch and parse DuckDuckGo's HTML results page through SSRF-safe HttpReader."""
        from app.channels.execution import HttpReader
        from app.execution_control import check_execution

        check_execution()
        reader = HttpReader()
        try:
            url = "https://html.duckduckgo.com/html/?" + urlencode({"q": query})
            html_text = reader.get(url, timeout=10, max_bytes=1024 * 1024)
            check_execution()
            return self._parse_duckduckgo_html(html_text, query)
        except ExecutionControlSignal:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError) as e:
            check_execution()
            logger.warning(f"DuckDuckGo HTML search failed for '{query}': {e}")
            return []
        finally:
            reader.close()

    def _execute_duckduckgo_instant_answer(self, query: str) -> list[SearchResult]:
        """Fallback to DuckDuckGo Instant Answer API through SSRF-safe HttpReader."""
        from app.channels.execution import HttpReader
        from app.execution_control import check_execution

        check_execution()
        reader = HttpReader()
        try:
            url = "https://api.duckduckgo.com/?" + urlencode({
                "q": query,
                "format": "json",
                "no_html": "1",
                "skip_disambig": "1",
            })
            raw = reader.get(url, timeout=10, max_bytes=512 * 1024)
            check_execution()
            data = json.loads(raw)
            results: list[SearchResult] = []

            # Extract related topics
            for topic in data.get("RelatedTopics", [])[:8]:
                if "Text" in topic and "URL" in topic:
                    results.append(SearchResult(
                        url=topic["URL"],
                        title=self._clean_html(data.get("Heading", query)),
                        snippet=self._clean_html(topic["Text"])[:300],
                        relevance_score=0.5,
                    ))

            # Extract abstract
            if data.get("AbstractText"):
                results.insert(0, SearchResult(
                    url=data.get("AbstractURL", ""),
                    title=data.get("Heading", query),
                    snippet=data["AbstractText"][:300],
                    relevance_score=0.9,
                ))

            return results

        except ExecutionControlSignal:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
            check_execution()
            logger.warning(f"DuckDuckGo instant answer failed for '{query}': {e}")
            return []
        finally:
            reader.close()

    def _parse_duckduckgo_html(self, html_text: str, query: str) -> list[SearchResult]:
        """Parse title, URL and snippet from DuckDuckGo HTML without extra deps."""
        from html.parser import HTMLParser

        class ResultsParser(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.rows = []
                self.capture = None
                self.parts = []
                self.url = ""

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                classes = attributes.get("class", "").split()
                if tag == "a" and "result__a" in classes:
                    self.capture, self.parts = "title", []
                    self.url = attributes.get("href", "")
                elif tag in ("a", "div") and "result__snippet" in classes:
                    self.capture, self.parts = "snippet", []

            def handle_data(self, data):
                if self.capture:
                    self.parts.append(data)

            def handle_endtag(self, tag):
                if self.capture == "title" and tag == "a":
                    self.rows.append({"url": self.url, "title": "".join(self.parts), "snippet": ""})
                    self.capture = None
                elif self.capture == "snippet" and tag in ("a", "div"):
                    if self.rows:
                        self.rows[-1]["snippet"] = "".join(self.parts)
                    self.capture = None

        parser = ResultsParser()
        parser.feed(html_text)
        results: list[SearchResult] = []
        for row in parser.rows:
            url = self._normalize_duckduckgo_url(row["url"])
            title = self._clean_html(row["title"])
            snippet = self._clean_html(row["snippet"])
            if not url.startswith("https://") or not title:
                continue
            results.append(SearchResult(url=url, title=title, snippet=snippet[:300] or title,
                                        relevance_score=0.7, domain=urlparse(url).netloc))
            if len(results) >= 10:
                break

        if not results:
            logger.info("DuckDuckGo HTML search parsed 0 results for query: %s", query)
        return results

    def _normalize_duckduckgo_url(self, raw_url: str) -> str:
        """Resolve DuckDuckGo redirect URLs to target URLs."""
        if raw_url.startswith("//"):
            raw_url = f"https:{raw_url}"
        parsed = urlparse(raw_url)
        qs = parse_qs(parsed.query)
        if qs.get("uddg"):
            return unquote(qs["uddg"][0])
        return raw_url

    def _clean_html(self, text: str) -> str:
        """Remove HTML entities and excess whitespace."""
        import html
        import re
        text = html.unescape(text)
        text = re.sub(r'\s+', ' ', text)
        return text.strip()

    def _deduplicate(self, results: list[SearchResult]) -> list[SearchResult]:
        """Remove duplicate URLs, keeping highest-scoring entry."""
        seen: dict[str, SearchResult] = {}
        for r in results:
            if r.url and r.url not in seen or r.url in seen and r.relevance_score > seen[r.url].relevance_score:
                seen[r.url] = r
        return list(seen.values())

    @staticmethod
    def _tokenize_bilingual(text: str) -> set[str]:
        lowered = (text or "").lower()
        latin = set(re.findall(r"[a-z0-9][a-z0-9_.-]{1,}", lowered))
        cjk_runs = re.findall(r"[\u4e00-\u9fff]+", lowered)
        cjk: set[str] = set()
        for run in cjk_runs:
            if len(run) == 1:
                cjk.add(run)
            else:
                for i in range(len(run) - 1):
                    cjk.add(run[i : i + 2])
        return latin | cjk

    def _rank_results(self, results: list[SearchResult], user_query: str) -> list[SearchResult]:
        """Re-rank results by bilingual (Latin + CJK bigram) overlap with user query."""
        keywords = self._tokenize_bilingual(user_query)
        for r in results:
            score = r.relevance_score
            title_words = self._tokenize_bilingual(r.title)
            snippet_words = self._tokenize_bilingual(r.snippet)
            overlap = len(keywords & title_words) + 0.5 * len(keywords & snippet_words)
            r.relevance_score = score + 0.1 * overlap
        return sorted(results, key=lambda r: r.relevance_score, reverse=True)

    def execute_search(self, query: str, *, channels: list[str] | None = None, owner_id: str | None = None, limit: int = 10, max_calls: int = 24, timeout_seconds: float = 90,
                       query_variants:list[str]|None=None,fusion:dict|None=None,query_type:str|None=None,source_policy=None,
                       required_terms:list[str]|None=None,public_search_failover:bool=False,
                       max_total_requests: int | None = None, deadline_monotonic: float | None = None,
                       owner_scope: str | None = None, policy_version: str | None = None) -> list[SearchResult]:
        """
        Execute a single search query (主题 3 工具接口).

        直接执行单个搜索查询，供 DAG executor 调用。
        """
        from app.channels import ChannelService, CollectionRequest
        from app.channels.catalog import route_query

        channel, operation, routed_query = route_query(query)
        self.last_channel_attempts = []
        self.last_fusion={}
        from app.candidate_fusion import FusionPolicy,fuse_candidates
        from app.external_evidence import request_url_identity
        fusion_policy=FusionPolicy.model_validate(fusion or {}).model_dump(mode='json')
        if not 1<=limit<=100:raise ValueError('search_result_limit_out_of_range')
        fusion_policy['global_top_k']=min(limit,fusion_policy['global_top_k'])
        explicit = channel != "web" or operation == "read" or query.startswith("web:")
        selected = [channel] if explicit else (channels or [channel])
        if len(selected) > 8 or len(selected) != len(set(selected)):
            raise ValueError("select at most eight unique channels")
        deadline = time.monotonic() + timeout_seconds
        if deadline_monotonic is not None:
            deadline = min(deadline, deadline_monotonic)
        if max_total_requests is not None:
            max_calls = min(max_calls, max_total_requests)
        if max_calls <= 0 or deadline <= time.monotonic():
            return []
        # Preserve the existing plain-web interface and its fallback behavior.
        if max_total_requests is None and deadline_monotonic is None and selected == ["web"] and operation == "search" and not channels and owner_id is None and query_variants is None and fusion is None and source_policy is None and not required_terms and not public_search_failover:
            return self._execute_search(routed_query)
        service = ChannelService(owner_id, legacy_search=self._execute_search)
        used_calls = 0
        variants=query_variants if query_variants is not None else [query]
        if not 1<=len(variants)<=MAX_QUERY_VARIANTS or len(set(variants))!=len(variants):raise ValueError('invalid_query_variant_count')
        requests=[]
        for variant in variants:
            variant_channel,variant_operation,variant_query=route_query(variant)
            if variant_channel!=channel or variant_operation!=operation:raise ValueError('query_variant_changed_transport')
            requests.extend((name,variant_query) for name in selected)
        fusion_channels={f'{"web" if name=="web" else "platform"}:{position}:{name}':[] for position,(name,_) in enumerate(requests)}
        fusion_status={name:{'status':'not_attempted'} for name in fusion_channels}
        observations={}; scope_rejected=[]

        def _run_one(position: int, name: str, actual_query: str, share: int, alloc_seconds: float):
            alloc_seconds = min(alloc_seconds, deadline - time.monotonic())
            if alloc_seconds <= 0:
                return None
            check_worker_tool("web_fetch" if operation == "read" else "web_search", owner_id=owner_id)
            result = service.collect(
                CollectionRequest(
                    channel=name,
                    operation=operation,
                    query=actual_query,
                    required_terms=required_terms or [],
                    limit=min(fusion_policy["per_route_top_k"], 20),
                ),
                max_calls=share,
                timeout_seconds=alloc_seconds,
                public_search_failover=public_search_failover,
            )
            return position, name, actual_query, share, alloc_seconds, result

        # Execute independent variant x channel requests concurrently (bounded <= 4) when budget permits (PRF-07).
        if len(requests) > 1 and max_calls >= len(requests) and deadline > time.monotonic():
            from contextvars import copy_context
            per_share = max(1, max_calls // len(requests))
            remainder = max(0, max_calls - per_share * len(requests))
            alloc_sec = max(0.1, deadline - time.monotonic())
            futures = []
            with ThreadPoolExecutor(max_workers=min(4, len(requests))) as pool:
                for position, (name, actual_query) in enumerate(requests):
                    share = per_share + (1 if position < remainder else 0)
                    ctx = copy_context()
                    futures.append(pool.submit(ctx.run, _run_one, position, name, actual_query, share, alloc_sec))
            completed_rows = [row for fut in futures if (row := fut.result()) is not None]
        else:
            completed_rows = []
            for position, (name, actual_query) in enumerate(requests):
                remaining = max_calls - used_calls
                seconds = deadline - time.monotonic()
                if remaining <= 0 or seconds <= 0:
                    break
                slots = len(requests) - position
                share = max(1, remaining // slots)
                alloc_sec = max(0.0, seconds / slots)
                row = _run_one(position, name, actual_query, share, alloc_sec)
                if row is None:
                    break
                completed_rows.append(row)
                used_calls += max(1, row[5].call_count)
                if used_calls >= max_calls or time.monotonic() >= deadline:
                    break

        for position, name, actual_query, share, alloc_sec, result in sorted(completed_rows, key=lambda item: item[0]):
            self.last_channel_attempts.extend({**a.model_dump(),'query':actual_query,'allocated_calls':share,
                'allocated_seconds':alloc_sec} for a in result.attempts)
            group=[SearchResult(url=i.url, title=i.title, snippet=i.content,
                                       domain=urlparse(i.url).netloc, relevance_score=0.7,
                                       channel=i.channel, backend=i.backend, collected_at=i.collected_at,data_governance=i.data_governance)
                          for i in result.items]
            provider_ranks={id(item):rank for rank,item in enumerate(group,1)}
            if source_policy:
                admitted,rejected=source_policy.filter_leads(group)
                scope_rejected.extend(rejected)
                admitted_urls={item['url'] for item in admitted}
                group=[item for item in group if item.url in admitted_urls]
            route=f'{"web" if name=="web" else "platform"}:{position}:{name}'
            fusion_status[route]={'status':result.status}
            for item in group:
                rank=provider_ranks[id(item)]
                try:key=request_url_identity(item.url)
                except (ValueError,TypeError):continue
                fusion_channels[route].append({'id':key,'score':None,'score_direction':'unscored',
                    'provider_rank':rank,
                    'score_meaning':'provider_order_no_comparable_score','content':item.title+' '+item.snippet,
                    'source_key':key,'record':item})
                observations.setdefault(key,[]).append({'route':route,'query':actual_query,'provider_rank':rank,
                    'url':item.url,'channel':item.channel,'backend':item.backend,'collected_at':item.collected_at,
                    'title':item.title[:500],'snippet':item.snippet[:1000]})
        fused,self.last_fusion=fuse_candidates(fusion_channels,fusion_policy,query=query,query_type=query_type,route_status=fusion_status)
        self.last_fusion.update(scope_rejected=scope_rejected,requested_limit=limit,returned_count=len(fused),
            shortfall=max(0,limit-len(fused)),effective_per_route_limit=min(20,fusion_policy['per_route_top_k']))
        output=[]
        for row in fused:
            item=row['record'].model_copy(deep=True)
            item.candidate_fusion={'version':self.last_fusion['version'],'score':row['fusion_score'],
                'memberships':row['fusion_routes'],'observations':observations[row['id']],
                'scope':'discovery_leads_not_full_text_or_support','identity':'version_and_query_preserving_public_URL',
                'duplicate_groups':[group for group in self.last_fusion['near_duplicate_groups'] if row['id'] in group['candidate_ids']]}
            output.append(item)
        return output

    def execute_for_node(self, node_query: str, context: str = "") -> list[SearchResult]:
        """兼容接口：根据节点 query 执行搜索。"""
        return self.execute_search(node_query)

    # ------------------------------------------------------------------
    # Wave-3: Multi-Wave Wide-Web Search-Browse-Reason Engine (100-350+ URLs)
    # ------------------------------------------------------------------

    @staticmethod
    def _check_wide_web_control(owner_id: str | None = None, session_id: str | None = None,
                                *, tool_name: str = "wide_web_search") -> None:
        from app.execution_control import current_control
        from app.workflow_errors import check_kill_switch

        check_kill_switch(owner_id=owner_id, session_id=session_id, tool_name=tool_name)
        control = current_control()
        if control is not None:
            control.check()

    @staticmethod
    def _normalize_query_entries(items: list[str] | list[dict[str, Any]] | None, default_facet: str = "general") -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in items or []:
            if isinstance(raw, dict):
                q = str(raw.get("query") or "").strip()
                facet = str(raw.get("facet") or default_facet).strip() or default_facet
            else:
                q = str(raw or "").strip()
                facet = default_facet
            if len(q) < 2:
                continue
            key = q.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append({"query": q, "facet": facet})
        return out

    @staticmethod
    def _large_web_run(scope):
        count = scope.get("target_fetched_pages") if isinstance(scope, dict) else getattr(scope, "target_fetched_pages", None)
        return int(count or 0) > 120

    @classmethod
    def _build_initial_wide_web_queries(
        cls,
        user_query: str,
        *,
        seed_queries: list[str] | list[dict[str, Any]] | None = None,
        scope_contract: dict[str, Any] | Any | None = None,
        query_understanding: dict[str, Any] | None = None,
        queries_per_wave: int = 12,
    ) -> list[dict[str, str]]:
        combined = cls._normalize_query_entries(seed_queries, default_facet="plan_seed")
        from app.web_focus import focused_queries
        compact = focused_queries(user_query, combined, queries_per_wave,
                                  large_run=SearchAgent._large_web_run(scope_contract))
        if compact:
            return compact
        seen = {item["query"].casefold() for item in combined}

        # Prefer intent-scale's orthogonal multi-facet ZH+EN query matrix when exported.
        try:
            from app.query_rewriting import build_wide_web_query_matrix
            understanding_arg = dict(query_understanding or {})
            if scope_contract is not None and "scope_contract" not in understanding_arg:
                understanding_arg["scope_contract"] = (
                    scope_contract.model_dump() if hasattr(scope_contract, "model_dump") else scope_contract
                )
            matrix = build_wide_web_query_matrix(
                user_query,
                understanding_arg or None,
                wave=1,
                limit=queries_per_wave,
            )
            for entry in cls._normalize_query_entries(matrix, default_facet="matrix"):
                if entry["query"].casefold() not in seen:
                    seen.add(entry["query"].casefold())
                    combined.append(entry)
        except Exception:
            pass

        # Built-in orthogonal multi-facet fallback guaranteeing broad 8-16 query diversity.
        base = user_query.strip()[:120]
        is_cjk = bool(re.search(r"[\u4e00-\u9fff]", base))
        en_hint = None
        if isinstance(scope_contract, dict):
            en_hint = scope_contract.get("english_academic_query")
        elif scope_contract is not None:
            en_hint = getattr(scope_contract, "english_academic_query", None)
        en_base = (str(en_hint).strip() if en_hint else base)[:120]

        facet_templates = [
            ("overview", base),
            ("official_docs", f"{base} 官方文档 架构 原理" if is_cjk else f"{en_base} official documentation architecture"),
            ("benchmarks", f"{base} 评测 基准 性能对比 数据" if is_cjk else f"{en_base} benchmark performance comparison metrics"),
            ("academic", f"{en_base} survey paper arxiv 2025"),
            ("technical_deep_dive", f"{base} 技术实现 源码 深度解析" if is_cjk else f"{en_base} technical deep dive implementation"),
            ("industry_report", f"{base} 行业报告 趋势 案例 2025 2026" if is_cjk else f"{en_base} industry report production case study 2025"),
            ("critique", f"{base} 局限 挑战 争议 问题" if is_cjk else f"{en_base} limitations trade-offs critique lessons learned"),
            ("open_source", f"{en_base} github open source framework comparison"),
            ("recent_updates", f"{base} 最新进展 2025 2026" if is_cjk else f"{en_base} latest developments 2025 2026"),
            ("production", f"{base} 生产部署 最佳实践 成本" if is_cjk else f"{en_base} production deployment best practices latency cost"),
            ("standards", f"{en_base} specification standard evaluation methodology"),
            ("community", f"{en_base} engineering blog experience discussion"),
        ]
        for facet, q_text in facet_templates:
            if len(combined) >= max(queries_per_wave, 8):
                break
            cleaned = q_text.strip()
            if len(cleaned) >= 2 and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                combined.append({"query": cleaned, "facet": facet})
        return [item for item in combined if len(item["query"]) <= 100][:max(1, min(16, queries_per_wave))] or [
            {"query": user_query[:100], "facet": "overview"}]

    @classmethod
    def _generate_followup_wave_queries(
        cls,
        user_query: str,
        *,
        wave: int,
        all_pages: list[Any],
        telemetry: dict[str, Any],
        already_dispatched: set[str],
        scope_contract: dict[str, Any] | Any | None = None,
        max_queries: int = 10,
    ) -> list[dict[str, str]]:
        """Generate adaptive drill-down queries for Wave 2..N from uncovered facets & emergent terms."""
        from app.web_focus import focused_queries
        compact = focused_queries(user_query, [], max_queries + len(already_dispatched),
                                  wave=wave, pages=all_pages, large_run=SearchAgent._large_web_run(scope_contract))
        fresh = [q for q in compact if q["query"].casefold() not in already_dispatched]
        if fresh:
            return fresh[:max_queries]
        base = user_query.strip()[:100]
        is_cjk = bool(re.search(r"[\u4e00-\u9fff]", base))
        en_hint = (
            scope_contract.get("english_academic_query")
            if isinstance(scope_contract, dict)
            else getattr(scope_contract, "english_academic_query", None)
        )
        en_base = (str(en_hint).strip() if en_hint else base)[:100]

        facets_covered = telemetry.get("facets_covered") or {}
        target_facets: list[tuple[str, str]] = [
            ("benchmarks", f"{base} 实测数据 吞吐 延迟 对比表" if is_cjk else f"{en_base} empirical evaluation numbers table"),
            ("critique", f"{base} 失败案例 风险 瓶颈 反思" if is_cjk else f"{en_base} failure modes bottlenecks critique"),
            ("academic", f"{en_base} empirical study paper 2025 2026"),
            ("official_docs", f"{en_base} official reference specification design doc"),
            ("industry_report", f"{base} 企业落地 商业化 规模实践" if is_cjk else f"{en_base} enterprise adoption case study"),
            ("open_source", f"{en_base} github repository release notes benchmark"),
            ("recent_updates", f"{en_base} 2026 update roadmap breakthrough"),
            ("technical_deep_dive", f"{base} 核心算法 调度 机制 细节" if is_cjk else f"{en_base} internals scheduling algorithm architecture"),
        ]
        # Prioritize facets with the lowest coverage first.
        target_facets.sort(key=lambda pair: int(facets_covered.get(pair[0]) or 0))

        # Check retrieval-synth's coverage summary if available for explicit uncovered facets.
        uncovered_hints: list[str] = []
        try:
            from app.evidence_selection import compute_crawl_coverage_summary
            summary = compute_crawl_coverage_summary([], telemetry)
            for item in summary.get("uncovered_facets") or []:
                if isinstance(item, str) and item.strip():
                    uncovered_hints.append(item.strip())
        except Exception:
            pass

        candidates: list[dict[str, str]] = []
        seen = set(already_dispatched)

        # Prefer intent-scale's wave-aware matrix generator prioritized by uncovered facets.
        try:
            from app.query_rewriting import build_wide_web_query_matrix
            sc_dict = scope_contract.model_dump() if hasattr(scope_contract, "model_dump") else scope_contract
            matrix = build_wide_web_query_matrix(
                user_query,
                {"scope_contract": sc_dict} if sc_dict else None,
                wave=wave,
                limit=max_queries,
                uncovered_facets=uncovered_hints or None,
            )
            for entry in cls._normalize_query_entries(matrix, default_facet=f"wave_{wave}"):
                if entry["query"].casefold() not in seen:
                    seen.add(entry["query"].casefold())
                    candidates.append(entry)
                    if len(candidates) >= max_queries:
                        return candidates
        except Exception:
            pass

        for hint in uncovered_hints:
            q_text = f"{base} {hint}".strip()
            if q_text.casefold() not in seen:
                seen.add(q_text.casefold())
                candidates.append({"query": q_text, "facet": hint[:40]})

        for facet, q_text in target_facets:
            if len(candidates) >= max_queries:
                break
            q_clean = q_text.strip()
            if q_clean.casefold() not in seen:
                seen.add(q_clean.casefold())
                candidates.append({"query": q_clean, "facet": facet})

        # Extract emergent high-frequency capitalized/technical entities from fetched titles for drill-down.
        if len(candidates) < max_queries and all_pages:
            from collections import Counter
            base_tokens = cls._tokenize_bilingual(user_query)
            term_counts: Counter[str] = Counter()
            for page in all_pages[-40:]:
                title = getattr(getattr(page, "lead", None), "title", "") or ""
                for tok in re.findall(r"\b[A-Z][A-Za-z0-9_-]{3,24}\b", title):
                    if tok.lower() not in base_tokens and tok.lower() not in {"http", "https", "html", "github", "arxiv", "wikipedia"}:
                        term_counts[tok] += 1
            for entity, _ in term_counts.most_common(6):
                if len(candidates) >= max_queries:
                    break
                drill_q = f"{en_base} {entity} evaluation architecture" if not is_cjk else f"{base} {entity} 评测 架构"
                if drill_q.casefold() not in seen:
                    seen.add(drill_q.casefold())
                    candidates.append({"query": drill_q, "facet": f"drilldown_w{wave}"})

        return candidates[: max(2, max_queries)]

    @staticmethod
    def pages_to_evidence(
        pages: list[Any],
        *,
        task_id: str | None = None,
        leads: list[Any] | None = None,
    ) -> list[Evidence]:
        """Convert FetchedWebPage objects into deduplicated Evidence with untrusted_external provenance."""
        from app.data_governance import classify_source

        evidence_items: list[Evidence] = []
        seen_urls: set[str] = set()
        ns_prefix = str(task_id or "wide-web")

        for page in pages:
            lead = getattr(page, "lead", None)
            if lead is None:
                continue
            url = str(getattr(lead, "canonical_url", "") or getattr(lead, "url", "")).strip()
            content = str(getattr(page, "content", "") or "").strip()
            if not url or not content or url in seen_urls:
                continue
            seen_urls.add(url)
            title = str(getattr(lead, "title", "") or getattr(lead, "domain", "") or url).strip()
            engine = str(getattr(lead, "engine", "web") or "web")
            extractor = str(getattr(page, "extractor", "http_fast") or "http_fast")
            backend = f"wide_web:{engine}:{extractor}"
            eid = str(uuid5(NAMESPACE_URL, f"{ns_prefix}:{url}"))
            data_gov = classify_source(backend=backend, channel="web", url=url, content=content)
            evidence_items.append(
                Evidence(
                    evidence_id=eid,
                    content=content,
                    source_url=url,
                    source_title=title[:300],
                    source_type="web",
                    collected_by=AgentType.BROWSER,
                    source_channel="web",
                    source_backend=backend,
                    acquisition={
                        "format": "wide_web_page",
                        **{key: getattr(lead, "metadata", {}).get(key)
                           for key in ("source_fetched_at", "source_cache_control", "source_expires")},
                        "indexed": bool(getattr(lead, "metadata", {}).get("indexed")),
                        "reading_focus": getattr(lead, "metadata", {}).get("reading_focus"),
                        "coverage": getattr(page, "coverage", "full_text"),
                        "truncated": bool(getattr(lead, "metadata", {}).get("truncated")
                                          or getattr(page, "content_chars", len(content)) >= 12000),
                        "pdf_pages": getattr(lead, "metadata", {}).get("pdf_pages", 0),
                        "landing_url": getattr(lead, "metadata", {}).get("landing_url"),
                        "parent_url": getattr(lead, "metadata", {}).get("parent_url"),
                        "source_kind": getattr(lead, "metadata", {}).get("source_kind"),
                        # A search index date is not proof of publication or deployment.
                        "indexed_date": getattr(lead, "published_at", None),
                        "integrity": "untrusted_external",
                        "provenance_digest": getattr(page, "provenance_digest", ""),
                        "engine": engine,
                        "extractor": extractor,
                        "facet": getattr(lead, "facet", "general"),
                        "wave": int(getattr(lead, "wave", 1) or 1),
                        "domain": getattr(lead, "domain", ""),
                        "score": round(float(getattr(lead, "score", 0.0) or 0.0), 4),
                        "status_code": int(getattr(page, "status_code", 200) or 200),
                        "fetch_ms": int(getattr(page, "fetch_ms", 0) or 0),
                        "content_chars": int(getattr(page, "content_chars", len(content)) or len(content)),
                        "data_governance": data_gov,
                    },
                )
            )

        # Graceful degradation: if very few full pages succeeded, preserve top discovery snippets.
        if len(evidence_items) < 10 and leads:
            fallback_cap = min(20, max(0, 20 - len(evidence_items)))
            ranked_leads = sorted(leads, key=lambda item: float(getattr(item, "score", 0.0) or 0.0), reverse=True)
            for lead in ranked_leads:
                if fallback_cap <= 0:
                    break
                url = str(getattr(lead, "canonical_url", "") or getattr(lead, "url", "")).strip()
                snippet = str(getattr(lead, "snippet", "") or "").strip()
                title = str(getattr(lead, "title", "") or getattr(lead, "domain", "") or url).strip()
                if not url or url in seen_urls or not snippet:
                    continue
                seen_urls.add(url)
                engine = str(getattr(lead, "engine", "web") or "web")
                backend = f"wide_web:{engine}:snippet"
                data_gov = classify_source(backend=backend, channel="web", url=url, content=f"{title}: {snippet}")
                eid = str(uuid5(NAMESPACE_URL, f"{ns_prefix}:lead:{url}"))
                evidence_items.append(
                    Evidence(
                        evidence_id=eid,
                        content=f"{title}: {snippet}",
                        source_url=url,
                        source_title=title[:300],
                        source_type="web",
                        collected_by=AgentType.SEARCH,
                        source_channel="web",
                        source_backend=backend,
                        acquisition={
                            "format": "search_snippet",
                            "data_governance": data_gov,
                            "coverage": "discovery_only",
                            "truncated": False,
                            "integrity": "untrusted_external",
                            "engine": engine,
                            "facet": getattr(lead, "facet", "general"),
                            "wave": int(getattr(lead, "wave", 1) or 1),
                            "domain": getattr(lead, "domain", ""),
                            "score": round(float(getattr(lead, "score", 0.0) or 0.0), 4),
                        },
                    )
                )
                fallback_cap -= 1

        return evidence_items

    async def execute_wide_web_research_async(
        self,
        user_query: str,
        *,
        seed_queries: list[str] | list[dict[str, Any]] | None = None,
        scope_contract: dict[str, Any] | Any | None = None,
        query_understanding: dict[str, Any] | None = None,
        session_id: str | None = None,
        owner_id: str | None = None,
        network_context: dict[str, Any] | None = None,
        max_total_requests: int | None = None,
        deadline_monotonic: float | None = None,
        owner_scope: str | None = None,
        policy_version: str | None = None,
        max_waves: int | None = None,
        target_discovered_urls: int | None = None,
        target_fetched_pages: int | None = None,
        queries_per_wave: int | None = None,
        max_per_domain: int | None = None,
        fetch_concurrency: int | None = None,
        telemetry_callback: Any | None = None,
        browser_fallback: Any | None = None,
        crawler: Any | None = None,
        previous_queries: set[str] | None = None,
        previous_evidence: list | None = None,
    ) -> dict[str, Any]:
        """Run a multi-wave crawl under the resolved discovery, reading and network allowances."""
        from app.query_scale import ExecutionScopeContract, resolve_scope_contract
        from app.wide_web_crawler import WideWebCrawler

        await refresh_kill_switches()
        self._check_wide_web_control(owner_id=owner_id, session_id=session_id, tool_name="wide_web_search")

        raw = scope_contract
        if raw is None:
            raw = (query_understanding or {}).get("scope_contract")
        if isinstance(raw, dict) and {"tier", "target_discovered_urls", "target_fetched_pages"} <= raw.keys():
            resolved_contract = ExecutionScopeContract.model_validate(raw)
        elif isinstance(raw, dict) or raw is None:
            resolved_contract = resolve_scope_contract(raw or {"query": user_query})
        else:
            resolved_contract = raw
        eff_waves = max(1, min(6, int(max_waves or resolved_contract.crawl_waves)))
        eff_discovered = max(1, min(MAX_DISCOVERED_URLS, int(target_discovered_urls or resolved_contract.target_discovered_urls)))
        eff_fetched = max(1, min(MAX_FETCHED_PAGES, int(target_fetched_pages or resolved_contract.target_fetched_pages)))
        eff_qpw = max(1, min(16, int(queries_per_wave or resolved_contract.queries_per_wave)))
        eff_mpd = max(1, min(60, int(max_per_domain or resolved_contract.max_per_domain)))
        eff_conc = max(1, min(32, int(fetch_concurrency or resolved_contract.fetch_concurrency)))

        def _cancel_check() -> None:
            self._check_wide_web_control(owner_id=owner_id, session_id=session_id, tool_name="wide_web_search")

        if crawler is None:
            init_params = inspect.signature(WideWebCrawler.__init__).parameters
            kwargs: dict[str, Any] = {
                "session_id": session_id,
                "owner_id": owner_id,
                "owner_scope": owner_scope or owner_id,
                "policy_version": policy_version,
                "max_total_requests": max_total_requests,
                "deadline_monotonic": deadline_monotonic,
                "max_waves": eff_waves,
                "max_per_domain": eff_mpd,
                "search_concurrency": min(12, max(6, eff_qpw)),
                "fetch_concurrency": eff_conc,
                "telemetry_callback": telemetry_callback,
                "browser_fallback": browser_fallback,
                "cancel_check": _cancel_check,
            }
            if "network_context" in init_params:
                kwargs["network_context"] = network_context
            if "cache" in init_params:
                from app.crawl_cache import get_research_cache
                kwargs["cache"] = get_research_cache(query_understanding)
            if "registry" in init_params:
                try:
                    from app.adaptive_concurrency import get_concurrency_registry
                    kwargs["registry"] = get_concurrency_registry()
                except Exception:
                    pass
            if "simhash_max_hamming" in init_params:
                kwargs["simhash_max_hamming"] = 3
            if "max_snowball_links" in init_params:
                kwargs["max_snowball_links"] = 20 if eff_fetched >= 40 else 8
            if "tail_grace_seconds" in init_params:
                kwargs["tail_grace_seconds"] = 1.5
            active_crawler = WideWebCrawler(**kwargs)
        else:
            active_crawler = crawler
            if isinstance(crawler, WideWebCrawler):
                crawler.constrain_requests(max_total_requests, deadline_monotonic, owner_scope or owner_id, policy_version)

        from types import SimpleNamespace
        previous_pages = []
        retained_bodies = []
        for record in previous_evidence or []:
            item = record if isinstance(record, dict) else record.model_dump()
            url = item.get("source_url") or ""
            if url and item.get("content"):
                from urllib.parse import urlsplit
                if (item.get("acquisition") or {}).get("coverage") == "full_text":
                    retained_bodies.append(item["content"])
                previous_pages.append(SimpleNamespace(
                    content=item["content"], lead=SimpleNamespace(
                        title=item.get("source_title") or "", domain=urlsplit(url).hostname or "")))
        if retained_bodies and isinstance(active_crawler, WideWebCrawler):
            await asyncio.to_thread(active_crawler.simhash_index.retain_bodies, retained_bodies)
        dispatched_keys = {q.casefold() for q in previous_queries or []}
        waves_completed = 0
        wave_queries = self._build_initial_wide_web_queries(
            user_query,
            seed_queries=seed_queries,
            scope_contract=resolved_contract,
            query_understanding=query_understanding,
            queries_per_wave=eff_qpw,
        )

        if dispatched_keys:
            wave_queries = [q for q in wave_queries if q["query"].casefold() not in dispatched_keys]
            for item in self._normalize_query_entries(seed_queries or []):
                if len(item["query"]) <= 100 and item["query"].casefold() not in dispatched_keys:
                    wave_queries.append(item)
            if len(wave_queries) < eff_qpw:
                wave_queries.extend(self._generate_followup_wave_queries(
                    user_query, wave=2, all_pages=previous_pages, telemetry={},
                    already_dispatched=dispatched_keys | {q["query"].casefold() for q in wave_queries},
                    scope_contract=resolved_contract, max_queries=eff_qpw - len(wave_queries)))
            wave_queries = self._normalize_query_entries(wave_queries)[:eff_qpw]
        # The last dozen reads still belong to the original large study.
        # Rotate outstanding plan seeds through the existing query slots so
        # they need not run serially as separate searches after the sweep.
        plan_terms = [item for item in self._normalize_query_entries(seed_queries or [])
                      if item["facet"] == "plan_seed"] if eff_fetched > 120 or self._large_web_run(resolved_contract) else []

        prior_ids = getattr(active_crawler, "prior_discovery_ids", None)

        def new_discoveries():
            if not prior_ids:
                return len(active_crawler.all_leads)
            # Prior failures can yield a real page on a later plan, but are
            # already in the task's discovery ledger. Count the same final
            # destinations as the compiler, including redirects within a wave.
            from app.data_governance import read_identity
            from app.wide_web_crawler import canonicalize_url

            return len({read_identity(url[0]) for lead in active_crawler.all_leads
                        if (url := canonicalize_url(lead.canonical_url))} - prior_ids)

        discovered = new_discoveries()
        for wave in range(1, eff_waves + 1):
            self._check_wide_web_control(owner_id=owner_id, session_id=session_id, tool_name="wide_web_search")
            if (deadline_monotonic is not None and time.monotonic() >= deadline_monotonic
                    or max_total_requests is not None and max_total_requests <= 0
                    or getattr(getattr(active_crawler, "budget", None), "exhausted", False)):
                break
            if plan_terms:
                # Dispatch the approved open searches alongside compact
                # discovery, instead of repeating them serially afterwards.
                pending = [item for item in plan_terms if item["query"].casefold() not in dispatched_keys]
                remaining = eff_waves - wave + 1
                slots = min(max(1, eff_qpw // 3), (len(pending) + remaining - 1) // remaining)
                chosen = pending[:slots]
                keys = {item["query"].casefold() for item in chosen}
                others = [item for item in wave_queries if item["query"].casefold() not in keys]
                wave_queries = chosen + others[:eff_qpw - slots]
            if not wave_queries:
                break
            for item in wave_queries:
                dispatched_keys.add(str(item["query"]).casefold())

            remaining_waves = max(1, eff_waves - wave + 1)
            rem_disc = eff_discovered - discovered
            rem_fetch = eff_fetched - len(active_crawler.all_pages)
            if rem_disc <= 0 or rem_fetch <= 0:
                break
            # Keep a larger share for targeted, evidence-led follow-ups on
            # high-attrition searches. A successful wave still stops the crawl.
            share = 0.5 if wave > 1 else (0.35 if eff_discovered > 600 else 0.45)
            wave_disc_target = rem_disc if remaining_waves == 1 else min(rem_disc, max(40, int(rem_disc * share)))
            wave_fetch_target = rem_fetch

            await active_crawler.run_wave(
                wave=wave,
                query=user_query,
                queries=wave_queries,
                target_discovered=wave_disc_target,
                target_fetched_pages=wave_fetch_target,
                drain_on_discovery_cap=wave_disc_target == rem_disc,
            )
            waves_completed = wave
            discovered = new_discoveries()

            if (discovered >= eff_discovered or len(active_crawler.all_pages) >= eff_fetched
                    or getattr(getattr(active_crawler, "budget", None), "exhausted", False)):
                break
            if wave < eff_waves:
                cum_tel = active_crawler.cumulative_telemetry(phase="planning_next_wave").to_dict()
                wave_queries = self._generate_followup_wave_queries(
                    user_query,
                    wave=wave + 1,
                    all_pages=previous_pages + active_crawler.all_pages,
                    telemetry=cum_tel,
                    already_dispatched=dispatched_keys,
                    scope_contract=resolved_contract,
                    max_queries=eff_qpw if eff_fetched >= 100 else min(eff_qpw, 10),
                )

        final_result = active_crawler.to_result()
        telemetry_dict = final_result.telemetry.to_dict()
        if prior_ids:
            # candidate_records still includes every attempted lead.
            telemetry_dict["discovered_total"] = discovered
        telemetry_dict["requests_dispatched"] = getattr(getattr(active_crawler, "budget", None), "used", 0)
        telemetry_dict["wave_summaries"] = list(final_result.wave_summaries)
        telemetry_dict["waves_completed"] = waves_completed
        telemetry_dict["stream_screened_pages"] = sum(
            bool(page.lead.metadata.get("reading_focus")) for page in final_result.pages)
        telemetry_dict["index_reads"] = sum(
            bool(page.lead.metadata.get("indexed")) for page in final_result.pages)
        telemetry_dict["target_discovered_urls"] = eff_discovered
        telemetry_dict["target_fetched_pages"] = eff_fetched
        telemetry_dict["scope_tier"] = getattr(resolved_contract, "tier", "comprehensive")
        telemetry_dict.setdefault("time_to_first_page_ms", getattr(final_result.telemetry, "time_to_first_page_ms", None))
        telemetry_dict.setdefault("near_duplicates_dropped", int(getattr(final_result.telemetry, "near_duplicates_dropped", 0) or 0))
        telemetry_dict.setdefault("snowball_enqueued", int(getattr(final_result.telemetry, "snowball_enqueued", 0) or 0))
        telemetry_dict.setdefault("pdf_pages_extracted", int(getattr(final_result.telemetry, "pdf_pages_extracted", 0) or 0))
        telemetry_dict.setdefault("cache_hits", int(getattr(final_result.telemetry, "cache_hits", 0) or 0))
        telemetry_dict.setdefault("stragglers_shed", int(getattr(final_result.telemetry, "stragglers_shed", 0) or 0))
        telemetry_dict.setdefault("circuit_open_engines", list(getattr(final_result.telemetry, "circuit_open_engines", []) or []))

        evidence_items = self.pages_to_evidence(
            final_result.pages,
            task_id=session_id,
            leads=final_result.leads,
        )
        return {
            "evidence": evidence_items,
            "crawl_result": final_result,
            "telemetry": telemetry_dict,
            "discovered_urls_count": telemetry_dict["discovered_total"],
            "fetched_pages_count": len(final_result.pages),
            "waves_completed": waves_completed,
            "requests_dispatched": telemetry_dict["requests_dispatched"],
            "queries_dispatched": int(telemetry_dict.get("queries_dispatched", len(dispatched_keys))),
        }

    def execute_wide_web_research(self, user_query: str, **kwargs: Any) -> dict[str, Any]:
        """Synchronous entry for callers without a running event loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.execute_wide_web_research_async(user_query, **kwargs))
        raise RuntimeError("Use await execute_wide_web_research_async() inside an event loop")
