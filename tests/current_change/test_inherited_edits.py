"""Repair one misplaced reference without changing other paragraphs' meaning."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, BudgetedClient
from app.publication_revision import revise_publication_report


@pytest.mark.parametrize("shared", [False, True, "neighbor_title", "new_evidence_selection"])
def test_shared_reference_split_preserves_all_originals_and_the_period_qualifier(shared):
    body = ("# 2022–2023 年网络调研\n\n"
            "第一组研究在两台独立的交换机上测试了链路故障响应速度。"
            "第二组工作说明了交换机出口配置。 [citation:1][citation:2]\n\n"
            "后续草案于 2025 年提出，超出 2022–2023 窗口。 [citation:3]")
    if shared in ("neighbor_title", "new_evidence_selection"):
        body = body.replace("第一组研究", "AzurePlan 与 RedPlan").replace("第二组工作", "BlueFlow").replace(
            "[citation:1][citation:2]", "[citation:1][citation:2][citation:4]")
    sources = [Evidence(evidence_id=str(i), collected_by="browser", content=text,
                        acquisition={"coverage": "full_text"}) for i, text in enumerate(
                            ["测试了链路故障响应速度。", "说明了交换机出口配置。", "后续草案于 2025 年提出。"], 1)]
    if shared in ("neighbor_title", "new_evidence_selection"):
        sources[0].source_title = "AzurePlan: measuring link failures"
        sources[1].source_title = "Delivery via BlueFlow"
        sources.append(Evidence(evidence_id="4", collected_by="browser", source_title="RedPlan: timing link failures",
                               content="RedPlan 也测试了故障响应速度。", acquisition={"coverage": "full_text"}))
    links = []

    def respond(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        out = {"repairs": []}
        if "claims" in data:
            mapping = {item["excerpt_reference"]: item["citation_id"] for item in data["excerpts"]}
            verdicts = []
            for row in data["claims"]:
                i = int(row["claim_id"][-1])
                refs = row.get("repair_obligations", [])
                links.extend([i for _ in refs])
                choices = {i}
                if shared in ("neighbor_title", "new_evidence_selection") and i in (1, 2):
                    choices.add(4)
                    if shared == "new_evidence_selection" and i == 2 and 3 in links:
                        choices.discard(4)
                elif i == 1 and shared:
                    choices.add(2)
                numbers = [p["passage_number"] for p in row["passages"]
                           if mapping[p["excerpt_references"][0]] in choices]
                refuse = shared == "new_evidence_selection" and i == 1 and links.count(1) == 1
                verdicts.append(dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                                     premise_status="supported", conclusion_status="entailed",
                                     passage_numbers=numbers, reason="Confirmed experiment.",
                                     repair_relations=[dict(obligation_id=p["obligation_id"],
                                                            relation="uncertain" if refuse else "direct_correction",
                                                            reason="Review alignment.")
                                                       for p in refs]))
            out = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(out)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    audit = audit_report(body, sources, client=BudgetedClient(client, budget, "audit"), model="fixture")
    assert audit['claims'][1]['unanchored_citation_ids'] == [1]
    text, checked = revise_publication_report(body, audit, evidence=sources, client=client, model="fixture",
                                             budget=budget, deadline=None)
    first_ids = [1, 4] if shared in ("neighbor_title", "new_evidence_selection") else [1, 2] if shared else [1]
    assert [r["citation_ids"] for r in checked["claims"]] == [first_ids, [2], [3]]
    assert not checked["needs_review"] and not checked["numeric_audit"]["mismatch_count"]
    assert "2025 年提出，超出" in text and set(links) == {1, 2, 3}


@pytest.mark.parametrize("allow_first", [False, True])
def test_inherited_sources_survive_reassignment_and_other_paragraphs_can_be_repaired(allow_first):
    body = ("青色链路在两台交换机之间单独测量了丢包率与传输时延。红色链路测量了所有流量 [citation:1][citation:2]。"
            "\n\n蓝色链路测试了全部路由 [citation:3]。")
    correct = ["青色链路在两台交换机之间单独测量了丢包率与传输时延 [citation:1]。",
               "红色链路测量了突发流量 [citation:2]。", "蓝色链路测试了备用路由 [citation:3]。"]
    evidence = [Evidence(evidence_id=str(i), collected_by="browser", content=text.split(" [")[0],
                         acquisition={"coverage": "full_text"}) for i, text in enumerate(correct, 1)]
    observed = []

    def respond(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if 'targets' in data:
            out = {"repairs": [dict(claim_id=t["claim_id"], replacement=correct[int(t['claim_id'][-1])-1])
                               for t in data['targets']]}
        else:
            verdicts = []
            sources = {e["excerpt_reference"]: e["citation_id"] for e in data["excerpts"]}
            for row in data['claims']:
                ordinal = int(row["claim_id"][-1])
                obligations = row.get('repair_obligations', [])
                if obligations:
                    observed.append(ordinal)
                verdicts.append(dict(claim_id=row['claim_id'], status="supported" if ordinal == 1 or
                                     row["text"] == correct[ordinal-1] else "unverifiable",
                                     assessment_kind="fact", premise_status="supported",
                                     conclusion_status="entailed", reason="Tested against the linked source.",
                                     passage_numbers=[p["passage_number"] for p in row["passages"]
                                                      if sources[p["excerpt_references"][0]] == ordinal],
                                     repair_relations=[dict(obligation_id=r["obligation_id"],
                                         relation="different_claim" if ordinal == 1 and not allow_first
                                         else "direct_correction", reason="Checked in context.") for r in obligations]))
            out = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(out)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(body, evidence, client=BudgetedClient(client, budget, "audit"), model="fixture")
    assert [r['status'] for r in initial['claims']] == ['supported', 'unverifiable', 'unverifiable']
    text, audit = revise_publication_report(body, initial, evidence=evidence, client=client, model="fixture",
                                            budget=budget, deadline=None)
    assert text.endswith(correct[-1])
    assert bool(audit['needs_review']) is not allow_first
    if allow_first:
        assert text.startswith("".join(correct[:2]))
        assert set(observed) == {1, 2, 3}
    else:
        assert text.startswith(body.split("\n")[0])


@pytest.mark.parametrize("last_supported", [True, False])
@pytest.mark.parametrize("omit_last", [False, True])
def test_last_pass_progress_gets_a_bounded_residual_review(last_supported, omit_last):
    body = "\n\n".join(f"{name}链路已用于生产 [citation:{i}]。" for i, name in enumerate("红绿蓝", 1))
    evidence = [Evidence(evidence_id=str(i), collected_by="browser", content=name + "链路经过单机测试。",
                         acquisition={"coverage": "full_text"}) for i, name in enumerate("红绿蓝", 1)]
    attempts = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            attempts.append([t["claim_id"] for t in packet["targets"]])
            edits = []
            for t in packet["targets"]:
                replacement = t["text"].replace("已用于生产", "经过单机测试")
                if omit_last and t["claim_id"] == "claim:3" and len(attempts) == 3:
                    continue
                if t["claim_id"] == "claim:3" and (not last_supported or len(attempts) < 4):
                    replacement = replacement.replace("单机", ["双机", "多机", "集群", "虚拟机", "实机"][len(attempts)-1])
                edits.append({"claim_id": t["claim_id"], "replacement": replacement})
            result = {"repairs": edits}
        else:
            verdicts = []
            for r in packet["claims"]:
                verdicts.append(dict(claim_id=r["claim_id"], status="supported" if "单机" in r["text"] else "unverifiable",
                                     assessment_kind="fact", premise_status="supported", conclusion_status="entailed",
                                     passage_numbers=[1], reason="Only a single host is documented.",
                                     repair_relations=[dict(obligation_id=c["obligation_id"], relation="direct_correction",
                                                            reason="Checked.") for c in r.get("repair_obligations", [])]))
            result = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(result)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(body, evidence, client=BudgetedClient(client, budget, "audit"), model="fixture")
    text, audit = revise_publication_report(body, initial, evidence=evidence, client=client, model="fixture",
                                            budget=budget, deadline=None)
    assert text.count("经过单机测试") == (3 if last_supported else 2)
    assert bool(audit['needs_review']) is not last_supported
    assert 4 <= len(attempts) <= 5 and all(ids == ["claim:3"] for ids in attempts[1:])


@pytest.mark.parametrize("recover", [True, False])
def test_table_rejects_papers_internal_reference_and_requests_plain_cells(recover):
    source = Evidence(evidence_id="link", collected_by="browser", content="链路在单机测试中正常传输。",
                      acquisition={"coverage": "full_text"})
    body = ("| 对象 | 适用条件 | 观察结果 | 来源 |\n| --- | --- | --- | --- |\n"
            "| 链路 | 单机测试 | 吞吐达到 500 Gbps | [citation:1] |")
    calls = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            row, = packet["claims"]
            out = {"verdicts": [dict(claim_id=row['claim_id'], status="supported", assessment_kind="fact",
                                     premise_status="supported", conclusion_status="entailed", passage_numbers=[1],
                                     reason="Measured on a single host.",
                                     repair_relations=[dict(obligation_id=c["obligation_id"], relation="direct_correction",
                                                            reason="Checked.") for c in row.get("repair_obligations", [])])]}
        else:
            item, = packet['targets']
            calls.append(item)
            out = {"repairs": [dict(claim_id=item["claim_id"], condition="单机测试",
                                    outcome="正常传输" if recover and item.get("rejected_revision") else "正常传输 [11]")]}
        return NS(choices=[NS(message=NS(content=json.dumps(out)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(body, [source], client=BudgetedClient(client, budget, "audit"), model="fixture")
    text, audit = revise_publication_report(body, initial, evidence=[source], client=client, model="fixture",
                                            budget=budget, deadline=None)
    assert text == (body.replace("吞吐达到 500 Gbps", "正常传输") if recover else body)
    assert len(calls) == 2
    assert bool(audit['needs_review']) is not recover
