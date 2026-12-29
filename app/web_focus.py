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


@lru_cache(maxsize=1)
def _suffixes():
    # Use the packaged ICANN list offline. Private hosting subdomains share
    # the parent site's allowance, even when individual tenants differ.
    from publicsuffixlist import PublicSuffixList
    return PublicSuffixList(only_icann=True)


@lru_cache(maxsize=4096)
def source_site(host: str) -> str:
    """Group related hosts for diversity only. Keep URLs and network checks exact."""
    host = host.lower().rstrip(".")
    if not host or host[-1].isdigit() or ":" in host:
        return host
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return host
    return _suffixes().privatesuffix(host) or host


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

# Search alternate terms used in standards, papers and deployments only
# for mechanisms requested by the user. Never use these to admit a page.
_NETWORK_SEARCH_TERMS = {
    "congestion control": ("incast", "flow control", "congestion management", "lossless Ethernet"),
    "buffer": ("queue management", "switch buffer", "packet buffering", "buffer sharing"),
    "telemetry": ("network monitoring", "in-band telemetry", "traffic measurement", "network observability"),
}


# Share the names used for publisher searches with the coverage display.
# A mention in the body is only a name check, never proof of attribution.
_TEAM_ALIASES = {"腾讯": "Tencent", "阿里巴巴": "Alibaba", "微软": "Microsoft",
                 "谷歌": "Google", "英伟达": "NVIDIA"}
_TEAM_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(?:Microsoft|Google|Meta|NVIDIA|Alibaba|Tencent)(?![A-Za-z0-9_])"
    r"|阿里巴巴|腾讯|微软|谷歌|英伟达", re.I
)


def requested_teams(text):
    return list(dict.fromkeys(m.group() for m in _TEAM_PATTERN.finditer(text)))


def unmentioned_teams(question, report):
    names = {}
    for item in requested_teams(question):
        names.setdefault(_TEAM_ALIASES.get(item, item).casefold(), item)
    if len(names) < 2:
        return []
    body = re.split(r"(?im)^#{1,6}\s*(?:references|参考文献|参考资料)\s*$", report, maxsplit=1)[0]
    body = re.sub(r"https?://\S+", " ", body)
    for item in requested_teams(body):
        names.pop(_TEAM_ALIASES.get(item, item).casefold(), None)
    return list(names.values())


@lru_cache(maxsize=32)
def requested_years(question):
    span = re.search(r"(?<!\d)((?:19|20)\d\d)\s*年?\s*(?:至|到|to|[-–—])\s*((?:19|20)\d\d)(?!\d)",
                     question, re.I)
    if span and span[1] <= span[2]:
        return int(span[1]), int(span[2])
    return None


def dated_query(query, question):
    years = requested_years(question)
    if years and not re.search(r"\d{4}-\d{4}$", query):
        return f"{query} {years[0]}-{years[1]}"
    return query


def focused_queries(question, seeds, limit, *, wave=1, pages=(), large_run=False):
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
    # Keep organizations out of the topic filter, but let the question's
    # requested teams inform searches for deployments and counterexamples.
    teams = requested_teams(question)
    team_queries = list(dict.fromkeys(t for team in teams for t in (team, _TEAM_ALIASES.get(team, team))))
    def team_query(team):
        # Search an additional English alias in academic indexes without
        # querying the same publisher's directory twice.
        # Search multi-topic publisher directories once, using only the
        # user's own concepts. Keep keyword endpoints on short queries.
        if large_run and team in teams and _TEAM_ALIASES.get(team, team).lower() in {"google", "nvidia"}:
            add([team, *acronyms[:2], *[t.split()[0] for t in topics[:3]], context], "engineering_cases")
        else:
            add([primary, team], "engineering_cases" if team in teams else "academic")

    native_topics = [k for k in _CONCEPTS if k in question]
    network = any(topic in topics for topic in ("network", "switch", "datacenter"))

    def period_reports(term):
        dated = dated_query(term, question)
        if network and dated != term:
            add([dated], "network_reports")
    if wave == 1:
        for name in names[:4]:
            add([name], "publication_lookup")
        if len(acronyms) >= 2:
            add(acronyms[:2], "academic")
        # Make room for requested mechanisms before lower-priority variations
        # from the plan. Search the meeting program independently of indexes.
        if network:
            words = [*acronyms[:2], *topics[:3]]
            plain = " ".join(words)
            dated = dated_query(plain, question)
            if dated != plain:
                add([dated], "network_programs")
        add([primary], "network_standards" if network else "engineering_cases")
        period_reports(primary)
        if native_topics:
            add([primary, native_topics[0]], "official_docs")
        for team in team_queries[:2]:
            team_query(team)
        for topic in topics[:3]:
            add([primary, topic], "academic")
        if len(acronyms) > 1 and topics:
            add([acronyms[1], topics[0], *topics[3:4]], "academic")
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
        if len(topics) > 3:
            add([primary, topics[3]], "academic")
        for topic in topics[1:3]:
            if len(topics) > 3:
                add([topics[3], topic], "academic")
        add([primary, "papers"], "community_critiques")
        for phrase, _ in phrases.most_common(8):
            add([primary, phrase], "academic")
        for item in seeds:
            if len(item["query"].split()) < 8:
                add([item["query"]], item.get("facet", "plan_seed"))
    else:
        # Native names reach local cases. English aliases reach the proceedings
        # in the same sweep, even if the reading target is met before wave 3.
        for team in team_queries[2:] if wave == 2 else ():
            team_query(team)
        if context == "datacenter":
            # Indexers do not consistently stem the compound or recognize
            # abbreviations. Keep room for each aspect before term expansion.
            if large_run and "network" in topics:
                # Some indexes require exact phrases. Alternate the spelling
                # of the field itself before adding a more restrictive aspect.
                if wave in (2, 3):
                    add(["data center" if wave == 2 else context, "networks"], "academic")
                if 3 <= wave < 3 + len(acronyms[:2]):
                    add([acronyms[wave - 3], "networks"], "academic")
            focus = [topic for topic in topics if topic not in {context, "network", "mixed traffic"}]
            if focus:
                if wave == 2 and network:
                    for topic in focus[1:3]:
                        add(["data center network", topic], "academic")
                aspect = focus[(wave - 2) % len(focus)]
                add(["data center", aspect], "academic")
                if len(acronyms) > 1:
                    add(["data center", acronyms[1], aspect], "academic")
                if network:
                    add(["data center network", aspect], "academic")
            for anchor in acronyms[:2]:
                add(["data center", anchor], "academic")
        # Vote once per origin. Do not put sentences, instructions or URLs
        # from the open web into follow-up queries.
        origins = {}
        frequency = Counter()
        generic = {"IEEE", "ACM", "USA", "USENIX", "NSDI", "SIGCOMM", "ISBN", "RFC",
                   "AND", "FOR", "API", "PDF", "HTTPS", "HTTP", "CONCLUSION", "INTRODUCTION",
                   "NIC", "CPU", "GPU", "RAM", "HPC", "LAN", "WAN", "DDR", "LLM", "PCI", "PCIe",
                   "USB", "SSD", "MHz", "GHz", "MAC", "Linux"}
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
                    origins.setdefault(w, set()).add(source_site(page.lead.domain))
                    frequency[w] += min(20, count)
        popular = sorted(origins, key=lambda w: (-(len(origins[w]) * min(6, len(w))), -frequency[w], w))
        anchors = [primary, context or primary, topics[0] if topics else primary]
        supported = [w for w in popular if len(origins[w]) >= 2]
        if large_run and wave >= 3:
            # Later waves used to run out of indexed searches, falling back
            # to long documentation queries. Rotate one term per aspect
            # across standards, dated reporting and open repositories.
            groups = [terms for key, terms in _NETWORK_SEARCH_TERMS.items() if network and key in topics]
            variants = [term for row in zip(*groups) for term in row]
            if network and topics:
                # Short deployment queries reach engineering documentation
                # missed by dated academic searches. Do not wait for replan.
                aspect = topics[(wave - 3) % len(topics)]
                for anchor in acronyms[:2]:
                    add([anchor, aspect, "configuration"], "official_docs")
                if variants:
                    add([primary, variants[(wave - 3) % len(variants)]], "community_critiques")
            if variants:
                offset = (wave - 3) % len(variants)
                variants = variants[offset:] + variants[:offset]
                add([variants[0]], "network_standards")
                period_reports(variants[0])
            if context:
                for topic in topics[:3]:
                    if topic != context:
                        add([context, topic], "academic")
            # Keep high-yield short searches in the mix even after other
            # sources corroborate more terms. Revisit the most popular
            # terms on a rotation in case their relative rank has changed.
            offset = 2 * (wave - 3)
            for word in supported[offset:offset + 2]:
                add([word], "network_standards" if network else "engineering_cases")
                if word in supported[:4]:
                    period_reports(word)
            if native_topics:
                add([primary, native_topics[(wave - 2) % len(native_topics)]], "official_docs")
            if context:
                for word in supported[offset:offset + 2]:
                    add([word, context], "academic")
            # Short pairs reach indexes that require all query terms. Let
            # the caller skip previously sent combinations across waves.
            subjects = [context, primary, *acronyms[1:2]]
            if context == "datacenter":
                subjects.insert(2, "data center")
            for topic in variants + topics:
                for subject in subjects:
                    if subject and subject != topic:
                        add([subject, topic], "academic")
        # A term on its own often retrieves different implementation notes
        # from the pair used for publication searches.
        # Ranking can change when new sites join. Recompute the shortlist
        # from the beginning and let the caller remove already-issued terms.
        # A fixed slice skips terms that move up between waves.
        for term in supported[:3 * (wave - 1)]:
            add([term], "network_standards" if network else "engineering_cases")
            if term in supported[:4]:
                period_reports(term)
        for term in supported[:5]:
            add([term, anchors[(wave - 2) % len(anchors)]], "academic")
        if wave == 2:
            add([primary, "papers"], "community_critiques")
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
        if large_run and wave >= 3:
            # Exhaust the existing short queries first. When replanning,
            # the caller reserves space for already-dispatched terms in
            # limit. Fill that space with corroborated terms tied to the
            # original question before falling back to long templates.
            for term in supported:
                if len(items) >= limit:
                    break
                add([term, context or primary], "academic")
                add([term, primary], "academic")
    return items[:limit]


# A protocol or component mentioned in passing is not a discussion of
# network behaviour. Match the mechanisms requested, including standard
# terms that often appear without a spelled-out protocol name.
_NETWORK_TOPICS = {
    "拥塞": re.compile(
        r"\b(?:congest(?:ion|ed)|ecn|pfc|qcn|dcqcn|dctcp|incast|flow control|"
        r"packet loss|queueing|queuing|head.of.line blocking|backpressure|"
        r"lossless (?:ethernet|networks?|fabrics?|transport|rdma|switching))\b|拥塞|无损网络|流控|丢包"),
    "缓冲": re.compile(r"\b(?:buffers?|buffering|queues?|bufferbloat|queueing|queuing|qos)\b|缓冲|队列"),
    "遥测": re.compile(r"\b(?:telemetry|network monitoring|network observability|traffic analysis)\b|遥测|网络监测"),
}
_FABRIC = re.compile(r"\b(?:switch(?:es)?|routers?|fabric|leaf.spine|ingress|egress|packet drops?)\b|交换机|路由器|丢包")
_DC = re.compile(r"\b(?:data ?cent(?:er|re)s?|leaf.spine|datacentre|dctcp|dcqcn|roce(?:v?2)?)\b|数据中心")

_NETWORK_DETAIL = re.compile(
    r"\b(?:rdma|roce(?:v?2)?|tcp|infiniband|dcqcn|dctcp|incast|rnic|"
    r"explicit congestion notification|(?:ecn|packet) mark(?:s|ing|ed)?|"
    r"congestion (?:control|management|avoidance|notification)|network telemetry|"
    r"priority (?:based )?flow control|(?:ingress|egress|switch|packet|output|port) (?:buffers?|queues?)|"
    r"(?:packet|queue|buffer) (?:delays?|scheduling|depth|occupancy|management|sharing)|"
    r"flow completion|queueing delay|lossless (?:ethernet|networks?|fabrics?|transport))\b|"
    r"拥塞控制|拥塞管理|网络遥测|交换机缓冲|队列长度|队列管理|缓冲共享|无损网络"
)


def _network_match(question, text, acronyms):
    if "数据中心" not in question or not ("网络" in question or "交换机" in question):
        return None
    topics = [k for k in _NETWORK_TOPICS if k in question]
    if len(topics) < 2:
        return None
    body = text.casefold().replace("-", " ")
    # A switch API's buffer parameter is not evidence of queue management.
    switch_buffer = ("缓冲" in topics and _NETWORK_TOPICS["缓冲"].search(body)
                     and _FABRIC.search(body) and re.search(
                         r"\b(?:packets?|traffic|flows?|ethernet|switch (?:buffers?|queues?)|"
                         r"(?:ingress|egress|output|port) queues?)\b|流量|报文|分组|排队|交换机缓冲", body))
    mechanism = switch_buffer or any(_NETWORK_TOPICS[k].search(body) for k in topics if k != "缓冲")
    if not mechanism:
        return False
    # Unrelated sections of a long article can mention the protocol and
    # temperature telemetry, storage buffers, etc. Look for corroboration
    # in a local window, including Chinese text without word boundaries.
    if not any(_NETWORK_DETAIL.search(body, max(0, hit.start() - 300), hit.end() + 300)
               for key in topics for hit in _NETWORK_TOPICS[key].finditer(body)):
        return False
    if _DC.search(body):
        # A ubiquitous protocol and an unrelated location elsewhere on
        # the page do not establish a datacenter workload. Look for either
        # a specific mechanism or a datacenter reference near the observation.
        if (not any(m[0] != "tcp" for m in _NETWORK_DETAIL.finditer(body))
                and not any(_DC.search(body, max(0, hit.start() - 400), hit.end() + 400)
                            for key in topics for hit in _NETWORK_TOPICS[key].finditer(body))):
            return False
        return bool(_FABRIC.search(body) or re.search(
            r"\b(?:rdma|roce(?:v?2)?|infiniband|dcqcn|dctcp|tcp|ethernet|incast|packets?|"
            r"traffic|networking|routing|bandwidth|network telemetry|flow control)\b|网络|以太网|流量|报文", body))
    # The question may explicitly cover the transport itself. Exclude
    # coincidental mentions of a ubiquitous protocol in a different domain.
    return any(re.search(r"\b" + re.escape(word.lower()) + r"\b", body)
               for word in acronyms if word not in {"TCP", "UDP", "IP", "HTTP", "API", "AI"})


def content_matches(question, search_terms, content, *, title="", discovery=False):
    """A name or ambiguous acronym needs independent contextual support."""
    acronyms, names = _anchors(question)
    if not acronyms and not names:
        return True
    short_english = len(question) < 100 and not re.search(r"[\u4e00-\u9fff]", question)
    concepts = {v.split()[0] for k, v in _CONCEPTS.items() if k in question}
    concepts.update(w.lower() for w in _words(question)
                    if len(w) > 3 and (w[0].islower() or (short_english and not w.isupper())))
    if short_english and (not acronyms or len(concepts) < 2):
        return True
    if not discovery:
        network = _network_match(question, content, acronyms)
        if network is not None:
            return network
    words = set(re.findall(r"[a-z][a-z0-9]+", content.lower()))
    signals = {w.lower() for w in (*acronyms, *names)}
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
