"""Produce UTF-8 XeLaTeX from the typed publication, never from raw TeX input."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from app.report_publication import Publication, safe_url


_PREAMBLE_ZH = r"""% Compile twice with XeLaTeX for bookmarks, contents, and cross-references.
\documentclass[a4paper,11pt]{article}
\usepackage[scheme=plain,heading=true]{ctex}
\usepackage{xeCJK}
\usepackage[top=24mm,bottom=24mm,left=25mm,right=25mm,headheight=15pt]{geometry}
\usepackage{xcolor,booktabs,longtable,array,fancyhdr,graphicx,caption}
\usepackage[most]{tcolorbox}
\definecolor{Obsidian}{HTML}{0F0E15}
\definecolor{Ink}{HTML}{18262E}
\definecolor{Accent}{HTML}{0E7C6B}
\definecolor{Coral}{HTML}{E5484D}
\definecolor{Slate}{HTML}{566A75}
\definecolor{CalloutBg}{HTML}{F2F7F6}
\usepackage[unicode,colorlinks,linkcolor=Accent,urlcolor=Accent,citecolor=Accent]{hyperref}
\newtcolorbox{keyfinding}{breakable,enhanced,colback=CalloutBg,colframe=Coral,boxrule=0pt,leftrule=3pt,arc=2pt,left=10pt,right=10pt,top=7pt,bottom=7pt}
\pagestyle{fancy}\fancyhf{}
\fancyhead[L]{\small\sffamily\color{Accent}ADRS\quad RESEARCH}
\fancyhead[R]{\small\sffamily\color{Slate}研究报告}
\fancyfoot[C]{\small\color{Slate}\thepage}
\renewcommand{\headrulewidth}{0.4pt}
\renewcommand{\arraystretch}{1.28}
\renewcommand{\contentsname}{目录}
\setcounter{tocdepth}{2}
\setlength{\parindent}{0pt}
\setlength{\parskip}{.55em}
\setlength{\emergencystretch}{4em}
\linespread{1.24}
\ctexset{section/format={\sffamily\Large\bfseries\color{Accent}},
         subsection/format={\sffamily\large\bfseries\color{Ink}}}
\begin{document}
\color{Ink}
"""

_PREAMBLE_EN = r"""% Compile twice with XeLaTeX for bookmarks, contents, and cross-references.
\documentclass[a4paper,11pt]{article}
\usepackage[english]{babel}
\usepackage{fontspec}
\usepackage[top=24mm,bottom=24mm,left=25mm,right=25mm,headheight=15pt]{geometry}
\usepackage{xcolor,booktabs,longtable,array,fancyhdr,graphicx,caption,titlesec}
\usepackage[most]{tcolorbox}
\definecolor{Obsidian}{HTML}{0F0E15}
\definecolor{Ink}{HTML}{18262E}
\definecolor{Accent}{HTML}{0E7C6B}
\definecolor{Coral}{HTML}{E5484D}
\definecolor{Slate}{HTML}{566A75}
\definecolor{CalloutBg}{HTML}{F2F7F6}
\usepackage[unicode,colorlinks,linkcolor=Accent,urlcolor=Accent,citecolor=Accent]{hyperref}
\newtcolorbox{keyfinding}{breakable,enhanced,colback=CalloutBg,colframe=Coral,boxrule=0pt,leftrule=3pt,arc=2pt,left=10pt,right=10pt,top=7pt,bottom=7pt}
\titleformat{\section}{\sffamily\Large\bfseries\color{Accent}}{\thesection}{0.8em}{}
\titleformat{\subsection}{\sffamily\large\bfseries\color{Ink}}{\thesubsection}{0.7em}{}
\pagestyle{fancy}\fancyhf{}
\fancyhead[L]{\small\sffamily\color{Accent}ADRS\quad RESEARCH}
\fancyhead[R]{\small\sffamily\color{Slate}Research Report}
\fancyfoot[C]{\small\color{Slate}\thepage}
\renewcommand{\headrulewidth}{0.4pt}
\renewcommand{\arraystretch}{1.28}
\renewcommand{\contentsname}{Contents}
\setcounter{tocdepth}{2}
\setlength{\parindent}{0pt}
\setlength{\parskip}{.55em}
\setlength{\emergencystretch}{4em}
\linespread{1.20}
\begin{document}
\color{Ink}
"""
_PREAMBLE = _PREAMBLE_ZH

_PREAMBLE_IEEE_ZH = r"""% Compile twice with XeLaTeX for IEEE Transactions two-column layout.
\documentclass[journal,twocolumn]{IEEEtran}
\usepackage[UTF8,scheme=plain]{ctex}
\usepackage{amsmath,amssymb,booktabs,array,longtable,graphicx,xcolor,caption}
\usepackage[unicode,colorlinks,linkcolor=black,urlcolor=blue,citecolor=black]{hyperref}
\definecolor{Accent}{HTML}{2D5A9E}
\definecolor{Slate}{HTML}{566A75}
\renewcommand{\arraystretch}{1.18}
\begin{document}
"""

_PREAMBLE_IEEE_EN = r"""% Compile twice with XeLaTeX or pdfLaTeX for IEEE Transactions two-column layout.
\documentclass[journal,twocolumn]{IEEEtran}
\usepackage{amsmath,amssymb,booktabs,array,longtable,graphicx,xcolor,caption}
\usepackage[unicode,colorlinks,linkcolor=black,urlcolor=blue,citecolor=black]{hyperref}
\definecolor{Accent}{HTML}{2D5A9E}
\definecolor{Slate}{HTML}{566A75}
\renewcommand{\arraystretch}{1.18}
\begin{document}
"""

_TRANSLATE = str.maketrans({
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&",
    "%": r"\%", "_": r"\_", "#": r"\#", "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
})
_SLOTS = threading.BoundedSemaphore(2)


def _text(value: str) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value))
    # Break long identifiers without ever splitting a generated control sequence.
    return "".join(r"\allowbreak{}".join(piece[i:i+12] for i in range(0, len(piece), 12))
                   if index % 2 else piece.translate(_TRANSLATE)
                   for index, piece in enumerate(re.split(r"([A-Za-z0-9./]{16,})", text)))


def _code_block(text: str) -> str:
    # Keep indentation and blank lines without accepting arbitrary TeX delimiters.
    lines = [_text(line.expandtabs(4)).replace(" ", r"\space{}") or r"\mbox{}"
             for line in text.splitlines()]
    return r"{\small\ttfamily\parindent=0pt " + r"\par ".join(lines) + r"\par}"


def _table(rows: list[list[str]], series: list) -> list[str]:
    columns = len(rows[0])
    if columns > 5 or any(len(str(c)) > 260 for row in rows for c in row):
        # Very wide or tall rows can run past the page even inside longtable.
        return [r"\par\smallskip " + r"\quad ".join(
            r"\textbf{" + _text(label) + "} " + _text(value) for label, value in zip(rows[0], row))
            for row in rows[1:]]
    rule_bars = series and all(x >= 0 for _, x in series) and max(x for _, x in series) > 0
    if rule_bars:
        peak = max(x for _, x in series)
    # Proportional column widths from actual cell lengths so narrow metric columns stay crisp
    scores = []
    for c in range(columns):
        lens = sorted(len(str(row[c])) for row in rows if c < len(row))
        p85 = lens[min(len(lens) - 1, int(len(lens) * 0.85))] if lens else 6
        scores.append(max(5.0, min(55.0, float(p85))))
    tot = sum(scores) or 1.0
    fracs = [max(0.11, min(0.46, s / tot)) for s in scores]
    fsum = sum(fracs) or 1.0
    col_spec = "".join(r">{\raggedright\arraybackslash}p{" + f"{0.86 * f / fsum:.4f}" + r"\linewidth}" for f in fracs)
    parts = [r"{\small\begin{longtable}{" + col_spec + "}", r"\toprule",
             " & ".join(r"\textbf{" + _text(c) + "}" for c in rows[0]) + r"\\\midrule\endhead"]
    for i, row in enumerate(rows[1:]):
        cells = [_text(c) for c in row]
        if rule_bars:
            width = series[i][1] / peak * .23
            cells[-1] += rf" \quad\textcolor{{Accent}}{{\rule{{{width:.4f}\linewidth}}{{.52em}}}}"
        parts.append(" & ".join(cells) + r"\\")
    parts.append(r"\bottomrule\end{longtable}}")
    return parts


def _href(url: str, title: str) -> str:
    target = quote(url, safe=":/?&=.+,%_~-#@").replace("%", r"\%").replace("#", r"\#")
    return r"\href{" + target + "}{" + _text(title) + "}"


def render_bibtex(doc: Publication) -> str:
    """Export companion BibTeX (.bib) entries for every cited source in the publication."""
    entries: list[str] = []
    for num, (title, url) in doc.sources.items():
        clean_title = re.sub(r"[\x00-\x1f\x7f]+", " ", str(title or f"Source {num}")).strip()
        clean_title = clean_title.translate(_TRANSLATE)
        url = safe_url(url)
        year_m = re.search(r"\b((?:19|20)\d{2})\b", clean_title)
        year_line = f"  year = {{{year_m.group(1)}}},\n" if year_m else ""
        url_line = "  howpublished = {" + _href(url, url) + "},\n" if url else ""
        entries.append(
            f"@misc{{adrs_src_{num},\n"
            f"  title = {{{{{clean_title}}}}},\n"
            f"{year_line}"
            f"{url_line}"
            f"  note = {{ADRS Citation [{num}]}}\n"
            f"}}"
        )
    return "\n\n".join(entries) + ("\n" if entries else "")


def _render_ieee_tex(doc: Publication, assets: dict[str, bytes] | None = None) -> bytes:
    is_zh = getattr(doc, "language", "zh") != "en"
    preamble = _PREAMBLE_IEEE_ZH if is_zh else _PREAMBLE_IEEE_EN

    # Derive concise abstract from first narrative paragraph
    abstract_text = ""
    for sec in doc.sections:
        for blk in sec.blocks:
            if blk.kind in {"paragraph", "blockquote"} and blk.text.strip():
                abstract_text = re.sub(r"==([^=]+)==", r"\1", blk.text.strip())[:700]
                break
        if abstract_text:
            break
    keywords = [re.sub(r"^\d+[.、]\s*|^[IVX]+\.\s*", "", s.title).strip() for s in doc.sections[:5] if s.title]
    parts = [
        preamble,
        r"\title{" + _text(doc.title) + "}",
        r"\author{DeepIntel Autonomous Research System}",
        r"\maketitle",
    ]
    if abstract_text:
        parts.append(r"\begin{abstract}" + _text(abstract_text) + r"\end{abstract}")
    if keywords:
        parts.append(r"\begin{IEEEkeywords}" + ", ".join(_text(k) for k in keywords) + r"\end{IEEEkeywords}")

    def link(match):
        number = match[1]
        return rf"\cite{{src:{number}}}" if number in doc.sources else match[0]

    def _ieee_runs(runs, fallback_text):
        cleaned = re.sub(r"==([^=]+)==", r"\1", fallback_text)
        if not runs:
            return re.sub(r"\[(?:citation:)?([0-9]+)\]", link, _text(cleaned))
        out = []
        for run in runs:
            escaped = re.sub(r"\[(?:citation:)?([0-9]+)\]", link, _text(re.sub(r"==([^=]+)==", r"\1", run.text)))
            if run.kind == "strong":
                out.append(r"\textbf{" + escaped + "}")
            elif run.kind == "em":
                out.append(r"\emph{" + escaped + "}")
            elif run.kind == "code":
                out.append(r"\texttt{" + _text(run.text) + "}")
            elif run.kind == "link" and run.href:
                out.append(_href(run.href, run.text))
            else:
                out.append(escaped)
        return "".join(out)

    figure_counter = 0
    for section in doc.sections:
        clean_sec = re.sub(r"^\d+[.、]\s*|^[IVX]+\.\s*", "", section.title).strip() or section.title
        parts.append(r"\section{" + _text(clean_sec) + "}")
        for block in section.blocks:
            if block.kind == "paragraph":
                parts.append(_ieee_runs(block.runs, block.text) + r"\par")
            elif block.kind == "blockquote":
                parts.append(r"\begin{quote}\emph{" + _ieee_runs(block.runs, block.text) + r"}\end{quote}")
            elif block.kind == "list_bullet":
                parts.append(r"\begin{itemize}" + "".join(r"\item " + _ieee_runs(runs, txt) for txt, runs in block.items) + r"\end{itemize}")
            elif block.kind == "list_ordered":
                parts.append(r"\begin{enumerate}" + "".join(r"\item " + _ieee_runs(runs, txt) for txt, runs in block.items) + r"\end{enumerate}")
            elif block.kind == "subtitle":
                parts.append(r"\subsection{" + _ieee_runs(block.runs, block.text) + "}")
            elif block.kind == "code":
                parts.append(_code_block(block.text))
            else:
                if block.png and assets is not None:
                    figure_counter += 1
                    name = f"adrs-figure-{figure_counter}.png"
                    assets[name] = block.png
                    fig_cap = _text(block.text or f"Figure {figure_counter}")
                    parts.append(
                        r"\begin{figure*}[t]\centering"
                        + r"\includegraphics[width=.88\textwidth,height=.38\textheight,keepaspectratio]{" + name + "}"
                        + r"\caption{" + fig_cap + r"}\label{fig:ieee-" + str(figure_counter) + r"}"
                        + r"\end{figure*}"
                    )
                elif block.png:
                    parts.append(r"\par\textbf{" + _text(block.text or "Figure")
                                 + r"}\quad See the TeX project for the original figure.\par")
                if block.rows and block.rows[0]:
                    # longtable repeats headers and paginates without clipping rows.
                    parts.append(r"\onecolumn")
                    if block.text:
                        parts.append(r"\par\textbf{" + _text(block.text) + r"}\par")
                    parts.extend(_table(block.rows, block.series))
                    parts.append(r"\twocolumn")
                if block.note:
                    parts.append(_text(block.note) + r"\par")

    if doc.sources:
        parts.append(r"\begin{thebibliography}{99}")
        for num, (title, url) in doc.sources.items():
            url_part = (" " + _href(url, url)) if url else ""
            parts.append(rf"\bibitem[{num}]{{src:{num}}} " + _text(title) + url_part)
        parts.append(r"\end{thebibliography}")
    parts.append(r"\end{document}")
    source = "\n".join(parts).encode("utf-8")
    if len(source) > 8_000_000:
        raise ValueError("publication_text_limit")
    return source


def render_tex(doc: Publication, assets: dict[str, bytes] | None = None, *, style: str = "panorama") -> bytes:
    if style not in {"panorama", "ieee"}:
        raise ValueError("unsupported_publication_style")
    if style == "ieee":
        return _render_ieee_tex(doc, assets)
    is_zh = getattr(doc, "language", "zh") != "en"
    preamble = _PREAMBLE_ZH if is_zh else _PREAMBLE_EN
    crawl_sum = doc.crawl_summary if isinstance(getattr(doc, "crawl_summary", None), dict) else {}
    meta_bits = []
    if crawl_sum.get("discovered_pages"):
        meta_bits.append(
            f"{crawl_sum.get('discovered_pages', 0)} 个候选网页 · {crawl_sum.get('fetched_pages', 0)} 页取得正文 · {crawl_sum.get('unique_domains', 0)} 个主机名"
            if is_zh else
            f"{crawl_sum.get('discovered_pages', 0)} Pages Discovered · {crawl_sum.get('fetched_pages', 0)} Fetched · {crawl_sum.get('unique_domains', 0)} Hosts"
        )
    meta_bits.append(f"{len(doc.sections)} 章节 · {len(doc.sources)} 引用" if is_zh else f"{len(doc.sections)} Sections · {len(doc.sources)} References")
    parts = [
        preamble,
        r"{\sffamily\bfseries\huge\color{Obsidian} " + _text(doc.title) + r"\par}",
        r"{\small\sffamily\color{Slate} " + _text("  |  ".join(meta_bits)) + r"\par}",
        r"\textcolor{Coral}{\rule{28mm}{2pt}}\textcolor{Accent}{\rule{\dimexpr\linewidth-28mm\relax}{0.8pt}}\par\medskip",
    ]
    if len(doc.sections) >= 8 or sum(len(b.text) for s in doc.sections for b in s.blocks) > 4_000:
        parts.append(r"\tableofcontents\clearpage")
    def link(match):
        number = match[1]
        return (rf"\hyperlink{{src-{number}}}{{[{number}]}}"
                if number in doc.sources else match[0])
    def _tex_runs(runs, fallback_text):
        if not runs:
            return re.sub(r"\[(?:citation:)?([0-9]+)\]", link, _text(re.sub(r"==([^=]+)==", r"\1", fallback_text)))
        out = []
        for run in runs:
            escaped = re.sub(r"\[(?:citation:)?([0-9]+)\]", link, _text(re.sub(r"==([^=]+)==", r"\1", run.text)))
            if run.kind == "strong":
                out.append(r"\textbf{" + escaped + "}")
            elif run.kind == "em":
                out.append(r"\emph{" + escaped + "}")
            elif run.kind == "code":
                out.append(r"\texttt{" + _text(run.text) + "}")
            elif run.kind == "link" and run.href:
                out.append(_href(run.href, run.text))
            else:
                out.append(escaped)
        return "".join(out)
    figure_counter = 0
    for section in doc.sections:
        # Keep short figures with their headings, while longtable handles larger data.
        if section.blocks and section.blocks[0].rows:
            parts.append(r"\ifdim\dimexpr\pagegoal-\pagetotal\relax<14\baselineskip\newpage\fi")
        parts.append(r"\section{" + _text(section.title) + "}")
        for block in section.blocks:
            if block.kind == "paragraph":
                parts.append(_tex_runs(block.runs, block.text) + r"\par")
            elif block.kind == "blockquote":
                parts.append(r"\begin{keyfinding}" + _tex_runs(block.runs, block.text) + r"\end{keyfinding}")
            elif block.kind == "list_bullet":
                parts.append(r"\begin{itemize}" + "".join(r"\item " + _tex_runs(runs, txt) for txt, runs in block.items) + r"\end{itemize}")
            elif block.kind == "list_ordered":
                parts.append(r"\begin{enumerate}" + "".join(r"\item " + _tex_runs(runs, txt) for txt, runs in block.items) + r"\end{enumerate}")
            elif block.kind == "code":
                parts.append(_code_block(block.text))
            elif block.kind == "subtitle":
                parts.append(r"\subsection*{" + _tex_runs(block.runs, block.text) + "}")
            else:
                if block.png:
                    figure_counter += 1
                    fig_cap = _text(block.text or (f"研究图表 {figure_counter}" if is_zh else f"Figure {figure_counter}"))
                    if assets is not None:
                        name = f"adrs-figure-{figure_counter}.png"
                        assets[name] = block.png
                        parts.append(
                            r"\begin{figure}[htbp]\centering"
                            + r"\includegraphics[width=.92\linewidth,height=.52\textheight,keepaspectratio]{" + name + "}"
                            + r"\caption{" + fig_cap + r"}\label{fig:adrs-" + str(figure_counter) + r"}"
                            + r"\end{figure}"
                        )
                    else:
                        msg = "原图见 TeX 工程包、排版 PDF 或离线网页。" if is_zh else "Figures are embedded in the TeX bundle, PDF, or offline HTML edition."
                        parts.append(r"\par\textbf{" + fig_cap + r"}\quad{\small\color{Slate} " + msg + r"\par}")
                elif block.text:
                    parts.append(r"\par\medskip\textbf{" + _text(block.text) + r"}\nopagebreak")
                if block.rows:
                    if not block.text and len(block.rows) <= 6:
                        parts.append(r"\ifdim\dimexpr\pagegoal-\pagetotal\relax<9\baselineskip\newpage\fi")
                    parts.extend(_table(block.rows, [] if block.png and assets is not None else block.series))
                if block.note:
                    parts.append(r"{\small\color{Slate} " + _text(block.note) + r"\par}")
        if section.links:
            lbl = r"文中链接\quad " if is_zh else r"Links:\quad "
            parts.append(r"{\small " + lbl + r"\quad ".join(
                _href(url, name) for url, name in section.links.items()) + r"\par}")
    if doc.sources:
        parts.append(r"\section{参考资料}" if is_zh else r"\section{References}")
        src_lbl = "查看来源" if is_zh else "Source"
        for num, (title, url) in doc.sources.items():
            line = rf"\hypertarget{{src-{num}}}{{\textbf{{[{num}]}}}} " + _text(title)
            if url:
                line += " " + _href(url, src_lbl)
            parts.append(line + r"\par")
    parts.append(r"\end{document}")
    source = "\n".join(parts).encode()
    if len(source) > 8_000_000:
        raise ValueError("publication_text_limit")
    return source


def _project_files(doc: Publication, *, style: str = "panorama") -> dict[str, bytes]:
    """The archive and the server-side compiler consume this exact project."""
    files: dict[str, bytes] = {}
    files["report.tex"] = render_tex(doc, files, style=style)
    if doc.sources:
        files["references.bib"] = render_bibtex(doc).encode("utf-8")
    if sum(map(len, files.values())) > 40_000_000:
        raise ValueError("publication_output_limit")
    return files


def render_tex_project(doc: Publication, *, style: str = "panorama") -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for name, data in _project_files(doc, style=style).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _validate_pdf(data: bytes) -> None:
    from pypdf import PdfReader

    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise ValueError("tex_compile_failed")
    # The engine can leave a trailer even when page objects are missing.
    # Resolve each page's content without attempting to repair the download.
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        readable = len(reader.pages) > 0 and all(page.get_contents() is not None for page in reader.pages)
    except Exception:
        # Parser and stream-decoder errors must not escape through the API.
        raise ValueError("tex_compile_failed") from None
    if not readable:
        raise ValueError("tex_compile_failed")


def compile_pdf(doc: Publication, *, style: str = "panorama") -> bytes:
    """Use a private workdir, a bounded slot and one deadline for both passes."""
    if not _SLOTS.acquire(blocking=False):
        raise ValueError("tex_compile_busy")
    try:
        with tempfile.TemporaryDirectory(prefix="adrs-tex-") as tmp:
            folder = Path(tmp)
            for name, data in _project_files(doc, style=style).items():
                (folder / name).write_bytes(data)
            engine = shutil.which("xelatex")
            if not engine:
                raise ValueError("tex_engine_unavailable")
            flags = (["--disable-installer", "--disable-write18", "--dont-parse-first-line"]
                     if "miktex" in engine.lower() else ["-no-shell-escape", "-no-parse-first-line"])
            try:
                from app.security.sandbox import build_sanitized_env, popen_isolation_kwargs
                env = build_sanitized_env("renderer", extra={"TMPDIR": tmp, "TMP": tmp, "TEMP": tmp, "openin_any": "p", "openout_any": "p"})
                iso_kwargs = popen_isolation_kwargs()
            except ImportError:
                env = {k: v for k, v in os.environ.items() if k.upper() in {
                    "PATH", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "USERPROFILE", "COMSPEC",
                    "PROGRAMDATA", "PROGRAMFILES", "LOCALAPPDATA", "APPDATA", "COMMONPROGRAMFILES",
                }}
                env.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp, openin_any="p", openout_any="p")
                iso_kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
            argv = [engine, *flags, "-interaction=nonstopmode", "-halt-on-error", "report.tex"]
            deadline = time.monotonic() + 60
            for _ in range(2):
                try:
                    subprocess.run(argv, cwd=tmp, env=env, timeout=deadline - time.monotonic(),
                                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, **iso_kwargs)
                except FileNotFoundError:
                    raise ValueError("tex_engine_unavailable") from None
                except subprocess.TimeoutExpired:
                    raise ValueError("tex_compile_timeout") from None
                except (OSError, subprocess.CalledProcessError):
                    raise ValueError("tex_compile_failed") from None
            with (folder / "report.pdf").open("rb") as stream:
                result = stream.read(32_000_001)
            if len(result) > 32_000_000:
                raise ValueError("publication_output_limit")
            _validate_pdf(result)
            return result
    except OSError:
        raise ValueError("tex_compile_failed") from None
    finally:
        _SLOTS.release()
