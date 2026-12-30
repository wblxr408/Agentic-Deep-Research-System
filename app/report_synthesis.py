"""Connect already-read passages to answerable research questions. No model or I/O here."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from app.discovery_handoff import _arxiv_document
from app.evidence_selection import _web_page_identity

# Shared by the regular editor and the narrow repair request. The verifier
# independently evaluates the inference and every cited premise.
GUIDE = """
For a decision, identify the observation that distinguishes competing explanations. Compare
the actual population, test, statistic, time and baseline. A mirror, shared dataset or
retelling is not independent replication. Distinguish agreement, complementary tests,
opposed results under comparable conditions, and differences of scope. Explain which
evidence is more diagnostic for the question and why, and when the choice would reverse.
If mechanisms are unresolved, contrast plausible explanations as hypotheses and identify
the observation needed to decide. Avoid inferring causality or ranking incompatible results.
A list of results, 'not comparable' or 'more research is needed' alone is not a judgment.
"""

ZH_GUIDE = """
围绕读者要做的判断，找能区分不同解释的观测。对齐对象、条件、时间、统计量与基线，
分清相互印证、证据互补、同条件冲突和条件不同。镜像、转述和共用数据不算独立复现。
说明哪个证据更能回答问题、为什么、改变什么条件会推翻判断。机制未定时给出竞争解释和能区分它们的观测，
把假设写成假设。不能从相关推出因果，不能给口径不同的结果排名，也不能停在“不可比”或“仍需研究”。
"""


def synthesis_instruction(is_zh):
    schema = (' {"relation":"different_conditions","text":"...", "citations":[1,2]}. '
              'relation = converge | complementary | conflict | different_conditions.')
    if is_zh:
        return ZH_GUIDE + """
有跨来源线索、正反证据或不同研究的对照表时，在对应节添加一个 synthesis 对象，另列于 paragraphs 之外。
comparison_leads 是待检验假设，不能作证据。优先检验反例，按 quote 重新判断，可推翻原假设。
text 写一句完整、有条件的研究判断，句内先解释差异或印证关系，再说明对选择的影响或翻转条件。
只引本节中共同支撑判断的两至四份不同原始工作，不用转述、超出时段的后续工作或同一组 same_work 中的多个编号。
不要把判断重复放进正文，不在 text 内写编号。没有相关材料时不要强行关联。格式为""" + schema
    return GUIDE + """
For sections with linked evidence, opposing observations or tables comparing different studies, add a separate
synthesis object alongside paragraphs. Check comparison_leads as hypotheses, never as
evidence. Actively test them against counterexamples using the literal quotes. In text
write one bounded analytical sentence linking the reason for agreement or divergence to
a decision or reversal condition. Use two to four distinct primary works from this section.
Avoid secondary, after-period sources or two IDs from one same_work group. No inline
citations, duplicating this sentence in paragraphs or forcing unrelated links. Use""" + schema


def _identifiers(source, quote):
    """Only negative signals for duplicate evidence. Distinct hosts prove nothing."""
    url = source.source_url or ""
    if page := _web_page_identity(source):
        yield "url", page
    if paper := _arxiv_document(url):
        yield "arxiv", paper[0]
    try:
        path = unquote(urlsplit(url).path)
    except ValueError:
        path = ""
    if doi := re.search(r"/(10\.\d{4,9}/[^?#\s]+)", path, re.I):
        yield "doi", doi[1].casefold().rstrip("/")
    title = " ".join((source.source_title or "").casefold().split())
    if len(title) >= 32:
        yield "title", title
    normalized = " ".join(quote.split())
    if len(normalized) >= 60:
        yield "excerpt", normalized
    yield "body", source.content


def prepare_synthesis(payload, evidence, secondary, analysis):
    """Filter whole hypotheses and retain only current, directly citable sources."""
    groups, by_key = {}, {}
    for note in payload["notes"]:
        n = note["citation"]
        source = evidence[n - 1]
        meta = source.acquisition or {}
        if (n in secondary or note.get("date_hint", {}).get("scope") == "after"
                or meta.get("coverage_kind") == "metadata_only"
                or meta.get("coverage") in {"discovery_only", "snippet_only", "metadata_only", "page_text"}):
            continue
        group = groups.setdefault(n, {n})
        for key in _identifiers(source, note["quote"]):
            other = by_key.get(key)
            if other is not None and groups[other] is not group:
                group.update(groups[other])
                for number in group:
                    groups[number] = group
            by_key[key] = n
    works = {n: min(group) for n, group in groups.items()}
    mirrors = [sorted(group) for n, group in groups.items() if len(group) > 1 and works[n] == n]
    if mirrors:
        payload["same_work"] = mirrors
    leads, seen = [], set()
    pattern = re.compile(r"\[(?:citation:)?(\d{1,9})\]")
    for line in analysis.splitlines():
        if len(line) > 720:
            continue
        numbers = list(dict.fromkeys(int(n) for n in pattern.findall(line)))
        if not 2 <= len(numbers) <= 4 or not all(n in works for n in numbers):
            continue
        key = frozenset(works[n] for n in numbers)
        hypothesis = pattern.sub("", line).strip()
        if (len(key) != len(numbers) or key in seen or not hypothesis
                or re.search(r"\[\s*(?:citation|\d)", hypothesis, re.I)):
            continue
        seen.add(key)
        leads.append({"hypothesis": hypothesis, "citations": numbers})
    adverse = {r["citation"] for r in payload["notes"] if r["role"] in {"counter", "limit"}}
    if leads:
        leads.sort(key=lambda lead: not adverse.intersection(lead["citations"]))
        payload["comparison_leads"] = leads[:12]
    return works


def comparison_targets(article, payload, works):
    """Keep the premises of each comparison together, even across sections."""
    local, targets = {}, {}
    adverse = {r["citation"] for r in payload["notes"] if r["role"] in {"counter", "limit"}}
    supporting = {r["citation"] for r in payload["notes"] if r["role"] == "support"}
    for i, section in enumerate(article.sections, 1):
        table = [n for row in section.comparisons for n in row.citations if n in works]
        ids = list(dict.fromkeys([*table, *(n for p in section.paragraphs for n in p.citations if n in works)]))
        local[i] = ids
        contrary = [n for n in ids if n in adverse]
        support = [n for n in ids if n in supporting]
        if any(works[a] != works[b] for a in contrary for b in support):
            targets[i] = {"support": support, "challenge": contrary}
        elif len({works[n] for n in table}) > 1:
            targets[i] = {"table": list(dict.fromkeys(table))}

    # Prefer a section already making the link. An unrelated table elsewhere
    # must not suppress an otherwise answerable question.
    for lead in payload.get("comparison_leads", []):
        pair = lead["citations"]
        def priority(index):
            proposal = article.sections[index - 1].synthesis
            posted = proposal.get("citations") if isinstance(proposal, dict) else None
            matching = isinstance(posted, list) and all(n in posted for n in pair)
            return matching, len(set(pair).intersection(local[index])), index not in targets

        relevant = [i for i, ids in local.items() if set(ids).intersection(pair)]
        if relevant:
            selected = max(relevant, key=priority)
            targets.setdefault(selected, {}).setdefault("linked", []).append(pair)

    # Repeating a comparison in methods, findings and recommendations does
    # not require paying to generate the same inference again.
    questions = {}
    for i, target in targets.items():
        key = frozenset(works[n] for n in candidate_ids(target))
        if key not in questions or article.sections[i - 1].synthesis:
            questions[key] = i
    return local, {i: targets[i] for i in questions.values()}


def candidate_ids(target):
    """Offer a full linked group or both sides before spending room on alternatives."""
    pairs = target.get("linked", [])
    support, challenge = target.get("support", []), target.get("challenge", [])
    return list(dict.fromkeys([*(n for pair in pairs for n in pair), *challenge[:1], *support[:1],
                               *target.get("table", []), *challenge, *support]))


def covers_comparison(ids, target):
    cited = set(ids)
    return (any(set(pair) <= cited for pair in target.get("linked", []))
            or len(cited.intersection(target.get("table", []))) >= 2
            or bool(cited.intersection(target.get("support", [])) and cited.intersection(target.get("challenge", []))))
