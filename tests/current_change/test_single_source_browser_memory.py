"""Concurrent single-source fallback in the same execution, offline Chromium."""
import asyncio
import threading
from collections import Counter
from types import SimpleNamespace

import pytest

from app import execution_control
from app.agents.browser import BrowserAgent
from app.external_evidence import collect_public_source
from app.graph.state import BrowserResult
from app.tools.public_browser import HttpReader
from app.workflow_errors import ExecutionCanceled


def read_page(number, control, calls=4, timeout=25):
    token = execution_control._current.set(control)
    agent = BrowserAgent()
    try:
        pages = collect_public_source(
            f"https://research.example.org/{number}", None, {}, agent,
            owner_id=control.binding["owner_id"], max_calls=calls, timeout_seconds=timeout)
        return pages[-1], agent.last_channel_attempts
    finally:
        execution_control._current.reset(token)


@pytest.fixture
def rendered_pages(monkeypatch):
    launches = []
    launch = BrowserAgent._launch_chromium

    async def observe(self, driver):
        browser = await launch(self, driver)
        launches.append(browser)
        return browser

    def pinned(url, *args, **kwargs):
        return [BrowserResult(url=url, title="Sample", extracted_content="Enable JavaScript",
                              acquisition={"format": "html", "network_call_count": 1})]

    def offline(self, url, **kwargs):
        kwargs["on_request"]()
        n = int(url.rsplit("/", 1)[-1])
        html = f"""<html><head><title>Sample</title></head><body><article></article>
        <script>
        const old = localStorage.getItem('run') || 'isolated';
        localStorage.setItem('run', 'reused');
        document.querySelector('article').innerText =
            old + ' sample {n}. ' + 'Observed queue depth during testing. '.repeat(30);
        </script></body></html>"""
        return SimpleNamespace(status=200, url=url, headers={"content-type": "text/html"}, body=html.encode())

    monkeypatch.setattr("app.organization_corpus.read_corpus_source", pinned)
    monkeypatch.setattr("app.security.egress._resolve_host_ips", lambda *_: ["93.184.216.34"])
    monkeypatch.setattr(HttpReader, "read", offline)
    monkeypatch.setattr(BrowserAgent, "_launch_chromium", observe)
    return launches


def test_three_single_source_workers_share_one_browser_and_release_it(rendered_pages):
    psutil = pytest.importorskip("psutil")
    process = psutil.Process()
    existing = {child.pid for child in process.children(recursive=True)}
    barrier = threading.Barrier(3, timeout=15)

    def consume(n, control):
        barrier.wait()
        return read_page(n, control, calls=n + 3)

    def sample():
        size = 0
        names = Counter()
        for child in process.children(recursive=True):
            if child.pid in existing:
                continue
            try:
                size += child.memory_info().rss
                names[child.name()] += 1
            except psutil.Error:
                pass
        return round(size / 2**20), dict(names)

    async def exercise():
        control = execution_control.ExecutionControl("research", "owner", "run")
        jobs = asyncio.gather(*(asyncio.to_thread(consume, n, control) for n in range(3)))
        peak = (0, {})
        while not jobs.done():
            peak = max(peak, sample(), key=lambda s: s[0])
            await asyncio.wait([jobs], timeout=.05)
        results = await jobs
        remaining = sample()
        print(f"child peak MiB and processes {peak}, after reads {remaining}")
        for n, (page, attempts) in enumerate(results):
            assert f"isolated sample {n}." in page.extracted_content
            assert [item["call_count"] for item in attempts] == [1, 1]
            assert attempts[-1]["remaining_request_allowance"] == n + 1
        assert not control._closers
        assert not any(browser.is_connected() for browser in rendered_pages)
        assert not remaining[1]
        assert len(rendered_pages) == 1

    asyncio.run(exercise())


def test_separate_executions_never_share_browser(rendered_pages):
    async def exercise():
        controls = [execution_control.ExecutionControl("research", "owner", str(n)) for n in range(2)]
        pages = await asyncio.gather(*(asyncio.to_thread(read_page, n, c) for n, c in enumerate(controls)))
        assert all(f"isolated sample {n}." in page.extracted_content for n, (page, _) in enumerate(pages))
        assert len(rendered_pages) == 2
        assert not any(browser.is_connected() for browser in rendered_pages)

    asyncio.run(exercise())


def test_worker_waiting_for_a_slot_cannot_spend_more_time_or_requests(monkeypatch, rendered_pages):
    settings = SimpleNamespace(browser=BrowserAgent().cfg.model_copy(update={"pool_size": 1}))
    monkeypatch.setattr("app.agents.browser.get_settings", lambda: settings)
    waiting, release = threading.Event(), threading.Event()
    reads = []

    def delayed(self, url, **kwargs):
        kwargs["on_request"]()
        reads.append(url)
        waiting.set()
        assert release.wait(10)
        raise OSError("source unavailable")

    monkeypatch.setattr(HttpReader, "read", delayed)

    async def exercise():
        control = execution_control.ExecutionControl("research", "owner", "run")
        first = asyncio.create_task(asyncio.to_thread(read_page, 1, control))
        try:
            assert await asyncio.to_thread(waiting.wait, 10)
            with pytest.raises(TimeoutError):
                await asyncio.to_thread(read_page, 2, control, timeout=.2)
        finally:
            release.set()
            page, attempts = await first
        assert page.acquisition["rendering_gap"] == "rendered_source_text_unavailable"
        assert attempts[-1]["status"] == "failed"
        assert reads == ["https://research.example.org/1"]
        assert not rendered_pages and not control._closers

    asyncio.run(exercise())


def test_cancel_closes_each_live_context_and_does_not_return_evidence(monkeypatch, rendered_pages):
    async def exercise():
        control = execution_control.ExecutionControl("research", "owner", "run")
        loop, active = asyncio.get_running_loop(), [asyncio.Event(), asyncio.Event()]

        async def hold(self, page, url, **kwargs):
            assert execution_control.current_control() is control
            event = active[int(url.rsplit("/", 1)[-1])]
            loop.call_soon_threadsafe(event.set)
            await page.wait_for_event("close", timeout=10000)
            execution_control.check_execution()

        monkeypatch.setattr(BrowserAgent, "_navigate_with_retry", hold)
        jobs = asyncio.gather(*(asyncio.to_thread(read_page, n, control) for n in range(2)),
                              return_exceptions=True)
        try:
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in active)), timeout=20)
        finally:
            control.stop("execution_canceled")
            results = await asyncio.wait_for(jobs, timeout=15)
        assert all(isinstance(value, ExecutionCanceled) for value in results)
        assert len(rendered_pages) == 1 and not rendered_pages[0].is_connected()
        assert not control._closers

    asyncio.run(exercise())
