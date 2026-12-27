"""Engineering search returns discoverable URLs, never assertions of full-text coverage."""
import asyncio

import httpx

from app.engineering_search import ENGINE_MAP


def test_engineering_sources_give_distinct_public_candidates():
    seen = []

    def response(req):
        seen.append(req.url.host)
        if req.url.host == "learn.microsoft.com":
            data = {"results": [
                {"title": "RDMA network settings", "url": "https://learn.microsoft.com/en-us/azure/local",
                 "description": "Configure <b>RDMA</b>.", "lastUpdatedDate": "2025-01-17"},
                {"title": "untrusted", "url": "https://other.example/direct"},
                {"title": "Q&A", "url": "https://learn.microsoft.com/en-us/answers/questions/456"},
            ]}
        elif req.url.host == "forums.developer.nvidia.com":
            data = {"posts": [{"topic_id": 3, "blurb": "RoCE operational failure"}],
                    "topics": [{"id": 3, "title": "RDMA deployment", "slug": "rdma-deployment"},
                               {"id": 4, "title": "Hidden topic", "visible": False}]}
        else:
            site = req.url.params["site"]
            data = {"items": [{"title": "RDMA error", "link": f"https://{site}.com/questions/42/rdma-error",
                               "creation_date": 1745971200, "tags": ["rdma"]}]}
        return httpx.Response(200, json=data)

    async def search():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            return [lead for engine in ENGINE_MAP.values()
                    for lead in await engine(client, "RDMA", "engineering_cases", 2, 5)]

    leads = asyncio.run(search())
    assert {lead.engine for lead in leads} == {"mslearn", "nvidia_forums", "stackexchange"}
    assert len(seen) == len(leads) == 3
    assert all(lead.status == "discovered" and lead.query == "RDMA" and lead.wave == 2 for lead in leads)
    assert all(lead.facet == "engineering_cases" for lead in leads)
    docs = next(x for x in leads if x.engine == "mslearn")
    assert docs.snippet == "Configure RDMA." and docs.published_at is None
    assert docs.metadata["modified_at"] == "2025-01-17"
    forum = next(x for x in leads if x.engine == "nvidia_forums")
    assert forum.snippet == "RoCE operational failure" and forum.url.endswith("/3")



def test_discourse_keeps_public_posts_in_order_without_cards_and_hidden_templates():
    from app.engineering_search import discourse_text

    content = """<html><body>
        <script>ignored</script><div class="post">non-crawler navigation</div>
        <noscript><div class="topic-body crawler-post">
          <div class="post" itemprop="articleBody"><p>RoCE &amp; RDMA</p><p>Link is up.</p>
           <div aria-hidden="true">private</div><aside class="onebox"><article>ignored</article></aside>
          </div>
        </div>
        <div class="crawler-post"><div class="post">
          <p>Verify <b>PFC</b> settings.</p><span hidden>hidden</span>
          <button>Like</button></div></div>
        <div class="crawler-post" hidden><div class="post">hidden post</div></div>
        <div class="crawler-post"><div class="post"><script>no</script></div></div>
        </noscript></body></html>"""
    posts = discourse_text(content).split("\n\n")
    assert len(posts) == 2
    assert " ".join(posts[0].split()) == "RoCE & RDMA Link is up."
    assert " ".join(posts[1].split()) == "Verify PFC settings."
    assert discourse_text("") == ""
    assert discourse_text("<noscript>please enable javascript</noscript>") == ""
    assert discourse_text("<noscript class='crawler-post'><![invalid]></noscript>") == ""
