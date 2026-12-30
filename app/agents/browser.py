"""
受控网页取证：读取、滚动及提取正文、表格和页面元数据。

主流程在原根期限和调用份额内运行公开HTTP网关，记录实际请求。
浏览入口不调用页面分析模型；综合、下一步规划及事实核对由根角色负责。
旧PageAnalyzer辅助类未接入取证通道，不能视为已计量的研究工作流。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import contextmanager
from datetime import UTC,datetime
from typing import TYPE_CHECKING, Any, ClassVar

from playwright.async_api import Error as PlaywrightError

from app.config import get_settings
from app.bibliography import bibtex_entries
from app.graph.state import BrowserResult, Citation, PageType, PlanStep
from app.channels.models import ChannelError
from app.tools.public_browser import PublicBrowserGateway
from app.workflow_errors import ExecutionControlSignal

if TYPE_CHECKING:
    from playwright.async_api import Browser, Page, Playwright

logger = logging.getLogger(__name__)


class _ConcurrentRenderer:
    """One short-lived Chromium owner for overlapping synchronous DAG reads."""

    def __init__(self):
        self.runtime = BrowserAgent()
        self.readers = 0
        # The calling workers may already occupy every slot in the graph
        # loop's executor. Gateway HTTP work needs its own available workers.
        self.loop = asyncio.new_event_loop()
        self.stop = asyncio.Event()
        self.thread = threading.Thread(target=self._serve, name="adrs-source-renderer")
        self.thread.start()

    def _serve(self):
        async def serve():
            try:
                await self.stop.wait()
            finally:
                await self.runtime._cleanup_browser()

        with asyncio.Runner(loop_factory=lambda: self.loop) as runner:
            runner.run(serve())


_renderers = {}
_render_lock = threading.Lock()


@contextmanager
def _execution_renderer(control):
    # The live execution object, not a URL or a caller-supplied task id, is
    # the capability. No browser survives the last overlapping request.
    with _render_lock:
        renderer = _renderers.get(control)
        if renderer is None:
            renderer = _renderers[control] = _ConcurrentRenderer()
        renderer.readers += 1
    try:
        yield renderer
    finally:
        with _render_lock:
            renderer.readers -= 1
            last = renderer.readers == 0
            if last:
                del _renderers[control]
        if last:
            renderer.loop.call_soon_threadsafe(renderer.stop.set)
            renderer.thread.join()


# ==============================================================
# URL Discovery - Query to URL
# ==============================================================

class URLDiscovery:
    """
    将自然语言查询转换为可访问的 URL。

    这是 Browser Use 的第一步：用户给的是查询，Agent 需要找到正确的页面。
    """

    SEARCH_ENGINES: ClassVar[list[str]] = [
        "https://www.google.com/search?q={q}&hl=zh-CN",
        "https://www.bing.com/search?q={q}&ensearch=1",
        "https://duckduckgo.com/?q={q}&ia=web",
        "https://search.yahoo.com/search?p={q}",
    ]

    WIKI_TEMPLATE = "https://en.wikipedia.org/wiki/{topic}"
    ZHIHU_TEMPLATE = "https://www.zhihu.com/search?type=content&q={topic}"

    def __init__(self):
        self.search_engine = self.SEARCH_ENGINES[0]

    def query_to_search_url(self, query: str, lang: str = "zh-CN") -> str:
        """
        将查询转换为搜索引擎 URL。
        """
        q_encoded = self._encode_query(query)
        url = self.search_engine.format(q=q_encoded)
        if lang == "zh-CN":
            url = url.replace("hl=en", "hl=zh-CN")
        return url

    def query_to_wiki_url(self, topic: str) -> str:
        """将主题转换为 Wikipedia URL。"""
        return self.WIKI_TEMPLATE.format(topic=self._encode_query(topic))

    def query_to_zhihu_url(self, topic: str) -> str:
        """将主题转换为知乎搜索 URL。"""
        return self.ZHIHU_TEMPLATE.format(topic=self._encode_query(topic))

    def _encode_query(self, query: str) -> str:
        """URL 编码，支持中文。"""
        import urllib.parse
        return urllib.parse.quote(query, safe="")


# ==============================================================
# Smart Scroller - 动态内容加载
# ==============================================================

class SmartScroller:
    """
    智能滚动控制器。

    问题：很多网页是无限滚动加载（Twitter/知乎/微博）。
    解决方案：
    1. 检测页面滚动区域
    2. 滚动直到无新内容加载
    3. 检测"加载更多"按钮并点击
    4. 防止无限循环（最大滚动次数）
    """

    def __init__(self, max_scrolls: int = 10):
        self.max_scrolls = max_scrolls
        self.scroll_delay_ms = 800  # 等待内容加载

    async def auto_scroll(
        self,
        page: Page,
        target_content_type: str = "article",
    ) -> dict[str, Any]:
        """
        自动滚动页面直到内容加载完成。

        返回: {
            "scroll_count": 滚动次数,
            "new_content_loaded": 是否加载了新内容,
            "reached_bottom": 是否到达底部,
            "loaded_more_button": 是否点击了加载更多,
        }
        """

        stats = {
            "scroll_count": 0,
            "new_content_loaded": False,
            "reached_bottom": False,
            "loaded_more_button": False,
        }

        last_height = 0

        for i in range(self.max_scrolls):
            # 获取当前页面高度
            try:
                current_height = await page.evaluate("document.body.scrollHeight")
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                break

            # 检测是否有新内容
            if current_height > last_height:
                stats["new_content_loaded"] = True

            # 滚动到页面底部
            try:
                await page.evaluate(
                    "window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})"
                )
                await asyncio.sleep(self.scroll_delay_ms / 1000)
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                break

            stats["scroll_count"] += 1
            last_height = current_height

            # 检查是否到达底部
            try:
                at_bottom = await page.evaluate(
                    "(window.innerHeight + window.scrollY) >= document.body.scrollHeight - 100"
                )
                if at_bottom:
                    stats["reached_bottom"] = True
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                pass

            # 点击"加载更多"按钮
            more_button = await self._find_load_more_button(page)
            if more_button:
                try:
                    await more_button.click(timeout=3000)
                    await asyncio.sleep(1.0)
                    stats["loaded_more_button"] = True
                    logger.info(f"Clicked 'load more' button, scroll {i+1}")
                except ExecutionControlSignal:
                    raise
                except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                    pass

            # 如果到达底部且没有加载更多按钮，停止
            if stats["reached_bottom"] and not more_button:
                break

        return stats

    async def _find_load_more_button(self, page: Page):
        """查找并返回"加载更多"按钮。"""
        from playwright.async_api import TimeoutError

        button_selectors = [
            "button:has-text('加载更多')",
            "button:has-text('Load More')",
            "button:has-text('Load more')",
            "button:has-text('查看更多')",
            "button:has-text('Read More')",
            "[class*='load-more']",
            "[class*='loadmore']",
            "[class*='show-more']",
            "[data-action='load-more']",
        ]

        for selector in button_selectors:
            try:
                btn = await page.query_selector(selector)
                if btn and await btn.is_visible():
                    return btn
            except TimeoutError:
                continue
        return None

    async def find_and_click_target(
        self,
        page: Page,
        target_text: str,
    ) -> bool:
        """
        在页面内搜索并点击包含目标文本的元素。

        用于：翻页、展开评论、点击相关链接等。
        """
        # 查找包含文本的链接/按钮
        selectors = [
            f"a:has-text('{target_text}')",
            f"button:has-text('{target_text}')",
            f"span:has-text('{target_text}')",
        ]

        for selector in selectors:
            try:
                el = await page.query_selector(selector)
                if el and await el.is_visible():
                    await el.click(timeout=3000)
                    await asyncio.sleep(0.5)
                    return True
            except ExecutionControlSignal:
                raise
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                continue

        return False


# ==============================================================
# Structured Data Extractor
# ==============================================================

class StructuredExtractor:
    """
    从网页中提取结构化数据。

    支持：表格、JSON-LD、列表、评论、报价等。
    """

    async def extract_all(self, page: Page) -> dict[str, Any]:
        """
        提取页面中所有可用的结构化数据。
        """
        results = {}

        results["tables"] = await self.extract_tables(page)
        results["lists"] = await self.extract_lists(page)
        results["json_ld"] = await self.extract_json_ld(page)
        results["metadata"] = await self.extract_metadata(page)
        results["links"] = await self.extract_links(page)

        return results

    async def extract_tables(self, page: Page) -> list[list[str]]:
        """提取页面中的所有表格。"""
        tables = []
        try:
            table_elements = await page.query_selector_all("table")
            for table in table_elements[:5]:  # 最多 5 个表
                rows = await table.query_selector_all("tr")
                table_data = []
                for row in rows[:20]:  # 最多 20 行
                    cells = await row.query_selector_all("th, td")
                    row_data = []
                    for cell in cells[:10]:  # 最多 10 列
                        text = await cell.inner_text()
                        row_data.append(text.strip())
                    if row_data:
                        table_data.append(row_data)
                if table_data:
                    tables.append(table_data)
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError) as e:
            logger.warning(f"Table extraction failed: {e}")
        return tables

    async def extract_lists(self, page: Page) -> list[str]:
        """提取有序和无序列表内容。"""
        items = []
        try:
            for tag in ["ul", "ol"]:
                elements = await page.query_selector_all(f"{tag} li")
                for el in elements[:50]:
                    text = (await el.inner_text()).strip()
                    if text and len(text) > 5:
                        items.append(text)
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
            pass
        return items[:30]  # 最多 30 项

    async def extract_json_ld(self, page: Page) -> list[dict]:
        """提取 JSON-LD 结构化数据。"""
        json_lds = []
        try:
            scripts = await page.query_selector_all('script[type="application/ld+json"]')
            for script in scripts[:5]:
                content = await script.inner_text()
                import json
                try:
                    data = json.loads(content)
                    if isinstance(data, dict):
                        json_lds.append(data)
                    elif isinstance(data, list):
                        json_lds.extend([d for d in data if isinstance(d, dict)])
                except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                    pass
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
            pass
        return json_lds

    async def extract_metadata(self, page: Page) -> dict[str, str]:
        """提取页面元数据（SEO 信息）。"""
        metadata = {}
        meta_tags = [
            ("description", 'meta[name="description"]'),
            ("keywords", 'meta[name="keywords"]'),
            ("author", 'meta[name="author"]'),
            ("og:title", 'meta[property="og:title"]'),
            ("og:description", 'meta[property="og:description"]'),
            ("article:published_time", 'meta[property="article:published_time"]'),
            ('article:modified_time','meta[property="article:modified_time"]'),
            ('event:start_time','meta[property="event:start_time"]'),
            ('citation_title', 'meta[name="citation_title"]'),
            ('citation_date', 'meta[name="citation_date"]'),
            ('citation_publication_date', 'meta[name="citation_publication_date"]'),
            ('citation_conference_title', 'meta[name="citation_conference_title"]'),
            ('citation_journal_title', 'meta[name="citation_journal_title"]'),
            ('citation_doi', 'meta[name="citation_doi"]'),
        ]
        for name, selector in meta_tags:
            try:
                el = await page.query_selector(selector)
                if el:
                    content = await el.get_attribute("content")
                    if content:
                        metadata[name] = content
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                continue
        return metadata

    async def extract_bibliography(self, page: Page) -> str:
        """Preserve publisher bibliography text, including hidden citation panels."""
        blocks = []
        seen = set()
        for element in (await page.query_selector_all('pre, code, textarea, [class*="bibtex"], [id*="bibtex"]'))[:30]:
            value = (await element.text_content() or '').strip()
            for entry in bibtex_entries(value):
                identity = ' '.join(entry.split())
                if len(entry) <= 3000 and identity not in seen:
                    seen.add(identity)
                    blocks.append(entry)
            if len(blocks) >= 3:
                break
        return '\n\n'.join(blocks)

    async def extract_links(self, page: Page) -> list[dict[str, str]]:
        """提取所有外链（用于页面链式导航）。"""
        links = []
        try:
            anchors = await page.query_selector_all("a[href]")
            for a in anchors[:50]:
                href = await a.get_attribute("href")
                text = (await a.inner_text()).strip()
                if href and len(text) > 3:
                    links.append({"href": href, "text": text})
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
            pass
        return links


# ==============================================================
# Page Analyzer - 理解页面内容
# ==============================================================

class PageAnalyzer:
    """
    分析页面内容，理解结构并决定提取策略。

    这是 Browser Use 的核心：不是硬编码提取规则，
    而是让 AI 理解页面结构后决定如何提取。
    """

    def __init__(self):
        from app.config import get_settings
        settings = get_settings()
        self.model = settings.llm.model
        self._client = None

    @property
    def client(self):
        if self._client is None:
            from app.llm_client import create_llm_client, get_llm_model
            self._client = create_llm_client()
            self.model = get_llm_model()
        return self._client

    async def analyze_and_plan(
        self,
        page_content: str,
        user_query: str,
    ) -> dict[str, Any]:
        """Deprecated unbudgeted page LLM helper; root Analyst owns page synthesis."""
        raise ValueError("page_model_analysis_belongs_to_root_analyst")


# ==============================================================
# Main Browser Agent
# ==============================================================

class BrowserAgent:
    """
    兼容既有工具名称的受控读取器，支持三级文字提取及页面结构。
    根入口显式传入原调用份额／期限，完成后关闭自己的浏览资源。
    """

    def __init__(self):
        settings = get_settings()
        self.cfg = settings.browser
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._semaphore = asyncio.Semaphore(self.cfg.pool_size)
        self._init_lock = asyncio.Lock()
        self._url_discovery = URLDiscovery()
        self._scroller = SmartScroller()
        self._extractor = StructuredExtractor()

    async def _launch_chromium(self, playwright: Playwright) -> Browser:
        # Playwright resolves its own bundled build and known stable channels.
        # Never run arbitrary executables from PATH or a stale browser cache.
        channels: list[str | None] = [None]
        if self.cfg.headless:
            channels.append("chromium")  # Full matching build, if only the shell is missing.
        channels.extend(("msedge", "chrome"))
        missing_bundle: PlaywrightError
        for channel in channels:
            try:
                browser = await playwright.chromium.launch(
                    channel=channel,
                    headless=self.cfg.headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--disable-dev-shm-usage",
                        "--no-sandbox",
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    ],
                )
            except PlaywrightError as exc:
                # Playwright exposes missing executables via its general Error type.
                # Fail closed for permission, policy, timeout and startup errors.
                message = str(exc).removeprefix("BrowserType.launch: ")
                missing_prefix = (
                    f"Chromium distribution '{channel}' is not found at "
                    if channel in ("msedge", "chrome")
                    else "Executable doesn't exist at "
                )
                if not message.startswith(missing_prefix):
                    raise
                if channel is None:
                    missing_bundle = exc
                continue
            logger.info("Browser Agent: Playwright browser initialized (%s)", channel or "bundled")
            return browser
        raise missing_bundle

    @staticmethod
    async def _finish_lifecycle(action):
        """Finish acquiring or releasing the driver before propagating cancellation."""
        task = asyncio.create_task(action)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Shield alone would abandon a driver that starts after the caller
            # has timed out. Keep ownership even across a second cancellation.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    # A failed start must not convert an outer cancellation
                    # into an ordinary page error and let the sweep proceed.
                    break
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    logger.warning("Browser lifecycle failed during cancellation: %s", type(error).__name__)
            raise

    async def _ensure_browser(self) -> Browser:
        """Reuse the sweep's browser while it is connected."""
        async with self._init_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            if self._browser is not None or self._playwright is not None:
                await self._finish_lifecycle(self._release_browser())

            async def start_driver():
                from playwright.async_api import async_playwright
                self._playwright = await async_playwright().start()

            try:
                await self._finish_lifecycle(start_driver())
                # Chromium launch itself remains cancellable. The owned driver
                # can terminate a child even before a Browser handle is returned.
                self._browser = await self._launch_chromium(self._playwright)
                return self._browser
            except BaseException:
                await self._finish_lifecycle(self._release_browser())
                raise

    async def _cleanup_browser(self) -> None:
        """Serialize shutdown with launches and other shutdown requests."""
        async def close():
            async with self._init_lock:
                await self._release_browser()
        await self._finish_lifecycle(close())

    async def _release_browser(self) -> None:
        """Called under the lifecycle lock. Detach both handles exactly once."""
        browser, self._browser = self._browser, None
        driver, self._playwright = self._playwright, None
        try:
            if browser is not None:
                await browser.close()
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError) as exc:
            logger.warning("Browser cleanup error: %s", exc)
        finally:
            if driver is not None:
                try:
                    await driver.stop()
                except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError) as exc:
                    logger.warning("Playwright cleanup error: %s", exc)

    # ==============================================================
    # CORE BROWSER USE METHODS
    # ==============================================================

    async def open_and_browse(
        self,
        query_or_url: str,
        user_query: str,
        extraction_level: str = "deep",
        max_chars: int = 8000,
        analyze_page: bool = False,
        max_calls:int=64,
        timeout_seconds:float=45,
        *,
        _runtime: BrowserAgent | None = None,
    ) -> BrowserResult:
        """
        主入口：接收查询或 URL，执行完整的 Browser Use 流程。

        Step 1 OPEN  - 如果是查询，先转换为 URL
        Step 2 SCROLL - 智能滚动加载内容
        Step 3 EXTRACT - 结构化数据提取
        综合与规划由根Analyst／Planner接收保留资料后执行。

        Args:
            query_or_url: 搜索查询或直接 URL
            user_query: 原始研究目标（用于 AI 分析）
            extraction_level: snippet / skim / deep
            max_chars: 最大字符数

        Returns:
            BrowserResult with full extraction
        """
        if analyze_page:raise ValueError('page_model_analysis_belongs_to_root_analyst')
        start_time = time.time()
        request_started_at=datetime.now(UTC).isoformat()
        context = None
        completed=False
        gateway = PublicBrowserGateway(timeout=timeout_seconds,max_requests=max_calls)

        try:
            # ===== STEP 1: OPEN =====
            url = self._resolve_target(query_or_url)
            url = await gateway.prepare(url)
            browser = await (_runtime or self)._ensure_browser()
            context = await gateway.new_context(browser)
            page = await context.new_page()
            logger.info(f"Browser Use Step 1 OPEN: {url}")

            await self._navigate_with_retry(page, url)
            page_type = await self._classify_page(page, url)

            # ===== STEP 2: SCROLL =====
            if page_type in (PageType.NEWS_ARTICLE, PageType.TECHNICAL, PageType.GENERAL):
                scroll_stats = await self._scroller.auto_scroll(
                    page,
                    target_content_type="article",
                )
                logger.info(f"Browser Use Step 2 SCROLL: scrolls={scroll_stats['scroll_count']}, "
                            f"bottom={scroll_stats['reached_bottom']}")

            # ===== STEP 3: EXTRACT =====
            extraction_method = {
                "snippet": self._extract_snippet,
                "skim": self._extract_skim,
                "deep": self._extract_deep,
            }.get(extraction_level, self._extract_skim)

            content = await extraction_method(page, max_chars)
            title = await page.title() or url

            structured = await self._extractor.extract_all(page)
            bibliography = await self._extractor.extract_bibliography(page)
            metadata = structured.get('metadata', {})
            publication_metadata = '\n'.join(f'{key}: {value}' for key, value in metadata.items()
                if key.startswith('citation_') or key == 'article:published_time')
            source_fields = '\n\n'.join(part for part in (bibliography, publication_metadata) if part)
            if source_fields:
                content = source_fields[:4000] + '\n\n' + content
            structured.get("tables", [])

            # ===== STEP 4: ANALYZE =====
            analysis = {
                'page_type':page_type.value,'confidence':0.0,'key_information':[],
                'model_analysis':'not_requested'}
            logger.info(f"Browser Use Step 4 ANALYZE: type={analysis.get('page_type')}, "
                        f"confidence={analysis.get('confidence')}")

            # 构建 Citation
            from app.channels.execution import public_url
            url=page.url
            public_url(url)
            citation = Citation(
                source_url=url,
                source_title=title,
                source_type="web",
                extracted_evidence=content[:500],
                relevance_score=0.8,
            )

            elapsed_ms = int((time.time() - start_time) * 1000)

            logger.info(f"Browser Use complete: {url} in {elapsed_ms}ms, "
                        f"{len(content)} chars, {analysis.get('page_type')}")

            completed=True
            from app.external_evidence import source_time_declarations
            response_headers=gateway.primary_response.headers if gateway.primary_response else {}
            return BrowserResult(
                url=url,
                page_type=page_type,
                title=title,
                extracted_content=content[:max_chars],
                citations=[citation.source_url],
                extraction_level=extraction_level,
                tokens_estimate=len(content) // 4,
                citation=citation.source_url,
                channel='web',backend='public-browser',
                collected_at=datetime.now(UTC).isoformat(),
                acquisition={'format':'html','coverage':'page_text','truncated':len(content)>max_chars,
                    'requested_url':query_or_url,'final_url':url,'page_metadata':metadata,
                    'table_count':len(structured.get('tables',[])),
                    'source_fetched_at':request_started_at,
                    'source_etag':response_headers.get('etag'),'source_last_modified':response_headers.get('last-modified'),
                    'source_cache_control':', '.join(gateway.cache_controls),'source_expires':response_headers.get('expires'),
                    'source_time_declarations':source_time_declarations(metadata,response_headers),
                    'http_headers_scope':'initial_main_document_cache_controls_include_observed_resources',
                    'text_scope':'controlled_rendered_page_text_may_include_dynamic_content',
                    'metadata_status':'page_declarations_not_independently_verified'},
            )

        except ExecutionControlSignal:
            raise
        except (ChannelError, OSError, PlaywrightError, RuntimeError, TypeError, ValueError) as e:
            gateway.failure_diagnostics=getattr(e,'diagnostics',{})
            gateway.failure_category=getattr(e,'category',None)
            logger.error(f"Browser Use failed for {query_or_url}: {e}")
            return self._fallback_result(query_or_url, error_message=str(e))
        finally:
            try:
                if context is not None:await context.close()
            finally:
                gateway.close()
                self.last_channel_attempts=[{'channel':'web','backend':'public-browser','call_count':gateway.budget.used,
                    'error_category':getattr(gateway,'failure_category',None),
                    'diagnostics':getattr(gateway,'failure_diagnostics',{}),
                    'status':'success' if completed else 'failed',
                    'result_count':int(completed),'remaining_request_allowance':max(0,gateway.budget.max_calls-gateway.budget.used)}]

    async def _navigate_with_retry(
        self,
        page: Page,
        url: str,
        retries: int = 2,
    ) -> None:
        """Navigate with retry logic."""
        from playwright.async_api import TimeoutError

        for attempt in range(retries + 1):
            try:
                response = await page.goto(
                    url,
                    timeout=self.cfg.navigation_timeout,
                    wait_until="domcontentloaded",
                )
                if response and response.status < 500:
                    return
                logger.warning(f"HTTP {response.status if response else 'None'}, retry {attempt+1}")
            except TimeoutError:
                logger.warning(f"Navigation timeout, retry {attempt+1}")
            except ExecutionControlSignal:
                raise
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError) as e:
                logger.warning(f"Navigation error: {e}, retry {attempt+1}")

            if attempt < retries:
                await asyncio.sleep(1)

    def _resolve_target(self, query_or_url: str) -> str:
        """
        将输入解析为 URL。

        规则：
        - 已经是 URL → 直接返回
        - 是搜索查询 → 使用搜索引擎
        - 是主题词 → 使用 Wikipedia
        """
        if query_or_url.startswith(("http://", "https://")):
            return query_or_url

        # 包含空格但不以 http 开头 → 可能是查询或主题
        return self._url_discovery.query_to_search_url(query_or_url)

    async def _classify_page(self, page: Page, url: str) -> PageType:
        """基于 URL 和页面内容分类页面类型。"""
        url_lower = url.lower()

        if any(kw in url_lower for kw in ["news", "article", "blog", "post"]):
            return PageType.NEWS_ARTICLE
        if any(kw in url_lower for kw in ["github.com", "readthedocs", "stackoverflow",
                                           "stackoverflow", "wiki", "docs"]):
            return PageType.TECHNICAL
        if any(kw in url_lower for kw in ["google.com/search", "bing.com/search",
                                           "baidu.com/search", "duckduckgo"]):
            return PageType.SEARCH_RESULT
        if any(kw in url_lower for kw in ["zhihu.com", "weibo.com",
                                           "twitter.com", "x.com"]):
            return PageType.SOCIAL

        return PageType.GENERAL

    # ==============================================================
    # Extraction Methods
    # ==============================================================

    async def _extract_snippet(self, page: Page, max_chars: int) -> str:
        """Snippet: 仅使用 meta 标签，快速低 token。"""
        snippets: list[str] = []

        meta_fields = [
            'meta[name="description"]',
            'meta[property="og:title"]',
            'meta[property="og:description"]',
            'meta[name="keywords"]',
        ]

        for selector in meta_fields:
            try:
                el = await page.query_selector(selector)
                if el:
                    content = await el.get_attribute("content")
                    if content:
                        snippets.append(content.strip())
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                continue

        return " | ".join(snippets)[:max_chars]

    async def _extract_skim(self, page: Page, max_chars: int) -> str:
        """Skim: 提取主要内容段落。"""
        content_parts: list[str] = []

        selectors = [
            "article p", "main p", ".content p", "#content p",
            ".post-content p", ".article-content p", ".entry-content p",
            "div[class*='content'] p",
        ]

        for selector in selectors:
            try:
                elements = await page.query_selector_all(selector)
                for el in elements[:15]:
                    text = (await el.inner_text()).strip()
                    if len(text) > 50:
                        content_parts.append(text)
                        if sum(len(p) for p in content_parts) > max_chars:
                            break
                if content_parts:
                    break
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                continue

        # 降级：提取 body 文本
        if not content_parts:
            try:
                body = await page.query_selector("body")
                if body:
                    text = await body.inner_text()
                    content_parts = [text[:max_chars]]
            except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
                pass

        result = "\n\n".join(content_parts)
        return result[:max_chars]

    async def _extract_deep(self, page: Page, max_chars: int) -> str:
        """Deep: single-evaluate DOM extraction avoiding N+1 CDP round-trips (PRF-08)."""
        try:
            parts = await page.evaluate(
                """() => {
                    const out = [];
                    const headings = document.querySelectorAll('h1, h2, h3, h4');
                    for (let i = 0; i < Math.min(headings.length, 20); i++) {
                        const h = headings[i];
                        const t = (h.innerText || '').trim();
                        if (t.length > 3) {
                            const lvl = Math.min(parseInt(h.tagName.slice(1), 10) || 2, 4);
                            out.push('#'.repeat(lvl) + ' ' + t);
                        }
                    }
                    let paras = document.querySelectorAll('article p, main p, .content p, #content p, .mw-parser-output p');
                    if (!paras.length) paras = document.querySelectorAll('p');
                    for (let i = 0; i < Math.min(paras.length, 60); i++) {
                        const t = (paras[i].innerText || '').trim();
                        if (t.length > 30) out.push(t);
                    }
                    const items = document.querySelectorAll('ul li, ol li');
                    for (let i = 0; i < Math.min(items.length, 40); i++) {
                        const t = (items[i].innerText || '').trim();
                        if (t.length > 10) out.push('- ' + t);
                    }
                    return out;
                }"""
            )
            if parts:
                return "\n\n".join(parts)[:max_chars]
        except ExecutionControlSignal:
            raise
        except (OSError, PlaywrightError, RuntimeError, TypeError, ValueError):
            pass
        return await self._extract_skim(page, max_chars)

    def _fallback_result(self, url: str, error_message: str | None = None) -> BrowserResult:
        """提取失败时的降级结果。"""
        return BrowserResult(
            url=url,
            page_type=PageType.GENERAL,
            title=url,
            extracted_content="",
            citations=[],
            extraction_level="snippet",
            tokens_estimate=0,
            citation=url,
            error_message=error_message,
        )

    # ==============================================================
    # Entry Points
    # ==============================================================

    def execute_browse(self, query: str, *, owner_id: str | None = None, max_calls: int = 8, timeout_seconds: float = 90, analyze_page: bool = False,force_browser:bool=False) -> list[BrowserResult]:
        """同步入口：供 DAG executor 调用。"""
        from app.channels import ChannelService, CollectionRequest
        from app.channels.catalog import route_query
        channel, operation, value = route_query(query)
        self.last_channel_attempts = []
        if not force_browser and operation == "read" and (channel != "web" or query.startswith("web:")):
            result = ChannelService(owner_id).collect(CollectionRequest(channel=channel, operation="read", query=value), max_calls=max_calls, timeout_seconds=timeout_seconds)
            self.last_channel_attempts = [a.model_dump() for a in result.attempts]
            if not result.items:
                return [self._fallback_result(value, error_message=result.attempts[-1].error_category if result.attempts else "empty_content")]
            return [BrowserResult(url=i.url, title=i.title, extracted_content=i.content,
                                  acquisition={'data_governance':i.data_governance},
                                  citations=[i.url], citation=i.url, extraction_level="deep",
                                  channel=i.channel, backend=i.backend, collected_at=i.collected_at)
                    for i in result.items]
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError('await_async_browse_in_running_event_loop')

        from app.execution_control import current_control
        control = current_control()
        deadline = time.monotonic() + timeout_seconds

        async def invoke(runtime=None):
            try:
                async with asyncio.timeout(max(0, deadline - time.monotonic())):
                    return await self._async_browse(query, analyze_page=analyze_page, max_calls=max_calls,
                                                    timeout_seconds=timeout_seconds, runtime=runtime, deadline=deadline)
            finally:
                if runtime is None:
                    await self._cleanup_browser()

        if force_browser and control and owner_id and str(owner_id) == control.binding["owner_id"]:
            with _execution_renderer(control) as renderer:
                return asyncio.run_coroutine_threadsafe(invoke(renderer.runtime), renderer.loop).result()
        return asyncio.run(invoke())

    def execute(self, plan_steps: list[PlanStep]) -> list[BrowserResult]:
        """多步入口：处理 PlanStep 列表。"""
        from app.config import get_settings
        get_settings()
        results: list[BrowserResult] = []

        for step in plan_steps:
            query = step.target_query or step.query
            if query:
                results.extend(self.execute_browse(query))

        return results

    async def _async_browse(self, query: str, *, analyze_page: bool = False, max_calls: int = 64,
                            timeout_seconds: float = 45, runtime: BrowserAgent | None = None,
                            deadline: float | None = None) -> list[BrowserResult]:
        """异步执行。"""
        async with (runtime or self)._semaphore:
            if deadline is not None:
                timeout_seconds = deadline - time.monotonic()
                if timeout_seconds <= 0:
                    raise TimeoutError("browser_read_deadline")
            result = await self.open_and_browse(
                query_or_url=query,
                user_query=query,
                extraction_level="deep",
                max_chars=self.cfg.deep_max_chars,
                analyze_page=analyze_page,
                max_calls=max_calls,timeout_seconds=timeout_seconds,
                _runtime=runtime,
            )
            return [result]

    async def browse_multiple(
        self,
        queries: list[str],
        parallel: bool = True,
    ) -> list[BrowserResult]:
        """
        并行/顺序浏览多个查询。

        Args:
            queries: URL 或搜索查询列表
            parallel: 是否并行执行（使用浏览器池）
        """
        if parallel:
            tasks = [self.open_and_browse(q, q) for q in queries]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            return [r for r in results if isinstance(r, BrowserResult)]
        else:
            results: list[BrowserResult] = []
            for q in queries:
                r = await self.open_and_browse(q, q)
                results.append(r)
            return results
