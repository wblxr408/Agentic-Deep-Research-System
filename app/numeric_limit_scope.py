"""Preserve upper bounds on measured improvements in verified source passages."""
import re
from decimal import Decimal

_AMOUNT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(%|％|percent\b|倍|×|x(?![a-z0-9])|[- ]?fold\b)", re.I)
_GAIN = re.compile(
    r"提升|提高|改进|加速|增幅|增长|降幅|降低|减少|下降|缩短|节省|改善"
    r"|\b(?:improv\w*|reduc\w*|gain\w*|increas\w*|decreas\w*|speedups?|faster|higher|lower|savings?)\b",
    re.I,
)
_UPPER = re.compile(
    r"最高|最大|最多|至多|上限|峰值|可高达|高达|不超过|≤"
    r"|\b(?:up\s+to|at\s+most|as\s+(?:much|high)\s+as|max(?:imum)?|peak|no\s+more\s+than)\b", re.I,
)
_RANGE = re.compile(r"(?:介于|之间|\d\s*[倍%％×x]?\s*(?:[-~–—至到]|to\b)|\bbetween\b)", re.I)
_SPLIT = re.compile(r"[。；;|!?！？]|(?<!\b[vV][sS])\.(?=\s+[A-Z])")
_COMPARATOR = r"(?:compared\s+(?:to|with)|versus|vs\.?)"
_MEAN_BASELINE = re.compile(
    rf"\s+(?i:on\s+average,?\s+{_COMPARATOR})\s+"
    r"((?=[A-Za-z0-9-]*[A-Z])[A-Za-z][A-Za-z0-9-]{1,24})\b")
_NAME = r"[A-Za-z][A-Za-z0-9-]{1,24}"
_COMPARISON_PHRASE = re.compile(
    rf"(?:相较于?|相比于?|相对于?|较|对比|基线[为是:：]?|{_COMPARATOR}|against)\s*({_NAME})"
    rf"|[与和同]\s*({_NAME})\s*相比|以\s*({_NAME})\s*为(?:基线|基准)", re.I)
_METRICS = (
    r"精度|准确率|准确度|\baccuracy\b",
    r"时延|延迟|耗时|\b(?:latency|delay|runtime)\b",
    r"吞吐|带宽|\b(?:throughput|bandwidth|goodput)\b",
    r"成本|开销|\b(?:cost|overhead)\b",
    r"暂停|\bpauses?\b",
)


def _improvements(text, *, claim=False, prefix=""):
    # A table row is one claim. Only an explicit comparison in the immediately
    # preceding cell may qualify a result, never another cell's measurement.
    if claim and text.lstrip().startswith("|"):
        text = text.replace("|", "，")
    for index, sentence in enumerate(_SPLIT.split(text)):
        matches = list(_AMOUNT.finditer(sentence))
        for i, match in enumerate(matches):
            # Keep the modifier local to this value. Source passages may
            # include PDF line wraps and parenthesized baseline names.
            start = matches[i - 1].end() if i else 0
            end = matches[i + 1].start() if i + 1 < len(matches) else len(sentence)
            before = sentence[max(start, match.start() - 220):match.start()]
            after = sentence[match.end():min(end, match.end() + 48)]
            if prefix and index == 0 and i == 0:
                # Restore a qualifier just outside the chosen excerpt. Only
                # values within the verified span can count as observations.
                prior = _AMOUNT.split(_SPLIT.split(prefix)[-1])[-1]
                before = (prior + before)[-220:]
            # A leading "Compared with X," can sit before the metric. If a
            # number precedes it, require a separator on both sides so we do
            # not take the previous result's trailing comparison.
            parts = re.split("[,，、]", before)
            leading = (_COMPARISON_PHRASE.fullmatch(parts[-2].strip())
                       if len(parts) >= (3 if i else 2) else None)
            comparison = leading[0] if leading else ""
            if claim:
                before = parts[-1]
                tail = re.split("[,，、]", after, maxsplit=1)
                if len(tail) == 2 and i + 1 == len(matches):
                    last = re.sub(r"(?:\s*\[(?:citation:)?\d+\])+\s*$", "", tail[1]).strip(" .")
                    if _COMPARISON_PHRASE.fullmatch(last):
                        comparison += " " + last
                after = tail[0]
                if _RANGE.search(before + after):
                    continue
            context = before + " " + after
            # A short Chinese verb directly before the amount also asserts
            # a gain. Do not treat unrelated words such as 升级 as gain verbs.
            if not _GAIN.search(context) and not re.search(r"[升降]\s*$", before):
                continue
            # Exclude input conditions such as "up to 20% load".
            if re.match(r"\s*(?:load|utilization|负载|利用率)", after, re.I):
                continue
            # A modifier in a preceding clause can qualify a different
            # experimental variable, for example the size of the population.
            modifier = re.split("[,，、]", before[-64:])[-1]
            upper = bool(_UPPER.search(modifier) or re.match(
                r"\s*[（(]?\s*(?:上限|为上限|最高值|maximum\b|at most\b)", after, re.I))
            metric = {m for m in _METRICS if re.search(m, context, re.I)}
            unit = "%" if match[2].lower() in ("%", "％", "percent") else "×"
            baseline = None
            if not claim:
                if direct := _MEAN_BASELINE.match(sentence, match.end()):
                    baseline = direct[1]
                elif leading and re.match(r"\s+on\s+average\b", after, re.I):
                    baseline = next(g for g in leading.groups() if g)
            yield ((Decimal(match[1]), unit), metric, upper, match[0], baseline, comparison + " " + context)


_FCT = re.compile(r"流完成时间|流完成时延|FCTs?\b|flow completion times?", re.I)
_MEASURE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(%|％|ms\b|ms(?=[\u3400-\u9fff]))", re.I)
_CONDITIONAL_FCT = re.compile(
    r"(?:flow completion times?|FCTs?) (?:for|under|on) (bursty|incast|short|long) "
    r"(?:workloads?|traffic|flows?) by (?:up to )?(\d+(?:\.\d+)?)%", re.I)
_LOAD = {"bursty": r"突发|bursty", "incast": r"汇聚|扇入|incast", "short": r"短流|short", "long": r"长流|long"}
_FLOW_TEST = re.compile(
    r"(?P<rates>\d+(?:\.\d+)? [KMGT]bps(?:[, ]{1,3}(?:(?:and|to) )?\d+(?:\.\d+)? [KMGT]bps){1,8})"
    r"[^.!?]{0,50}?(?:FCT|flow completion time) of (?:the )?(?P<count>\d+|two|three|four|five) flows\b", re.I)
_SIM_RESULT = re.compile(
    r"(?i:\bthe simulation\b).{0,470}?(?i:\bresults (?:indicate|show) that )"
    r"(?P<method>[A-Z][A-Za-z0-9_-]{1,25}(?: [A-Z][A-Z0-9_-]{1,15})?) (?:consistently )?outperforms\b")
_FLOW_REASON = ("Preserve the measured flow count and varied link bandwidths with the FCT result. "
                "State the sampled rates separately, not an interpolated result.")


def measured_flow_edit(row, evidence, is_zh):
    """Propose an explicit setup, leaving approval to the full repair audit."""
    text = row["text"]
    ids = row.get("citation_ids") or []
    if (row.get("reason") != _FLOW_REASON or row.get("model_verdict") != "supported"
            or text.lstrip().startswith("|") or len(ids) != 1 or not 1 <= ids[0] <= len(evidence)):
        return None
    source = evidence[ids[0]-1]
    if (source.acquisition or {}).get("coverage") != "full_text":
        return None
    figures = {Decimal(n) for n, unit in _MEASURE.findall(text) if unit in ("%", "％")}
    settings = set()
    for check in row.get("source_checks", ()):
        start, end = check.get("quote_start"), check.get("quote_end")
        if (check.get("quote_valid") is not True or check.get("evidence_id") != source.evidence_id
                or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(source.content)
                or source.content[start:end] != check.get("source_quote")):
            continue
        passage = " ".join(check["source_quote"].split())
        for setup in _FLOW_TEST.finditer(passage):
            results = passage[setup.end():setup.end()+440]
            if (not figures or not _FCT.search(results)
                    or not figures <= {Decimal(n) for n, u in _MEASURE.findall(results) if u == "%"}):
                continue
            rates = tuple(re.findall(r"\d+(?:\.\d+)? [KMGT]bps", setup["rates"], re.I))
            if len(set(rates)) >= 2:
                settings.add((setup["count"].lower(), rates))
    if len(settings) != 1:
        return None
    count, rates = settings.pop()
    if is_zh:
        count = {"two": "两", "three": "三", "four": "四", "five": "五"}.get(count, count)
        return f"在{count}条流、链路带宽分别为{'、'.join(rates)}的实验中，" + text
    return f"With {count} flows and link bandwidths of {', '.join(rates)}, " + text


def _measurement_scope(text, passage):
    """Only flag a condition tied to a matching measurement in a checked passage."""
    def quantities(fragment):
        return {(Decimal(n), u.lower().replace("％", "%")) for n, u in _MEASURE.findall(fragment)}

    measured = quantities(text)
    if not measured:
        return ""
    if _FCT.search(text):
        for match in _CONDITIONAL_FCT.finditer(passage):
            load = match[1].lower()
            if (Decimal(match[2]), "%") in measured and not re.search(_LOAD[load], text, re.I):
                return f"Specify the {load} workload for the reported FCT result of {match[2]}%."
        for setup in _FLOW_TEST.finditer(passage):
            results = passage[setup.end():setup.end()+440]
            if (not _FCT.search(results)
                    or not any(u == "%" and (v, u) in measured for v, u in quantities(results))):
                continue
            count = setup["count"].lower()
            digits = {"two": "2", "three": "3", "four": "4", "five": "5"}.get(count, count)
            numeral = {"2": "二|两", "3": "三", "4": "四", "5": "五"}.get(digits, digits)
            if (not re.search(rf"(?<!\d)(?:{count}|{digits}|{numeral})\s*(?:个|条|路)?\s*(?:流|flows?\b)", text, re.I)
                    or not re.search(r"[kmgt]b(?:ps|/s)|链路带宽|link bandwidth", text, re.I)):
                return _FLOW_REASON
    if re.search(r"重路由|重新路由|rerout|流完成时间|FCT|flow completion time", text, re.I):
        for finding in _SIM_RESULT.finditer(passage):
            results = passage[finding.end():finding.end()+300]
            if not measured.intersection(quantities(results)):
                continue
            method = finding["method"]
            if (not re.search(r"仿真|模拟|\bsimulat", text, re.I)
                    or re.sub(r"[\s-]", "", method).lower() not in re.sub(r"[\s-]", "", text).lower()):
                return (f"Identify {method} and its simulation explicitly for the measured result. "
                        "Include the tested network and switches if specified. Do not generalize to the whole technique.")
    return ""


def _checked_passages(row, by_id):
    for check in row.get("source_checks", ()):
        if check.get("quote_valid") is not True:
            continue
        source = by_id[check["evidence_id"]].content
        quote = check.get("source_quote") or check.get("quote") or ""
        start, end = check.get("quote_start"), check.get("quote_end")
        if not quote or start is None or end is None or source[start:end] != quote:
            continue
        yield check["evidence_id"], quote, source[max(0, start - 220):start]


def limit_conflict(row, by_id) -> str:
    """Reopen a flat gain only if the checked evidence gives a bound exclusively."""
    return passage_conflict(row["text"], _checked_passages(row, by_id))


def passage_conflict(text, passages):
    """Use the same comparison rules for repair proposals and checked evidence."""
    gains = list(_improvements(text, claim=True))
    if not gains and not _MEASURE.search(text):
        return ""
    observations = []
    for evidence_id, quote, prefix in passages:
        if conflict := _measurement_scope(text, " ".join(quote.split())):
            return conflict
        observations.extend((evidence_id, item) for item in _improvements(quote, prefix=prefix))
    for key, metric, bounded, raw, _, context in gains:
        matches = [(eid, item) for eid, item in observations
                   if key == item[0] and (not metric or not item[1] or metric & item[1])]
        if not bounded and matches and all(item[2] for _, item in matches):
            return (f"The cited result gives only an upper bound for {raw}. Preserve 'up to' "
                    "or '最高' beside this gain. State its specific metric, baseline and experiment "
                    "separately from other workloads. Do not report a typical or fixed improvement.")
        # Only a direct, unambiguous comparison in a verified passage can
        # supply a baseline. Never borrow a label from a neighboring number.
        # A short restatement in the same paper cannot cancel the named
        # baseline. An independent paper may describe a different experiment.
        baselines = {item[4] for _, item in matches if item[4]}
        named_sources = {eid for eid, item in matches if item[4]}
        if len(baselines) == 1 and all(eid in named_sources for eid, _ in matches):
            name = baselines.pop()
            comparisons = {g for m in _COMPARISON_PHRASE.finditer(context) for g in m.groups() if g}
            if (not re.search(r"平均|\b(?:average|mean)\b", context, re.I)
                    or (comparisons and comparisons != {name})
                    or not re.search(r"(?<![A-Za-z0-9-])" + re.escape(name) + r"(?![A-Za-z0-9-])", context)):
                return (f"The cited result for {raw} is an average compared to {name}. "
                        "State the statistic, comparison, measured conditions and metric together.")
    return ""
