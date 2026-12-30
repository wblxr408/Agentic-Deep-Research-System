"""A linked article can be identified without having been read independently."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


LINK = "Originally published at: https://developer.example.org/blog/network-control/"
SUMMARY = "The new RTTCC algorithm delivers RoCE performance at scale without special switch configuration."
THREAD = LINK + "\n" + SUMMARY + "\n\nThanks for the write-up. I tried a different setup."
SCOPED = "仅据论坛首帖，发帖者转述 RTTCC 无需特殊交换机配置，未独立核验厂商原文"


def audit(claim=SCOPED, content=THREAD, *, speaker="发帖者", verdict="supported"):
    source = Evidence(evidence_id="forum", collected_by="browser", content=content,
                      source_url="https://forum.example.org/thread/demo",
                      acquisition={"coverage": "full_text", "source_kind": "community"})

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        item = dict(claim_id=row["claim_id"], status=verdict, assessment_kind="fact",
                    premise_status="supported", conclusion_status="entailed",
                    passage_numbers=[p["passage_number"] for p in row["passages"]],
                    secondary_attributions=[{"citation_id": 1, "phrase": speaker}] if speaker else [],
                    reason="The forum post is the cited source.")
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [item]})),
                              finish_reason="stop")], usage=None)

    result = audit_report(claim + " [citation:1]。", [source],
                          client=NS(chat=NS(completions=NS(create=respond))), model="offline")
    row, = result["claims"]
    assert row["model_verdict"] == verdict
    assert result["needs_review"] == (row["status"] != "supported")
    return row


def test_recognize_retelling_only_as_the_original_posters_statement():
    row = audit()
    assert row["status"] == "supported", row["reason"]
    assert row["secondary_attributions"] == [{"citation_id": 1, "phrase": "发帖者"}]
    assert {check["evidence_id"] for check in row["source_checks"]} == {"forum"}
    assert audit(speaker="")["status"] == "unverifiable"
    assert audit(verdict="unsupported")["status"] == "unsupported"


def test_an_attributed_reply_about_the_respondents_own_experience_is_distinct():
    row = audit("论坛回复者称自己试用了不同的配置", speaker="论坛回复者")
    assert row["status"] == "supported"


def test_indirect_attribution_can_vary_without_adding_an_independent_blog_claim():
    row = audit("仅依据该论坛原帖的内容，原帖作者转述 RTTCC 无需特殊交换机配置，厂商原文尚未独立核实",
                speaker="论坛原帖的内容，原帖作者")
    assert row["status"] == "supported", row["reason"]


def test_linked_but_not_independently_reviewed_is_a_different_repair_from_no_blog():
    claim = "论坛用户转述厂商开发者博客称 RTTCC 无需特殊交换机配置"
    linked = audit(claim, speaker="论坛用户")
    unlinked = audit(claim, SUMMARY, speaker="论坛用户")
    no_summary = audit(claim, LINK, speaker="论坛用户")
    assert all(row["status"] == "unverifiable" for row in (linked, unlinked, no_summary))
    assert len({row["reason"] for row in (linked, unlinked, no_summary)}) == 3


@pytest.mark.parametrize("content", [
    LINK,
    SUMMARY,
    LINK + "\n\nReply: " + SUMMARY,
    LINK + "\nReply: " + SUMMARY,
    LINK + "\nThe post covers storage devices.\n\n" + SUMMARY,
    LINK + "\nHow do I configure RTTCC?",
    "I had a problem.\n\nReply:\n" + LINK + "\n" + SUMMARY,
    LINK.replace("/blog/", "/support/") + "\n" + SUMMARY,
    LINK.replace("/blog/", "/?ref=/blog/") + "\n" + SUMMARY,
])
def test_the_same_opening_passage_must_contain_a_link_and_the_retelling(content):
    assert audit(content=content)["status"] == "unverifiable"


@pytest.mark.parametrize("claim", [
    SCOPED.replace("转述", "转述所链接的博客称"),
    SCOPED.split("，未")[0],
    SCOPED.split("，", 1)[1],
    SCOPED.replace("发帖者", "厂商工程师发帖者"),
    SCOPED.replace("发帖者", "发帖者代表厂商"),
    SCOPED.replace("转述", "确认厂商官方博客证明"),
    SCOPED.replace("RTTCC", "ECMP"),
    SCOPED.replace("RTTCC", "ECMP 和 RTTCC"),
    SCOPED.replace("RTTCC", "厂商官方确认 RTTCC"),
    SCOPED.replace("转述", "声称厂商官方确认"),
    SCOPED.replace("转述", "转述 ExampleCorp 确认"),
    SCOPED + "，厂商官方博客确认了该结论",
])
def test_link_cannot_authenticate_vendor_speaker_or_unrelated_subject(claim):
    assert audit(claim)["status"] == "unverifiable"
