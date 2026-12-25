"""Recognize explicit report requests without treating research subjects as orders."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from unicodedata import normalize


_QUOTED = re.compile(
    r'https?://[^\s,。;]+|“[^”]*”|「[^」]*」|《[^》]*》|"[^"]*"|‘[^’]*’|'
    r"(?<!\w)'[^'\n]+'|\x60[^\x60]*\x60",
    re.I,
)
# Match the compound first. A separate "TeX and PDF" asks for two files.
_TOKEN = re.compile(
    r'(?:'
    r'(?<![a-z0-9_])(?P<tex_pdf>(?:la)?tex\s*(?:编译(?:好|生成|后|出)?的?|生成的?|→|->|_|\s+compiled)\s*pdf)(?![a-z0-9_])'
    r'|(?<![a-z0-9_])(?P<tex>(?:la)?tex(?:\s*(?:源码|源文件|源代码|source))?)(?![a-z0-9_])'
    r'|(?<![a-z0-9_])(?P<markdown>md|markdown)(?![a-z0-9_])'
    r'|(?<![a-z0-9_])(?P<html>html)(?![a-z0-9_])'
    r'|(?<![a-z0-9_])(?P<pdf>pdf)(?![a-z0-9_])'
    r'|(?<![a-z0-9_])(?P<json>json)(?![a-z0-9_])'
    r'|(?P<pptx>(?<![a-z0-9_])(?:pptx?|powerpoint)(?![a-z0-9_])|幻灯片|演示文稿)'
    r'|(?P<long>长(?:篇|文)?(?:研究|调研|分析)?报告|详尽(?:版|报告)|深度长文|完整版(?:报告)?'
    r'|(?<![a-z0-9_])(?:long(?:[- ]form)?|detailed|comprehensive|in[- ]depth|full[- ]length)\s+report(?![a-z0-9_]))'
    r'|(?P<medium>(?:标准|中篇)(?:研究|调研|分析)?(?:报告|版)|(?<![a-z0-9_])standard\s+report(?![a-z0-9_]))'
    r'|(?P<short>(?:短篇?|简短|精简|简化|简要|极简|简明)(?:研究|调研|分析)?(?:报告|版|总结|摘要|说明|概览)'
    r'|简报|一页纸(?:总结|报告)?|不要太长|别(?:写)?太长'
    r'|(?<![a-z0-9_])(?:short|brief|concise|quick|executive)\s+(?:report|summary|overview|brief)(?![a-z0-9_]))'
    r')',
    re.I,
)
# Standalone implicit short cues that carry their own directive meaning (e.g. "不要太长", "给个精简版就行")
_SELF_DIRECTIVE_SHORT = re.compile(
    r'^(?:不要太长|别(?:写)?太长|精简版|简要版|极简版|简明版|一页纸(?:总结|报告)?|(?:brief|concise|quick|executive)\s+(?:summary|overview|brief))$',
    re.I,
)
_COMMAND = re.compile(
    r"(?:(?P<negate>不需要|无需|不要|不想要|不用|不必|别|不|取消|排除|\bno|\bwithout|\bdo not|\bdon['’]t)\s*)?"
    r'(?P<verb>改为|改成|改用|只要|只需|给我|给个|给一份|给|交付|提供|输出|生成|导出|保存|以|用|写|撰写|做|转|'
    r'格式|篇幅|需要|想要|制作|\boutput|\bexport|\bdeliver|\bgive(?:\s+me)?|\bwrite|\bsave|\bgenerate|\breturn|\bformat|\brender|\bproduce|\bcreate|\bmake)?'
    r'(?:\s*(?:为|成|是|用|[:：]|as\b|to\b|in\b))?'
    r'(?:\s*(?:一份|一篇|普通|一套|个|a\b|an\b))?'
    r'(?:\s*(?:(?:关于|针对)[^,。.!?;\n]{1,16}?的|(?:精简|简要|简短|标准|完整|详尽|中文|英文)(?:版)?\s*){0,2})?'
    r'\s*(?:as\b|in\b|to\b)?\s*\.?$',
    re.I,
)
_PREPOSITION_ONLY = re.compile(r'(?:^|\s)(?P<prep>in|as)\s*$', re.I)
_SUBJECT = re.compile(
    r'如何|怎样|怎么|支持|能否|是否|可以|可否|哪些|例如|比如|示例|举例|原理|机制|'
    r'\b(?:how|(?:can|could)(?! you\b)|supports?|example)\b',
    re.I,
)
_TOPIC = re.compile(r'研究|比较|分析|调研|对比|\b(?:compare|analy[sz]e)\b', re.I)
_NEW_ACTION = re.compile(r'(?:并且?|再|同时|然后|请|之后|最后|给(?:我|个)?|输出|生成|导出|写|以|用|\band|\bthen|\boutput|\bexport|\bin|\bas)\s*$', re.I)
_POSTFIX = re.compile(r'\s*(?:格式)?\s*(?:输出|交付|保存|导出|生成|提供)(?:报告)?')
_ENDING = re.compile(
    r'\s*(?:格式|文件|版本|报告|文档|就行|即可|就好|就行)?\s*(?:即可|就好|就行)?\s*(?:$|[,、。.!?;/&+]|'
    r'和|与|以及|及|并|或|还是|再|同时|另|的?(?=长|短|标准|中篇|精简|简短|简报|pdf|md|markdown|html|json|pptx|tex)|\b(?:and|or|in|as)\b)',
    re.I,
)
_CONNECTOR = re.compile(
    r'(?:格式的?|文件|版本|版|报告)?[\s,、/&+]*(?:和|与|及|以及|并|and|或(?:者)?|还是|or|in|as)?\s*(?:普通|一份|一篇)?\s*\.?',
    re.I,
)
_ALTERNATIVE = re.compile(r'或|还是|\bor\b', re.I)
_CORRECTION = {'改为', '改成', '改用', '只要', '只需'}
_FORMAT_GROUPS = {'tex_pdf', 'tex', 'markdown', 'html', 'pdf', 'json', 'pptx'}


@dataclass
class Choices:
    selected: list[str] = field(default_factory=list)
    excluded: set[str] = field(default_factory=set)
    ambiguous: bool = False

    def add(self, value: str, *, negate: bool, replace: bool, alternative: bool):
        if replace:
            self.selected.clear()
            self.ambiguous = False
        if negate:
            self.excluded.add(value)
            if value in self.selected:
                self.selected.remove(value)
                if len(self.selected) < 2:
                    self.ambiguous = False
        else:
            self.excluded.discard(value)
            if value not in self.selected:
                self.ambiguous |= alternative and bool(self.selected)
                self.selected.append(value)


def _group_has_trailing_postfix(text: str, tokens: list[re.Match], idx: int) -> bool:
    """Look ahead across coordinated format tokens (e.g. '用Markdown和PDF格式输出') for a shared postfix."""
    cur_end = tokens[idx].end()
    if _POSTFIX.match(text, cur_end):
        return True
    for nxt in tokens[idx + 1:]:
        if nxt.lastgroup not in _FORMAT_GROUPS:
            break
        between = text[cur_end:nxt.start()].strip()
        if not _CONNECTOR.fullmatch(between):
            break
        cur_end = nxt.end()
        if _POSTFIX.match(text, cur_end):
            return True
    return False


def requested_delivery(query: str, constraints: str = '') -> tuple[Choices, Choices]:
    """Only act on a direct instruction or an attached list in owner-written text."""
    formats, lengths = Choices(), Choices()
    for raw in (query or '', constraints or ''):
        text = _QUOTED.sub('■', normalize('NFKC', raw))
        text = re.sub(r'[^\S\n]+', ' ', text)
        tokens = list(_TOKEN.finditer(text))
        previous, end, negative = None, 0, False
        for idx, token in enumerate(tokens):
            value = token.lastgroup
            is_length = value in {'long', 'short', 'medium'}
            choices = lengths if is_length else formats
            gap = text[end:token.start()].removesuffix('.').strip()
            join = previous is not None and bool(_CONNECTOR.fullmatch(gap))
            if previous is not choices and (negative or _ALTERNATIVE.search(gap)):
                join = False
            postfix = _POSTFIX.match(text, token.end())
            if not _ENDING.match(text, postfix.end() if postfix else token.end()):
                continue
            replace = False
            token_text = token[0].strip()

            # Self-directive short tokens like "不要太长" / "精简版" / "brief summary"
            if value == 'short' and _SELF_DIRECTIVE_SHORT.fullmatch(token_text):
                clause = re.split(r'[,。.!?;\n]', gap)[-1].strip()
                if not _SUBJECT.search(clause):
                    choices.add('short', negate=False, replace=False, alternative=False)
                    previous, end, negative = choices, token.end(), False
                    continue

            if not join:
                clause = re.split(r'[,。.!?;\n]', gap)[-1].strip()
                command = _COMMAND.search(clause)
                prep_only = _PREPOSITION_ONLY.search(clause)
                if not command and not prep_only:
                    continue
                verb = command['verb'] if command else None
                neg_raw = command['negate'] if command else None
                subject = clause[:command.start()] if command else clause[:prep_only.start()]
                if _SUBJECT.search(subject):
                    continue
                if _TOPIC.search(subject) and not _NEW_ACTION.search(subject) and not verb and not neg_raw:
                    continue
                if verb in ('以', '用') and not postfix and not _group_has_trailing_postfix(text, tokens, idx):
                    continue
                negative = bool(neg_raw)
                # English "brief summary in PDF" -> allow "in/as PDF" when preceded by length/summary or verb in same clause
                has_prep_delivery = bool(
                    not is_length and prep_only and (
                        previous is lengths or re.search(r'(?:summary|report|overview|brief|output|format|export|deliver)\b', clause, re.I)
                    )
                )
                if not (verb or negative or has_prep_delivery or (is_length and not clause)):
                    continue
                replace = (verb or '').lower() in _CORRECTION
            choices.add(
                value,
                negate=negative,
                replace=replace,
                alternative=join and bool(_ALTERNATIVE.search(gap)),
            )
            previous, end = choices, token.end()
    lengths.ambiguous = len(lengths.selected) > 1
    return formats, lengths
