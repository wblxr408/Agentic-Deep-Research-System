"""Publisher discovery must spend its existing slots on distinct relevant pages."""

import json

import pytest

from app import wide_web_crawler as crawler
from app.reference_search import search_publisher


pytestmark = pytest.mark.asyncio


def sitemap(urls):
    return ("<urlset>" + "".join(f"<url><loc>{url}</loc></url>" for url in urls) + "</urlset>").encode()


async def run(monkeypatch, q, routes):
    calls = []

    async def fetch(client, endpoint, **kwargs):
        calls.append(endpoint)
        return 200, endpoint, "text/plain", routes.get(endpoint, b"<urlset/>"), {}

    monkeypatch.setattr(crawler, "_pinned_get_bounded", fetch)
    hits = await search_publisher(None, q, "engineering_cases", 1, 5)
    return [hit.url for hit in hits], calls


async def test_hardware_and_switch_docs_surface_distinct_chapters_before_version_repeats(monkeypatch):
    root = "https://docs.nvidia.com/networking-ethernet-software/"
    repeated = [root + f"cumulus-linux-{v}/Settings/RDMA-over-Ethernet/" for v in range(40, 73)]
    telemetry = root + "cumulus-linux-72/Monitoring/High-Frequency-Telemetry/"
    buffer = root + "cumulus-linux-72/Quality-of-Service/Buffer-and-Queue-Management/"
    different_section = root + "cumulus-linux-72/Diagnostics/RDMA-over-Ethernet/"
    hits, calls = await run(monkeypatch, "NVIDIA RDMA telemetry buffer", {
        root + "sitemap.xml": sitemap(repeated + [different_section, telemetry, buffer, "https://other.example/telemetry/"]),
    })
    assert len(calls) == 1
    assert set(hits) == {repeated[-1], different_section, telemetry, buffer}


async def test_explicit_container_search_preserves_operator_directory(monkeypatch):
    root = "https://docs.nvidia.com/networking/"
    page = root + "display/kubernetes26100/quick-start/sriov-network-rdma.html"
    hits, calls = await run(monkeypatch, "NVIDIA Kubernetes RDMA", {
        root + "networking-bsp-sitemap.xml": sitemap([page]),
    })
    assert len(calls) == 1 and hits == [page]


async def test_publication_order_is_not_sitemap_order(monkeypatch):
    root = "https://research.google/"
    weak = [root + f"pubs/datacenter-energy-{n}/" for n in range(40)]
    exact = root + "pubs/datacenter-congestion-control/"
    other = root + "pubs/transport-congestion-control/"
    rare = root + "pubs/remote-access-rdma/"
    hits, calls = await run(monkeypatch, "Google datacenter congestion-control RDMA", {
        root + "sitemap_main.xml": sitemap(weak + [other, exact, rare]),
    })
    assert len(calls) == 1 and len(hits) == 30
    assert hits[:3] == [exact, other, rare]


async def test_cloud_directory_retains_technical_installation_pages_without_commercial_pages(monkeypatch):
    endpoint = "https://cloud.tencent.com/document"
    path = "/document/product/430"
    product = "https://cloud.tencent.com" + path
    chapters = [{"type": "page", "title": title, "link": path + "/" + str(n)} for n, title in
                enumerate(["计费概述", "通信插件安装", "诊断项汇总", "购买方式", "驱动部署"])]
    tree = {"loaderData": {"product": {"data": {"sidebar": {"catalogue": {"list": chapters}}}}}}
    script = "<script>window.__staticRouterHydrationData = JSON.parse(" + json.dumps(json.dumps(tree)) + ")</script>"
    hits, calls = await run(monkeypatch, "腾讯云 RDMA", {
        endpoint: f'<meta charset="utf-8"><a href="{path}">高性能网络</a>'.encode(),
        product: script.encode(),
    })
    assert len(calls) == 2
    assert set(hits) == {product + "/1", product + "/2", product + "/4"}
