"""A source verdict alone does not establish that an edit fixed the original issue."""

import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report, extract_claims
from app.graph.state import Evidence
from app.query_understanding import identity
from app.recovery_policy import reviewed_clause_progress


@pytest.mark.parametrize("correct", [True, False, "expanded"])
def test_preserve_measurements_only_after_correcting_the_measured_subject(correct):
    from test_competitor_grid import GRID
    from app.llm_budget import BudgetedClient, ModelTokenBudget
    from app.publication_revision import revise_publication_report

    source = Evidence(evidence_id="measurement", collected_by="browser", content=GRID,
                      acquisition={"coverage": "full_text"})
    content = "32KB 吞吐敏感 QP 与 8KB QP 竞争时由 76.8 Gbps 降至 22.5 Gbps [citation:1]。"
    repaired = "8KB 吞吐敏感 QP 与 32KB QP 竞争时由 76.8 Gbps 降至 22.5 Gbps [citation:1]。"

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            row, = packet["claims"]
            links = [dict(obligation_id=p["obligation_id"], relation="direct_correction", reason="Reviewed")
                     for p in row.get("repair_obligations", [])]
            output = {"verdicts": [dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                                        premise_status="supported", conclusion_status="entailed",
                                        passage_numbers=[1], reason="Evaluated", repair_relations=links)]}
        else:
            target, = packet["targets"]
            actual = {s["expected_subject"] for s in target.get("measurement_subjects", [])}
            candidate = repaired if correct else content
            if correct == "expanded":
                candidate = candidate.replace(" [citation:1]", "，32KB QP 为 54.3 Gbps [citation:1]")
            output = {"repairs": [dict(claim_id=target["claim_id"], replacement=candidate)]
                      if actual == {"8KB"} and not target.get("unverified_quantities") else []}
        return NS(choices=[NS(message=NS(content=json.dumps(output)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(content, [source], client=BudgetedClient(client, budget, "audit"), model="fixture")
    result, audit = revise_publication_report(content, initial, evidence=[source], client=client,
                                              model="fixture", budget=budget, deadline=None)
    accept = correct is True
    assert result == (repaired if accept else content)
    assert audit["needs_review"] is not accept
    assert bool(audit["numeric_audit"]["mismatch_count"]) is not accept


@pytest.mark.parametrize("case", ["range", "different_title", "deployment", "rejected", "other_number"])
def test_review_period_is_not_an_experiment_date_and_still_requires_reaudit(case):
    from app.llm_budget import BudgetedClient, ModelTokenBudget
    from app.publication_revision import revise_publication_report

    title = "# 2024–2025 年数据中心网络研究"
    prefix = "在 2024–2025 年可核实的材料中，"
    if case == "deployment":
        prefix = "在 2024–2025 年生产部署中，"
    if case == "different_title":
        title = "# 2023–2024 年数据中心网络研究"
    value = 90 if case == "other_number" else 60
    content = f"{title}\n\n{prefix}共享缓冲方案减少 {value}% 暂停。该实验使用了仿真。 [citation:1]"
    source = Evidence(evidence_id="simulation", collected_by="browser",
                      content="2024: 共享缓冲方案在仿真实验中减少 60% 暂停。",
                      acquisition={"coverage": "full_text"})
    checks = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        output = {"repairs": []}
        if "claims" in packet:
            verdicts = []
            for row in packet["claims"]:
                links = row.get("repair_obligations", [])
                checks.extend(links)
                verdicts.append(dict(
                    claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                    premise_status="supported", conclusion_status="entailed", reason="Test checked.",
                    passage_numbers=[p["passage_number"] for p in row["passages"]],
                    repair_relations=[dict(obligation_id=pair["obligation_id"], reason="Reviewed.",
                                           relation="different_claim" if case == "rejected" else "direct_correction")
                                      for pair in links]))
            output = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(output)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(content, [source], client=BudgetedClient(client, budget, "audit"), model="fixture")
    result, audit = revise_publication_report(content, initial, evidence=[source], client=client,
                                              model="fixture", budget=budget, deadline=None)
    if case == "range":
        assert not audit["needs_review"] and not audit["numeric_audit"]["mismatch_count"]
        assert result == content.replace(prefix, "在本报告所涉时期可核实的材料中，")
        assert audit["numeric_audit"]["verified_tuples"] == 1
    else:
        assert result == content and audit["needs_review"]
    assert bool(checks) == (case in {"range", "rejected"})


@pytest.mark.parametrize("answer, accepted", [
    ("complete", True), ("overlapping", True), ("incorrect", False), ("empty", False), ("different_claim", False),
    ("lost_anchor", False), ("abstain", False), ("explicit_rejection", False),
])
def test_recheck_malformed_repair_link_once_with_unchanged_evidence(answer, accepted):
    original = "The hardware improved latency [citation:1]."
    content = "The prototype reduced queueing delay [citation:1]."
    source = Evidence(evidence_id="demo", collected_by="browser", content="The prototype reduced queueing delay.",
                      acquisition={"coverage": "full_text"})
    row, = extract_claims(content)
    pair = dict(original_claim=original, original_status='unsupported', original_reason='Narrow the scope.',
                original_paragraph=original, candidate_claim=content, original_citations=[1],
                candidate_wire=identity(row['paragraph_context']), candidate_paragraph_id=row['paragraph_id'],
                source_window_id=None)
    pair['obligation_id'] = identity(pair)
    requests = []

    def respond(**params):
        packet = json.loads(params["messages"][-1]["content"].splitlines()[1])
        requests.append(packet)
        target, = packet['claims']
        obligation, = target["repair_obligations"]
        bad = len(requests) == 1 and answer != 'explicit_rejection'
        relation = "different_claim" if answer in ("different_claim", "explicit_rejection") else "direct_correction"
        item = {"claim_id": target["claim_id"], "status": "supported", "reason": "The test supports the wording.",
                "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": [1] if bad or answer != "lost_anchor" else [999],
                "repair_relations": [{
                    "obligation_id": "old-repair" if bad or answer == "incorrect" else obligation['obligation_id'],
                    "relation": relation, "reason": "Scope checked." if bad or answer != "empty" else "",
                }]}
        if answer == "abstain" and not bad:
            item["status"] = "unverifiable"
        if answer == "overlapping":
            # The reviewer selected the numbered full excerpt describing the
            # delay. Requiring a fresh decision must never expand that excerpt.
            item["passage_numbers"] = [e["excerpt_reference"] for e in packet["excerpts"]
                                       if e["quote"] == source.content]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [item]})), finish_reason="stop")],
                  usage=NS(prompt_tokens=300, completion_tokens=100, total_tokens=400))

    context = {row['paragraph_context']: [{"evidence_id": "demo", "citation_id": 1, "excerpt_id": "demo:4:20",
                                           "start": 4, "end": 20, "quote": source.content[4:20]}]}
    result = audit_report(content, [source], client=NS(chat=NS(completions=NS(create=respond))),
                          paragraph_source_context=context if answer == "overlapping" else None,
                          model="fixture", repair_obligations=[pair])
    assert len(requests) == (1 if answer == 'explicit_rejection' else 2)
    if answer == "overlapping":
        assert [c['source_quote'] for c in result['claims'][0]['source_checks']] == [source.content]
    else:
        assert requests[0]['excerpts'] == requests[-1]['excerpts']
    change = dict(unresolved_claim=original, candidate_claim=content, candidate_wire=pair['candidate_wire'],
                  repair_obligation=pair)
    assert reviewed_clause_progress(result, [change], require_relation=True) is accepted
