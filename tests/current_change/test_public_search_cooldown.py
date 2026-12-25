"""A provider's retry window starts at its response, even across later searches."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.channels import ChannelService, CollectionRequest
from app.channels.execution import PublicResponse, response_error
from app.channels.models import ChannelConfig
from app.channels.store import ChannelStore


@pytest.mark.parametrize("retry_after,before,scoped", [
    (32, 30, True),
    (90, 70, True),
    (None, 55, False),
])
def test_web_search_uses_remaining_provider_delay_without_sliding_on_skips(
    monkeypatch, tmp_path, retry_after, before, scoped
):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    class PublicSearch:
        calls = 0

        def get(self, url, *, timeout, on_request):
            nonlocal now
            on_request()
            self.calls += 1
            if self.calls == 1:
                now += timedelta(seconds=4)
                headers = {} if retry_after is None else {"retry-after": str(retry_after)}
                raise response_error(PublicResponse(url, 429, headers, b""))
            return """<rss><channel><item><title>energy efficiency</title>
            <link>https://example.org/energy</link></item></channel></rss>"""

    monkeypatch.setattr("app.channels.service.datetime", Clock)
    monkeypatch.setattr("app.model_scope.host_credentials_allowed", lambda: False)
    http = PublicSearch()
    service = ChannelService(str(uuid4()), store=ChannelStore(tmp_path), http=http)
    service.configure("web", ChannelConfig(backends=["bing-rss"]))

    def search():
        return service.collect(CollectionRequest(query="energy efficiency"),
                               max_calls=1, public_search_failover=scoped)

    assert search().attempts[0].error_category == "rate_limited"
    now += timedelta(seconds=before)
    skipped = search()
    assert skipped.call_count == 0 and http.calls == 1
    remaining = (retry_after if retry_after is not None else 60) - before
    assert skipped.attempts[0].diagnostics.get("retry_after_seconds") == remaining
    now += timedelta(seconds=remaining)
    assert [item.url for item in search().items] == ["https://example.org/energy"]
    assert http.calls == 2
