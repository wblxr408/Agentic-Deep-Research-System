"""Ordinary accounts can discover public evidence with the root's call allowance."""
import json
from urllib.parse import urlsplit

import pytest

from app.channels import ChannelService, CollectionRequest
from app.channels.models import ChannelError


class _PublicSession:
    def __init__(self, backends=None):
        self.backends = backends or []
        self.requests = []

    def read(self, owner):
        return {"configs": {"web": {"backends": self.backends}}, "history": []}

    def record(self, *args):
        pass

    def get(self, url, *, timeout, on_request):
        on_request()
        host = urlsplit(url).hostname
        self.requests.append(host)
        if host == "html.duckduckgo.com":
            raise ChannelError("access_denied")
        if host == "www.bing.com":
            raise ChannelError("timeout")
        if host == "news.google.com":
            return """<rss><channel>
            <item><title>消费品价格</title><link>https://news.google.com/rss/articles/unrelated</link></item>
            <item><title>东南大学 AI 系统论文</title><link>https://news.google.com/rss/articles/report</link></item>
            </channel></rss>"""
        if host == "api.crossref.org":
            return json.dumps({"message": {"items": [
                {"URL": "https://doi.org/10.5555/example", "title": ["Efficient AI systems"],
                 "author": [{"affiliation": [{"name": "CS Dept, Example University"}]}]},
                {"URL": "https://doi.org/10.5555/other", "title": ["Large AI systems"],
                 "author": [{"affiliation": [{"name": "Elsewhere University"}]}]},
            ]}})
        pytest.fail(f"Unexpected search destination {host}")


@pytest.fixture
def ordinary_user(monkeypatch):
    monkeypatch.setattr("app.model_scope.host_credentials_allowed", lambda: False)


def test_public_search_preserves_actual_failure_instead_of_unavailable_host_tool(ordinary_user):
    session = _PublicSession(["duckduckgo", "bing-rss", "exa-mcp"])
    result = ChannelService(store=session, http=session).collect(
        CollectionRequest(query="campus computing costs"), max_calls=3, public_search_failover=True)
    assert result.attempts[-1].error_category == "timeout"
    assert session.requests == ["html.duckduckgo.com", "www.bing.com"]
    assert result.call_count == 2


def test_publication_lookup_selects_matching_affiliation_in_three_call_budget(ordinary_user):
    session = _PublicSession()
    result = ChannelService(store=session, http=session).collect(
        CollectionRequest(query="Example University AI systems papers", required_terms=["AI"]),
        max_calls=3, public_search_failover=True)
    assert [(item.url, item.backend, item.data_governance["data_class"]) for item in result.items] == [
        ("https://doi.org/10.5555/example", "crossref", "public")]
    assert 0 < result.call_count == len(session.requests) <= 3


def test_chinese_public_feed_filters_topic_before_limiting_search_results(ordinary_user):
    session = _PublicSession()
    result = ChannelService(store=session, http=session).collect(
        CollectionRequest(query="东南大学 AI 系统 论文", required_terms=["AI"], limit=1),
        max_calls=3, public_search_failover=True)
    assert [(item.url, item.data_governance["data_class"]) for item in result.items] == [
        ("https://news.google.com/rss/articles/report", "public")]
    assert 0 < result.call_count == len(session.requests) <= 3


def test_unrelated_system_support_hit_cannot_preempt_a_named_university(ordinary_user):
    class MixedFeed(_PublicSession):
        def get(self, url, *, timeout, on_request):
            if urlsplit(url).hostname != "www.bing.com":
                return super().get(url, timeout=timeout, on_request=on_request)
            on_request()
            self.requests.append("www.bing.com")
            return """<rss><channel><item><title>系统更新后无线网络消失</title>
            <link>https://example.org/support</link></item></channel></rss>"""

    session = MixedFeed()
    result = ChannelService(store=session, http=session).collect(
        CollectionRequest(query="东南大学 AI 系统 论文", required_terms=["AI", "系统"]),
        max_calls=3, public_search_failover=True)
    assert [item.url for item in result.items] == ["https://news.google.com/rss/articles/report"]
