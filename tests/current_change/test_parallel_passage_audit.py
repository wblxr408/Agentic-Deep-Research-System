"""Verify the public claim audit contract beyond the 20-claim parallel threshold."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget


@pytest.mark.parametrize("parallel_batches", [1, 4])
def test_passage_numbers_bind_to_originals_across_batches(parallel_batches):
    facts = [f"Experiment {i} recorded {i * 17} samples in the laboratory." for i in range(1, 25)]
    evidence = [
        Evidence(evidence_id=f"sample-{i}", content=fact, source_url=f"https://example.org/{i}",
                 collected_by="browser")
        for i, fact in enumerate(facts, 1)
    ]
    report = "\n\n".join(f"{fact} [citation:{i}]" for i, fact in enumerate(facts, 1))
    invalid = {"claim:2": [999], "claim:3": [1, 1], "claim:4": [True]}

    def create(**kwargs):
        body = kwargs["messages"][-1]["content"]
        payload = json.loads(next(line for line in body.splitlines() if line.startswith("{")))
        verdicts = [
            {"claim_id": row["claim_id"], "status": "supported",
             "passage_numbers": invalid.get(row["claim_id"], [1]),
             "source_checks": [{"excerpt_id": "forged", "quote": "fabricated"}],
             "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed"}
            for row in payload["claims"]
        ]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts})),
                              finish_reason="stop")], usage=None)

    result = audit_report(report, evidence, model="fixture", parallel_batches=parallel_batches,
                          client=NS(chat=NS(completions=NS(create=create))))
    assert result["checked_claims"] == len(facts), result["errors"]
    assert result["supported_claims"] == len(facts) - len(invalid)
    for row, source in zip(result["claims"], evidence, strict=True):
        if row["claim_id"] in invalid:
            assert row["status"] == "unverifiable" and not row["source_checks"]
            continue
        check, = row["source_checks"]
        assert check["evidence_id"] == source.evidence_id and check["quote_valid"]
        assert source.content[check["quote_start"]:check["quote_end"]] == check["source_quote"] == source.content


def test_resume_only_expands_the_pending_claim_and_preserves_the_prior_verdict():
    source = Evidence(evidence_id="measure", content="One switch was used in the trial. " * 18, collected_by="browser")
    body = "单链路测量结果更稳定 [citation:1]。\n\n相同拓扑内的延迟有所增加 [citation:1]。"
    requests = []

    def respond(**kwargs):
        packet = json.loads(kwargs["messages"][-1]["content"].splitlines()[1])
        rows = packet if isinstance(packet, list) else packet["claims"]
        requests.append([row["claim_id"] for row in rows])
        result = [{"claim_id": row["claim_id"], "search_query": "switch trial"} if isinstance(packet, list)
                  else {"claim_id": row["claim_id"], "status": "unsupported", "passage_numbers": [1]}
                  for row in rows]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": result})), finish_reason="stop")],
                  usage=NS(prompt_tokens=80, completion_tokens=22, total_tokens=102))

    def run(**options):
        provider = NS(chat=NS(completions=NS(create=respond)))
        return audit_report(body, [source], client=BudgetedClient(provider, ModelTokenBudget(None), "audit"),
                            model="fixture", **options)

    previous = run(max_claims=1)
    requests.clear()
    current = run(previous_audit=previous, resume_judged=True)
    assert requests == [["claim:2"], ["claim:2"]]
    assert current["checked_claims"] == 2 and current["reused_judged_claims"] == 1
    assert current["claims"][0]["status"] == "unsupported"


def test_repeated_cross_language_requests_only_expand_changed_paragraphs_within_one_run():
    source = Evidence(evidence_id="paper", content="The test used a single link. " * 20, collected_by="browser")
    body = "团队在单链路上测量发送延迟 [citation:1]。\n\n团队使用单链路测量吞吐量 [citation:1]。"
    prompts, judgments = [], []

    def respond(**kwargs):
        packet = json.loads(kwargs["messages"][-1]["content"].splitlines()[1])
        if isinstance(packet, list):
            prompts.append([row["claim_id"] for row in packet])
            results = [{"claim_id": row["claim_id"], "search_query": "single link measurement"} for row in packet]
        else:
            judgments.extend(row["claim_id"] for row in packet["claims"])
            results = [{"claim_id": row["claim_id"], "status": "unsupported", "passage_numbers": [1]}
                       for row in packet["claims"]]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": results})), finish_reason="stop")],
                  usage=NS(prompt_tokens=65, completion_tokens=25, total_tokens=90))

    provider = NS(chat=NS(completions=NS(create=respond)), route_info={"data_class": "internal"})
    meter = ModelTokenBudget(None)

    def run(text, previous=None):
        return audit_report(text, [source], client=BudgetedClient(provider, meter, "audit"),
                            model="fixture", previous_audit=previous)

    initial = run(body)
    assert prompts == [["claim:1", "claim:2"]]
    initial["claims"][0]["retrieval_query"] = "untrusted replacement"
    changed = body.replace("吞吐量", "丢包率")
    current = run(changed, initial)
    assert prompts[1:] == [["claim:2"]]
    assert current["claims"][0]["retrieval_query"] == "single link measurement"
    assert current["newly_checked_claims"] == 2 and len(judgments) == 4
    assert current["supported_claims"] == 0
    settled = run(changed, current)
    assert len(prompts) == 2 and len(judgments) == 6
    assert not any(row.get("purpose") == "cross_language_retrieval" for row in settled["usage"])
    assert meter.spent == len(meter.calls) * 90

    # A fresh execution, changed retained material or changed authority requires fresh model output.
    meter = ModelTokenBudget(None)
    run(changed, current)
    source.content += "The sample changed."
    run(changed, current)
    meter.data_governance = {"data_class": "internal", "max_model_class": "internal", "owner": "another"}
    run(changed, current)
    provider.route_info["route_id"] = "changed"
    run(changed, current)
    assert prompts[2:] == [["claim:1", "claim:2"]] * 4


def test_incomplete_or_ambiguous_retrieval_output_cannot_seed_later_audits():
    source = Evidence(evidence_id="paper", content="A small laboratory trial. " * 20, collected_by="browser")
    body = "研究团队做了先导试验 [citation:1]。"
    prompts = []

    def respond(**kwargs):
        packet = json.loads(kwargs["messages"][-1]["content"].splitlines()[1])
        finish = "stop"
        if isinstance(packet, list):
            prompts.append(packet[0]["claim_id"])
            record = {"claim_id": "claim:1", "search_query": "lab trial"}
            if len(prompts) == 1:
                finish = "length"
            if len(prompts) == 3:
                record["status"] = "supported"
            verdicts = [record] * (2 if len(prompts) == 2 else 1)
        else:
            verdicts = [{"claim_id": "claim:1", "status": "unsupported", "passage_numbers": [1]}]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": verdicts})), finish_reason=finish)],
                  usage=NS(prompt_tokens=50, completion_tokens=10, total_tokens=60))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), ModelTokenBudget(None), "audit")
    for _ in range(5):
        result = audit_report(body, [source], client=client, model="fixture")
        assert result["supported_claims"] == 0 and result["checked_claims"] == 1
    assert prompts == ["claim:1"] * 4
