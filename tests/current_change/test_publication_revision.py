"""Check ordinary report editing against the real auditor with a deterministic provider."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.publication_revision import revise_publication_report


CONTEXT = "东南大学团队在 A100 上测量了单批延迟 [citation:1]。"
FINDING = "实验采用 128 个输入词元 [citation:1]。"
UNSUPPORTED = "所有工作负载的延迟均下降了 25% [citation:1]。"
NARROWED = "在批大小为 1 的实验中，延迟下降了 25% [citation:1]。"
BODY = "# 推理优化\n\n" + CONTEXT + "\n\n- " + FINDING + UNSUPPORTED + "\n"


def exercise(*, replacement=NARROWED, verdict="supported", relation="supported_narrowing", limited=False):
    papers = [Evidence(evidence_id="paper", collected_by="browser", content=(
        "Southeast University tested 128 input tokens on A100. Latency dropped by 25% at batch size 1."
    ))]
    budget = ModelTokenBudget(120000)
    targets, reviewed = [], []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            reviewed.append([row["claim_id"] for row in packet["claims"]])
            results = []
            for row in packet["claims"]:
                status = ("unsupported" if len(reviewed) == 1 else verdict) if row["claim_id"] == "claim:3" else "supported"
                results.append({
                    "claim_id": row["claim_id"], "status": status, "assessment_kind": "fact",
                    "premise_status": "supported", "conclusion_status": "entailed", "passage_number": 1,
                    "reason": "Only batch size 1 was tested.",
                    "repair_relations": [{"obligation_id": item["obligation_id"], "relation": relation,
                                          "reason": "The tested workload is specified."}
                                         for item in row.get("repair_obligations", [])],
                })
            data = {"verdicts": results}
        else:
            targets.extend(packet["targets"])
            data = {"repairs": [{"claim_id": "claim:3", "replacement": replacement}]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(BODY, papers, client=BudgetedClient(client, budget, "audit"), model="reviewer")
    assert initial["supported_claims"] == 2 and initial["audit_incomplete"] is False
    if limited:
        budget.limit = budget.spent + 128
    text, result = revise_publication_report(BODY, initial, evidence=papers, client=client,
                                             model="reviewer", budget=budget, deadline=None)
    return text, result, targets, reviewed, budget


def test_verified_narrowing_preserves_data_and_rechecks_only_the_changed_paragraph():
    text, audit, targets, reviewed, budget = exercise()
    assert text == BODY.replace(UNSUPPORTED, NARROWED)
    assert audit["needs_review"] is False and audit["supported_claims"] == 3
    assert audit["reused_supported_claims"] == 1 and audit["newly_checked_claims"] == 2
    assert [row["claim_id"] for row in targets] == ["claim:3"]
    assert reviewed == [["claim:1", "claim:2", "claim:3"], ["claim:2", "claim:3"]]
    assert [row["purpose"] for row in budget.calls] == ["audit", "report", "audit"]
    assert audit["repair_rounds"][0]["before"] == 1 and audit["repair_rounds"][0]["after"] == 0


@pytest.mark.parametrize("options, calls", [
    ({"verdict": "unsupported"}, 3),
    ({"relation": "different_claim"}, 3),
    ({"replacement": ""}, 2),
    ({"replacement": NARROWED.replace("citation:1", "citation:2")}, 2),
    ({"limited": True}, 1),
])
def test_rejected_or_unaffordable_edits_keep_the_original_unresolved(options, calls):
    text, audit, _, _, budget = exercise(**options)
    assert text == BODY
    assert audit["needs_review"] and audit["supported_claims"] == 2
    assert len(budget.calls) == calls


def test_repair_and_reaudit_receive_the_fourth_located_original_passage():
    observation = "Both telemetry mechanisms consume link bandwidth."
    text = ("Background discussion of the protocol. " * 175) + observation + (" End of the appendix." * 120)
    paper = Evidence(evidence_id="study", source_title="Measurements", collected_by="browser",
                     content=text, acquisition={"coverage": "full_text"})
    original = "两种方案都消耗带宽，并且影响很大 [citation:1]。"
    narrowed = "两种遥测方案都消耗链路带宽 [citation:1]。"
    start = text.index(observation)
    spans = {"study": [("long_report_quote", i, i+60) for i in (0, 200, 400)]
             + [("long_report_quote", start, start+len(observation))]}
    budget = ModelTokenBudget(None)
    edits = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            target = packet["targets"][0]
            edits.append(target)
            present = any(observation in p["quote"] for p in target["passages"])
            data = {"repairs": [{"claim_id": target["claim_id"], "replacement": narrowed}] if present else []}
        else:
            claim = packet["claims"][0]
            fragments = {ex["excerpt_reference"]: ex["quote"] for ex in packet["excerpts"]}
            number = next((p["passage_number"] for p in claim["passages"] if observation in
                           "".join(fragments[k] for k in p["excerpt_references"])), None)
            supported = number is not None and claim["text"] == narrowed
            data = {"verdicts": [{
                "claim_id": claim["claim_id"], "status": "supported" if supported else "unsupported",
                "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
                "passage_number": number or 1, "reason": "No magnitude was established.",
                "repair_relations": [{"obligation_id": pair["obligation_id"], "relation": "supported_narrowing",
                                      "reason": "The candidate removed the magnitude."}
                                     for pair in claim.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(original, [paper], client=BudgetedClient(client, budget, "audit"), model="reviewer")
    revised, verdict = revise_publication_report(original, initial, evidence=[paper], client=client, model="reviewer",
                                                budget=budget, deadline=None, source_spans=spans,
                                                clarification="保留原文可以支持的判断，明确指出差异。")
    assert revised == narrowed
    assert len(edits) == 1
    assert not verdict["needs_review"] and verdict["supported_claims"] == 1
    check = verdict["claims"][0]["source_checks"][0]
    assert check["quote_valid"] and observation in check["source_quote"]
    assert text[check["quote_start"]:check["quote_end"]] == check["source_quote"]


@pytest.mark.parametrize(("original", "claimed", "mismatches"), [
    ("Lat-Sensitive (256B Msg.) 2.44 us", "256B 时延敏感型 QP", 0),
    ("Lat-Sensitive (256B Msg.) 2.44 us", "256B QP 的时延", 0),
    ("The model has 256B parameters.", "256B 带宽饥饿型 QP", 1),
    ("The model has 256B parameters.", "模型规模为 256B 参数。", 0),
    ("The fairness index reached 1.6 times that of the original BBR.", "公平性指数达到原来的 1.6 倍。", 0),
    ("The transfer was repeated 5 times during the test.", "吞吐率达到原来的 5 倍。", 1),
    ("This version measured 2 times as much traffic.", "流量达到原来的 2 倍。", 0),
    ("We measured 2 times the original value.", "此值达到原来的 3 倍。", 1),
    ("FCT fell by 42.8%-98.2%, tail 1.6×-215×.", "FCT 42.8%–98.2%, tail 1.6×–215×.", 0),
    ("FCT fell by 42.8%-98.2%.", "FCT was -98.2%.", 1),
    ("First group 42.8%, second group -98.2%.", "Second group 98.2%.", 1),
    ("First group 42.8%, second group -98.2%.", "Second group −98.2%.", 0),
    ("Throughput reached 92 GBytes/s.", "The measured rate was 92 GB/s.", 0),
    ("Throughput reached 92 GBytes/s.", "The measured rate was 92 Gbps.", 1),
    ("Throughput reached 92 Gbits/s.", "The measured rate was 92 Gbps.", 0),
    ("Throughput reached 92 Gbits/s.", "The measured rate was 92 GB/s.", 1),
    ("Labels 0\n5\n10\n15\n6.4\n15.9\n12.8\nPayload Bandwidth in Gbps", "CPU reached 12.8 Gbps.", 1),
])
def test_source_range_and_byte_word_verification(original, claimed, mismatches):
    from app.claim_verification import verify_numeric_claims_deterministic

    article = Evidence(content=original, source_title="Performance", source_url="https://lab.edu/data",
                       collected_by="browser")
    rows = [{"claim_id": "claim:1", "text": claimed, "citation_ids": [1]}]
    audit = verify_numeric_claims_deterministic(rows, [article])
    assert audit["total_numeric_tuples"] == (4 if "tail" in claimed else 1)
    assert audit["mismatch_count"] == mismatches


@pytest.mark.parametrize("accept", [True, False])
def test_isolated_chart_number_requires_an_approved_narrowing(accept):
    from app.claim_verification import extract_claims

    source = Evidence(evidence_id="lab", collected_by="browser",
                      content="The transfer used RDMA at 25 Gbps. Figure labels 12.8, 16.0 and 31.7.")
    original = "The transfer used RDMA at 25 Gbps and the control achieved 12.8 Gbps [citation:1]."
    narrowed = "The transfer used RDMA at 25 Gbps [citation:1]."
    row = extract_claims(original)[0]
    prior = {"claims": [{**row, "status": "supported", "reason": "Model accepted the chart."}],
             "supported_claims": 1, "needs_review": False}
    budget = ModelTokenBudget(None)
    checks = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            target = packet["targets"][0]
            if target.get("unverified_quantities") == ["12.8 Gbps"]:
                data = {"repairs": [{"claim_id": target["claim_id"], "replacement": narrowed}]}
            else:
                data = {"repairs": []}
        else:
            claim = packet["claims"][0]
            checks.append(claim["text"])
            data = {"verdicts": [{
                "claim_id": claim["claim_id"], "status": "supported", "assessment_kind": "fact",
                "premise_status": "supported", "conclusion_status": "entailed",
                "passage_number": 1, "reason": "Throughput is reported in the body.",
                "repair_relations": [{"obligation_id": pair["obligation_id"],
                                      "relation": "supported_narrowing" if accept else "different_claim",
                                      "reason": "Compare the retained measurement."}
                                     for pair in claim.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    report, audit = revise_publication_report(original, prior, evidence=[source], client=client,
                                              model="fixture", budget=budget, deadline=None)
    assert checks and set(checks) == {narrowed}
    assert report == (narrowed if accept else original)
    assert audit["needs_review"] is not accept
    assert audit["numeric_audit"]["mismatch_count"] == (0 if accept else 1)

def test_isolated_chart_number_cannot_leave_its_unlabeled_peer_as_a_rounded_match():
    from app.claim_verification import extract_claims

    paper = Evidence(evidence_id="chart", collected_by="browser", content=(
        "The two paths achieved 31 million and 25 million messages per second. "
        "The first path delivers roughly 16 Gbps. Figure axis\n15.9\n12.8\nPayload in Gbps"))
    original = "直达和中继的消息率为 31M/s 和 25M/s，对应带宽 15.9 Gbps、12.8 Gbps [citation:1]。"
    partial = "直达和中继的消息率为 31M/s 和 25M/s，直达带宽 15.9 Gbps [citation:1]。"
    narrowed = "直达和中继的消息率为 31M/s 和 25M/s [citation:1]。"
    row = extract_claims(original)[0]
    prior = {"claims": [{**row, "status": "supported", "reason": "Both rates come from a chart."}],
             "supported_claims": 1, "needs_review": False}
    budget = ModelTokenBudget(None)
    rechecked = []
    targets = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            entry = packet["targets"][0]
            targets.append(entry.get("unverified_quantities", []))
            # A first proposal retains a plausible rounded match. It must not reach the auditor.
            revised = narrowed if len(targets) > 1 and "15.9 Gbps" in targets[-1] else partial
            data = {"repairs": [{"claim_id": entry["claim_id"], "replacement": revised}]}
        else:
            claim = packet["claims"][0]
            rechecked.append(claim["text"])
            data = {"verdicts": [{
                "claim_id": claim["claim_id"], "status": "supported", "assessment_kind": "fact",
                "premise_status": "supported", "conclusion_status": "entailed", "passage_number": 1,
                "reason": "The two rates are given in the text.",
                "repair_relations": [{"obligation_id": pair["obligation_id"], "relation": "supported_narrowing",
                                      "reason": "Comparison retained for the measured message rates."}
                                     for pair in claim.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    report, audit = revise_publication_report(original, prior, evidence=[paper], client=client,
                                              model="fixture", budget=budget, deadline=None)
    assert report == narrowed
    assert all(set(values) == {"12.8 Gbps", "15.9 Gbps"} for values in targets)
    assert rechecked == [narrowed]
    assert audit["supported_claims"] == 1 and not audit["needs_review"]
    assert audit["numeric_audit"]["verified_tuples"] == 2

def test_explicit_source_contract_rejects_a_partially_anchored_comparison_and_rechecks_it():
    papers = [Evidence(evidence_id="east", collected_by="browser", content="The eastern site tested a private network."),
              Evidence(evidence_id="west", collected_by="browser", content="The western site tested public traffic.")]
    content = "The eastern site tested a private network and the western site used public traffic [citation:1][citation:2]."
    budget = ModelTokenBudget(None)
    requests = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        row = packet["claims"][0]
        requests.append(row)
        selected = [p["passage_number"] for p in row["passages"]]
        if len(requests) == 1:
            selected = selected[:1]
        data = {"verdicts": [{"claim_id": row["claim_id"], "status": "supported",
            "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
            "passage_numbers": selected, "reason": "The sites used different networks."}]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "audit")
    initial = audit_report(content, papers, client=client, model="reviewer")
    assert initial["needs_review"] and initial["supported_claims"] == 0
    row = initial["claims"][0]
    assert row["status"] == "unverifiable" and row["model_verdict"] == "supported"
    missing = {1, 2} - {row["excerpts"][0]["citation_id"]}
    assert set(row["unanchored_citation_ids"]) == missing
    assert len(row["source_checks"]) == 1
    assert set(requests[0]["required_citation_ids"]) == {1, 2}
    assert {p["citation_id"] for p in requests[0]["passages"]} == {1, 2}
    # Simulate a saved verdict written before the per-source check was introduced.
    row.update(status="supported")
    row.pop("unanchored_citation_ids")
    updated = audit_report(content, papers, client=client, model="reviewer", previous_audit=initial)
    assert not updated["needs_review"] and updated["supported_claims"] == 1
    assert len(requests) == 2
    assert {check["evidence_id"] for check in updated["claims"][0]["source_checks"]
            if check["quote_valid"]} == {"east", "west"}


def test_explicit_source_contract_does_not_require_every_paragraph_source_for_each_inherited_clause():
    papers = [Evidence(evidence_id="east", collected_by="browser", content="The eastern site tested a private network."),
              Evidence(evidence_id="west", collected_by="browser", content="The western site used public traffic.")]
    content = ("The eastern site tested a private network. "
               "The sites used different test conditions [citation:1][citation:2].")
    budget = ModelTokenBudget(None)

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        verdicts = []
        for row in packet["claims"]:
            selected = [p["passage_number"] for p in row["passages"]]
            if row["claim_id"] == "claim:1":
                selected = selected[:1]
            verdicts.append({"claim_id": row["claim_id"], "status": "supported",
                "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": selected, "reason": "The site records verify the conditions."})
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts})), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "audit")
    audit = audit_report(content, papers, client=client, model="reviewer")
    assert [row['citation_scope'] for row in audit['claims']] == ["paragraph_inherited", "sentence"]
    assert audit["supported_claims"] == 2 and not audit["needs_review"]

def test_explicit_source_contract_retries_split_proposals_without_approving_the_fragments():
    papers = [Evidence(evidence_id="east", collected_by="browser",
                       content="The eastern site tested its private network with a private workload."),
              Evidence(evidence_id="west", collected_by="browser",
                       content="The western site used public traffic in its evaluation.")]
    original = "Tests at both sites used private traffic [citation:1][citation:2]."
    split = ("The eastern site tested its own private network [citation:1]. "
             "The western site was evaluated with public traffic [citation:2].")
    fixed = "The eastern site used private traffic [citation:1] while the western site used public traffic [citation:2]."
    budget = ModelTokenBudget(None)
    edits = []
    checked = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            target = packet["targets"][0]
            edits.append(target)
            replacement = fixed if target.get("rejected_revision", {}).get("text") == split else split
            data = {"repairs": [{"claim_id": target["claim_id"], "replacement": replacement}]}
        else:
            row = packet["claims"][0]
            checked.append(row["text"])
            data = {"verdicts": [{
                "claim_id": row["claim_id"], "status": "supported", "assessment_kind": "fact",
                "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": [p["passage_number"] for p in row["passages"]] if row["text"] == fixed else [1],
                "reason": "The sites used different traffic.",
                "repair_relations": [{"obligation_id": pair["obligation_id"], "relation": "direct_correction",
                                      "reason": "Restores the distinction."}
                                     for pair in row.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(original, papers, client=BudgetedClient(client, budget, "audit"), model="fixture")
    text, result = revise_publication_report(original, initial, evidence=papers, client=client,
                                             model="fixture", budget=budget, deadline=None)
    assert text == fixed and not result["needs_review"]
    assert checked == [original, fixed]
    assert len(edits) == 2
    assert len(result["claims"][0]["source_checks"]) == 2


@pytest.mark.parametrize("can_resolve", [True, False])
def test_explicit_source_contract_reconsiders_the_specific_unanswered_question(can_resolve):
    # A correct description of a device is not an answer about its deployment.
    original = "All the papers lack production measurements for queue sharing [citation:1]."
    vague = "The device shares a queue [citation:1]."
    detail = "The device shares a queue under bursty workloads [citation:1]."
    measured = "The queue sharing measurement reported here uses simulated bursts [citation:1]."
    papers = [Evidence(evidence_id="study", collected_by="browser", content=(
        "The device shares a queue. We measure queue sharing under bursty workloads using simulated bursts."
    ))]
    budget = ModelTokenBudget(None)
    checked = []
    answers = {vague: "Describe the tested workload.", detail: "Was the workload simulated or deployed?"}

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            previous = packet["targets"][0].get("rejected_revision") or {}
            why = previous.get("reason", "")
            replacement = vague
            if answers[vague] in why:
                replacement = detail
            if answers[detail] in why and can_resolve:
                replacement = measured
            data = {"repairs": [{"claim_id": "claim:1", "replacement": replacement}]}
        else:
            row = packet["claims"][0]
            sentence = row["text"]
            checked.append(sentence)
            data = {"verdicts": [{
                "claim_id": row["claim_id"], "assessment_kind": "fact",
                "status": "unverifiable" if sentence == original else "supported",
                "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": [1], "reason": "Only the quoted experiment is known.",
                "repair_relations": [{
                    "obligation_id": pair["obligation_id"],
                    "relation": "supported_narrowing" if sentence == measured else "different_claim",
                    "reason": answers.get(sentence, "Names the measurement boundary for queue sharing."),
                } for pair in row.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(original, papers, client=BudgetedClient(client, budget, "audit"), model="fixture")
    text, result = revise_publication_report(original, initial, evidence=papers, client=client,
                                             model="fixture", budget=budget, deadline=None,
                                             clarification="Describe the difference in evaluation conditions.")
    if can_resolve:
        assert text == measured and not result["needs_review"]
        assert result["claims"][0]["source_checks"][0]["quote_valid"]
        assert checked == [original, vague, detail, measured]
    else:
        assert text == original and result["needs_review"]
        assert checked == [original, vague, detail]


@pytest.mark.parametrize("kind", ["community", "industry_reporting"])
def test_explicit_source_contract_requires_attribution_when_a_participant_retells_a_paper(kind):
    source = Evidence(evidence_id="post", collected_by="search",
                      source_url="https://discussion.example.org/device",
                      acquisition={"source_kind": kind, "coverage": "full_text"},
                      content="A contributor said the paper used custom firmware. A reply discussed the production build.")
    raw = "The paper demonstrated the feature in the production firmware [citation:1]."
    author = "A forum contributor" if kind == "community" else "An industry article"
    corrected = author + " described the paper as using custom firmware [citation:1]."
    budget = ModelTokenBudget(None)
    seen = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            row = packet["claims"][0]
            seen.append((row["text"], row["passages"][0].get("source_kind")))
            verdict = {"claim_id": row["claim_id"], "status": "supported",
                       "assessment_kind": "fact", "premise_status": "supported",
                       "conclusion_status": "entailed", "passage_numbers": [1],
                       "reason": "The post described a study.",
                       "repair_relations": [{"obligation_id": x["obligation_id"], "relation": "direct_correction",
                                             "reason": "Corrects the attribution and measured build."}
                                            for x in row.get("repair_obligations", [])]}
            if row["passages"][0].get("source_kind") == kind:
                verdict["secondary_attributions"] = [{"citation_id": 1, "phrase": author}]
            data = {"verdicts": [verdict]}
        else:
            item = packet["targets"][0]
            replacement = (corrected if item["passages"][0].get("source_kind") == kind else raw)
            data = {"repairs": [{"claim_id": item["claim_id"], "replacement": replacement}]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    audit_client = BudgetedClient(client, budget, "audit")
    initial = audit_report(raw, [source], client=audit_client, model="fixture")
    assert initial["needs_review"] and initial["supported_claims"] == 0
    # An exact source passage is not proof that the reader saw who made the statement.
    assert initial["claims"][0]["source_checks"][0]["quote_valid"]
    text, result = revise_publication_report(raw, initial, evidence=[source], client=client,
                                             model="fixture", budget=budget, deadline=None)
    assert text == corrected and not result["needs_review"]
    assert seen == [(raw, kind), (corrected, kind)]
    saved = result["claims"][0]
    assert saved["secondary_attributions"] == [{"citation_id": 1, "phrase": author}]
    saved.pop("secondary_attributions")
    reviewed = audit_report(text, [source], client=audit_client, model="fixture", previous_audit=result)
    assert reviewed["supported_claims"] == 1 and len(seen) == 3


@pytest.mark.parametrize(("kind", "sentence", "phrases", "expected"), [
    ("community", "论坛发帖者提到测试成功，社区回复则要求确认固件版本。", ["论坛发帖者", "社区回复"], True),
    ("community", "论文称固件支持此功能。", ["论文称"], False),
    ("industry_reporting", "设备制造商的产品支持该功能。", ["设备制造商"], False),
    ("industry_reporting", "据行业媒体报道，供应商宣称其产品支持该功能。", ["据行业媒体报道"], True),
    ("community", "The paper tested the product.", ["The paper"], False),
    ("industry_reporting", "Media reports describe the lab trial.", ["Media reports"], True),
])
def test_explicit_source_contract_distinguishes_a_speaker_from_a_product_name(kind, sentence, phrases, expected):
    source = Evidence(evidence_id="one", collected_by="browser",
                      source_url="https://technical.example.org/article", acquisition={"source_kind": kind},
                      content="One user reported success and a reply asked about the firmware.")
    def respond(**request):
        data = {"verdicts": [{"claim_id": "claim:1", "status": "supported", "assessment_kind": "fact",
                              "premise_status": "supported", "conclusion_status": "entailed", "passage_numbers": [1],
                              "secondary_attributions": [{"citation_id": 1, "phrase": x} for x in phrases],
                              "reason": "A user discussed the test."}]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=210, completion_tokens=41, total_tokens=251))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), ModelTokenBudget(None), "audit")
    result = audit_report(sentence + " [citation:1]", [source], client=client, model="fixture")
    assert (result["supported_claims"] == 1) is expected
    assert result["needs_review"] is not expected
    if expected:
        assert {item["phrase"] for item in result["claims"][0]["secondary_attributions"]} == set(phrases)


@pytest.mark.parametrize("same_paragraph", [False, True])
def test_explicit_source_contract_keeps_verified_repairs_only_in_unchanged_context(same_paragraph):
    papers = [
        Evidence(evidence_id="east", collected_by="browser", content="The east lab used a simulator."),
        Evidence(evidence_id="west", collected_by="browser", content="The west lab used physical switches."),
    ]
    original_a = "The east lab measured all traffic [citation:1]."
    original_b = "The west lab measured all traffic [citation:2]."
    east = "The east lab used a simulator [citation:1]."
    unrelated = "The west lab published its work [citation:2]."
    west = "The west lab used physical switches [citation:2]."
    sep = " " if same_paragraph else "\n\n"
    budget = ModelTokenBudget(None)
    reviews = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            data = {"repairs": [{"claim_id": item["claim_id"],
                                 "replacement": east if item["text"] == original_a
                                 else west if item.get("rejected_revision") else unrelated}
                                for item in packet["targets"]]}
        else:
            results = []
            for row in packet["claims"]:
                reviews.append(row["text"])
                accepted = row["text"] in (east, west)
                results.append({"claim_id": row["claim_id"], "status": "supported" if accepted else "unverifiable",
                                "assessment_kind": "fact", "premise_status": "supported",
                                "conclusion_status": "entailed", "passage_numbers": [1],
                                "reason": "Identify the actual setup.",
                                "repair_relations": [{"obligation_id": p["obligation_id"],
                                                      "relation": "direct_correction" if accepted else "different_claim",
                                                      "reason": "Tested setup."}
                                                     for p in row.get("repair_obligations", [])]})
            data = {"verdicts": results}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    body = original_a + sep + original_b
    initial = audit_report(body, papers, client=BudgetedClient(client, budget, "audit"), model="fixture")
    text, result = revise_publication_report(body, initial, evidence=papers, client=client,
                                             model="fixture", budget=budget, deadline=None)
    assert text == east + sep + west and result["supported_claims"] == 2
    assert reviews.count(west) == 1
    assert reviews.count(east) == (2 if same_paragraph else 1)
    assert all(c["repair_relations"][0]["relation"] == "direct_correction" for c in result["claims"])
    assert result["reused_supported_claims"] == (0 if same_paragraph else 1)
