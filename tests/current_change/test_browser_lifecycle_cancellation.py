"""Exercise browser ownership through reads with no network or subprocesses."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.agents import browser as module


class LocalGateway:
    def __init__(self, *, timeout, max_requests):
        self.budget = NS(used=1, max_calls=max_requests)
        self.cache_controls = []
        self.primary_response = None

    async def prepare(self, url):
        return url

    async def new_context(self, browser):
        if not browser.is_connected():
            raise RuntimeError("browser disconnected")
        page = NS(title=AsyncMock(return_value="Document"), body=f"page from browser {browser.number}")

        async def goto(url, **options):
            page.url = url
            return NS(status=200)

        page.goto = goto
        return NS(new_page=AsyncMock(return_value=page), close=AsyncMock())

    def close(self):
        pass


@pytest.fixture
def local_browser(monkeypatch):
    gate = NS(stage=None, entered=asyncio.Event(), resume=asyncio.Event(), drivers=[])

    async def pause(stage):
        if gate.stage == stage:
            gate.entered.set()
            await gate.resume.wait()

    class Driver:
        async def start(self):
            await pause("start_error")
            if gate.stage == "start_error":
                raise RuntimeError("driver unavailable")
            gate.drivers.append(self)
            self.number = len(gate.drivers)
            self.stops = 0
            self.closes = 0
            self.connected = False
            self.chromium = self
            await pause("start")
            return self

        async def launch(self, **options):
            self.connected = True
            await pause("launch")
            return self

        def is_connected(self):
            return self.connected

        async def close(self):
            self.closes += 1
            await pause("close")
            self.connected = False

        async def stop(self):
            self.stops += 1
            await pause("stop")
            self.connected = False

    monkeypatch.setattr("playwright.async_api.async_playwright", Driver)
    monkeypatch.setattr(module, "PublicBrowserGateway", LocalGateway)
    monkeypatch.setattr(module, "get_settings", lambda: NS(browser=NS(
        pool_size=2, headless=True, navigation_timeout=1000)))
    agent = module.BrowserAgent()
    agent._classify_page = AsyncMock(return_value=module.PageType.SEARCH_RESULT)
    agent._extractor = NS(extract_all=AsyncMock(return_value={}), extract_bibliography=AsyncMock(return_value=""))
    agent._extract_deep = AsyncMock(side_effect=lambda page, limit: page.body)
    gate.agent = agent
    return gate


async def read(agent):
    return await agent.open_and_browse("https://example.org/paper", user_query="Fetch this document")


@pytest.mark.asyncio
async def test_driver_failure_during_cancellation_cannot_turn_a_cancelled_read_into_a_result(local_browser):
    gate = local_browser
    gate.stage = "start_error"
    first = asyncio.create_task(read(gate.agent))
    await asyncio.wait_for(gate.entered.wait(), 3)
    first.cancel()
    await asyncio.sleep(0)
    gate.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    gate.stage = None
    assert (await read(gate.agent)).extracted_content == "page from browser 1"
    await gate.agent._cleanup_browser()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["start", "launch"])
async def test_cancelled_first_read_releases_driver_and_next_read_is_usable(local_browser, stage):
    gate = local_browser
    gate.stage = stage
    first = asyncio.create_task(read(gate.agent))
    await asyncio.wait_for(gate.entered.wait(), 3)
    first.cancel()
    gate.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    abandoned, = gate.drivers
    assert abandoned.stops == 1 and not abandoned.is_connected()
    second = await read(gate.agent)
    assert second.extracted_content == "page from browser 2"
    await gate.agent._cleanup_browser()
    assert [d.stops for d in gate.drivers] == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["close", "stop"])
async def test_cancelled_cleanup_still_stops_driver_exactly_once(local_browser, stage):
    gate = local_browser
    assert (await read(gate.agent)).extracted_content == "page from browser 1"
    gate.stage = stage
    closing = asyncio.create_task(gate.agent._cleanup_browser())
    await asyncio.wait_for(gate.entered.wait(), 3)
    closing.cancel()
    gate.resume.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    await gate.agent._cleanup_browser()
    driver, = gate.drivers
    assert (driver.closes, driver.stops, driver.is_connected()) == (1, 1, False)
    assert (await read(gate.agent)).extracted_content == "page from browser 2"
    await gate.agent._cleanup_browser()


@pytest.mark.asyncio
async def test_parallel_reads_share_one_launch_and_replace_a_disconnected_instance(local_browser):
    gate = local_browser
    first, second = await asyncio.gather(read(gate.agent), read(gate.agent))
    assert first.extracted_content == second.extracted_content == "page from browser 1"
    old, = gate.drivers
    old.connected = False
    third, fourth = await asyncio.gather(read(gate.agent), read(gate.agent))
    assert third.extracted_content == fourth.extracted_content == "page from browser 2"
    await asyncio.gather(gate.agent._cleanup_browser(), gate.agent._cleanup_browser())
    assert [d.stops for d in gate.drivers] == [1, 1]
