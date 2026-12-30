"""Connect already-read passages to answerable research questions. No model or I/O here."""
from __future__ import annotations

import re
from collections import defaultdict
from itertools import zip_longest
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
Use any premise_quote as a second excerpt of that source only. Verify who measured what
under which conditions. Keep limits, units and baselines with each value. Never repeat
the analyst's suggested numbers as absent. A mechanism in one study cannot establish
why a different deployment changed. Do not infer comprehensive coverage from examples.
"""

ZH_GUIDE = """
围绕读者要做的判断，找能区分不同解释的观测。对齐对象、条件、时间、统计量与基线，
分清相互印证、证据互补、同条件冲突和条件不同。镜像、转述和共用数据不算独立复现。
说明哪个证据更能回答问题、为什么、改变什么条件会推翻判断。机制未定时给出竞争解释和能区分它们的观测，
把假设写成假设。不能从相关推出因果，不能给口径不同的结果排名，也不能停在“不可比”或“仍需研究”。
premise_quote 是同一来源的补充原文。逐篇核对实测对象、条件、上限、单位与基线。不要复述假设中的数值或声称它们缺失。
不能用一篇研究的机制解释另一部署的决策，不能以个案断定唯一性、完整覆盖或不同方案共同产生了效果。
"""


def synthesis_instruction(is_zh):
    schema = (' {"relation":"different_conditions","text":"...", "citations":[1,2]}. '
              'relation = converge | complementary | conflict | different_conditions.')
    if is_zh:
        return ZH_GUIDE + """
有跨来源线索、正反证据或不同研究的对照表时，在对应节添加 synthesis 数组，另列于 paragraphs 之外。
每个不同子问题或独立比较写一项，同一个结论只解释一次。导语概括选择，表格承担逐项数据，
正文解释机制或反例，建议给出执行条件。不要把同一组数字、结论或警告在这些位置逐次复述。
逐项考虑 comparison_leads，按问题归入最适合的一节，标清每个判断所依赖的全部原文。
对应线索时在对象中一并返回原整数 lead_id 及该项完整引文，其他判断省略 lead_id。
comparison_leads 是待检验假设，不能作证据。优先检验反例，按 quote 重新判断，可推翻原假设。
text 写一句完整、有条件的研究判断，句内先解释差异或印证关系，再说明对选择的影响或翻转条件。
只引本节中共同支撑判断的两至四份不同原始工作，不用转述、超出时段的后续工作或同一组 same_work 中的多个编号。
不要把判断重复放进正文，不在 text 内写编号。没有相关材料时不要强行关联。数组内每项格式为""" + schema
    return GUIDE + """
For sections with linked evidence, opposing observations or tables comparing different studies, add a separate
synthesis array alongside paragraphs. Give distinct questions or comparisons their own entries.
For a matched comparison lead, include its original integer lead_id and all its citations. Otherwise omit lead_id.
Cover each comparison_leads issue once in the most relevant section. Summarize the decision in the lead,
put detailed numbers in the table, use prose for mechanisms and objections, and give conditions for action.
Avoid restating the same results or warnings in each place. Check comparison_leads as hypotheses, never as
evidence. Actively test them against counterexamples using the literal quotes. In text
write one bounded analytical sentence linking the reason for agreement or divergence to
a decision or reversal condition. Use two to four distinct primary works from this section.
Avoid secondary, after-period sources or two IDs from one same_work group. No inline
citations, duplicating this sentence in paragraphs or forcing unrelated links. Each array entry uses""" + schema


def _identifiers(source, quote):
    """Only negative signals for duplicate evidence. Distinct hosts prove nothing."""
    url = source.source_url or ""
    if page := _web_page_identity(source):
        yield "url", page
    if paper := _arxiv_document(url):
        yield "arxiv", paper[0]
    try:
        parts = urlsplit(url)
        host = parts.hostname if parts.scheme in {"https", "http"} else None
        path = unquote(parts.path)
    except ValueError:
        host, path = None, ""
    if doi := re.search(r"/(10\.\d{4,9}/[^?#\s]+)", path, re.I):
        yield "doi", doi[1].casefold().rstrip("/")
    title = " ".join((source.source_title or "").casefold().split())
    if len(title) >= 32:
        yield "title", title
    # Some journals name a PDF with a year/issue/article key and the first
    # author's surname. An abstract may have that key instead of a title.
    # Match both identifiers AND an exact, long title at the head of each
    # copy on the same host. Never search the bibliography or crawl links.
    if host and len(path) <= 512 and len(title) <= 300:
        record = r"((?:19|20)\d{2}[_-]\d{1,3}[_-]\d{1,4})"
        pdf = re.search(r"(?:/|_|-)" + record + r"[_-]([^\W\d_]{4,48})\.pdf$", path, re.I)
        page = re.fullmatch(r"/(?:[a-z]{2}/)?(?:articles?/|abstract/|papers?/)?"+record+r"/?", path, re.I)
        if pdf or page:
            lines = [" ".join(line.split()) for line in source.content[:1024].splitlines() if line.strip()]
            if pdf and len(title) >= 42:
                if lines and re.fullmatch(r"\[Page 1\]", lines[0], re.I):
                    lines.pop(0)
                printed = " ".join((source.source_title or "").split())
                if any(" ".join(lines[:k]) == printed for k in range(1, min(3, len(lines)) + 1)):
                    yield "journal_article", (host, pdf[1], printed, pdf[2].casefold())
            elif (page and len(lines) >= 2 and 42 <= len(lines[1]) <= 300
                  and re.match(re.escape(page[1]) + r"(?:\s|$)", title)
                  and not re.search(r"\b(?:contents|index|issue|references|collection|proceedings|toc)\b", title)):
                # A single article byline followed immediately by its title.
                # An issue heading or a citation further down is insufficient.
                byline = lines[0]
                if (len(byline) <= 240 and re.fullmatch(r"[^\W\d_][^\d:;()\[\]]+", byline)
                        and not re.search(r"\b(?:contents|references|bibliography)\b", byline, re.I)):
                    first = re.split(r",|\s+and\s+|\s*&\s*", byline, maxsplit=1)[0].split()
                    if 2 <= len(first) <= 7:
                        yield "journal_article", (host, page[1], lines[1], first[-1].casefold())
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
    topics, seen = defaultdict(list), set()
    topic = ""
    pattern = re.compile(r"\[(?:citation:)?(\d{1,9})\]")
    for line in analysis.splitlines():
        if line.startswith("## "):
            topic = line[3:].strip() if len(line) <= 163 and "[" not in line else ""
            continue
        if len(line) > 720:
            continue
        numbers = list(dict.fromkeys(int(n) for n in pattern.findall(line)))
        if not 2 <= len(numbers) <= 4 or not all(n in works for n in numbers):
            continue
        key = frozenset(works[n] for n in numbers)
        hypothesis = pattern.sub("", line).strip()
        label = (topic, key, " ".join(hypothesis.casefold().split()))
        if (len(key) != len(numbers) or label in seen or not hypothesis
                or re.search(r"\[\s*(?:citation|\d)", hypothesis, re.I)):
            continue
        seen.add(label)
        topics[topic].append({"lead_id": len(seen), "hypothesis": hypothesis, "citations": numbers,
                              **({"question": topic} if topic else {})})
    adverse = {r["citation"] for r in payload["notes"] if r["role"] in {"counter", "limit"}}
    if topics:
        for group in topics.values():
            group.sort(key=lambda lead: not adverse.intersection(lead["citations"]))
        # Give later questions a turn before another item from the first one.
        payload["comparison_leads"] = [lead for row in zip_longest(*topics.values()) for lead in row if lead]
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
            proposed = proposal if isinstance(proposal, list) else [proposal]
            matching = any(isinstance(row, dict) and isinstance(row.get("citations"), list)
                           and all(n in row["citations"] for n in pair) for row in proposed)
            identified = any(isinstance(row, dict) and type(row.get("lead_id")) is int
                             and row["lead_id"] == lead.get("lead_id") and isinstance(row.get("citations"), list)
                             and sorted(n for n in row["citations"] if type(n) is int) == sorted(pair) for row in proposed)
            return identified, matching, len(set(pair).intersection(local[index])), index not in targets

        relevant = [i for i, ids in local.items() if set(ids).intersection(pair)]
        if relevant:
            selected = max(relevant, key=priority)
            target = targets.setdefault(selected, {})
            target.setdefault("linked", []).append(pair)
            target.setdefault("leads", []).append(lead)

    # Repeating a comparison in methods, findings and recommendations does
    # not require paying to generate the same inference again.
    questions = {}
    for i, target in targets.items():
        key = frozenset(works[n] for n in candidate_ids(target))
        if key not in questions or (target.get("linked") and not targets[questions[key]].get("linked")):
            questions[key] = i
    chosen = set(questions.values())
    return local, {i: target for i, target in targets.items() if i in chosen or target.get("linked")}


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
