"""A public page with a bare alt attribute lost its entire source text."""
from types import SimpleNamespace

import pytest

from app.organization_corpus import HttpReader, read_corpus_source


@pytest.mark.parametrize(("image", "url", "alt"), [
    ('<img src="/figure.png" alt>', "https://example.org/figure.png", ""),
    ('<img src alt="Signal">', None, "Signal"),
    ('<img alt="Signal">', None, "Signal"),
])
def test_read_source_retains_text_after_valueless_attributes(monkeypatch, image, url, alt):
    def read(self, address, *, on_request, **kwargs):
        on_request()
        html = (
            f"<article>{image}<table><tr><td colspan>5 Gbps</td></tr></table>"
            "<p>Throughput was measured under steady load.</p></article>"
        )
        return SimpleNamespace(url=address, status=200, body=html.encode(),
                               headers={"content-type": "text/html; charset=utf-8"})

    monkeypatch.setattr(HttpReader, "read", read)
    page, = read_corpus_source("https://example.org/report", {
        "corpus": {"collection_mode": "search_and_seeds"},
    }, timeout=5)

    assert "Throughput was measured under steady load." in page.extracted_content
    assert page.acquisition["network_call_count"] == 1
    structure = page.acquisition["document_structure"]
    figure, = structure["figures"]
    assert figure["source_url"] == url
    assert figure["source_alt"] == alt
    assert not figure["resource_followed"]
    assert structure["tables"][0]["cells"][0]["column_span"] is None
    assert "invalid_table_span_not_trusted" in structure["quality"]["warnings"]
