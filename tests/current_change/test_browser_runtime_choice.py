"""Exercise the public reader offline, including the real browser gateway."""

import os
from pathlib import Path

import pytest
from playwright.async_api import BrowserType, Error

from app.agents.browser import BrowserAgent
from app.channels.execution import HttpReader, PublicResponse

URL = "https://example.org/research"


@pytest.fixture
def reads(monkeypatch):
    requests = []

    def read(self, url, *, on_request, **kwargs):
        on_request()
        requests.append(url)
        if url == URL:
            body = b"""<main><p></p></main>
              <script src="/evidence.js"></script>
              <script src="https://127.0.0.1/private.js"
                      onerror="document.title = 'Private script blocked'"></script>"""
            mime = "text/html"
        elif url == "https://example.org/evidence.js":
            body = b"document.querySelector('p').textContent = 'Runtime evidence: ' + (17 * 3) + ' samples examined.'"
            mime = "application/javascript"
        else:
            pytest.fail(f"Unexpected request to {url}")
        return PublicResponse(url, 200, {"content-type": mime}, body)

    monkeypatch.setattr(HttpReader, "read", read)
    return requests


def test_missing_bundle_renders_with_installed_browser_only_through_gateway(monkeypatch, tmp_path, reads):
    if not any(
        (Path(os.environ[root]) / exe).is_file()
        for root in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if root in os.environ
        for exe in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe")
    ):
        pytest.skip("Requires an installed Windows Edge or Chrome")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    agent = BrowserAgent()
    result, = agent.execute_browse(URL, force_browser=True, max_calls=3)
    assert "Runtime evidence: 51 samples examined." in result.extracted_content, result.error_message
    assert result.title == "Private script blocked"
    assert result.citations == [URL]
    assert reads == [URL, "https://example.org/evidence.js"]
    assert agent.last_channel_attempts[0]["call_count"] == 2


def test_launch_denied_does_not_switch_browser(monkeypatch, reads):
    launches = []

    async def denied(self, **options):
        launches.append(options)
        raise Error("BrowserType.launch: Access denied")

    monkeypatch.setattr(BrowserType, "launch", denied)
    result, = BrowserAgent().execute_browse(URL, force_browser=True)
    assert not result.extracted_content and not result.citations
    assert result.error_message == "BrowserType.launch: Access denied"
    assert len(launches) == 1
    assert reads == [URL]


def test_all_browsers_missing_preserves_original_shell_diagnostic(monkeypatch, reads):
    shell_error = "BrowserType.launch: Executable doesn't exist at /bundle/headless-shell"

    async def missing(self, *, channel=None, **options):
        if channel in (None, "chromium"):
            raise Error(shell_error if channel is None else shell_error.replace("headless-shell", "chrome"))
        raise Error(f"BrowserType.launch: Chromium distribution '{channel}' is not found at /opt/{channel}")

    monkeypatch.setattr(BrowserType, "launch", missing)
    result, = BrowserAgent().execute_browse(URL, force_browser=True)
    assert result.error_message == shell_error
    assert not result.extracted_content and not result.citations
    assert reads == [URL]
