"""Recheck compound absence claims without owner input or weakening the audit."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.publication_revision import revise_publication_report


@pytest.mark.parametrize('outcome', ['corrected', 'unrelated', 'unresolved', 'invented'])
def test_measured_results_can_refute_a_blanket_absence_in_the_same_claim(outcome):
    sources = [
        Evidence(evidence_id='one', collected_by='browser', content='甲组在重映射后测得带宽下降 100 Gb/s。'),
        Evidence(evidence_id='two', collected_by='browser', content='乙组在丢包率 1% 时测得吞吐量为 86%。'),
    ]
    original = '两组均无公开实测：甲组报告重映射后带宽下降 100 Gb/s，乙组报告丢包率 1% 时吞吐量为 86% [citation:1][citation:2]。'
    fixed = '甲组测得重映射后带宽下降 100 Gb/s，乙组测得丢包率 1% 时吞吐量为 86%，两组测量条件不同 [citation:1][citation:2]。'
    budget = ModelTokenBudget(None)
    edits, reviewed = [], []

    def respond(**request):
        packet = json.loads(request['messages'][-1]['content'].splitlines()[1])
        assert 'owner_clarification' not in packet
        if 'targets' in packet:
            target = packet['targets'][0]
            edits.append(target)
            proposals = []
            if len(edits) > 1 and outcome != 'unresolved':
                replacement = fixed.replace('86%', '99%') if outcome == 'invented' else fixed
                proposals.append({'claim_id': target['claim_id'], 'replacement': replacement})
            data = {'repairs': proposals}
        else:
            row = packet['claims'][0]
            reviewed.append(row['text'])
            original_claim = row['text'] == original
            data = {'verdicts': [{
                'claim_id': row['claim_id'], 'status': 'supported', 'assessment_kind': 'fact',
                'premise_status': 'supported', 'conclusion_status': 'entailed',
                'passage_numbers': [1] if original_claim else [p['passage_number'] for p in row['passages']],
                'reason': 'The reported measurements contradict the blanket statement of absence.',
                'repair_relations': [{
                    'obligation_id': pair['obligation_id'],
                    'relation': 'different_claim' if outcome == 'unrelated' else 'direct_correction',
                    'reason': 'Comparison of the two measurements.',
                } for pair in row.get('repair_obligations', [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason='stop')],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, 'report')
    initial = audit_report(original, sources, client=BudgetedClient(client, budget, 'audit'), model='fixture')
    assert initial['needs_review']
    report, audit = revise_publication_report(original, initial, evidence=sources, client=client, model='fixture',
                                              budget=budget, deadline=None)
    if outcome == 'corrected':
        assert report == fixed and not audit['needs_review']
        assert reviewed == [original, fixed]
        assert len(audit['claims'][0]['source_checks']) == 2
    else:
        assert report == original and audit['needs_review']
        if outcome in ('unresolved', 'invented'):
            assert reviewed == [original]
    assert 2 <= len(edits) <= 3
    assert edits[1]['comparison_sources'] == [1, 2]


def test_affiliation_is_reviewed_against_the_paper_opening_outside_academic_indexes():
    from app.claim_verification import select_excerpts
    text = "Aster: a transport\nAda Reed, Northern University\n" + "Paper information. " * 34
    text += "\nAbstract\n" + "Aster compares datacenter transport, congestion, shared buffers. " * 145
    article = Evidence(evidence_id="university", source_backend="wide_web:conference:pdf_stream",
                       collected_by="browser", content=text, acquisition={"coverage": "full_text"})
    claim = "高校方面，Northern 参与的 Aster 分析了拥塞和共享缓冲。"
    excerpts = select_excerpts(claim, [article], cited=[1], window=1400, windows_per_source=3, audit_context=True)
    assert any("Ada Reed, Northern University" in p["quote"] for p in excerpts)
    assert len(excerpts) <= 3 and all(text[p["start"]:p["end"]] == p["quote"] for p in excerpts)


@pytest.mark.parametrize("kind,confirmed,bad_anchors", [
    ("industry_reporting", True, 0), ("industry_reporting", False, 0), ("community", False, 0),
    ("industry_reporting", True, 1), ("industry_reporting", False, 2),
])
def test_media_attribution_requires_rechecking_each_report_and_the_original_claim(kind, confirmed, bad_anchors):
    sources = [Evidence(evidence_id=f"source-{n}", collected_by="browser",
                        content=f"Reporter: {company} prefers {strategy}.",
                        acquisition={"source_kind": role, "coverage": "full_text"})
               for n, (company, strategy, role) in enumerate([
                   ("Ridge", "flow control", "industry_reporting"), ("Crest", "buffering", kind)])]
    original = "Ridge 主张使用流控，Crest 主张采用缓冲 [citation:1][citation:2]。"
    budget = ModelTokenBudget(None)
    reviewed = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            data = {"repairs": []}
        else:
            row = packet["claims"][0]
            reviewed.append(row["text"])
            data = {"verdicts": [{
                "claim_id": row["claim_id"], "status": "supported", "assessment_kind": "fact",
                "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": ([70, 53] if 1 < len(reviewed) <= bad_anchors + 1 else
                                    [p["passage_number"] for p in row["passages"]]),
                "reason": "Both accounts report these preferences.",
                "secondary_attributions": [{"citation_id": i, "phrase": "行业媒体报道"} for i in
                                           ([1, 2] if confirmed else [1])],
                "repair_relations": [{"obligation_id": p["obligation_id"], "relation": "direct_correction",
                                      "reason": "Same two accounts with their source role."}
                                     for p in row.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(original, sources, client=BudgetedClient(client, budget, "audit"), model="fixture")
    assert initial["claims"][0]["unattributed_citation_ids"] == [1, 2]
    report, audit = revise_publication_report(original, initial, evidence=sources, client=client,
                                              model="fixture", budget=budget, deadline=None)
    if kind == "community":
        assert reviewed == [original]
    else:
        assert len(reviewed) == (3 if bad_anchors else 2) and reviewed[1].endswith(original)
        assert len(set(reviewed[1:])) == 1
    assert (not audit["needs_review"]) == confirmed
    assert report == (reviewed[1] if confirmed else original)


def test_affiliation_repair_can_use_a_missing_byline_without_other_sources():
    article = Evidence(evidence_id="study", collected_by="browser", acquisition={"coverage": "full_text"},
                       content="Aster\nAda Reed, Northern University\n" + "paper " * 134 + "\nAbstract\n" +
                       "Aster measures congestion. " * 150)
    other = Evidence(evidence_id="foreign", collected_by="browser", acquisition={"coverage": "full_text"},
                     content="Unrelated University")
    original = "高校方面，Northern 参与的 Aster 分析了拥塞 [citation:1]。"
    start, end = article.content.index("Abstract"), 1300
    initial = {"needs_review": True, "claims": [{
        "claim_id": "claim:1", "paragraph_id": "paragraph:1", "paragraph_context": original,
        "citation_ids": [1], "text": original, "status": "unverifiable", "reason": "Affiliation not shown",
        "excerpts": [{"citation_id": 1, "evidence_id": "study", "start": start, "end": end,
                      "quote": article.content[start:end]}],
    }]}
    budget = ModelTokenBudget(None)
    supplied = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        supplied.extend(p["quote"] for p in packet["targets"][0]["passages"])
        return NS(choices=[NS(message=NS(content='{"repairs":[]}'), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    report, audit = revise_publication_report(original, initial, evidence=[article, other], client=client,
                                              model="fixture", budget=budget, deadline=None)
    assert report == original and audit["needs_review"]
    assert all(q in article.content for q in supplied)
    assert any("Ada Reed, Northern University" in q for q in supplied)


@pytest.mark.parametrize("can_correct", [True, False])
def test_paragraph_change_protects_a_neighbor_without_losing_independent_fixes(can_correct):
    sources = [Evidence(evidence_id="a", collected_by="browser",
                        content="Aster shares queues. Buffer use varies by traffic. Birch measures latency.")]
    before = ["Aster always eliminates congestion [citation:1].", "Its results vary [citation:1].",
              "Birch measures power [citation:1]."]
    after = ["Aster shares queues [citation:1].", "Buffer use varies by traffic [citation:1].",
             "Birch measures latency [citation:1]."]
    body = before[0] + " " + before[1] + "\n\n" + before[2]
    budget = ModelTokenBudget(None)
    edits = []
    original_reviews = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in packet:
            edits.extend(t["text"] for t in packet["targets"])
            data = {"repairs": [{"claim_id": t["claim_id"], "replacement": after[before.index(t["text"])]}
                                for t in packet["targets"] if can_correct or t["text"] != before[1]]}
        else:
            changed = any(after[0] in p["text"] for p in packet["paragraphs"])
            verdicts = []
            for row in packet["claims"]:
                if row["text"] == before[1] and not changed:
                    original_reviews.append(row["text"])
                valid = row["text"] in after or row["text"] == before[1] and not changed
                verdicts.append({
                    "claim_id": row["claim_id"], "status": "supported" if valid else "unsupported",
                    "assessment_kind": "fact", "premise_status": "supported" if valid else "unsupported",
                    "conclusion_status": "entailed" if valid else "overclaim",
                    "passage_numbers": [1], "reason": "Clarify the reported measurement in context.",
                    "repair_relations": [{"obligation_id": pair["obligation_id"], "relation": "direct_correction",
                                          "reason": "Corrected the same finding."}
                                         for pair in row.get("repair_obligations", [])],
                })
            data = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(body, sources, client=BudgetedClient(client, budget, "audit"), model="fixture")
    assert [r["status"] for r in initial["claims"]] == ["unsupported", "supported", "unsupported"]
    report, audit = revise_publication_report(body, initial, evidence=sources, client=client,
                                              model="fixture", budget=budget, deadline=None)
    assert report.endswith(after[2])
    assert before[1] in edits
    assert audit["claims"][1]["status"] == "supported"
    assert report.startswith(" ".join((after if can_correct else before)[:2]))
    assert audit["needs_review"] is not can_correct
    assert original_reviews == [before[1]]
