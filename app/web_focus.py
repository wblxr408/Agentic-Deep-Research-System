"""Short, deterministic public search queries derived from the question and its plan."""
from collections import Counter
from functools import lru_cache
import re

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9-]{1,34}")
_STOP = set(("and the for in on with or to from of an as at is are by about how what when between "
             "current conduct paper papers conference research study official documentation github "
             "publication publications authors affiliation source sources site university industry "
             "review survey empirical study analysis technical report evidence detail detailed "
             "case benchmark evaluation related comparative comparison compare limitations baseline "
             "examples recent new results data microsoft google meta nvidia alibaba tencent").split())


def _words(text):
    return [w for w in _WORD.findall(text) if w.lower() not in _STOP]


@lru_cache(maxsize=32)
def _anchors(question):
    # Preserve spelling for exact-name searches. A broad report can mention many
    # companies as secondary targets, so an isolated company match is insufficient.
    words = list(dict.fromkeys(_words(question)))
    acronyms = [w for w in words if w.isupper() and len(w) >= 3]
    names = [w for w in words if not w.isupper() and w[0].isupper() and len(w) > 3]
    return acronyms, names


# Language bridges for common technical concepts. Also use the plan's own
# English phrases, so expansion is not confined to the lexical hints below.
_CONCEPTS = {
    "拥塞": "congestion control", "缓冲": "buffer", "遥测": "telemetry",
    "数据中心": "datacenter", "交换机": "switch", "混部": "mixed traffic",
    "网络": "network", "传输": "transport", "流量": "traffic", "存储": "storage",
    "延迟": "latency", "吞吐": "throughput", "计算": "computing", "分布式": "distributed",
    "数据库": "database", "内存": "memory", "并发": "concurrency", "推理": "inference",
    "通信": "communication", "编译": "compiler", "训练": "training", "路由": "routing",
}


def dated_query(query, question):
    span = re.search(r"\b((?:19|20)\d\d)\s*年?\s*(?:至|到|to|[-–—])\s*((?:19|20)\d\d)", question)
    if span and span[1] <= span[2] and not re.search(r"\d{4}-\d{4}$", query):
        return f"{query} {span[1]}-{span[2]}"
    return query


def focused_queries(question, seeds, limit, *, wave=1, pages=()):
    """Pair entities with independent aspects instead of expanding long prose."""
    acronyms, names = _anchors(question)
    if not acronyms and not names:
        return []
    if not re.search(r"[\u4e00-\u9fff]", question) and len(question) < 100:
        return []
    items = []
    used = set()

    def add(words, facet):
        q = " ".join(dict.fromkeys(words)).strip()
        if q and len(q) <= 100 and q.casefold() not in used:
            used.add(q.casefold())
            items.append({"query": q, "facet": facet})

    primary = (acronyms or names)[0]
    topics = [term for word, term in _CONCEPTS.items() if word in question]
    phrases = Counter()
    for item in seeds:
        text = item["query"]
        if len(text) > 200 or text.startswith(question[:60]):
            continue
        terms = [w.lower() for w in _words(text) if len(w) > 2 and not w[0].isupper()]
        phrases.update(" ".join(p) for p in zip(terms, terms[1:]))
    context = next((v for k, v in _CONCEPTS.items() if k in question and k in (
        "数据中心", "数据库", "存储", "训练", "计算", "编译", "路由")), "")
    if wave == 1:
        for name in names[:4]:
            add([name], "publication_lookup")
        if len(acronyms) >= 2:
            add(acronyms[:2], "academic")
        # Preserve short, recurring noun phrases from the model's plan as
        # separate public searches so smaller subtopics get their own results.
        matched = {w for v in topics for w in v.split()}
        covered = set()
        for pair, _ in sorted(phrases.items(), key=lambda x: (
            -len(set(x[0].split()) & matched), -int(x[0].split()[0] in matched), -x[1]
        )):
            tokens = set(pair.split())
            if not (tokens & matched) - covered or tokens & covered:
                continue
            add([pair], "official_docs")
            covered.update(tokens)
            if len(covered) >= 6:
                break
        for i, topic in enumerate(topics[:4]):
            add([primary, topic], "academic")
            if i == 0 and len(acronyms) > 1:
                add([acronyms[1], topic, *topics[3:4]], "academic")
        for topic in topics[1:3]:
            if len(topics) > 3:
                add([topics[3], topic], "academic")
        add([primary], "official_docs")
        for phrase, _ in phrases.most_common(8):
            add([primary, phrase], "academic")
        for item in seeds:
            if len(item["query"].split()) < 8:
                add([item["query"]], item.get("facet", "plan_seed"))
    else:
        # Vote once per origin. Do not put sentences, instructions or URLs
        # from the open web into follow-up queries.
        origins = {}
        frequency = Counter()
        generic = {"IEEE", "ACM", "USA", "USENIX", "NSDI", "SIGCOMM", "ISBN", "RFC",
                   "AND", "FOR", "API", "PDF", "HTTPS", "HTTP", "CONCLUSION", "INTRODUCTION"}
        for page in pages:
            body = getattr(page, "content", "")
            title = page.lead.title
            if not any(term in title.lower() for term in topics) and topics:
                continue
            terms = Counter(re.findall(r"\b[A-Za-z]{3,10}\b", title + " " + body))
            for w, count in terms.items():
                if (count >= 2 and sum(c.isupper() for c in w) >= 2 and
                        w not in acronyms and w.upper() not in generic and w.lower() not in _STOP):
                    if w.endswith("s") and w[:-1].isupper():
                        continue
                    origins.setdefault(w, set()).add(page.lead.domain)
                    frequency[w] += min(20, count)
        popular = sorted(origins, key=lambda w: (-(len(origins[w]) * min(6, len(w))), -frequency[w], w))
        anchors = [primary, context or primary, topics[0] if topics else primary]
        for term in [w for w in popular if len(origins[w]) >= 2][:6]:
            add([term, anchors[(wave - 2) % len(anchors)]], "academic")
        for aspect in topics:
            if len(aspect.split()) >= 2:
                add([aspect], "official_docs")
        if len(topics) >= 2:
            for aspect in topics[:3]:
                add([topics[-1] if not context else context, aspect], "academic")
        if wave == 2:
            for aspect in topics[:3]:
                add([context or primary, aspect], "academic")
            for key in _CONCEPTS:
                if key in question:
                    add([primary, key], "official_docs")
        else:
            for aspect in topics:
                add([acronyms[(wave-1) % len(acronyms)] if acronyms else primary,
                     context or primary, aspect], "academic" if wave < 4 else "official_docs")
        for term in acronyms[:2] or [primary]:
            for suffix in (("performance", "implementation"), ("design", "measurements"),
                           ("configuration", "deployment"))[(wave - 2) % 3]:
                add([term, suffix], "official_docs")
        for pair in zip(topics, topics[wave-1:]):
            add(list(pair), "academic")
    return items[:limit]


def content_matches(question, search_terms, content, *, title="", discovery=False):
    """A name or ambiguous acronym needs independent contextual support."""
    acronyms, names = _anchors(question)
    if not acronyms and not names:
        return True
    if not re.search(r"[\u4e00-\u9fff]", question) and len(question) < 100:
        return True
    words = set(re.findall(r"[a-z][a-z0-9]+", content.lower()))
    signals = {w.lower() for w in (*acronyms, *names)}
    concepts = {v.split()[0] for k, v in _CONCEPTS.items() if k in question}
    concepts.update(w.lower() for w in _words(question) if w[0].islower() and len(w) > 3)
    if not concepts:
        return bool(signals & words) or len(words & set(_words(search_terms.lower()))) >= 2
    hits = signals & words
    if len(hits) >= 2:
        return True
    present = {w for w in concepts if w in words or w + "s" in words}
    present.update(v.split()[0] for k, v in _CONCEPTS.items() if k in question and k in content)
    if "data center" in content.lower() and "datacenter" in concepts:
        present.add("datacenter")
    domains = concepts & {"datacenter", "database", "storage", "inference", "compiler", "training"}
    if domains and len(acronyms) >= 2:
        # A protocol in another discipline or network environment is not a
        # match. The leading technology and the deployment domain are anchors.
        primary = acronyms[0].lower()
        if primary in words:
            return discovery or bool(present)
        technical = concepts - domains - {"network", "traffic", "transport", "distributed",
                                         "mixed", "computing", "communication"}
        if domains & present:
            return bool(hits or len(technical & present) >= 2 or
                        (technical & present and ("network" in present or discovery)))
        if hits & {n.lower() for n in names}:
            # An unrelated benchmark may share the letters but use them as
            # an acronym. Require topical corroboration, not just common nouns.
            specific = set(_CONCEPTS.values()) - {"network", "traffic", "transport", "computing"}
            return bool(technical & present) or (
                any(name in content for name in names) and bool(words & specific) and bool(present))
        if not hits and title and len(technical & present) == 2 and not (
                "network" in present and words & {"packet", "packets", "ethernet", "queues"}
        ):
            # Generic terms in discussion comments can coincide without a
            # topical connection. Seek corroboration in the actual heading.
            heading = set(re.findall(r"[a-z][a-z0-9]+", title.lower()))
            if not (signals & heading or any(w in heading or w + "s" in heading for w in technical)
                    or any(k in title and k in question for k in _CONCEPTS)):
                return False
        return len(technical & present) >= 2
    if hits and (present or discovery):
        return True
    if discovery:
        return len(present) >= 2
    core = {v.split()[0] for k, v in _CONCEPTS.items() if k in question} - {
        "network", "traffic", "transport", "distributed", "communication", "computing"}
    return len(present) >= 3 and bool(core & present)
