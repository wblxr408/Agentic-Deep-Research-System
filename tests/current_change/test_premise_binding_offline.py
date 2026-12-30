"""Counterexamples observed in retained research, using only local fixtures."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.long_report import _assemble, _read_article, write_long_report
from app.publication_revision import _target_batches
from app.report_consistency import explicit_conflict, revision_conflict


def page(i, text):
    return Evidence(evidence_id=f"paper-{i}", content=text, source_title=f"Bridge survey {i}",
                    source_url=f"https://example{i}.com/paper", collected_by="browser",
                    acquisition={"coverage": "full_text"})


@pytest.mark.parametrize("specific", [False, True])
def test_a_writer_can_check_a_disputed_quantity_in_its_own_body_outside_the_reading_window(specific):
    bodies = [page(1, "Morning data were gathered at the bridge. " * 180 +
                   "At peak load the waiting time fell by up to 36.8\\% in the simulation. " +
                   "The real deployment is pending. " * 20),
              page(2, "Real vehicles were measured over a whole year. " * 180 +
                   "\nReferences\nEarlier work reported 36.8% on another bridge.")]
    context, spans, inputs = {}, {}, []

    def operation(name, **opts):
        def create(**kw):
            data = json.loads(next(s for s in kw["messages"][1]["content"].splitlines() if s.startswith("{")))
            if name == "long_reading":
                result = {"notes": [{"citation": p["citation_id"], "quote": 1, "role": "support",
                                     "finding": "Passage about bridge", "condition": "Morning"}
                                    for p in data["sources"]]}
            elif name == "long_editing":
                inputs.extend(data["notes"])
                observed = any("36.8" in r.get("premise_quote", "") for r in inputs if r["citation"] == 1)
                result = {"title": "Bridge survey", "lead": {"text": "Compare delays.", "citations": [1]},
                          "sections": [{"heading": "Peak conditions", "paragraphs": [
                              {"text": "The simulation measured a fall of up to 36.8%." if observed else
                                       "This result was missing.", "citations": [1]},
                              {"text": "Real vehicles were measured over a year.", "citations": [2]}],
                              "synthesis": [{"text": "Prioritize measured travel since model assumptions may differ.",
                                             "relation": "different_conditions", "lead_id": 1, "citations": [1, 2]}]}]}
            elif name == "long_argument_review":
                result = {"duplicates": []}
            else:
                raise AssertionError(name)
            return NS(choices=[NS(message=NS(content=json.dumps(result)), finish_reason="stop")])
        return NS(chat=NS(completions=NS(create=create)))

    hypothesis = ("The reported fall was 36.8%. [1]\nCompare both setups. [1][2]" if specific else
                  "Is the fall 36.8% or 80%? [1][2]")
    text = write_long_report(question="Compare bridges.", analysis=hypothesis,
                             evidence=bodies, system="Research", client=NS(with_operation=operation), model="fixture",
                             budget=ModelTokenBudget(None), located_spans=spans, retained={}, on_section=lambda *args: None,
                             manifest=context, editor_context={}, scope_contract={"tier":"deep_web", "target_fetched_pages":2})
    assert "up to 36.8%" in text
    first, second = sorted(inputs, key=lambda r:r["citation"])
    assert "premise_quote" not in second and "80%" not in first["premise_quote"]
    assert any(kind == "long_report_quote" and bodies[0].content[a:b] == first["premise_quote"]
               for kind, a, b in context["review_spans"]["paper-1"])


def test_separate_statements_keep_their_own_source_and_speaker():
    data = {"title":"Bridges", "lead":{"text":"There are two options.", "citations":[1]}, "sections":[
        {"heading":"Evidence", "paragraphs":[
            {"text":"Peak observations showed no delay. Traffic stopped on Sunday.",
             "citations":[1,2], "sentence_citations":[[1],[2]]}]}]}
    article = _read_article(json.dumps(data))
    notes = [NS(citation=n, role="support") for n in (1, 2)]
    report, _ = _assemble(article, notes, is_zh=False, secondary={2:"industry_reporting"})
    first, second = extract_claims(report)[-2:]
    assert first["citation_ids"] == [1] and second["citation_ids"] == [2]
    assert "media" not in first["text"] and "media" in second["text"]
    # Neither a stray source nor a missing statement can be silently accepted.
    for invalid in [[[1]], [[1],[3]], [[1],[]], [[1],[1]]]:
        data["sections"][0]["paragraphs"][0]["sentence_citations"] = invalid
        with pytest.raises(ValueError):
            _assemble(_read_article(json.dumps(data)), notes)


def test_repair_has_a_per_source_map_and_retains_only_distinct_verified_text_per_paper():
    body = "Peak observations showed no delay. Traffic stopped on Sunday."
    row, = extract_claims("Traffic stopped on Sunday for both trials. [citation:1][citation:2]")
    row.update(status="unsupported", reason="Wrong trial.", excerpts=[])
    for i, a, b in [(1,0,20),(1,0,40),(1,30,len(body)),(2,0,40),(1,0,40)]:
        row["excerpts"].append(dict(citation_id=i, evidence_id=f"paper-{i}", start=a, end=b, quote=body[a:b]))
    row["excerpts"].append(dict(citation_id=2, evidence_id="paper-2", start=0, end=len(body), quote="FORGED"))
    [targets] = _target_batches([row], [page(1,body),page(2,body+" Tests in May.")])
    target, = targets
    assert [(x["citation_id"],x["quote"]) for x in target["passages"]] == [(1,body),(2,body[:40])]
    assert [(x["citation_id"],x["passages"]) for x in target["premises"]] == [(1,[1]),(2,[2])]


def test_conference_dates_cannot_disprove_absence_of_a_publication_date():
    claim = "该材料未标注发表日期。"
    ref = [{"citation_id":1,"quote":"Demo 2018, May 20-23, 2018. Copyright 2018."}]
    assert not explicit_conflict(claim, ref)
    assert explicit_conflict(claim, [{"citation_id":1,"quote":"Published online May 23, 2018."}])


def test_same_percentage_on_a_second_metric_does_not_make_an_average_a_maximum():
    refs = [{"citation_id":1,"quote":"The trial reduced latency by up to 20%."},
            {"citation_id":2,"quote":"The warm trial reduced energy usage by 20% on average."}]
    assert not revision_conflict("首项实验延迟最多降 20%，另一实验平均能耗降 20%。", refs)


def test_revision_requires_the_observed_control_when_a_measured_average_is_misattributed():
    refs = [{"citation_id":1, "quote":"It reduces pause frames by 60% on average, compared to BaseA."}]
    assert revision_conflict("较 BaseB 平均减少 60% 暂停帧。", refs)
    assert not revision_conflict("较 BaseA 平均减少 60% 暂停帧。", refs)


@pytest.mark.parametrize("source,bad,good", [
    ("RateQ achieves an average bandwidth of 92 Gb/s. This outperforms BaseB by 4.1%.",
     "某方案比 BaseB 高 4.1%，选段未点明被测算法名称。", "RateQ 较 BaseB 高 4.1%。"),
    ("Bursts lasting under 100 milliseconds can cause drops.",
     "每次突发持续数微秒，会造成丢包。", "低于 100 毫秒的突发可能造成丢包。"),
    ("Bursts lasting\n\n[Page 3]\nunder 100 milliseconds can cause drops.",
     "持续数微秒的突发会造成丢包。", "低于 100 毫秒的突发可能造成丢包。"),
    ("The queue is controlled at only 70KB with a 256KB buffer.",
     "平均队列为 70KB，缓冲 256KB，已逼近上限。", "平均队列为 70KB，缓冲 256KB，未逼近上限。"),
])
def test_scope_cannot_be_repeated_with_different_punctuation(source, bad, good):
    passages = [{"citation_id":1,"quote":source}]
    assert revision_conflict(bad, passages)
    assert not revision_conflict(good, passages)


def test_failed_comparison_cannot_keep_repeating_a_control_missing_from_its_cited_passages():
    from app.publication_revision import _request_edits

    old = "Peak throughput for AirWay and TestOne exceeded that of BaseCC. [citation:1][citation:2]"
    row, = extract_claims(old)
    row.update(status="unsupported", reason="Unknown control.", excerpts=[])
    bodies = [page(1, "AirWay tested throughput."), page(2, "TestOne tested delay.")]
    for i, src in enumerate(bodies, 1):
        row["excerpts"].append(dict(citation_id=i, evidence_id=src.evidence_id, start=0,
                                    end=len(src.content), quote=src.content))
    [targets] = _target_batches([row], bodies)

    def propose(replacement):
        def respond(**kw):
            content = json.dumps({"repairs":[{"claim_id":row["claim_id"],"replacement":replacement}]})
            return NS(choices=[NS(finish_reason="stop",message=NS(content=content))])
        return _request_edits(targets, is_zh=False, client=NS(chat=NS(completions=NS(create=respond))),
                              model="fixture", budget=ModelTokenBudget(None), deadline=None, rejected={})
    assert not propose("Both tests compared with BaseCC. [citation:1][citation:2]")
    assert propose("AirWay tested throughput while TestOne tested delay. [citation:1][citation:2]")


def test_a_failed_aggregate_cannot_transfer_conditions_or_erase_a_press_attribution():
    sources = [{"citation_id":1,"quote":"A trial on an isolated connection only."},
               {"citation_id":2,"quote":"Two applications shared a link."}]
    assert revision_conflict("两种方法都能直接改善混部环境中的拥塞。", sources)
    assert not revision_conflict("两种方法是否直接改善混部环境中的拥塞，仍需验证。", sources)
    sources[1]["source_kind"] = "industry_reporting"
    assert revision_conflict("两项测试均测量传输表现。", sources)
    assert not revision_conflict("首项实验测试独占连接，据媒体报道另一实验共用链路。", sources)


def test_a_cosmetic_revision_of_the_same_unsupported_inference_is_not_sent_for_review():
    from app.publication_revision import _request_edits

    fact = "Telemetry never changes sending rates"
    row, = extract_claims(fact + ". [citation:1]")
    src = page(1, "Sampling may add packets to the stream.")
    row.update(status="unsupported", reason="An example is not a general property.",
               excerpts=[dict(citation_id=1, evidence_id="paper-1", start=0, end=len(src.content), quote=src.content)])
    [targets] = _target_batches([row], [src])
    rejected = {}

    def respond(**kw):
        content = json.dumps({"repairs":[{"claim_id":row["claim_id"],"replacement":fact + " [citation:1]."}]})
        return NS(choices=[NS(finish_reason="stop",message=NS(content=content))])

    proposals = _request_edits(targets, is_zh=False, client=NS(chat=NS(completions=NS(create=respond))),
                               model="fixture", budget=ModelTokenBudget(None), deadline=None, rejected=rejected)
    assert not proposals and row["claim_id"] in rejected
