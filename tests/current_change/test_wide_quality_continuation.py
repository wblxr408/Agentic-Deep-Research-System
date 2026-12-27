"""Resume rejected prose and four-column server comparisons from their actual bound text."""
import json
from types import SimpleNamespace as NS

import pytest

from app.agents.report import ReportAgent, _bind_bibliography
from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
from app.long_report import POLICY
from app.publication_revision import revise_publication_report
from app.query_understanding import identity


ROW = "| Flow | All installations | Delay reached 12 ms | [citation:1] |"
BODY = ("# Review\n\nIn this lab, delay reached 12 ms. [citation:1]\n\n"
        "| Subject | Conditions & Scope | Observed Outcome | Sources |\n"
        "| --- | --- | --- | --- |\n" + ROW + "\n\n"
        "All studies were outside the 2024–2025 scope [citation:1].")
PAGES = [Evidence(evidence_id="paper1", source_title="Flow", source_url="https://example.org/study",
                  content="In the 2019 study, Flow reduced delay to 12 ms in this lab.", collected_by="browser")]


class Provider:
    def __init__(self, invalid=False):
        self.chat = NS(completions=self)
        self.invalid = invalid
        self.targets = []
        self.judged = []

    def create(self, **kw):
        packet = json.loads(kw["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            results = []
            for row in packet["claims"]:
                self.judged.append(row["claim_id"])
                results.append(dict(
                    claim_id=row["claim_id"], assessment_kind="fact", premise_status="supported",
                    status="unsupported" if "All installations" in row["text"] else "supported",
                    conclusion_status="entailed", passage_numbers=[1], reason="A lab test only.",
                    repair_relations=[{"obligation_id": p["obligation_id"], "relation": "supported_narrowing",
                                       "reason": "Retains the measured outcome."}
                                      for p in row.get("repair_obligations", [])]))
            value = {"verdicts": results}
        else:
            rows = []
            for target in packet["targets"]:
                self.targets.append(target["claim_id"])
                if target["claim_id"] == "claim:2":
                    rows.append(dict(claim_id=target["claim_id"],
                                     condition="This lab" if not self.invalid else "Remote | [citation:777]",
                                     outcome="Delay reached 12 ms"))
                else:
                    rows.append(dict(claim_id=target["claim_id"],
                                     replacement="The 2019 study predates the review period [citation:1]."))
            value = {"repairs": rows}
        return NS(choices=[NS(message=NS(content=json.dumps(value)), finish_reason="stop")],
                  usage=NS(prompt_tokens=80, completion_tokens=10, total_tokens=90))


def setup(invalid=False):
    agent = ReportAgent()
    agent.model = "sample"
    client = Provider(invalid)
    agent._client = client
    agent.request_budget = ModelTokenBudget(None)
    audit = audit_report(BODY, PAGES, client=client, model=agent.model)
    assert audit["supported_claims"] == 2
    client.judged.clear()
    return agent, client, audit


@pytest.mark.parametrize("invalid", [False, True])
def test_only_grounded_cells_and_dates_survive_revision(invalid):
    agent, client, audit = setup(invalid)
    result, checked = revise_publication_report(BODY, audit, evidence=PAGES, client=client, model=agent.model,
                                                budget=agent.request_budget, deadline=None)
    assert set(client.targets) == {"claim:2", "claim:3"}
    assert "2019 study" in result and "2024" not in result
    assert ("All installations" in result) is invalid
    assert "Remote" not in result and "citation:777" not in result
    assert result.count("|") == BODY.count("|") and "| Flow |" in result
    assert checked["needs_review"] is invalid
    assert "claim:1" not in client.judged


def test_completed_audit_can_only_be_revised_with_unchanged_report_citations_and_permission():
    agent, client, audit = setup()
    citations = agent._build_citations(PAGES)
    published = BODY + "\n\n---\n\n## References\n\n" + agent._build_reference_list(citations, used_ids={1})
    _bind_bibliography(audit, BODY, published)
    opts = dict(user_query="Compare the studies.", evidence_list=PAGES,
                saved_citations=[c.model_dump() for c in citations], saved_audit=audit, module_report={},
                organization_research={}, organization_statistics=None, technical_reading=None,
                analysis_workflow=None, writing_plan={}, report_context={"version": POLICY,
                "editor_length": len(BODY), "editor_identity": identity(BODY), "review_spans": {}})
    with pytest.raises(TokenBudgetExceeded):
        agent.resume_audit(saved_report=published, **opts)
    agent.quality_revision = True
    with pytest.raises(TokenBudgetExceeded):
        agent.resume_audit(saved_report=published+"changed", **opts)
    with pytest.raises(TokenBudgetExceeded):
        agent.resume_audit(saved_report=published, **dict(opts, saved_audit={**audit, "body_sha256": "changed"}))
    assert not client.targets
    restored, _ = agent.resume_audit(saved_report=published, **opts)
    assert "All installations" not in restored and "2019 study" in restored
    assert restored.split("## References")[-1] == published.split("## References")[-1]
    assert not agent.last_audit["needs_review"] and agent.last_audit["supported_claims"] == 3
    assert agent.last_context_manifest["cited_sources"] == [1]
    assert "claim:1" not in client.judged


def test_one_wrong_date_does_not_consume_the_last_chance_to_correct_the_table():
    agent, client, audit = setup()
    audit["repair_rounds"] = [{"before": 3, "after": 2}]
    original = client.create

    def propose(**kw):
        result = original(**kw)
        if len(client.targets) == 2 and "targets" in json.loads(kw["messages"][-1]["content"].splitlines()[1]):
            msg = result.choices[0].message
            msg.content = msg.content.replace("2019 study", "2016 study")
        return result

    client.create = propose
    result, checked = revise_publication_report(BODY, audit, evidence=PAGES, client=client, model=agent.model,
                                                budget=agent.request_budget, deadline=None)
    assert checked["needs_review"] is False
    assert "2019 study" in result and "All installations" not in result
    assert client.targets.count("claim:2") == 1


def test_owner_reply_guides_repair_without_becoming_a_source():
    agent, client, audit = setup()
    audit["repair_rounds"] = [{"before": i, "after": i - 1} for i in [5, 4, 3]]
    citations = agent._build_citations(PAGES)
    published = BODY + "\n\n---\n\n## References\n\n" + agent._build_reference_list(citations, used_ids={1})
    _bind_bibliography(audit, BODY, published)
    agent.quality_revision = True
    agent.owner_clarification = "Focus on the lab only. Can you verify 88 seconds?"
    packets = []
    call = client.create

    def record(**kw):
        packet = json.loads(kw["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            packets.append(packet)
        return call(**kw)

    client.create = record
    restored, _ = agent.resume_audit(saved_report=published, user_query="Compare the studies.", evidence_list=PAGES,
                saved_citations=[c.model_dump() for c in citations], saved_audit=audit, module_report={},
                organization_research={}, organization_statistics=None, technical_reading=None,
                analysis_workflow=None, writing_plan={}, report_context={"version": POLICY,
                "editor_length": len(BODY), "editor_identity": identity(BODY), "review_spans": {}})
    assert packets and all(p['owner_clarification'] == agent.owner_clarification for p in packets)
    assert all("88 seconds" not in str(p['targets']) for p in packets)
    assert "All installations" not in restored and "88 seconds" not in restored
    assert agent.last_audit["supported_claims"] == 3 and len(agent.last_audit["repair_rounds"]) == 4


def test_ask_only_for_the_gap_when_one_valid_edit_and_one_rejected_edit_remain():
    agent, client, audit = setup()
    audit["repair_rounds"] = [{"before": 4, "after": 3}, {"before": 3, "after": 2}]
    call = client.create

    def respond(**kw):
        result = call(**kw)
        packet = json.loads(kw["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            msg = result.choices[0].message
            msg.content = msg.content.replace("2019 study", "2016 study")
        return result

    client.create = respond
    result, checked = revise_publication_report(BODY, audit, evidence=PAGES, client=client, model=agent.model,
                                                budget=agent.request_budget, deadline=None)
    assert "All installations" not in result
    assert "2016 study" not in result
    assert checked["needs_review"] and checked["numeric_audit"]["mismatched_claim_count"] == 1
    from app.research_delivery import report_digest
    assert checked["report_sha256"] == report_digest(result)
    assert client.targets.count("claim:2") == 1
