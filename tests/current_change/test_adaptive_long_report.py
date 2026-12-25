"""Exercise ordinary long reports via the existing report producer, without paid calls."""

import json
from types import SimpleNamespace as NS

import httpx
import pytest

from app.agents import report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget


class ResearchEditor:
    def __init__(self, *, interrupt=False, wrong_source=False):
        self.chat = NS(completions=self)
        self.interrupt = interrupt
        self.wrong_source = wrong_source
        self.groups = []
        self.editing_material = []

    def create(self, **request):
        # A provider supporting the old one-shot Markdown request as well as
        # the new structured evidence reading and editorial contracts.
        if request.get("stream"):
            return [NS(choices=[NS(delta=NS(content="一项结果 [citation:1]"), finish_reason="stop")])]
        payload = json.JSONDecoder().raw_decode(request["messages"][-1]["content"].split("\n", 1)[1])[0]
        if "sources" in payload:
            self.groups.append([s["citation_id"] for s in payload["sources"]])
            if self.interrupt and len(self.groups) == 2:
                raise httpx.ReadTimeout("transport interrupted")
            value = {
                "notes": [
                    {
                        "citation": 99 if self.wrong_source else s["citation_id"],
                        "quote": s["excerpts"][0]["quote"][:24],
                        "finding": s["title"],
                        "condition": "原研究样本",
                        "role": "counter" if s["citation_id"] == 10 else "support",
                    }
                    for s in payload["sources"]
                ]
            }
        else:
            self.editing_material = payload["notes"]
            refs = [n["citation"] for n in self.editing_material if n["role"] == "counter"]
            value = {
                "title": "两类样本差异",
                "lead": {"text": "两个样本的结果不同。", "citations": [1, *refs]},
                "sections": [
                    {
                        "heading": "样本条件",
                        "paragraphs": [
                            {"text": "干预后两个样本呈现不同方向的变化。", "citations": [1, *refs]}
                        ],
                    }
                ],
            }
        return NS(
            choices=[NS(message=NS(content=json.dumps(value, ensure_ascii=False)), finish_reason="stop")]
        )


def write(monkeypatch, provider, saved, *, credit=200000, method=None):
    monkeypatch.setattr(report, "audit_report", lambda *a, **kw: {"reviewed": True})
    agent = report.ReportAgent()
    agent._client = provider
    agent.request_budget = ModelTokenBudget(credit, audit_reserve=10000)
    agent.on_candidate = lambda row: saved.update({row["stage"].split(":", 1)[1]: row})
    evidence = [
        Evidence(
            evidence_id=f"measurement-{i}",
            source_title=f"样本{i}",
            content=(f"在样本{i}中，干预后的测量值发生了" + ("下降" if i == 10 else "上升") + "。") * 40,
            collected_by="browser",
            collected_at="2026-01-01",
        )
        for i in range(1, 11)
    ]
    agent.published, _ = agent.generate_stream(
        "比较干预效果及其研究条件",
        "存在差异",
        evidence,
        None,
        output_length="long",
        skill_prompt=method,
        retained_sections={k: {**v, "validated_root_input": True} for k, v in saved.items()},
    )
    return agent


class FragileEditor(ResearchEditor):
    def __init__(self, persistent=False):
        super().__init__()
        self.edits = 0
        self.persistent = persistent

    def create(self, **request):
        response = super().create(**request)
        message = response.choices[0].message
        article = json.loads(message.content)
        if "sections" in article:
            self.edits += 1
            article["sections"][0]["heading"] = "参考架构的适用条件"
            if self.persistent or self.edits == 1:
                for para in [article["lead"], *article["sections"][0]["paragraphs"]]:
                    para["citations"] = [1]
            message.content = json.dumps(article, ensure_ascii=False)
        return response


def test_method_selection_does_not_break_report_with_auditable_citations(monkeypatch):
    agent = write(monkeypatch, ResearchEditor(), {}, method="按试点条件比较。")
    assert agent.last_audit["reviewed"] and agent.last_context_manifest["cited_sources"] == [1, 10]


def test_single_editor_recovery_keeps_completed_readings_and_auditable_references(monkeypatch):
    editor = FragileEditor()
    agent = write(monkeypatch, editor, {})
    assert (
        editor.edits == 2
        and len(editor.groups) == 2
        and agent.last_context_manifest["cited_sources"] == [1, 10]
    )
    assert agent.last_audit["reviewed"] and len(agent.published) > len(agent.last_draft)


def test_permanent_omission_stops_after_one_repair_without_discarding_readings(monkeypatch):
    editor = FragileEditor(persistent=True)
    saved = {}
    with pytest.raises(report.ReportContractError):
        write(monkeypatch, editor, saved)
    assert len(saved) == 2 and editor.edits == 2
    next_editor = ResearchEditor()
    resumed = write(monkeypatch, next_editor, saved)
    assert not next_editor.groups and resumed.last_context_manifest["cited_sources"] == [1, 10]


def test_frozen_forecast_and_active_progress_are_distinct_from_audit(monkeypatch):
    from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query
    from app.report_planning import writing_plan

    snapshot = interpret_query(
        "整理长期试点的比较报告",
        QueryOptions(),
        DeliveryRequest(output_kind="report"),
        owner_id="user",
        organization=None,
        skill_context={},
        request_limits={"output_length": "long"},
    )
    plan = writing_plan(snapshot)
    assert plan["additional_model_calls"] is None
    assert plan["source_batch_size"] > 0
    saved = {}
    with pytest.raises(report.StreamInterruptedError):
        write(monkeypatch, ResearchEditor(interrupt=True), saved)
    from app.long_report import public_progress

    active = list(saved.values())[-1]["report_context"]
    progress = public_progress(active)
    assert progress == {
        "completed_batches": 1,
        "total_batches": 2,
        "selected_sources": 5,
        "total_sources": 10,
        "reused_batches": 0,
    }
    assert public_progress({"version": "legacy"}) is None


def test_long_audit_can_continue_with_the_retained_editor_text_only(monkeypatch):
    agent = write(monkeypatch, ResearchEditor(), {})
    evidence = [
        Evidence(
            evidence_id=f"measurement-{i}",
            source_title=f"样本{i}",
            content=(f"在样本{i}中，干预后的测量值发生了" + ("下降" if i == 10 else "上升") + "。") * 40,
            collected_by="browser",
            collected_at="2026-01-01",
        )
        for i in range(1, 11)
    ]
    reviewed = []

    def review(body, sources, **context):
        reviewed.append((body, context["previous_audit"], context["source_spans"]))
        return {"needs_review": False}

    monkeypatch.setattr(report, "audit_report", review)
    saved_audit = {"audit_model": agent.model, "audit_incomplete": True}
    options = dict(
        user_query="比较干预效果及其研究条件",
        evidence_list=evidence,
        saved_citations=[c.model_dump() for c in agent.last_citations],
        saved_audit=saved_audit,
        module_report={},
        organization_research={},
        organization_statistics=None,
        technical_reading=None,
        analysis_workflow=None,
        report_context=agent.last_context_manifest,
        writing_plan=agent.last_writing_plan,
    )
    text = agent.last_draft
    with pytest.raises(report.TokenBudgetExceeded):
        agent.resume_audit(saved_report=agent.published + "另一个版本", **options)
    resumed, _ = agent.resume_audit(saved_report=agent.published, **options)
    assert reviewed[0][0] == text and reviewed[0][1] == saved_audit and len(reviewed[0][2]) == 10
    assert len(reviewed) == 1 and resumed == agent.published


def test_later_counterevidence_survives_interruption_and_changes_reader_citations(monkeypatch):
    first = ResearchEditor(interrupt=True)
    saved = {}
    with pytest.raises(report.StreamInterruptedError):
        write(monkeypatch, first, saved)
    editor = ResearchEditor()
    result = write(monkeypatch, editor, saved)
    assert {n["citation"] for n in editor.editing_material} == set(range(1, 11))
    assert not set(first.groups[0]).intersection(i for batch in editor.groups for i in batch)
    assert result.last_context_manifest["selected_sources"] == 10
    from app.research_delivery import build_delivery_view

    view = build_delivery_view(
        task_id="trial",
        execution_id=None,
        query="研究",
        report=result.last_draft,
        citations=[c.model_dump() for c in result.last_citations],
        understanding={},
        organization_result=None,
        audit=None,
    )
    assert {c["locator"]["evidence_id"] for c in view["citations"]} >= {"measurement-1", "measurement-10"}
    assert result.last_context_manifest["reused_batches"] == 1


def test_reject_untraceable_long_report_before_publication(monkeypatch):
    saved = {}
    with pytest.raises(report.ReportContractError):
        write(monkeypatch, ResearchEditor(wrong_source=True), saved)
    assert not saved


def test_no_budget_for_remaining_batches_cannot_become_a_finished_report(monkeypatch):
    provider = ResearchEditor()
    saved = {}
    with pytest.raises(report.TokenBudgetExceeded):
        write(monkeypatch, provider, saved, credit=31000)
    assert saved and not provider.editing_material


def test_ordinary_long_analysis_can_reach_existing_report_resume(monkeypatch):
    import asyncio
    from app.graph import compiler
    from app.research_context import analysis_input_matches
    from app.graph.state import deserialize_evidence
    from app.agents.analyst import AnalystAgent
    from uuid import uuid4

    task = str(uuid4())
    sources = [
        Evidence(evidence_id=str(i), content="有限材料的独立研究结果。" * 50, collected_by="browser")
        for i in range(10)
    ]
    state = {
        "task_id": task,
        "session": {"session_id": task, "owner_id": str(uuid4()), "execution_id": str(uuid4())},
        "user_query": "比较不同研究样本的效果",
        "output_length": "long",
        "collected_evidence": [s.model_dump(mode="json") for s in sources],
        "skill_context": {},
        "analysis": "",
        "budget_state": {},
        "dag": {"dag_name": "review", "nodes": []},
    }

    async def authorized(value):
        return value

    monkeypatch.setattr("app.source_lifecycle.current_synthesis_state", authorized)
    monkeypatch.setattr(AnalystAgent, "analyze", lambda *args, **kwargs: "受样本影响，结果存在差异。")
    result = asyncio.run(compiler.analyst_node(state))
    state.update(result)
    assert (result.get("analysis_workflow") or {}).get("status") == "completed"
    assert analysis_input_matches(
        state,
        compiler._synthesis_question(state),
        compiler._skill_prompt(state, "analyst") or None,
        compiler._agent_skill_hints(state, "analyst"),
        [deserialize_evidence(row) for row in state["collected_evidence"]],
    )
    sources[-1].content = "此资料的内容已更正"
    assert not analysis_input_matches(
        state,
        compiler._synthesis_question(state),
        compiler._skill_prompt(state, "analyst") or None,
        compiler._agent_skill_hints(state, "analyst"),
        sources,
    )


@pytest.mark.asyncio
async def test_failed_editor_keeps_a_recoverable_graph_frontier_and_no_publication(monkeypatch):
    from app.graph import compiler
    from app.governance.runtime import RuntimePersistence
    from app.db.report_delivery import retained_report_sections
    from uuid import uuid4

    task = str(uuid4())
    agent = report.ReportAgent()
    agent._client = FragileEditor(persistent=True)
    monkeypatch.setattr(report, "ReportAgent", lambda: agent)

    async def authorize(state):
        return state

    persisted = []

    async def save(self, session_id, snapshot, **kwargs):
        persisted.append(snapshot)
        return len(persisted)

    monkeypatch.setattr("app.source_lifecycle.current_synthesis_state", authorize)
    monkeypatch.setattr(RuntimePersistence, "persist_model_checkpoint", save)
    state = {
        "task_id": task,
        "session": {"session_id": task, "owner_id": str(uuid4()), "execution_id": str(uuid4())},
        "user_query": "比较试点效果",
        "output_length": "long",
        "skill_context": {},
        "analysis": "结论因情况而异",
        "analysis_workflow": {"status": "completed"},
        "budget_state": {"max_total_tokens": 250000},
        "dag": {"dag_name": "review", "nodes": []},
        "collected_evidence": [
            Evidence(
                evidence_id=f"trial-{i}",
                source_title=f"试点{i}",
                content="研究条件有差异，不能直接作比较。" * 50,
                reliability=0.9,
                collected_by="browser",
            ).model_dump(mode="json")
            for i in range(1, 11)
        ],
    }
    failed = await compiler.report_node(state)
    state.update(failed)
    assert not state.get("final_report") and state["status"] == "failed"
    assert len(persisted) == 2 and len(retained_report_sections(state)) == 2
    assert state["review_status"].get("reason") == "report_contract_invalid"
    assert (
        state["review_status"]["retryable"]
        and state["review_status"]["recovery_reason"] == "counterevidence_missing_from_report"
    )
    state["analysis"] = "换一份分析"
    assert not retained_report_sections(state)


def test_reference_architecture_section_enters_final_claim_audit(monkeypatch):
    from app.claim_verification import extract_claims

    agent = write(monkeypatch, FragileEditor(), {})
    claims = extract_claims(agent.last_draft)
    assert len(claims) == 2 and claims[-1]["citation_ids"] == [1, 10]


def test_differing_study_conditions_are_editable_rows_with_distinct_review_scopes(monkeypatch):
    from app.claim_verification import extract_claims
    from app.research_delivery import build_delivery_view
    from app.report_publication import export_publication
    from pptx import Presentation
    from app.report_pptx import export_report_pptx
    from io import BytesIO

    class ComparisonEditor(ResearchEditor):
        def create(self, **request):
            response = super().create(**request)
            message = response.choices[0].message
            item = json.loads(message.content)
            if "sections" in item:
                item["sections"][0]["comparisons"] = [
                    {"subject": "试点甲", "condition": "干预后", "outcome": "测量值上升", "citations": [1]},
                    {"subject": "试点乙", "condition": "干预后", "outcome": "测量值下降", "citations": [10]},
                ]
                message.content = json.dumps(item, ensure_ascii=False)
            return response

    agent = write(monkeypatch, ComparisonEditor(), {})
    claims = extract_claims(agent.last_draft)
    assert [c["citation_ids"] for c in claims] == [[1, 10], [1, 10], [1], [10]]
    view = build_delivery_view(
        task_id="comparison",
        execution_id=None,
        query="比较试点",
        report=agent.published,
        citations=[c.model_dump() for c in agent.last_citations],
        understanding={},
        organization_result=None,
        audit={"needs_review": False},
    )
    slides = Presentation(BytesIO(export_report_pptx(view)))
    tables = [s.table for slide in slides.slides for s in slide.shapes if s.has_table]
    assert any([row.cells[0].text for row in table.rows][1:] == ["试点甲", "试点乙"] for table in tables)
    from bs4 import BeautifulSoup

    dom = BeautifulSoup(export_publication(view, "html"), "html.parser")
    # A separate source-coverage table may also appear in the publication.
    tables = [
        [
            [cell.get_text(strip=True) for cell in row.find_all("td")][:3]
            for row in table.select("tr")
            if row.find("td")
        ]
        for table in dom.select("table")
    ]
    assert [["试点甲", "干预后", "测量值上升"], ["试点乙", "干预后", "测量值下降"]] in tables


def test_small_editor_context_keeps_all_fifty_quotes_and_late_counter(monkeypatch):
    class VerboseReader(ResearchEditor):
        def create(self, **request):
            response = super().create(**request)
            message = response.choices[0].message
            value = json.loads(message.content)
            for note in value.get("notes", []):
                note.update(
                    finding="该试点的研究结果受不同外部条件影响。" * 8,
                    role="counter" if note["citation"] == 50 else "support",
                )
            message.content = json.dumps(value, ensure_ascii=False)
            return response

    reader = VerboseReader()
    agent = report.ReportAgent()
    agent._client = reader
    agent.request_budget = ModelTokenBudget(500000, audit_reserve=18000)
    agent.request_budget.context_limit = 21500
    monkeypatch.setattr(report, "audit_report", lambda *args, **options: {"needs_review": False})
    evidence = [
        Evidence(
            evidence_id=f"result-{i}",
            source_title=f"样本{i}",
            collected_by="browser",
            content=f"样本{i}在三个月复查后，实施效果出现了" + ("下降" if i == 50 else "上升") + "。",
        )
        for i in range(1, 51)
    ]
    agent.generate_stream(
        "比较五十个试点的成效", "不同试点的条件与成效不同。" * 400, evidence, None, output_length="long"
    )
    assert len(reader.groups) == 10 and len(reader.editing_material) == 50
    assert all(
        note["quote"] in evidence[note["citation"] - 1].content and note["condition"]
        for note in reader.editing_material
    )
    assert agent.last_context_manifest["cited_sources"] == [1, 50]
    assert agent.request_budget.available("audit") >= 18000


def test_temporary_editor_outage_does_not_recharge_completed_readings(monkeypatch):
    from openai import InternalServerError

    class Overloaded(ResearchEditor):
        def create(self, **kwargs):
            if len(self.groups) == 2:
                raise InternalServerError(
                    "overloaded",
                    response=httpx.Response(503, request=httpx.Request("POST", "https://model.invalid/")),
                    body=None,
                )
            return super().create(**kwargs)

    saved = {}
    with pytest.raises(report.StreamInterruptedError):
        write(monkeypatch, Overloaded(), saved)
    editor = ResearchEditor()
    agent = write(monkeypatch, editor, saved)
    assert not editor.groups and agent.last_context_manifest["reused_batches"] == 2
