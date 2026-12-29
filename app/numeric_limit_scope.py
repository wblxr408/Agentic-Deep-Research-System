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
_SPLIT = re.compile(r"[。；;|!?！？]|\.(?=\s+[A-Z])")
_MEAN_BASELINE = re.compile(
    r"\s+(?i:on\s+average\s+(?:compared\s+(?:to|with)|versus|vs\.?))\s+"
    r"([A-Z][A-Z0-9-]{1,24})\b")
_METRICS = (
    r"精度|准确率|准确度|\baccuracy\b",
    r"时延|延迟|耗时|\b(?:latency|delay|runtime)\b",
    r"吞吐|带宽|\b(?:throughput|bandwidth|goodput)\b",
    r"成本|开销|\b(?:cost|overhead)\b",
    r"暂停|\bpauses?\b",
)


def _improvements(text, *, claim=False, prefix=""):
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
            if claim:
                before = re.split("[,，、]", before)[-1]
                after = re.split("[,，、]", after)[0]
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
            baseline = None if claim else _MEAN_BASELINE.match(sentence, match.end())
            yield ((Decimal(match[1]), unit), metric, upper, match[0],
                   baseline[1] if baseline else None, context)


def limit_conflict(row, by_id) -> str:
    """Reopen a flat gain only if the checked evidence gives a bound exclusively."""
    gains = list(_improvements(row["text"], claim=True))
    if not gains:
        return ""
    observations = []
    for check in row.get("source_checks", ()):
        if check.get("quote_valid") is not True:
            continue
        source = by_id[check["evidence_id"]].content
        quote = check.get("source_quote") or check.get("quote") or ""
        start, end = check.get("quote_start"), check.get("quote_end")
        if not quote or start is None or end is None or source[start:end] != quote:
            continue
        observations.extend(_improvements(quote, prefix=source[max(0, start - 220):start]))
    for key, metric, bounded, raw, _, context in gains:
        matches = [item for item in observations
                   if key == item[0] and (not metric or not item[1] or metric & item[1])]
        if not bounded and matches and all(item[2] for item in matches):
            return (f"The cited result gives only an upper bound for {raw}. Preserve 'up to' "
                    "or '最高' beside this gain. State its specific metric, baseline and experiment "
                    "separately from other workloads. Do not report a typical or fixed improvement.")
        # Only a direct, unambiguous comparison in a verified passage can
        # supply a baseline. Never borrow a label from a neighboring number.
        baselines = {item[4] for item in matches}
        if len(baselines) == 1 and None not in baselines:
            name = baselines.pop()
            if (not re.search(r"平均|\b(?:average|mean)\b", context, re.I)
                    or not re.search(r"(?<![A-Za-z0-9-])" + re.escape(name) + r"(?![A-Za-z0-9-])", context)):
                return (f"The cited result for {raw} is an average compared to {name}. "
                        "State the statistic, comparison, measured conditions and metric together.")
    return ""
