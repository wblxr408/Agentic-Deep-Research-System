"""Exercise the actual browser fallback with offline JS, including context isolation."""
import asyncio
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.agents.browser import BrowserAgent
from app.agents.search import SearchAgent
from app.graph import compiler
from app.tools.public_browser import HttpReader
from test_wide_sweep_coverage import state


@pytest.mark.parametrize("finish", ["complete", "exception", "cancel", "no_js"])
def test_wide_sweep_owns_its_browser_and_releases_it(monkeypatch, finish):
    psutil = pytest.importorskip("psutil")
    clients, documents, live = [], [], []
    launches = []
    original = BrowserAgent._launch_chromium
    process = psutil.Process()

    def sample():
        names, size = [], 0
        for child in process.children(recursive=True):
            try:
                names.append(child.name())
                size += child.memory_info().rss
            except psutil.Error:
                pass
        return dict(Counter(names)), round(size / 2**20)

    async def launch(self, driver):
        clients.append(self)
        browser = await original(self, driver)
        launches.append(browser)
        return browser

    def read(self, url, **kw):
        kw["on_request"]()
        number = int(url.split("/")[-1])
        html = f"""<html><head><title>Trial</title></head><body><article></article>
        <script>
        const old = localStorage.getItem('sample') || 'fresh';
        localStorage.setItem('sample', 'reused');
        document.querySelector('article').innerText =
          old + ' trial {number}. ' + 'Observed queue depth during testing. '.repeat(30);
        </script></body></html>"""
        return NS(status=200, url=url, headers={"content-type": "text/html"}, body=html.encode())

    async def sweep(self, query, **kwargs):
        render = kwargs["browser_fallback"]
        if finish != "no_js":
            for position in range(0, 4 if finish == "complete" else 2, 2):
                documents.extend(await asyncio.gather(*(
                    render(f"https://research.example.org/{i}") for i in (position, position + 1))))
                live.append(sample())
        if finish == "exception":
            raise RuntimeError("discard partial sweep")
        if finish == "cancel":
            raise asyncio.CancelledError()
        return dict(evidence=[], crawl_result=NS(pages=[], failed_urls={}), discovered_urls_count=4,
                    waves_completed=1, requests_dispatched=len(documents), telemetry={"waves_completed": 1})

    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kw: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    monkeypatch.setattr("app.security.egress._resolve_host_ips", lambda *_: ["93.184.216.34"])
    monkeypatch.setattr(HttpReader, "read", read)
    monkeypatch.setattr(BrowserAgent, "_launch_chromium", launch)

    async def exercise():
        try:
            if finish == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await compiler.wide_web_sweep_node(state())
            else:
                request = state()
                request["crawl_telemetry"] = {"swept_plan_version": "prior",
                                               "browser_attempts": 2, "browser_errors": 1}
                result = await compiler.wide_web_sweep_node(request)
                if finish == "complete":
                    assert result["crawl_telemetry"]["browser_attempts"] == 4
                if finish in {"no_js", "complete"}:
                    totals = result["crawl_telemetry"]["task_totals"]
                    assert totals.get("browser_attempts") == 2 + len(documents)
                    assert totals.get("browser_errors") == 1
            remaining = sample()
            print(f"{finish} after page pairs {live}, after sweep {remaining}")
            assert len(documents) == {"complete": 4, "exception": 2, "cancel": 2, "no_js": 0}[finish]
            assert all(body and f"fresh trial {i}." in body for i, body in enumerate(documents)), documents
            assert not any(b.is_connected() for b in launches)
            assert len(launches) == (0 if finish == "no_js" else 1)
            assert all(client._playwright is None for client in clients)
        finally:
            # Also release a leaking implementation when the assertion fails.
            for client in clients:
                await client._cleanup_browser()

    asyncio.run(exercise())
