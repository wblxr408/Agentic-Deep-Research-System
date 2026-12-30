"""Local cross-checks for factual scope. A signal can require revision, never prove a claim."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

_MISSING = r"(?:未(?:出现|标注|说明|提供|标明|注明|给出|提及|报告|列出|披露)|没有(?:给出|提及|标注|出现|报告))"
_NO_LOAD = re.compile(_MISSING + r"(?:其|实验的?|具体|测试的?|相应|对应|任何|工作){0,3}负载|"
                      r"\b(?:no|missing|unspecified)\s+(?:work)?load\b", re.I)
_NO_DATE = re.compile(_MISSING + r"(?:任何|发表|出版|发布)?日期|"
                      r"\b(?:document|source|paper) (?:is undated|has no date)\b", re.I)
_PUBLICATION = re.compile(r"(?:published(?: online)?|publication date|发表[于日]?|出版[于日]?)"
                          r"[^。.!?\n]{0,26}(?:19|20)\d\d", re.I)
_DATE = re.compile(r"(?:©|copyright|published|publication date|published online)\D{0,20}(?:19|20)\d\d"
                   r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d[\d ,–—\-]{0,12}(?:19|20)\d\d", re.I)
_LOAD = re.compile(r"\d+(?:\.\d+)?\s*%\s*(?:offered |network )?load\b|"
                   r"(?:traffic|work)?load\s*(?:of|=|:|at)\s*\d+(?:\.\d+)?\s*%|"
                   r"\d+(?:\.\d+)?\s*%\s*负载|(?:workload|trace)\s+(?:called |named )?[A-Z]\w{2,}"
                   r"|\b[A-Z][a-z]+[A-Z][A-Za-z]+\s*,\s*[\w-]+ (?:achieves|reduces|improves) "
                   r"(?:large|short|small|long)[- ]flow")
_QTY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(%|[μu]s|ms|gbps|mbps|倍|×)", re.I)
_BOUND = re.compile(r"(?:up to|at most|as much as|maximum of|最多|至多|最高|上限|高达|不超过)\s*", re.I)
_SIM = re.compile(r"仿真|模拟|模拟器|\bsimulat(?:e[ds]?|ions?|or|ing)\b", re.I)
_REAL = re.compile(r"实机|真实测试床|物理测试床|真实集群|\btestbed\b|physical cluster", re.I)
_NEG_QTY = re.compile(r"未出现|没有出现|未在.{0,16}出现|未列出|没有对应数值|无对应数值|未给出.{0,16}(?:阈值|数值)|"
                      r"not (?:found|reported|present) in the (?:passage|excerpt)", re.I)


def _clean(text):
    return " ".join(unicodedata.normalize("NFKC", text).replace(r"\%", "%").split())


def _values(text):
    return {(m[1], m[2].lower().replace("μ", "u")) for m in _QTY.finditer(text)}


_LITERAL_QTY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*\\?(%|％|[μµu]s|ms|gbps|mbps|倍|×)(?![a-z])", re.I)
_REFERENCES = re.compile(r"(?im)^[ \t]*(?:\d+\.? +)?(?:references|bibliography|参考文献)\s*$")


def attach_premise_quotes(payload, evidence, spans, limit, *, analysis="", works=()):
    """Look up figures mentioned by the analyst without treating them as facts.

    An optional original passage, never a synthetic summary, is recorded with
    its source offsets. Do one scan per pertinent body, even for many leads.
    """
    from app.disclosure import redact_text

    wanted = defaultdict(set)
    for lead in payload.get("comparison_leads", ()):
        values = _values(_clean(lead["hypothesis"]))
        for number in lead["citations"]:
            wanted[number].update(values)
    # A single-source measurement may be one side of a later comparison.
    # Keep only lookup keys, never the analyst's suggested attribution.
    for line in analysis.splitlines():
        if len(line) > 720:
            continue
        ids = {int(n) for n in re.findall(r"\[(?:citation:)?(\d{1,9})\]", line)}
        if len(ids) == 1 and (number := next(iter(ids))) in works:
            wanted[number].update(_values(_clean(line)))
    notes = {}
    for row in payload["notes"]:
        number = row["citation"]
        if wanted.get(number):
            for key, val in row.items():
                if key.endswith("quote") and isinstance(val, str):
                    wanted[number].difference_update(_values(_clean(val)))
            notes.setdefault(number, row)
    for number, row in notes.items():
        source = evidence[number - 1]
        if (not wanted[number] or row.get("source_kind")
                or (source.acquisition or {}).get("coverage") != "full_text"):
            continue
        anchors = spans.get(source.evidence_id, [])
        existing = [(a, b) for kind, a, b in anchors if kind == "long_report_quote"]
        body = source.content
        if len(existing) >= limit or not any(body[a:b] == row["quote"] for a, b in existing):
            continue
        refs = _REFERENCES.search(body)
        end = refs.start() if refs else len(body)
        best, score = None, (0, 0)
        for match in _LITERAL_QTY.finditer(body, 0, end):
            if not _values(_clean(match[0])) & wanted[number]:
                continue
            left = max(0, min(match.start() - 180, end - 360))
            right = min(end, left + 360)
            part = body[left:right]
            rank = (len(_values(_clean(part)) & wanted[number]), int(bool(_BOUND.search(part))))
            if rank > score and redact_text(part) == part:
                best, score = (left, right), rank
                if rank == (len(wanted[number]), 1):
                    break
        if best:
            left, right = best
            row["premise_quote"] = body[left:right]
            if (left, right) not in existing:
                anchors.append(("long_report_quote", left, right))


def explicit_conflict(text, passages):
    """Check exact, scoped counterexamples in current literal passages only."""
    claim = _clean(text)
    if not (_NO_LOAD.search(claim) or _NO_DATE.search(claim) or _NEG_QTY.search(claim)
            or _REAL.search(claim)):
        return None
    evidence = [_clean(p["quote"]) for p in passages]
    single = len({p["citation_id"] for p in passages}) == 1
    if single and _NO_LOAD.search(claim) and any(_LOAD.search(q) for q in evidence):
        return "The cited passage identifies a workload or load level. Bind it to its own measurement."
    date = _PUBLICATION if re.search(r"(?:发表|出版|发布)日期", claim) else _DATE
    if single and _NO_DATE.search(claim) and any(date.search(q) for q in evidence):
        return "A date marker is visible. Distinguish copyright, event and publication dates before asserting absence."
    if _NEG_QTY.search(claim):
        for clause in re.split(r"[。；;|!?！？]", claim):
            missing = _NEG_QTY.search(clause)
            if not missing:
                continue
            # Only check the part denying the number, not the measured result before it.
            start = max(clause.rfind("，", 0, missing.start()), clause.rfind(",", 0, missing.start())) + 1
            stop = re.search(r"[，,]", clause[missing.end():])
            denied = _values(clause[start:missing.end() + stop.start() if stop else None])
            if denied and (single or "假设" in clause or "引文" in clause) and any(denied & _values(q) for q in evidence):
                return "The denied quantity occurs in a cited passage. Recheck the subject and condition before claiming absence."
    if single and _REAL.search(claim) and not _SIM.search(claim):
        contexts = [part for q in evidence for part in re.split(r"(?<=[.!?])\s+|[。；]", q)]
        simulated = {v for q in contexts if _SIM.search(q) and not _REAL.search(q) for v in _values(q)}
        physical = {v for q in contexts if _REAL.search(q) for v in _values(q)}
        if (_values(claim) & simulated) - physical:
            return "The cited simulation reports this value. Do not transfer it to a testbed without a matching observation."
    return None


_NAME = re.compile(r"(?<![a-zA-Z0-9])[A-Za-z][a-zA-Z0-9-]{3,39}(?![a-zA-Z0-9])")


def unlocated_names(text, passages):
    """Only flag distinctive mixed-case or hyphenated names in disputed observations."""
    names = {m[0].rstrip("-") for m in _NAME.finditer(text)
             if re.search(r"[a-z][A-Z]|[A-Z]{2,}-[A-Z]{2,}", m[0])}
    def normalized(value):
        return re.sub(r"[-‐‑\s]+", "", value.casefold())
    if not names:
        return []
    corpus = [normalized(p["quote"]) for p in passages]
    return sorted(n for n in names if not any(normalized(n) in q for q in corpus))


def _precision_conflict(text, passages):
    if re.search(r"未(?:点明|说明|标明|给出)(?:被测|实测)?(?:算法|方案|方法)(?:名称|名)", text):
        for p in passages:
            # Require a named subject, explicit comparison and overlapping
            # reading in the same passage, not just an acronym elsewhere.
            for measurement in re.finditer(
                    r"\b[A-Z][\w-]{2,}\s+(?:achieves|obtains|attains)\b.{0,230}?"
                    r"\b(?:outperforms|exceeds|surpasses)\s+[\w-]+ by \d+(?:\.\d+)?%", _clean(p["quote"])):
                if _values(measurement[0]) & _values(text):
                    return "The passage names a measured method for this comparison. Check the subject before asserting absence."
    if re.search(r"持续(?:数|几)微秒|last(?:s|ing)? (?:a )?few microseconds", text, re.I):
        if (any(re.search(r"(?:lasting|duration of|持续)\s*(?:\[Page \d+\]\s*)?(?:under|below|<|低于|不足)\s*\d+\s*"
                          r"(?:ms\b|milliseconds?|毫秒)", p["quote"], re.I) for p in passages)
                and not any(re.search(r"\d\s*[µμu]s\b|microseconds?|微秒", p["quote"], re.I) for p in passages)):
            return "A millisecond upper bound alone cannot establish a duration of a few microseconds."
    # Compare only adjacent occupied and total capacity in the same units.
    for m in re.finditer(r"(\d{1,12}(?:\.\d+)?)\s*([KMGT]i?B)\s*[,，]\s*(?:缓冲区?|总容量)"
                         r"(?:大小)?(?:为|是)?\s*(\d{1,12}(?:\.\d+)?)\s*\2[)，,）\s]*(?:已|仍)?"
                         r"(?:逼近|接近|达到)上限", text):
        if float(m[3]) > 2 * float(m[1]):
            return "The stated measurement is below half of the stated capacity. Report the values without claiming saturation."


def revision_conflict(text, passages):
    """A candidate that repeats the same scope error need not spend another audit."""
    from app.claim_verification import _pooled_effect_conflict, mentions_source_role
    from app.numeric_limit_scope import passage_conflict

    for role in {p.get("source_kind") for p in passages} & {"industry_reporting", "community"}:
        if not mentions_source_role(text, role):
            return f"Attribute the {role} account explicitly in the proposed statement."
    if reason := _pooled_effect_conflict(
            text, [{"evidence_id": p["citation_id"], "quote": p["quote"]} for p in passages]):
        return reason
    if reason := explicit_conflict(text, passages):
        return reason
    if reason := _precision_conflict(text, passages):
        return reason
    if reason := passage_conflict(text, ((p["citation_id"], p["quote"], "") for p in passages)):
        return reason
    if not re.search(r"降|减|升|增|提[高升]|改善|reduc|increase|improv", text, re.I):
        return None
    # Scope a qualifier to the list immediately following it. Other results
    # in the paragraph cannot turn a maximum into a measured typical gain.
    measured, other = set(), set()
    unbounded = set()
    for part in re.split(r"[，,。；;|]", _clean(text)):
        if not _BOUND.search(part):
            unbounded.update(_values(part))
    if not unbounded:
        return None
    for p in passages:
        q = _clean(p["quote"])
        bounded = set()
        for match in _BOUND.finditer(q):
            series = re.match(r"\d+(?:\.\d+)?\s*%(?:\s*(?:,|and|、|与|和)\s*(?:and )?\d+(?:\.\d+)?\s*%)*",
                              q[match.end():], re.I)
            if series and not re.match(r"\s*(?:load\b|负载)", q[match.end()+series.end():], re.I):
                bounded.update(_values(series[0]))
        measured.update(bounded)
        other.update(_values(q) - bounded)
    if (measured - other) & unbounded:
        return "An upper bound appears as a fixed gain. Keep the upper bound with the same metric, baseline and conditions."
    return None
