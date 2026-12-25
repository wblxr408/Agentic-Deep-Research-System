"""The reviewed reader snapshot is the input to every publication format."""
import base64
from io import BytesIO
from pathlib import Path
import subprocess
from uuid import uuid4
from zipfile import ZipFile

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import html
from pptx import Presentation
import pytest

from app.api import research
from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query
from app.research_delivery import build_delivery_view
from app.security.auth import Principal, require_principal


ROOT = "/api/v1/research/"
SOURCE = "https://example.org/results?year=2026&sample=12"
FINDING = "覆盖率为 75%，样本量为 12。"
QUALIFICATION = "远程团队的样本不足，不能用总体结果外推。"


@pytest.fixture
def publication(monkeypatch):
    task, execution, owner = uuid4(), str(uuid4()), str(uuid4())
    report = (
        "# 研发团队 & 交付质量\n\n## 研究结果\n\n" + FINDING + "[citation:7]\n\n"
        "| 地区 | 样本量 |\n| --- | ---: |\n| 杭州 | 12 |\n\n"
        "## 适用范围\n\n" + QUALIFICATION + "[citation:7]\n\n"
        "## 技术附录\n\n<script>0</script>\n\n"
        "![External](https://example.org/tracking.png)\n\n"
        r"字段 \input{not-a-tex-file}，名称 A_B，正文 #1 不能执行。"
    )
    view = build_delivery_view(
        task_id=str(task), execution_id=execution, query="研发团队交付情况", report=report,
        citations=[{"citation_id": "citation:7", "source_title": "样本说明", "source_url": SOURCE}],
        understanding={"delivery": {"formats": ["markdown", "html", "pptx", "tex", "tex_pdf"]}},
        organization_result=None, audit={"needs_review": False},
    )
    record = {"report": report, "execution_id": execution, "delivery_view": view, "status": "completed"}
    live = {"report": report, "execution": execution}

    async def retained(session, principal):
        assert (session, principal.id) == (str(task), owner)
        return record

    async def authorized_snapshot(session, requester, *, execution_id=None, report=None):
        if (session, requester, execution_id) != (task, owner, live["execution"]) or (
            report is not None and report != live["report"]
        ):
            raise ValueError("source_media_task_binding_changed")
        return {}

    monkeypatch.setattr(research, "get_research_result", retained)
    monkeypatch.setattr("app.source_media.owned_delivery_snapshot", authorized_snapshot)
    app = FastAPI()
    app.include_router(research.router)
    app.dependency_overrides[require_principal] = lambda: Principal(owner, "editor", "session")
    with TestClient(app) as client:
        yield lambda fmt: client.get(f"{ROOT}{task}/report.{fmt}"), view, live


def test_new_formats_do_not_block_research(publication):
    _, view, _ = publication
    try:
        formats = DeliveryRequest(formats=("pptx", "tex", "tex_pdf"))
    except ValueError as exc:
        pytest.fail(f"Research refused requested delivery formats: {exc}")
    result = interpret_query("研发团队交付质量分析", QueryOptions(), formats, owner_id=str(uuid4()),
                             organization=None, skill_context={}, request_limits={})
    assert not result["clarifications"]
    statuses = {item["format"]: item["status"] for item in view["formats"]}
    assert (statuses["pptx"], statuses["tex"], statuses["tex_pdf"]) == ("ready", "ready", "compile_on_demand")


def test_deck_contains_reviewed_sections_and_editable_data(publication):
    download, _, _ = publication
    deck = Presentation(BytesIO(download("pptx").content))
    notes = [slide.notes_slide.notes_text_frame.text for slide in deck.slides]
    assert any(FINDING in note for note in notes)
    assert any(QUALIFICATION in note for note in notes)
    series = [shape.chart.series[0] for slide in deck.slides for shape in slide.shapes if shape.has_chart]
    assert [tuple(item.values) for item in series] == [(1.0,)]
    for slide in deck.slides:
        for shape in slide.shapes:
            assert 0 <= shape.left < shape.left + shape.width <= deck.slide_width
            assert 0 <= shape.top < shape.top + shape.height <= deck.slide_height


def test_later_counterexample_and_inline_source_survive_publication(publication):
    download, view, _ = publication
    later = "远程团队的数据推翻了前两组的普适性假设。"
    source = "https://example.org/fieldwork"
    observations = [f"第 {i} 周的对照组有 {i + 1} 项交付延期。" for i in range(1, 8)]
    view["report_markdown"] = "## 证据汇总\n\n" + "\n\n".join(
        [*observations, f"{later} [补充调查]({source})"])
    deck = Presentation(BytesIO(download("pptx").content))
    visible = [s.text for page in deck.slides for s in page.shapes if s.has_text_frame]
    assert any(later in text for text in visible)
    page = html.fromstring(download("html").content.decode())
    assert source in page.xpath("//a/@href")


def test_downloadable_html_navigates_to_sections_and_citations(publication):
    download, _, _ = publication
    response = download("html")
    assert response.status_code == 200
    page = html.fromstring(response.content.decode())
    assert not page.xpath("//script | //img[not(starts-with(@src,'data:image/png;'))]")
    targets = [page.get_element_by_id(url[1:]) for url in page.xpath("//nav//a/@href")]
    assert len(targets) >= 3
    assert page.xpath("//article//td/text()")[:2] == ["杭州", "12"]
    links = page.xpath("//article//p/a[starts-with(@href,'#')]/@href")
    assert links and page.get_element_by_id(links[0][1:]).xpath(".//a/@href") == [SOURCE]
    assert QUALIFICATION in page.text_content()


def test_editable_markdown_retains_full_report_and_source_mapping(publication):
    download, _, _ = publication
    response = download("md")
    assert response.status_code == 200
    from markdown_it import MarkdownIt
    page = html.fromstring(MarkdownIt("js-default").render(response.text))
    assert QUALIFICATION in page.text_content()
    assert SOURCE in page.xpath("//a/@href")
    assert page.xpath("//table[last()]//td/text()")[:2] == ["example.org", "1"]


def test_chinese_xelatex_compilation_preserves_checked_findings_and_sources(publication):
    download, _, _ = publication
    source = download("tex")
    compiled = download("tex.pdf")
    assert (source.status_code, compiled.status_code) == (200, 200)
    with fitz.open(stream=compiled.content, filetype="pdf") as doc:
        narrative = "".join("".join(p.get_text().split()) for p in doc)
        assert "".join(FINDING.split()) in narrative
        assert QUALIFICATION in narrative
        assert SOURCE in [link.get("uri") for page in doc for link in page.get_links()]


@pytest.mark.parametrize("failure,status,code", [
    (FileNotFoundError(), 503, "tex_engine_unavailable"),
    (subprocess.TimeoutExpired("xelatex", 5), 504, "tex_compile_timeout"),
    (subprocess.CalledProcessError(1, "xelatex"), 422, "tex_compile_failed"),
])
def test_compile_errors_preserve_editable_download(publication, monkeypatch, failure, status, code):
    download, _, _ = publication
    def offline(*args, **kwargs):
        raise failure
    monkeypatch.setattr(subprocess, "run", offline)
    response = download("tex.pdf")
    assert (response.status_code, response.json()["detail"]) == (status, code)
    assert download("tex").status_code == 200


def test_draft_and_replaced_snapshot_do_not_release_publications(publication):
    download, view, live = publication
    view["delivery_complete"] = False
    assert download("html").status_code == 409
    view["delivery_complete"] = True
    live["report"] = "更新后的研究"
    assert download("tex").status_code == 409


def test_adjacent_markdown_citations_retain_visible_numbers(publication):
    from markdown_it import MarkdownIt
    download, view, _ = publication
    view["citations"].append({"citation_id": "citation:18", "source_title": "补充资料",
                              "source_url": "https://example.net/detail"})
    view["report_markdown"] = FINDING + "[7][18]"
    article = html.fromstring(MarkdownIt("js-default").render(download("md").text))
    assert article.xpath("//p")[0].text_content() == FINDING + "[7][18]"
    assert article.xpath("//p")[0].xpath(".//a/@href") == [SOURCE, "https://example.net/detail"]


def test_slide_budget_keeps_final_judgment_and_all_notes(publication):
    download, view, _ = publication
    records = [f"第 {n} 组抽样记录的观测范围为 {n} 至 {n + 3} 人。" for n in range(1, 300)]
    view["report_markdown"] = "## 分组调研\n\n" + "\n\n".join(records + [QUALIFICATION])
    deck = Presentation(BytesIO(download("pptx").content))
    assert len(deck.slides) <= 32
    notes = "\n".join(slide.notes_slide.notes_text_frame.text for slide in deck.slides)
    assert all(notes.count(record) == 1 for record in records)
    assert any(QUALIFICATION in item.text for page in deck.slides for item in page.shapes if item.has_text_frame)
    assert any(item.has_chart for page in deck.slides for item in page.shapes)


@pytest.fixture
def illustrated(publication):
    download, view, _ = publication
    with fitz.open() as graphic:
        page = graphic.new_page(width=320, height=160)
        page.draw_rect(fitz.Rect(10, 20, 260, 60), fill=(0.1, 0.5, 0.4))
        page.draw_rect(fitz.Rect(10, 90, 180, 130), fill=(0.1, 0.3, 0.4))
        png = base64.b64encode(page.get_pixmap().tobytes("png")).decode()
    view["charts"][0]["rendered_assets"] = [{"png": "data:image/png;base64," + png}]
    return download, view


def test_chart_and_accessible_values_share_one_caption(illustrated):
    download, _ = illustrated
    page = html.fromstring(download("html").content.decode())
    figures = page.xpath("//figure[img]")
    assert len(figures) == 1
    assert figures[0].xpath(".//tbody/tr/td/text()") == ["example.org", "1"]
    deck = Presentation(BytesIO(download("pptx").content))
    figures = [item for slide in deck.slides for item in slide.shapes if item.has_chart]
    assert [tuple(item.chart.series[0].values) for item in figures] == [(1.0,)]


def test_offline_tex_project_rebuild_includes_image_long_url_and_wide_table(illustrated, tmp_path):
    download, view = illustrated
    url = "https://example.net/a_b/" + "field" * 120 + "?q=%E4%B8%AD&n=12#section"
    view["citations"][0]["source_url"] = url
    view["report_markdown"] += "\n\n## 结果表\n\n| 年度 | 1 | 2 | 3 | 4 | 5 | 置信限 |\n" \
        "| --- | --- | --- | --- | --- | --- | --- |\n| 2025 | 2 | 4 | 5 | 7 | 3 | 84% |\n"
    archive = download("tex.zip")
    assert archive.status_code == 200
    with ZipFile(BytesIO(archive.content)) as project:
        project.extractall(tmp_path)
    subprocess.run(["xelatex", "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "report.tex"],
                   cwd=tmp_path, timeout=60, check=True, capture_output=True)
    compiled = download("tex.pdf")
    for data in ((tmp_path / "report.pdf").read_bytes(), compiled.content):
        with fitz.open(stream=data, filetype="pdf") as pdf:
            assert [(img[2], img[3]) for page in pdf for img in page.get_images()] == [(320, 160)]
            assert url in [link.get("uri") for page in pdf for link in page.get_links()]
            assert "84%" in "".join("".join(p.get_text().split()) for p in pdf)


def test_package_refuses_mixed_executions_and_removed_access(publication):
    download, view, live = publication
    view["execution_id"] = str(uuid4())
    assert download("tex.zip").status_code == 409
    view["execution_id"] = live["execution"]
    live["report"] = None
    assert download("tex.zip").status_code == 409


def test_corrupt_pdf_is_withheld_and_a_new_compilation_can_recover(publication, monkeypatch):
    download, _, _ = publication
    with fitz.open() as draft:
        draft.new_page().insert_text((72, 100), "Draft")
        data = draft.tobytes()

    def damaged_output(*args, cwd, **kwargs):
        # A lost section of the file can leave the PDF header and trailer intact.
        (Path(cwd) / "report.pdf").write_bytes(data[:24] + data[-100:])

    with monkeypatch.context() as offline:
        offline.setattr(subprocess, "run", damaged_output)
        response = download("tex.pdf")
        assert response.status_code == 422
        assert response.json()["detail"] == "tex_compile_failed"
    with fitz.open(stream=download("tex.pdf").content, filetype="pdf") as rebuilt:
        assert SOURCE in [link.get("uri") for page in rebuilt for link in page.get_links()]


def test_oversized_chart_is_a_resource_limit_not_a_snapshot_conflict(publication):
    from PIL import Image
    download, view, _ = publication
    image = BytesIO()
    Image.new("1", (3500, 3500)).save(image, "PNG")
    uri = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
    view["charts"][0]["rendered_assets"] = [{"png": uri}]
    response = download("tex.zip")
    assert (response.status_code, response.json()["detail"]) == (413, "publication_image_limit")
