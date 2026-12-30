"""Offline controls for the retained-body failures. No endpoint or paid model."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import extract_claims, _scope_conflict
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.publication_revision import (
    _assemble_repairs, _protect_inherited_citations, _request_edits, _split_shared_tail, _target_batches,
)


def source(n, quote):
    return Evidence(evidence_id=f"page-{n}", source_title=f"Trial {n}", content=quote,
                    acquisition={"coverage": "full_text"}, collected_by="browser")


def attach(row, n, quote):
    ex = dict(citation_id=n, evidence_id=f"page-{n}", excerpt_id=f"e-{n}", quote=quote,
              start=0, end=len(quote))
    row.setdefault("excerpts", []).append(ex)
    row.setdefault("source_checks", []).append(dict(evidence_id=ex["evidence_id"], excerpt_id=ex["excerpt_id"],
        quote_valid=True, source_quote=quote, quote=quote, quote_start=0, quote_end=len(quote)))


def test_failed_shared_tail_has_a_local_recheck_candidate_without_dropping_any_source():
    body = "Alpha measured delay. Beta measured fairness. [citation:1][citation:2]"
    first, last = rows = extract_claims(body)
    first.update(status="supported", model_verdict="supported", reason="supported")
    last.update(status="unverifiable", model_verdict="unverifiable", reason="First source does not test fairness.")
    attach(first, 1, "Alpha measured delay.")
    attach(last, 2, "Beta measured fairness.")
    edit = _split_shared_tail(last, rows)
    assert edit
    edits = {last["claim_id"]: edit}
    assert _protect_inherited_citations(rows, edits) == {first["paragraph_id"]}
    updated, obligations = _assemble_repairs(body, rows, edits, {})
    assert [r["citation_ids"] for r in extract_claims(updated)] == [[1], [2]]
    assert set(obligations) == {row["claim_id"] for row in rows}
    assert last["status"] == "unverifiable"
    first["status"] = "unsupported"
    assert _split_shared_tail(last, rows) is None


def proposed(text, replacement, quote):
    row, = extract_claims(text + " [citation:1]")
    row.update(status="contradicted", reason="Reopen the experiment.", model_verdict="contradicted")
    attach(row, 1, quote)
    targets, = _target_batches([row], [source(1, quote)])
    def respond(**kw):
        content = json.dumps({"repairs": [{"claim_id": row["claim_id"],
                                            "replacement": replacement + " [citation:1]"}]})
        return NS(choices=[NS(finish_reason="stop", message=NS(content=content))],
                  usage=NS(prompt_tokens=100, completion_tokens=35, total_tokens=135))
    return _request_edits(targets, is_zh=True, client=NS(chat=NS(completions=NS(create=respond))),
                          model="fixture", budget=ModelTokenBudget(None), deadline=None, rejected={})


@pytest.mark.parametrize("quote,bad,good", [
    ("Figure 7: Latency at 40% load. The trial reduced waiting by up to 41.8%.",
     "等待时间降 41.8%，选段未给出负载。", "40% 负载下等待时间最多降 41.8%。"),
    ("We reduced the deadline miss rate by 20% in the testbed. In simulations the rate fell by 75%.",
     "实机测试床测得错过截止期比例降 75%。", "仿真中错过截止期比例降 75%。"),
    ("The tests reduce flow completion times by up to 45.1%, 41.8% and 38.7% respectively.",
     "流完成时间分别降 45.1%、41.8% 和 38.7%。", "流完成时间分别最多降 45.1%、41.8% 和 38.7%。"),
    ("Experiments show a latency reduction of 86.6% on the busiest queue.",
     "引文中未出现假设中的 86.6%。", "繁忙队列中的延迟降幅为 86.6%。"),
    ("Copyright 2018. The adapter supports priority flow control.",
     "适配器支持流量控制，该文档未标注日期。", "这份带有 2018 年版权标记的材料说明适配器支持流量控制。"),
])
def test_contradictory_rewording_is_rejected_before_another_semantic_request(quote, bad, good):
    assert not proposed("测量值未核实。", bad, quote)
    assert proposed("测量值未核实。", good, quote)


def test_supported_verdict_does_not_override_explicit_load_in_the_original():
    quote = "Figure 7 shows flow completion times at 40% load."
    row, = extract_claims("图表给出流完成时间，但选段未给出负载强度。 [citation:1]")
    attach(row, 1, quote)
    assert _scope_conflict(row, {"page-1": source(1, quote)})
    row["text"] = "图表给出 40% 负载下的流完成时间，但无法确认生产部署表现。 [citation:1]"
    assert not _scope_conflict(row, {"page-1": source(1, quote)})


def test_repair_cannot_reuse_a_rejected_inference_without_one_of_its_premises():
    row, = extract_claims("One trial is more relevant under load. [citation:1][citation:2]")
    row.update(status="unsupported", reason="Need both observations.",
               synthesis_requirement={"relation":"different_conditions", "citation_ids":[1,2]})
    attach(row, 1, "Trial A tested a busy link.")
    attach(row, 2, "Trial B tested an idle link.")
    rejection = {}
    changed = _assemble_repairs(row["text"], [row], {row["claim_id"]: "Test trial A. [citation:1]"}, rejection)
    assert not changed and row["claim_id"] in rejection
