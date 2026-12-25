"""Minimal targeted behavior tests strictly for the 2026-12-06 PPTX/TODO completions.

Covers only newly added behaviors, input rejections, and owner/safety boundaries.
"""
from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


# 1. Step 1: Checkpointer, MCP executor/evidence, BM25s
def test_bm25s_rank_bilingual_and_empty_rejection():
    from app.rag.retriever import bm25s_rank

    docs = [
        ("d1", "大模型推理优化 DistServe 与预填充解码分离架构"),
        ("d2", "完全无关的园艺种植指南"),
        ("d3", "DistServe prefill decode disaggregation latency"),
    ]
    ranked = bm25s_rank("DistServe 推理优化", docs, top_k=3)
    assert ranked and ranked[0][0] in {"d1", "d3"}
    assert all(doc_id != "d2" for doc_id, _ in ranked)
    assert bm25s_rank("", docs) == []


def test_redis_checkpointer_roundtrip_and_writes():
    from app.graph.checkpointer import RedisCheckpointSaver

    store = {}
    lists = {}
    hashes = {}

    class FakePipe:
        def set(self, k, v, ex=None): store[k] = v; return self
        def lpush(self, k, v): lists.setdefault(k, []).insert(0, v.encode() if isinstance(v, str) else v); return self
        def ltrim(self, k, s, e): lists[k] = lists.get(k, [])[s:e+1]; return self
        def expire(self, k, t): return self
        def hset(self, k, f, v): hashes.setdefault(k, {})[f.encode()] = v; return self
        def execute(self): return []

    class FakeRedis:
        def pipeline(self): return FakePipe()
        def get(self, k): return store.get(k)
        def lindex(self, k, i): return (lists.get(k) or [None])[i]
        def lrange(self, k, s, e): return lists.get(k, [])
        def hgetall(self, k): return hashes.get(k, {})

    saver = RedisCheckpointSaver(FakeRedis())
    cfg = {"configurable": {"thread_id": "t-1", "checkpoint_ns": ""}}
    ckpt = {"v": 1, "id": "ckpt-001", "ts": "2026-12-06T00:00:00Z", "channel_values": {"k": "v"}, "channel_versions": {}, "versions_seen": {}}
    saved_cfg = saver.put(cfg, ckpt, {"source": "loop", "step": 1}, {})
    saver.put_writes(saved_cfg, [("messages", {"ok": True})], "task-1")
    loaded = saver.get_tuple(cfg)
    assert loaded is not None
    assert loaded.checkpoint["id"] == "ckpt-001"
    assert loaded.pending_writes == [("task-1", "messages", {"ok": True})]


def test_mcp_evidence_normalization_and_jsonschema():
    from app.governance.mcp import McpPolicyProxy, McpToolRequest, McpToolResult, normalize_mcp_evidence

    proxy = McpPolicyProxy()
    schema = {"type": "object", "properties": {"count": {"type": "integer", "minimum": 1}}, "required": ["count"]}
    assert proxy._validate_schema({"count": 2}, schema, label="argument", root_name="args") is None
    assert proxy._validate_schema({"count": 0}, schema, label="argument", root_name="args") is not None

    req = McpToolRequest(session_id="s1", decision_id=None, tool_name="fetch", requested_args={"q": "x"}, server_id="srv1")
    res = McpToolResult(status="success", payload={"text": "Verified result body", "url": "https://example.org/p"}, server_fingerprint="fp1", result_hash="h1")
    evs = normalize_mcp_evidence(req, res)
    assert len(evs) == 1 and evs[0]["source_type"] == "web" and evs[0]["acquisition"]["format"] == "mcp_tool_output" and evs[0]["source_url"] == "https://example.org/p"


# 2. Step 2: Co-STORM tree, LATS semantic scorer, RAPTOR, learning/preferences
def test_costorm_knowledge_tree_and_user_guidance():
    from app.research_perspectives import apply_user_guidance, knowledge_map

    state = {
        "user_query": "LLM serving systems",
        "task_id": "t1",
        "session": {"owner_id": "u1"},
        "plan_manifest": {"plan_version": "pv1", "perspectives": [{"perspective_id": "p1", "label": "Sys", "question": "How?", "rationale": "r", "node_ids": []}]},
        "collected_evidence": [],
        "method_workflow": {},
    }
    upd = apply_user_guidance(state, "Focus on prefill/decode disaggregation", perspective_id="p1")
    state["method_workflow"] = upd["method_workflow"]
    km = knowledge_map(state)
    assert km["knowledge_tree"]["children"][0]["user_guidance"] == ["Focus on prefill/decode disaggregation"]
    with pytest.raises(ValueError, match="unknown_node_perspective"):
        apply_user_guidance(state, "bad", perspective_id="missing")


def test_lats_semantic_value_scorer_and_bounds():
    from app.lats_search import LatsPolicy, bm25_value_scorer

    pol = LatsPolicy(semantic_value_weight=0.4)
    assert pol.semantic_value_weight == 0.4
    score = bm25_value_scorer("DistServe latency", [{"content": "DistServe improves prefill latency"}])
    assert 0.0 < score <= 1.0


def test_raptor_available_and_learning_awm_preferences():
    from app.rag.raptor import raptor_dependencies_available
    from app.research_learning import apply_preference_defaults, rank_workflow_catalog

    assert raptor_dependencies_available() is True
    merged = apply_preference_defaults({"query": "x", "language": "en"}, {"preferred_language": "zh", "preferred_depth": "long"})
    assert merged["language"] == "en"
    assert merged["report_length"] == "long"

    comp = {
        "ready": True,
        "profiles": {
            "planner": {
                "ready": True,
                "entries": [
                    {"skill_id": "s1", "version": 1, "name": "arXiv Paper Digest", "description": "academic paper benchmark", "tags": ["paper"], "activation": "registered_metadata_match", "research_program": {"steps": []}},
                    {"skill_id": "s2", "version": 1, "name": "Retail Pricing Tracker", "description": "ecommerce sku price", "tags": ["retail"], "activation": "registered_metadata_match", "research_program": {"steps": []}},
                ],
            }
        },
    }
    ranked = rank_workflow_catalog(comp, "academic paper benchmark", limit=2)
    assert ranked[0]["skill_id"] == "s1"


# 3. Step 3 & Step 7: R8 figures, multi-event timeline, PyMuPDF layout fallback, extended charts, PPTX import/export
def test_experiment_comparison_and_extended_matplotlib_rendering():
    from app.figure_renderer import render
    from app.research_figures import build_experiment_comparison_chart, check_figure_requirements_coverage, revise_single_figure_spec

    exp_chart = build_experiment_comparison_chart(
        "推理吞吐对照",
        [
            {"group_id": "g1", "metric": "Throughput", "unit": "tok/s", "condition_summary": "A100 80GB ShareGPT",
             "entries": [{"label": "Baseline", "value": 120.0, "is_baseline": True, "citation_ids": ["citation:1"]},
                         {"label": "DistServe", "value": 240.0, "citation_ids": ["citation:1"]}]},
        ],
        available_citations={"citation:1"},
    )
    charts = [
        exp_chart,
        {"chart_id": "tl1", "title": "多事件时间轴", "kind": "timeline", "unit_label": "事件", "axis_lower": "2024-01-01", "axis_upper": "2025-12-31",
         "events": [
             {"event_id": "e1", "event_type": "publication", "label": "Paper A", "lower": "2024-07-01", "upper": "2024-07-31", "date_label": "2024-07"},
             {"event_id": "e2", "event_type": "open_source_release", "label": "Code v1", "lower": "2025-01-10", "upper": "2025-01-10", "date_label": "2025-01-10"},
         ]},
        {"chart_id": "mp1", "title": "Multi Panel", "kind": "multi_panel", "unit_label": "ms",
         "panels": [{"title": "P1", "unit_label": "ms", "points": [{"label": "A", "value": 10}, {"label": "B", "value": 20}]},
                    {"title": "P2", "unit_label": "ms", "points": [{"label": "A", "value": 5}, {"label": "B", "value": 8}]}]},
        {"chart_id": "hm1", "title": "Heatmap", "kind": "heatmap", "unit_label": "score",
         "row_labels": ["R1", "R2"], "col_labels": ["C1", "C2"], "matrix_values": [[0.9, 0.4], [None, 0.8]]},
        {"chart_id": "sc1", "title": "Scatter", "kind": "scatter", "x_label": "Latency", "y_label": "Quality", "unit_label": "pts",
         "points": [{"label": "M1", "x": 10, "y": 85}, {"label": "M2", "x": 20, "y": 92}]},
        {"chart_id": "rd1", "title": "Radar", "kind": "radar", "unit_label": "1-5",
         "axes": ["A", "B", "C", "D"], "series": [{"label": "Sys1", "values": [4.5, 4.0, 4.2, 4.8]}]},
    ]
    plan = {"figures": [{"chart_id": c["chart_id"], "kind": c["kind"], "width": 7, "height": 4.5, "dpi": 120, "palette": "colorblind"} for c in charts]}
    out = render({"plan": plan, "charts": charts})
    assert len(out["assets"]) == 6
    assert all(a["png"].startswith("data:image/png;base64,") for a in out["assets"])

    cov = check_figure_requirements_coverage([{"requirement_id": "r1", "chart_id": "experiment_comparison"}], charts)
    assert cov["complete"] is True
    updated, rev = revise_single_figure_spec(charts, "experiment_comparison", {"title": "更新后的对照"}, allowed_citations={"citation:1"})
    assert rev["title"] == "更新后的对照" and rev["locally_revised"] is True


def test_pymupdf_pdf_figure_extraction_and_pptx_roundtrip():
    import fitz
    from app.report_layout import parse_layout_sample
    from app.report_pptx import export_report_pptx
    from app.source_figure_extraction import extract_figure_layout_pymupdf

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(fitz.Rect(72, 100, 500, 260), color=(0, 0, 1))
    page.insert_text((72, 290), "Figure 1: Architecture overview of DeepIntel system.")
    pdf_bytes = doc.tobytes()
    doc.close()

    layout = extract_figure_layout_pymupdf(pdf_bytes)
    assert layout["fallback_backend"] == "pymupdf_local_caption_region"
    assert len(layout["figures"]) == 1 and layout["figures"][0]["figure_name"] == "1"

    pptx_bytes = export_report_pptx(
        {
            "title": "DeepIntel Test Deck",
            "summary": [{"text": "Key finding with evidence."}],
            "modules": [{"module_id": "m1", "title": "Findings", "paragraphs": [{"text": "Finding body", "citations": ["citation:1"]}]}],
            "citations": [{"citation_id": "citation:1", "source_title": "Paper X", "source_url": "https://example.org"}],
        }
    )
    parsed = parse_layout_sample(pptx_bytes, "pptx")
    assert parsed["parse"]["format"] == "pptx"
    assert parsed["parse"]["source_content_retained_in_layout"] is False
    assert len(parsed["layout"]["sections"]) >= 3


# 4. Step 4, Step 5, Step 6: RAG reuse/legacy import, core claim ownership, budget forecast, P1 & Jev
def test_rag_incremental_reuse_and_legacy_catalog_import():
    from app.rag_corpus import incremental_corpus_reuse, parse_legacy_catalog_import

    res = incremental_corpus_reuse(
        "owner-1",
        {"owner_id": "owner-1", "sources": [{"source_id": "s1", "parse_version_id": "pv1", "content_hash": "h1", "reading_status": "done"}]},
        [
            {"source_id": "s1", "parse_version_id": "pv1", "content_hash": "h1", "work_id": "w1"},
            {"source_id": "s2", "parse_version_id": "pv2", "content_hash": "h2", "work_id": "w2"},
        ],
    )
    assert len(res["reused"]) == 1 and res["refresh_required_source_ids"] == ["s2"]

    tsv = "work_id\ttitle\tkind\turl\nw1\tDistServe Paper\tfulltext\thttps://arxiv.org/abs/2401.09670\n"
    imp = parse_legacy_catalog_import(tsv, fmt="auto")
    assert imp["format"] == "tsv" and imp["imported_count"] == 1


def test_core_claim_ownership_budget_and_p1_helpers():
    from app.adaptive_budget import full_entry_cost_forecast
    from app.claim_scope_dependencies import cross_chapter_invalidation, merge_synonymous_claim_ownership
    from app.claim_scope_windows import merge_window_decisions, partition_oversized_contexts
    from app.jev_decisions import screen_corpus_item
    from app.report_content_units import align_rewritten_paragraphs
    from app.report_document_review import assess_criterion_internal_progress
    from app.skills.stages import select_fine_grained_skills

    ownership = merge_synonymous_claim_ownership([
        {"claim_id": "c1", "chapter_id": "ch1", "text": "DistServe disaggregates prefill and decode phases", "citation_ids": ["citation:1"]},
        {"claim_id": "c2", "chapter_id": "ch2", "text": "DistServe disaggregates prefill and decode phases", "citation_ids": ["citation:1"]},
        {"claim_id": "c3", "chapter_id": "ch3", "text": "Unrelated topic about database storage", "citation_ids": ["citation:2"]},
    ])
    inv = cross_chapter_invalidation(ownership, modified_chapters=["ch1"])
    assert "ch2" in inv["affected_chapters"] and "ch3" in inv["unaffected_chapters"]

    fc = full_entry_cost_forecast(
        {"query_understanding": {"research_methods": {"raptor": {"max_layers": 2}, "search_r1": {"max_rounds": 2}}}, "dag": {"nodes": []}},
        {"max_total_tokens": 100000, "used_total_tokens": 10000, "reserved_inflight_tokens": 0},
        pricing={"input_per_1m": 2.0, "output_per_1m": 8.0, "currency": "CNY"},
    )
    assert fc["currency"] == "CNY" and "raptor" in fc["entries"] and "search_r1" in fc["entries"]

    aligned = align_rewritten_paragraphs(
        [{"unit_id": "u1", "text": "DistServe separates prefill and decode", "citations": ["citation:1"]}],
        [{"unit_id": "u2", "text": "DistServe separates prefill and decode stages", "citations": ["citation:1"]}],
    )
    assert aligned["all_resolved"] is True and aligned["alignments"][0]["relation"] == "one_to_one_rewrite"

    prog = assess_criterion_internal_progress(
        [{"paragraph_id": "p1", "reason": "missing latency unit", "blocking": True}],
        [],
        criterion_id="accuracy",
    )
    assert prog["allow_continuation"] is True

    part = partition_oversized_contexts({"ctx1": {"text": "A sentence. " * 700}}, max_context_bytes=4000, max_chunk_chars=1200, overlap_chars=100)
    assert part["split_count"] == 1 and len(part["windows"]) >= 2
    merged = merge_window_decisions([{"k1": {"required": False, "dependencies_complete": True, "depends_on": ["a"]}},
                                     {"k1": {"required": True, "dependencies_complete": False, "depends_on": ["b"]}}])
    assert merged["k1"]["required"] is True and merged["k1"]["dependencies_complete"] is False

    # Jev unconfigured cleanly signals LLM fallback
    res, _, err = screen_corpus_item({}, scope_summary="LLM serving", item_excerpt="DistServe paper")
    assert res is None and err == "jev_not_configured_use_llm"

    # Fine-grained skill selection preserves explicit user selection
    ctx = {
        "stage_compilation": {
            "schema_version": "adrs-stage-skills-v2-shared-sections",
            "ready": True,
            "profiles": {
                "analyst": {
                    "ready": True,
                    "entries": [
                        {"skill_id": "exp", "name": "Explicit", "activation": "explicit_user_selection"},
                        {"skill_id": "a1", "name": "Serving Latency Analysis", "activation": "registered_metadata_match"},
                        {"skill_id": "a2", "name": "Bioinformatics", "activation": "registered_metadata_match"},
                        {"skill_id": "a3", "name": "Legal Contract", "activation": "registered_metadata_match"},
                    ],
                }
            },
        },
        "resolved_skills": [
            {"skill_id": "a1", "description": "prefill decode latency serving", "tags": ["llm"], "keywords": ["latency"]},
            {"skill_id": "a2", "description": "dna sequencing", "tags": ["bio"], "keywords": ["gene"]},
            {"skill_id": "a3", "description": "law statute", "tags": ["law"], "keywords": ["contract"]},
        ],
    }
    picked = select_fine_grained_skills(ctx, "analyst", query="llm serving latency", max_auto_skills=1)
    assert set(picked["selected_skill_ids"]) == {"exp", "a1"}


def test_evolution_loop_main_pipeline_wiring(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.agents.planner import PlannerAgent
    from app.api.research import ResearchRequest
    from app.research_learning import apply_preference_to_research_request, planner_learning_hints

    # 1. User preferences fill only unset ResearchRequest fields and preserve explicit ones
    req = ResearchRequest(query="Evaluate LLM serving latency and throughput", output_length="short")
    updated, applied = apply_preference_to_research_request(
        req,
        {
            "preferences": {
                "preferred_channels": ["web", "github"],
                "preferred_depth": "long",
                "preferred_template": "technology-comparison-v1",
                "preferred_drawing_mode": "auto_skill",
                "preferred_report_format": "pptx",
            }
        },
    )
    assert updated.output_length == "short"  # explicit value preserved
    assert updated.channels == ["web", "github"]
    assert updated.delivery.template == "technology-comparison-v1"
    assert updated.delivery.drawing_mode == "auto_skill"
    assert "pptx" in updated.delivery.formats
    assert "output_length" not in applied and "channels" in applied

    # 2. Cross-task Reflexion episodes flow into planner_learning_hints even before any in-task episode
    state = {
        "task_id": "t-new",
        "session": {
            "owner_id": "00000000-0000-0000-0000-000000000001",
            "cross_task_episodes": [
                {
                    "episode_id": "ep-prev-1",
                    "observation": "Timeout on dynamic JS page",
                    "lesson": "Prefer direct arXiv PDF or static endpoint before browser fetch",
                    "next_action": "Use arxiv search first",
                }
            ],
        },
        "method_workflow": {},
    }
    hints = planner_learning_hints(state, cross_task_episodes=state["session"]["cross_task_episodes"])
    assert "ep-prev-1" in hints and "Prefer direct arXiv PDF" in hints

    # 3. PlannerAgent uses rank_workflow_catalog (bm25s) to order offered workflows
    captured_messages = {}

    def fake_call_chat(client, model, fallback, **kwargs):
        captured_messages["messages"] = kwargs.get("messages")
        msg = SimpleNamespace(content=json.dumps({"dag_name": "test", "nodes": [{"node_id": "n1", "node_type": "search", "query": "llm serving"}]}))
        resp = SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)
        return resp, model, False

    monkeypatch.setattr("app.agents.planner.call_chat_with_fallback", fake_call_chat)
    monkeypatch.setattr("app.agents.planner.create_fallback_llm_client", lambda: None)
    monkeypatch.setattr(PlannerAgent, "client", property(lambda self: SimpleNamespace(base_url="https://api.openai.com/v1")))
    planner = PlannerAgent()
    planner.stage_skill_compilation = {
        "ready": True,
        "profiles": {
            "planner": {
                "ready": True,
                "effective_tools": ["search", "browser", "rag"],
                "entries": [
                    {
                        "skill_id": "wf-retail",
                        "version": 1,
                        "name": "Retail Pricing Audit",
                        "description": "ecommerce sku discount tracking",
                        "tags": ["retail"],
                        "activation": "registered_metadata_match",
                        "research_program": {"steps": [{"node_id": "s1", "tool": "search", "query_template": "{{question}}", "depends_on": []}]},
                    },
                    {
                        "skill_id": "wf-general",
                        "version": 1,
                        "name": "General Benchmark Survey",
                        "description": "basic benchmark survey checklist",
                        "tags": ["survey"],
                        "activation": "registered_metadata_match",
                        "research_program": {"steps": [{"node_id": "s1", "tool": "search", "query_template": "{{question}}", "depends_on": []}]},
                    },
                    {
                        "skill_id": "wf-llm",
                        "version": 2,
                        "name": "LLM Serving Benchmark Workflow",
                        "description": "prefill decode latency throughput paper evaluation",
                        "tags": ["llm", "benchmark"],
                        "activation": "registered_metadata_match",
                        "research_program": {"steps": [{"node_id": "s1", "tool": "search", "query_template": "{{question}}", "depends_on": []}]},
                    },
                ],
            }
        },
    }
    planner.create_dag("Evaluate LLM serving latency and throughput benchmark")
    user_msg = captured_messages["messages"][1]["content"]
    assert "wf-llm" in user_msg and "wf-retail" not in user_msg
    assert user_msg.index("wf-llm") < user_msg.index("wf-general")

