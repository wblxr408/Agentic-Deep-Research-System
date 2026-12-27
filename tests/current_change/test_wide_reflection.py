"""A long evidence review can hit a per-request output boundary."""
import asyncio
import json
from types import SimpleNamespace

from app.graph.compiler import reflection_node
from app.graph.state import Evidence
from app.llm_budget import request_token_bound


def _review(monkeypatch, *, needed, window=128000, sources=None, analysis=None, sent=None, first=None, response=None):
    attempts = []

    def create(**request):
        size = request_token_bound(request["messages"], response_format=request["response_format"])
        cap = request["max_tokens"]
        assert size + cap <= window
        attempts.append(cap)
        if sent is not None:
            sent.append(request["messages"])
        verdict = dict(total_claims=2, verified_claims=1, hallucinated_claims=[],
                       conflicts=[dict(claim_a="One queue", claim_b="Two queues",
                                       conflict_description="Different setups")],
                       citation_coverage=0.5, overall_confidence=0.6,
                       needs_revision=True, revision_focus="Check queue setup")
        if response is not None:
            verdict = response
        elif first and len(attempts) == 1:
            verdict.update(first)
        clipped = cap < needed
        message = SimpleNamespace(content='{"total_claims":' if clipped else json.dumps(verdict))
        output = min(needed, cap)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="length" if clipped else "stop")],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=output, total_tokens=100+output),
        )

    def initialize(agent, stage):
        agent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
                                        route_info={"context_tokens": window, "data_class": "internal"})
        agent.model = "fixture"
        agent.routed_fallback = None
        return True

    monkeypatch.setattr("app.model_routing.initialize_agent_client", initialize)
    source = Evidence(content="One queue for one case, two for another.", collected_by="search",
                      source_url="https://example.com/experiment", source_title="Queue setup")
    state = {"user_query": "Compare queue setup", "analysis": analysis or "The two cases use one and two queues.",
             "collected_evidence": [e.model_dump(mode="json") for e in sources or [source]],
             "budget_state": {"unlimited": True}, "session": {}, "agent_trace": []}
    result = asyncio.run(reflection_node(state))
    receipts = result["budget_state"]["model_requests"]
    assert len(receipts) == len(attempts)
    assert result["budget_state"]["used_total_tokens"] == sum(100+min(needed, cap) for cap in attempts)
    return result, attempts


def test_review_that_cannot_finish_leaves_the_full_claim_audit_required(monkeypatch):
    result, attempts = _review(monkeypatch, needed=50000, window=11000)
    assert len(attempts) == 2
    assert result["verification"]["response_status"] == "invalid"
    assert not result["verification"]["verified_claims"]
    assert result["iteration_control"]["action"] == "report"
    assert result["iteration_control"]["reason"] == "reflection_unavailable_proceed_to_claim_audit"
    context = result["organization_result"]["reflection_context"]
    assert [r["failure_reason"] for r in context["attempts"]] == ["output_truncated"] * 2


def test_review_retries_long_output_with_room_for_complete_conflicts(monkeypatch):
    result, attempts = _review(monkeypatch, needed=9200)
    assert len(attempts) <= 2
    assert result["verification"]["response_status"] == "valid"
    assert result["revision_needed"]
    assert result["verification"]["conflicts"][0]["claim_b"] == "Two queues"


def test_wide_review_sees_cited_experiments_after_a_long_uncited_preamble(monkeypatch):
    sources = [Evidence(
        content=(f"Unrelated lead {i}. " * 280
                 + f" Trial {i} measured packet loss at {i}.73% under load on the controlled link. "
                 + "Discussion of limitations. " * 100),
        source_title=f"Trial {i}", source_url=f"https://study{i}.org/report", collected_by="search",
        acquisition={"format": "wide_web_page", "coverage": "full_text", "truncated": True},
    ) for i in range(1, 121)]
    preamble = [f"General coverage observation number {i} is preliminary." for i in range(17)]
    cited = list(range(66, 121))
    analysis = "\n".join(preamble + [
        f"Trial {i} measured {i}.73% packet loss [citation:{i}]." for i in cited])
    sent = []
    result, _ = _review(monkeypatch, needed=2500, sources=sources, analysis=analysis, sent=sent)
    # Read exactly the material delivered to the model, using its data boundary.
    contents = sent[0][1]["content"].split("source='external_evidence'", 1)[1].split("\n", 1)[1]
    records = [json.loads(line) for line in contents.split("</untrusted_data", 1)[0].splitlines()
               if line.startswith("{")]
    delivered = {row["citation_id"]: row for row in records if "citation_id" in row}
    assert set(delivered) == set(cited)
    for number in cited:
        passages = delivered[number]["excerpts"]
        assert any(f"at {number}.73% under load" in part["quote"] for part in passages)
        for part in passages:
            assert sources[number-1].content[part["start"]:part["end"]] == part["quote"]
    manifest = result["organization_result"]["reflection_context"]["evidence_selection"]
    assert manifest["included_citation_ids"] == cited
    assert manifest["omitted_citation_ids"] == []
    assert manifest["uncited_claims"] == len(preamble)


def test_large_draft_review_finishes_in_one_billed_call_when_the_window_allows(monkeypatch):
    sources = [Evidence(
        content=f"Trial {i} was performed with a single queue on a separate lab network. " * 15,
        source_title=f"Trial {i}", source_url=f"https://experiment{i}.org/trial",
        collected_by="search", acquisition={"format": "wide_web_page", "coverage": "full_text"},
    ) for i in range(1, 121)]
    analysis = "\n".join(f"Test {i} used two queues under load [citation:{i}]." for i in range(1, 80))
    result, attempts = _review(monkeypatch, needed=10757, sources=sources, analysis=analysis)
    assert result["verification"]["response_status"] == "valid"
    assert result["verification"]["conflicts"][0]["claim_a"] == "One queue"
    assert result["revision_needed"]
    assert len(attempts) == 1
    assert result["budget_state"]["used_total_tokens"] == 10857


def test_wide_review_rejects_impossible_findings_and_labels_provisional_feedback(monkeypatch):
    source = Evidence(content="A control trial used one queue and another trial used two queues.",
                      source_title="Trials", source_url="https://trial.org/trials", collected_by="search",
                      acquisition={"format": "wide_web_page", "coverage": "full_text"})
    claims = [dict(claim=f"An unsupported claim {i}", severity="high", reason="No data",
                   suggested_action="Remove") for i in range(4)]
    # The first reply claims to have inspected two judgments but reports
    # four different unsupported ones. Only the coherent answer may reach planning.
    result, calls = _review(monkeypatch, needed=1700, sources=[source], first={"hallucinated_claims": claims})
    assert len(calls) == 2
    assert result["verification"]["response_status"] == "valid"
    assert result["verification"]["review_scope"] == "key_research_judgments_not_final_report_verification"
    assert result["verification"]["hallucinated_claims"] == []
    assert len(result["verification"]["conflicts"]) == 1
    assert result["iteration_control"]["action"] == "replan"
    assert "evidence_conflicts" in result["iteration_control"]["gap_reasons"]


def _judgments(monkeypatch, rows):
    source = Evidence(content="The experiment on our link used one queue. Other links were outside scope.",
                      source_title="Trial", source_url="https://trial.org/trials", collected_by="search",
                      acquisition={"format": "wide_web_page", "coverage": "full_text"})
    response = {"judgments": rows, "conflicts": [], "overall_confidence": 0.7,
                "needs_revision": True, "revision_focus": "Verify the other links."}
    return _review(monkeypatch, needed=1600, sources=[source], response=response,
                   analysis="One queue on this link [citation:1]. All links use it. Some links may use two.")


def test_wide_feedback_is_counted_from_the_actual_judgments(monkeypatch):
    result, calls = _judgments(monkeypatch, [
        {"claim": "One queue on this link", "status": "supported", "citation_ids": [1],
         "reason": "Trial explicitly specifies one queue."},
        {"claim": "All links use it", "status": "unsupported", "citation_ids": [],
         "reason": "Overgeneralization", "severity": "high", "suggested_action": "Restrict to this link."},
        {"claim": "Some links may use two", "status": "unassessed", "citation_ids": [1],
         "reason": "Outside the selected excerpt."},
    ])
    check = result["verification"]
    assert len(calls) == 1
    assert (check["total_claims"], check["verified_claims"]) == (3, 1)
    assert check["citation_coverage"] == 2/3
    assert [row["claim"] for row in check["hallucinated_claims"]] == ["All links use it"]
    assert result["iteration_control"]["action"] == "replan"


def test_unseen_or_duplicate_evidence_cannot_inflate_feedback_totals(monkeypatch):
    row = {"claim": "One queue on this link", "status": "supported", "citation_ids": [1],
           "reason": "Trial statement."}
    for entries in ([row, row], [{**row, "citation_ids": [99]}], [{**row, "citation_ids": []}]):
        result, _ = _judgments(monkeypatch, entries)
        assert result["verification"]["response_status"] == "invalid"
        assert result["verification"]["verified_claims"] == 0
        assert result["iteration_control"]["reason"] == "reflection_unavailable_proceed_to_claim_audit"


def _contradictory_review(monkeypatch, *, conflict=True, status="supported", needs_revision=False):
    source = Evidence(content="Only the lab prototype used a queue. The production card lacks queue support.",
                      source_title="Queue support", source_url="https://devices.org/queues", collected_by="search",
                      acquisition={"format": "wide_web_page", "coverage": "full_text"})
    response = {
        "judgments": [{"claim": "The prototype used one queue", "status": status, "citation_ids": [1],
                       "reason": "The source distinguishes firmware versions.", "severity": "high",
                       "suggested_action": "Identify which build was measured."}],
        "conflicts": [{"claim_a": "Firmware supports queues", "claim_b": "Firmware lacks queue support",
                       "conflict_description": "The source describes incompatible firmware configurations."}]
                     if conflict else [],
        "overall_confidence": 0.8, "needs_revision": needs_revision, "revision_focus": None,
    }
    return _review(monkeypatch, needed=1000, sources=[source], response=response,
                   analysis="The prototype used a queue [citation:1].")


def test_valid_conflict_is_preserved_even_if_the_reviewer_votes_to_finish(monkeypatch):
    result, calls = _contradictory_review(monkeypatch)
    check = result["verification"]
    assert check["response_status"] == "valid"
    assert len(check["conflicts"]) == 1 and check["needs_revision"] is True
    assert check["conflicts"][0]["claim_b"] == "Firmware lacks queue support"
    assert result["iteration_control"]["action"] == "replan"
    assert "evidence_conflicts" in result["iteration_control"]["gap_reasons"]
    assert len(calls) == 1
    record = result["organization_result"]["reflection_context"]["attempts"][0]
    assert record["revision_basis"] == "structured_findings"
    assert json.loads(record["raw_response"])["needs_revision"] is False


def test_unsupported_judgment_cannot_be_voted_away(monkeypatch):
    result, calls = _contradictory_review(monkeypatch, conflict=False, status="unsupported")
    assert result["verification"]["verified_claims"] == 0
    assert result["verification"]["needs_revision"] is True
    assert result["iteration_control"]["action"] == "replan"
    assert "unsupported_claims" in result["iteration_control"]["gap_reasons"]
    assert len(calls) == 1


def test_unassessed_limitation_stays_unverified_without_becoming_a_conflict(monkeypatch):
    result, calls = _contradictory_review(monkeypatch, conflict=False, status="unassessed")
    check = result["verification"]
    assert check["response_status"] == "valid" and not check["needs_revision"]
    assert not check["conflicts"] and not check["verified_claims"]
    assert result["iteration_control"]["action"] == "report"
    assert len(calls) == 1


def test_untyped_verdict_with_conflict_cannot_bypass_validation(monkeypatch):
    result, _ = _contradictory_review(monkeypatch, needs_revision="false")
    assert result["verification"]["response_status"] == "invalid"
    assert result["verification"]["verified_claims"] == 0
