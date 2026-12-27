"""Consumer checks for claim-by-claim correction of large ordinary reports."""
import json
from types import SimpleNamespace as NS

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.publication_revision import revise_publication_report


def run_repair(count, *, edit=None, uncertain=(), table=False, revise=None):
    evidence = [Evidence(evidence_id=f"doc-{i}", collected_by="browser",
                         content=f"Team {i} measured a latency drop in a controlled lab experiment.")
                for i in range(1, count + 2)]
    sentences = [f"Team {i} measured a latency drop in all locations [citation:{i}]."
                 for i in range(1, count + 1)]
    sentences.append(f"Team {count+1} measured a latency drop in the lab [citation:{count+1}].")
    body = "\n\n".join(sentences)
    if table:
        body += "\n\n| Study | Finding |\n| --- | --- |\n| Team 1 | Drop in all locations [citation:1] |"
    calls = []
    budget = ModelTokenBudget(None)

    def create(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            data = {"verdicts": [
                {"claim_id": row["claim_id"],
                 "status": "unsupported" if "all locations" in row["text"] else "supported",
                 "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
                 "passage_numbers": [1], "reason": "Only the lab was tested.",
                 "repair_relations": [{"obligation_id": pair["obligation_id"],
                                       "relation": "uncertain" if row["claim_id"] in uncertain
                                       else "supported_narrowing", "reason": "Retains the study and outcome."}
                                      for pair in row.get("repair_obligations", [])]}
                for row in packet["claims"]
            ]}
        else:
            calls.append([row["claim_id"] for row in packet["targets"]])
            repairs = [{"claim_id": row["claim_id"],
                        "replacement": row["text"].replace("all locations", "the lab")}
                       for row in packet["targets"]]
            if revise:
                repairs = revise(packet["targets"], repairs)
            data = {"repairs": edit(repairs) if edit else repairs}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    client = NS(chat=NS(completions=NS(create=create)))
    audit = audit_report(body, evidence, client=client, model="fixture")
    assert audit["supported_claims"] == 1
    updated, result = revise_publication_report(body, audit, evidence=evidence, client=client,
                                               model="fixture", budget=budget, deadline=None)
    return body, updated, result, calls, budget


def test_correct_every_failed_claim_beyond_one_editor_request():
    before, after, audit, calls, budget = run_repair(19)
    assert after == before.replace("all locations", "the lab")
    assert audit["supported_claims"] == 20 and not audit["needs_review"]
    assert len(calls) > 1 and sum(map(len, calls)) == 19
    assert [row["after"] for row in audit["repair_rounds"]] == [0]
    assert budget.spent == 150 * len(budget.calls)


def test_invalid_edits_cannot_damage_their_valid_neighbour_or_a_table():
    def corrupt(repairs):
        for row in repairs:
            if row["claim_id"] == "claim:1":
                row["replacement"] = "## Broken heading\nNew sentence"
            if row["claim_id"] == "claim:2":
                row["replacement"] = row["replacement"].replace("citation:2", "citation:3")
        return repairs

    before, after, audit, calls, _ = run_repair(3, edit=corrupt, table=True)
    assert after == before.replace("all locations [citation:3]", "the lab [citation:3]")
    assert audit["needs_review"] and audit["supported_claims"] == 2
    assert all("claim:5" not in call for call in calls)


def test_uncertain_relation_cannot_be_substituted_for_a_correction():
    before, after, audit, _, _ = run_repair(2, uncertain={"claim:2"})
    assert after == before.replace("all locations [citation:1]", "the lab [citation:1]")
    assert audit["needs_review"] and audit["supported_claims"] == 2


def test_progress_is_bounded_at_three_accepted_rounds():
    before, after, audit, calls, _ = run_repair(4, edit=lambda proposals: proposals[:1])
    assert after == before.replace("all locations", "the lab", 3)
    assert [row["after"] for row in audit["repair_rounds"]] == [3, 2, 1]
    assert len(calls) == 3 and audit["needs_review"]


def test_narrow_again_when_an_initial_correction_still_makes_a_universal_claim():
    def narrow(targets, repairs):
        for target, repair in zip(targets, repairs, strict=True):
            if not target.get("rejected_revision"):
                repair["replacement"] = repair["replacement"].replace("the lab", "all locations including the lab")
            else:
                feedback = target["rejected_revision"]
                assert "all locations including the lab" in feedback["text"]
                assert feedback["reason"] == "Only the lab was tested."
        return repairs

    before, after, audit, calls, _ = run_repair(1, revise=narrow)
    assert after == before.replace("all locations", "the lab")
    assert len(calls) == 2 and audit["supported_claims"] == 2
