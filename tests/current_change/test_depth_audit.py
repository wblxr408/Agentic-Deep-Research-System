"""Cross-source conclusions must survive a verdict, a repair and a resumed audit."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.publication_revision import revise_publication_report


SOURCES = [
    Evidence(evidence_id="a", collected_by="browser", content="Atlas measures mean delay for long requests."),
    Evidence(evidence_id="b", collected_by="browser", content="Beacon measures tail delay for short requests."),
]
LISTING = "Atlas measures mean delay and Beacon measures tail delay [citation:1][citation:2]."
JUDGMENT = ("For short requests Beacon's tail measure bears more directly on outlier risk "
            "than Atlas's long-request average [citation:1][citation:2].")
ONE_SIDE = "Beacon measures tail delay for short requests [citation:2]."
REQUIREMENTS = [{"paragraph_id": "paragraph:1", "citation_ids": [1, 2], "relation": "different_conditions"}]


class Reviewer:
    def __init__(self, *, partial=False):
        self.reviewed, self.edits = [], []
        self.chat = NS(completions=NS(create=self.create))
        self.partial = partial

    def create(self, **request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            target, = packet["targets"]
            self.edits.append(target)
            proposal = ONE_SIDE if len(self.edits) == 1 else JUDGMENT
            data = {"repairs": [{"claim_id": target["claim_id"], "replacement": proposal}]}
        else:
            verdicts = []
            for row in packet["claims"]:
                self.reviewed.append(row)
                reasoned = row["text"] == JUDGMENT
                passages = [p["passage_number"] for p in row["passages"]
                            if not self.partial or p.get("citation_id") == 1]
                verdicts.append({
                    "claim_id": row["claim_id"], "status": "supported",
                    "assessment_kind": "interpretation" if reasoned else "fact",
                    "premise_status": "supported",
                    "conclusion_status": "bounded_inference" if reasoned else "entailed",
                    "passage_numbers": passages,
                    "reason": "Each delay statistic is linked to its own population.",
                    "repair_relations": [
                        {"obligation_id": pair["obligation_id"], "relation": "direct_correction",
                         "reason": "The corrected comparison now addresses tail delay."}
                        for pair in row.get("repair_obligations", [])
                    ],
                })
            data = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=100, total_tokens=200))


def review(text, client, previous=None, **options):
    return audit_report(text, SOURCES, model="fixture", client=client,
                        previous_audit=previous or {"synthesis_requirements": REQUIREMENTS}, **options)


def test_fully_anchored_observations_do_not_satisfy_a_synthesis_obligation():
    client = Reviewer()
    ordinary = audit_report(LISTING, SOURCES, client=client, model="fixture")
    assert not ordinary["needs_review"]
    strict = review(LISTING, client, {**ordinary, "synthesis_requirements": REQUIREMENTS})
    assert strict["needs_review"] and strict["newly_checked_claims"] == 1
    assert strict["claims"][0]["status"] == "unverifiable"
    assert client.reviewed[-1]["synthesis_requirement"] == REQUIREMENTS[0]


def test_one_sided_edit_is_refused_before_spending_a_review_on_it():
    client = Reviewer()
    initial = review(LISTING, client)
    text, final = revise_publication_report(LISTING, initial, evidence=SOURCES, model="fixture",
                                           client=client, budget=ModelTokenBudget(None), deadline=None)
    assert text == JUDGMENT and not final["needs_review"]
    assert [r["text"] for r in client.reviewed] == [LISTING, JUDGMENT]
    assert [t["synthesis_requirement"] for t in client.edits] == REQUIREMENTS * 2
    assert final["synthesis_requirements"] == REQUIREMENTS


def test_same_review_can_resume_but_cannot_drop_a_premise_or_its_origin():
    client = Reviewer()
    passed = audit_report(JUDGMENT, SOURCES, model="fixture", client=client,
                          synthesis_requirements=REQUIREMENTS)
    assert not passed["needs_review"] and passed["inference_supported_claims"] == 1
    resumed = review(JUDGMENT, client, passed, resume_judged=True)
    assert not resumed["needs_review"] and resumed["reused_supported_claims"] == 1
    assert resumed.get("synthesis_requirements") == REQUIREMENTS
    assert len(client.reviewed) == 1
    assert review(ONE_SIDE, client, resumed)["needs_review"]
    incomplete = review(JUDGMENT, Reviewer(partial=True))
    assert incomplete["needs_review"] and incomplete["claims"][0]["unanchored_citation_ids"] == [2]


@pytest.mark.parametrize("changed", ["# Removed\n\n" + ONE_SIDE, LISTING + " " + ONE_SIDE])
def test_lost_or_split_analysis_paragraph_cannot_pass_on_remaining_facts(changed):
    client = Reviewer()
    with pytest.raises(ValueError, match="synthesis_binding_changed"):
        review(changed, client)
    assert not client.reviewed


def test_durable_review_keeps_synthesis_obligation_and_refuses_later_downgrade():
    client = Reviewer()
    saved = []
    checked = audit_report(JUDGMENT, SOURCES, client=client, model="fixture",
                           on_progress=saved.append, synthesis_requirements=REQUIREMENTS)
    assert not checked["needs_review"]
    restored = audit_report(JUDGMENT, SOURCES, client=client, model="fixture",
                            on_progress=saved.append, retained_progress=saved[-1])
    assert restored["synthesis_requirements"] == REQUIREMENTS
    assert not restored["needs_review"] and len(client.reviewed) == 1
    with pytest.raises(ValueError, match="synthesis_binding_changed"):
        review(JUDGMENT, client, restored, synthesis_requirements=[])


def test_same_words_in_a_changed_research_version_need_a_fresh_interpretation():
    client = Reviewer()
    first = review(JUDGMENT, client)
    updated = SOURCES[1].model_copy(update={
        "source_title": "Beacon correction", "acquisition": {"source_content_version": "correction"},
    })
    second = audit_report(JUDGMENT, [SOURCES[0], updated], client=client,
                          model="fixture", previous_audit=first)
    assert not second["needs_review"] and len(client.reviewed) == 2


def test_parallel_verdicts_use_the_owners_scoped_model_before_dispatch(monkeypatch):
    from contextvars import Context

    from app import model_scope
    from app.api.config import LLMConfigRequest

    monkeypatch.setattr(model_scope, "get_settings", lambda: NS(security=NS(auth_enabled=True)))
    calls = []

    class ScopedReviewer(Reviewer):
        def create(self, **request):
            config = model_scope.get_scoped_config()
            calls.append((config.provider, config.model, config.temperature))
            # One worker's temporary change must not leak to its next batch.
            model_scope.set_model_identity("other", "user")
            return super().create(**request)

    def run():
        model_scope.set_model_identity("researcher", "user")
        settings = LLMConfigRequest(provider="agnes", model="agnes-3.0-pro", temperature=0.35)
        model_scope.set_scoped_config(settings)
        report = "\n\n".join(
            f"Trial {letter} measures the mean delay [citation:1]." for letter in "ABCDEFGHIJKLMNOPQRSTUVWX"
        )
        result = audit_report(report, SOURCES, model=settings.model, client=ScopedReviewer())
        assert result["errors"] == []
        assert not result["needs_review"] and result["supported_claims"] == 24
        assert calls == [("agnes", settings.model, settings.temperature)] * 6
        assert model_scope.get_scoped_config() == settings

    Context().run(run)
