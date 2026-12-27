"""Script-free HTML and editable Markdown editions of a reviewed publication."""
from __future__ import annotations

import base64
import re
from html import escape
from urllib.parse import urlsplit

from app.report_publication import InlineRun, Publication


_STYLE = """
*{box-sizing:border-box}
html{--obsidian:#0f0e15;--ink:#18242c;--teal:#0e7c6b;--coral:#e5484d;--muted:#5a6b75;--rule:#dce2e0;
--surface:#ffffff;--canvas:#f6f4ef;--callout:#f1f7f6;--badge:#eef4f2;
background:var(--canvas);color:var(--ink);font:16.5px/1.88 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;scroll-behavior:smooth}
body{margin:0}
header{color:#fff;background:radial-gradient(circle at 88% 18%,rgba(14,124,107,.24),transparent 42%),
radial-gradient(circle at 12% 90%,rgba(229,72,77,.18),transparent 38%),
radial-gradient(rgba(255,255,255,.07) 1px,transparent 1px),var(--obsidian);
background-size:auto,auto,22px 22px,auto;border-top:4px solid var(--coral);border-bottom:1px solid #262533}
.hero-inner{max-width:1420px;margin:auto;padding:52px 36px 42px}
header small{display:inline-block;color:#e8a1a4;letter-spacing:.18em;font-weight:700;font-size:11.5px;text-transform:uppercase}
h1,h2,h3{font-family:Georgia,"Noto Serif CJK SC","Songti SC",serif;line-height:1.34;text-wrap:balance}
h1{font-size:clamp(30px,3.6vw,48px);max-width:24em;margin:.38em 0 .55em;color:#fff;letter-spacing:-.01em}
.hero-meta{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:16px}
.chip{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;font-size:12.5px;
font-variant-numeric:tabular-nums;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.15);color:#e6f1ee}
.chip strong{color:#fff;font-weight:700}
.chip.accent{background:rgba(14,124,107,.28);border-color:rgba(125,222,199,.38);color:#d7fff3}
.chip.coral{background:rgba(229,72,77,.22);border-color:rgba(229,72,77,.42);color:#ffdadb}
main{max-width:1420px;margin:auto;padding:34px 36px 64px;display:grid;grid-template-columns:212px minmax(0,1fr) 292px;gap:34px;align-items:start}
nav.toc-spine{position:sticky;top:24px;max-height:88vh;overflow:auto;font-size:13.5px;padding-right:10px}
nav.toc-spine strong{display:block;margin-bottom:12px;font-size:11.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
nav.toc-spine a{display:flex;gap:10px;padding:8px 0 8px 12px;border-left:2px solid var(--rule);color:var(--muted);text-decoration:none;transition:border-color .15s,color .15s}
nav.toc-spine a:hover{border-left-color:var(--coral);color:var(--ink)}
nav.toc-spine span{color:var(--teal);font-weight:700;font-variant-numeric:tabular-nums;font-size:12px}
article.editorial-canvas{min-width:0;overflow-wrap:anywhere;background:var(--surface);border:1px solid var(--rule);border-radius:12px;padding:42px 48px;box-shadow:0 8px 28px rgba(15,14,21,.04)}
section{margin:0 0 46px;scroll-margin-top:26px}
section:target h2{color:var(--coral)}
section>small{display:block;font-weight:700;letter-spacing:.16em;font-size:11.5px;color:var(--coral)}
h2{margin:.2em 0 .75em;font-size:27px;color:var(--obsidian);padding-bottom:10px;border-bottom:1px solid var(--rule)}
h3{font-size:19.5px;color:#143a44;margin:1.3em 0 .55em}
p{margin:0 0 1.05em}
a{color:var(--teal);text-underline-offset:3px}a:focus-visible{outline:2px solid var(--coral)}
a.cite-pill{display:inline-block;font-size:.76em;line-height:1.25;padding:1px 5px;margin:0 1px;border-radius:4px;
background:var(--badge);color:var(--teal);font-weight:700;text-decoration:none;vertical-align:super;font-variant-numeric:tabular-nums}
a.cite-pill:hover{background:var(--coral);color:#fff}
code{font-family:"JetBrains Mono","Cascadia Code",Consolas,monospace;font-size:.86em;background:#eef4f2;padding:.12em .38em;border-radius:4px;color:#12454c}
pre{margin:22px 0;background:#151821;color:#e6eef2;border-radius:8px;padding:16px 18px;overflow:auto;font-size:13.5px}
pre code{background:transparent;padding:0;color:inherit}
blockquote{margin:20px 0;padding:14px 20px;border-left:4px solid var(--coral);background:var(--callout);color:#1d3b45;border-radius:0 8px 8px 0}
article ul,article ol.content-list{margin:0 0 1.15em;padding-left:1.45em}
article ul li,article ol.content-list li{font-size:15.8px;color:var(--ink);margin:.38em 0}
figure{margin:24px 0;background:#fcfbf9;border:1px solid var(--rule);padding:18px;overflow:auto;border-radius:10px}
img{display:block;max-width:100%;margin:auto;border-radius:4px}
figcaption{font-weight:700;margin-bottom:.65em;color:var(--obsidian);font-size:15px}
figure p{font-size:13.5px;color:var(--muted);margin:.65em 0 0}
table{border-collapse:collapse;width:100%;font-size:14.5px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:10px 13px;border-bottom:1px solid var(--rule);vertical-align:top}
tbody tr:nth-child(even){background:#f8fbfa}
th{color:var(--obsidian);background:#edf4f2;font-weight:700;border-bottom:2px solid var(--teal)}
meter{width:100%;accent-color:var(--teal)}
aside.evidence-rail{position:sticky;top:24px;max-height:88vh;overflow:auto;display:flex;flex-direction:column;gap:16px}
.rail-card{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:16px}
.rail-card h3{margin:0 0 10px;font-size:12.5px;font-family:inherit;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.rail-stat-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.rail-stat{background:var(--canvas);border-radius:7px;padding:8px 10px}
.rail-stat strong{display:block;font-size:18px;color:var(--obsidian);font-variant-numeric:tabular-nums;line-height:1.2}
.rail-stat span{font-size:11.5px;color:var(--muted)}
.source-list{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:8px}
.source-list li{font-size:12.8px;line-height:1.5;padding:9px 10px;border:1px solid var(--rule);border-radius:8px;background:#fcfbf9;transition:border-color .18s,background .18s,box-shadow .18s}
.source-list li:target{border-color:var(--coral);background:#fff3f2;box-shadow:0 0 0 3px rgba(229,72,77,.16)}
.source-num{display:inline-block;font-weight:700;color:var(--coral);margin-right:6px;font-variant-numeric:tabular-nums}
.source-dom{display:block;font-size:11px;color:var(--muted);margin-top:3px;word-break:break-all}
.top-link{display:inline-block;margin-top:8px;font-size:13.5px;font-weight:600;text-decoration:none}
@media(max-width:1160px){main{grid-template-columns:200px minmax(0,1fr)}aside.evidence-rail{grid-column:1 / -1;position:static;max-height:none}}
@media(max-width:780px){main{display:block;padding:18px}.hero-inner{padding:32px 20px}nav.toc-spine{position:static;max-height:none;margin-bottom:20px}article.editorial-canvas{padding:24px 20px}}
@media print{html{font-size:10.5pt;background:#fff}header{background:#fff;color:var(--ink);border-top:2px solid var(--obsidian);border-bottom:1px solid var(--rule)}
header h1,header small,.chip,.chip strong{color:var(--ink);background:none;border-color:var(--rule)}
nav.toc-spine{display:none}main{display:block;padding:0}article.editorial-canvas{border:none;box-shadow:none;padding:0}
aside.evidence-rail{position:static;max-height:none;margin-top:24px}section{margin:18pt 0}figure,pre{overflow:visible}h2,h3,figcaption{break-after:avoid}tr,img{break-inside:avoid}}
"""


def render_html(doc: Publication) -> str:
    is_zh = getattr(doc, "language", "zh") != "en"

    def cite_links(escaped_html: str) -> str:
        def link(match):
            num = match[1]
            return f'<a class="cite-pill" href="#source-{num}">[{num}]</a>' if num in doc.sources else match[0]
        escaped_html = re.sub(r"==([^=\n]+)==", r"<mark>\1</mark>", escaped_html)
        return re.sub(r"\[(?:citation:)?([0-9]+)\]", link, escaped_html)

    def content(value: str) -> str:
        return cite_links(escape(str(value)))

    def render_runs(runs: list[InlineRun], fallback_text: str) -> str:
        if not runs:
            return content(fallback_text)
        out: list[str] = []
        for run in runs:
            if run.kind == "code":
                out.append(f"<code>{escape(run.text)}</code>")
            elif run.kind == "strong":
                out.append(f"<strong>{cite_links(escape(run.text))}</strong>")
            elif run.kind == "em":
                out.append(f"<em>{cite_links(escape(run.text))}</em>")
            elif run.kind == "link" and run.href:
                out.append(f'<a href="{escape(run.href)}" rel="noreferrer">{escape(run.text)}</a>')
            else:
                out.append(cite_links(escape(run.text)))
        return "".join(out)

    title = escape(doc.title)
    html_lang = "zh-CN" if is_zh else "en"
    crawl_sum = doc.crawl_summary if isinstance(getattr(doc, "crawl_summary", None), dict) else {}
    ver_sum = doc.verification_summary if isinstance(getattr(doc, "verification_summary", None), dict) else {}
    toc_label = "目录导航" if is_zh else "Contents"
    ref_label = "来源星图与引用" if is_zh else "Source Constellation"
    scale_label = "调研规模与核验" if is_zh else "Scale & Audit"
    links_label = "文中链接" if is_zh else "Links"
    rel_scale_label = "相对大小" if is_zh else "Relative"
    top_label = "回到顶部 ↑" if is_zh else "Back to top ↑"

    hero_chips: list[str] = []
    if crawl_sum.get("discovered_pages"):
        hero_chips.append(
            f'<span class="chip accent"><strong>{int(crawl_sum.get("discovered_pages", 0))}</strong> '
            + ("个候选网页" if is_zh else "Discovered") + "</span>"
        )
        hero_chips.append(
            f'<span class="chip"><strong>{int(crawl_sum.get("fetched_pages", 0))}</strong> '
            + ("页取得正文" if is_zh else "Fetched") + "</span>"
        )
        hero_chips.append(
            f'<span class="chip"><strong>{int(crawl_sum.get("unique_domains", 0))}</strong> '
            + ("个主机名" if is_zh else "Hosts") + "</span>"
        )
    hero_chips.append(
        f'<span class="chip"><strong>{len(doc.sections)}</strong> '
        + ("章节" if is_zh else "Sections") + "</span>"
    )
    hero_chips.append(
        f'<span class="chip"><strong>{len(doc.sources)}</strong> '
        + ("条引用" if is_zh else "Citations") + "</span>"
    )
    if ver_sum.get("total_claims"):
        sup = int(ver_sum.get("supported_claims", 0))
        tot = int(ver_sum.get("total_claims", 0))
        hero_chips.append(
            f'<span class="chip coral"><strong>{sup}/{tot}</strong> '
            + ("核验支持" if is_zh else "Verified Claims") + "</span>"
        )

    parts = [f"""<!doctype html><html lang="{html_lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">""",
             f"<title>{title}</title><style>{_STYLE}</style></head><body>",
             f'<header id="top"><div class="hero-inner"><small>ADRS  //  MAGAZINE EDITION</small><h1>{title}</h1>',
             f'<div class="hero-meta">{"".join(hero_chips)}</div></div></header>',
             f'<main><nav class="toc-spine" aria-label="{toc_label}"><strong>{toc_label}</strong>']
    for i, section in enumerate(doc.sections, 1):
        parts.append(f'<a href="#section-{i}"><span>{i:02}</span>{escape(section.title)}</a>')
    if doc.sources:
        parts.append(f'<a href="#references"><span>★</span>{ref_label}</a>')
    parts.append('</nav><article class="editorial-canvas">')
    for i, section in enumerate(doc.sections, 1):
        parts.append(f'<section id="section-{i}"><small>SECTION {i:02}</small><h2>{escape(section.title)}</h2>')
        for block in section.blocks:
            if block.kind == "paragraph":
                parts.append(f"<p>{render_runs(block.runs, block.text)}</p>")
            elif block.kind == "blockquote":
                parts.append(f"<blockquote>{render_runs(block.runs, block.text)}</blockquote>")
            elif block.kind == "list_bullet":
                lis = "".join(f"<li>{render_runs(runs, txt)}</li>" for txt, runs in block.items)
                parts.append(f"<ul>{lis}</ul>")
            elif block.kind == "list_ordered":
                lis = "".join(f"<li>{render_runs(runs, txt)}</li>" for txt, runs in block.items)
                parts.append(f'<ol class="content-list">{lis}</ol>')
            elif block.kind == "subtitle":
                parts.append(f"<h3>{render_runs(block.runs, block.text)}</h3>")
            elif block.kind == "code":
                if block.visual_summary:
                    title, _, details = block.visual_summary.partition("\n")
                    parts.append(f'<figure class="visual-{escape(block.language)}"><figcaption>{content(title)}</figcaption>'
                                 f'<pre>{content(details)}</pre></figure>')
                else:
                    parts.append(f'<pre><code class="language-{escape(block.language)}">{escape(block.text)}</code></pre>')
            else:
                parts.append("<figure>")
                if block.text:
                    parts.append(f"<figcaption>{content(block.text)}</figcaption>")
                if block.png:
                    data = base64.b64encode(block.png).decode()
                    parts.append(f'<img alt="{escape(block.text)}" src="data:image/png;base64,{data}">')
                if block.rows:
                    bars = not block.png and block.series and all(value >= 0 for _, value in block.series)
                    peak = max(value for _, value in block.series) if bars else 0
                    parts.append("<table><thead><tr>" + "".join(
                        f'<th scope="col">{content(cell)}</th>' for cell in block.rows[0]) +
                        (f'<th scope="col">{rel_scale_label}</th>' if peak else "") + "</tr></thead><tbody>")
                    for idx, row in enumerate(block.rows[1:]):
                        parts.append("<tr>" + "".join(f"<td>{content(cell)}</td>" for cell in row))
                        if peak:
                            parts.append(f'<td><meter max="{peak}" value="{block.series[idx][1]}"></meter></td>')
                        parts.append("</tr>")
                    parts.append("</tbody></table>")
                if block.note:
                    parts.append(f"<p>{content(block.note)}</p>")
                parts.append("</figure>")
        if section.links:
            links = [f'<a href="{escape(url)}" rel="noreferrer">{escape(name)}</a>'
                     for url, name in section.links.items()]
            parts.append(f'<p>{links_label}　' + "　·　".join(links) + '</p>')
        parts.append("</section>")
    parts.append(f'<a class="top-link" href="#top">{top_label}</a></article>')

    # Right Living Evidence & Source Constellation Rail (CSS :target highlight on inline [N] click)
    parts.append('<aside class="evidence-rail">')
    parts.append(f'<div class="rail-card"><h3>{scale_label}</h3><div class="rail-stat-grid">')
    if crawl_sum.get("discovered_pages"):
        counts = [
            ("discovered_pages", "候选网页", "Discovered"),
            ("fetched_pages", "取得正文", "Fetched"),
            ("complete_pages", "未截断", "Untruncated"),
            ("truncated_pages", "仅保留选段", "Excerpts only"),
            ("unique_domains", "主机名", "Hosts"),
        ]
        for key, zh, en in counts:
            if crawl_sum.get(key) is not None:
                parts.append(f'<div class="rail-stat"><strong>{int(crawl_sum[key])}</strong><span>{zh if is_zh else en}</span></div>')
        parts.append(f'<div class="rail-stat"><strong>{len(doc.sources)}</strong><span>{"引用来源" if is_zh else "Cited sources"}</span></div>')
    else:
        parts.append(f'<div class="rail-stat"><strong>{len(doc.sections)}</strong><span>{"报告章节" if is_zh else "Sections"}</span></div>')
        parts.append(f'<div class="rail-stat"><strong>{len(doc.sources)}</strong><span>{"参考来源" if is_zh else "Sources"}</span></div>')
        if ver_sum.get("total_claims"):
            parts.append(f'<div class="rail-stat"><strong>{int(ver_sum.get("supported_claims", 0))}/{int(ver_sum.get("total_claims", 0))}</strong><span>{"核验通过" if is_zh else "Verified"}</span></div>')
    parts.append('</div></div>')

    if doc.sources:
        parts.append(f'<section id="references" class="rail-card"><h3>{ref_label}</h3><ol class="source-list">')
        for number, (name, url) in doc.sources.items():
            label = escape(name)
            host = (urlsplit(url).hostname or "").removeprefix("www.") if url else ""
            if url:
                label = f'<a rel="noreferrer" href="{escape(url)}">{label}</a>'
            dom_html = f'<span class="source-dom">{escape(host)}</span>' if host else ""
            parts.append(f'<li id="source-{number}"><span class="source-num">[{number}]</span>{label}{dom_html}</li>')
        parts.append("</ol></section>")
    parts.append("</aside></main></body></html>")
    return "\n".join(parts)


def render_markdown(doc: Publication) -> str:
    is_zh = getattr(doc, "language", "zh") != "en"

    def link_citations(value: str) -> str:
        return re.sub(
            r"\[(?:citation:)?([0-9]+)\]",
            lambda m: f"[[{m[1]}]][ref-{m[1]}]" if doc.sources.get(m[1], ("", ""))[1] else f"[{m[1]}]",
            value,
        )

    def safe_md(value: str) -> str:
        cleaned = str(value).replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")
        return link_citations(cleaned)

    def runs_to_md(runs: list[InlineRun], fallback_text: str) -> str:
        if not runs:
            return safe_md(fallback_text)
        out: list[str] = []
        for run in runs:
            val = run.text.replace("<", "&lt;").replace(">", "&gt;")
            if run.kind == "code":
                delim = "`" * (1 + max((len(s) for s in re.findall(r"`+", run.text)), default=0))
                pad = " " if run.text.startswith(("`", " ")) or run.text.endswith(("`", " ")) else ""
                out.append(delim + pad + run.text + pad + delim)
            elif run.kind == "strong":
                out.append(f"**{link_citations(val)}**")
            elif run.kind == "em":
                out.append(f"*{link_citations(val)}*")
            elif run.kind == "link" and run.href:
                out.append(f"[{val}](<{run.href}>)")
            else:
                out.append(link_citations(val))
        return "".join(out)

    parts = ["# " + safe_md(doc.title)]
    for section in doc.sections:
        parts.append("## " + safe_md(section.title))
        for block in section.blocks:
            if block.kind == "code":
                fence = "`" * max(3, 1 + max((len(s) for s in re.findall(r"`+", block.text)), default=0))
                parts.append(f"{fence}{block.language}\n{block.text}\n{fence}")
                continue
            if block.kind == "blockquote":
                parts.append("> " + runs_to_md(block.runs, block.text))
                continue
            if block.kind == "list_bullet":
                parts.append("\n".join("- " + runs_to_md(runs, txt) for txt, runs in block.items))
                continue
            if block.kind == "list_ordered":
                parts.append("\n".join(f"{idx}. " + runs_to_md(runs, txt) for idx, (txt, runs) in enumerate(block.items, 1)))
                continue
            if block.text:
                if block.kind == "paragraph":
                    parts.append(runs_to_md(block.runs, block.text))
                else:
                    parts.append("### " + runs_to_md(block.runs, block.text))
            if block.png:
                alt = "图表" if is_zh else "Figure"
                parts.append(f"![{alt}](data:image/png;base64," + base64.b64encode(block.png).decode() + ")")
            if block.rows:
                table = ["| " + " | ".join(safe_md(cell).replace("|", r"\|") for cell in row) + " |" for row in block.rows]
                table.insert(1, "|" + " --- |" * len(block.rows[0]))
                parts.append("\n".join(table))
            if block.note:
                parts.append("> " + safe_md(block.note))
        if section.links:
            lbl = "文中链接　" if is_zh else "Links: "
            parts.append(lbl + " · ".join(f"[{safe_md(name)}](<{url}>)"
                                          for url, name in section.links.items()))
    if doc.sources:
        parts.append("## 参考资料" if is_zh else "## References")
        definitions = []
        for number, (title, url) in doc.sources.items():
            parts.append(f"[{number}] {safe_md(title)}")
            if url:
                definitions.append(f"[ref-{number}]: <{url}>")
        parts.extend(definitions)
    return "\n\n".join(parts) + "\n"
