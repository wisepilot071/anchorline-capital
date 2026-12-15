import httpx
import pytest

from anchorline.providers.llm.providers import OpenAICompatibleLLM
from anchorline.providers.scraping.extractors import ScrapingBeeExtractor, FirecrawlExtractor
from anchorline.core.ssrf import UnsafeURL


@pytest.mark.parametrize("body, verified", [('{"ok":true}', True), ('{"ok":false}', False), ("", False)])
def test_model_health_requires_valid_ping(body, verified):
    def respond(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": body}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAICompatibleLLM("fake", "test", "https://test.invalid", client=client)
        assert provider.health_check().connection_verified is verified


def test_firecrawl_checks_usage_without_scraping():
    def respond(request):
        assert request.method == "GET"
        assert request.url.path == "/v2/team/credit-usage"
        assert request.headers["Authorization"] == "Bearer fake"
        return httpx.Response(200, json={"success": True})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert FirecrawlExtractor("fake", client).health_check().connection_verified


def test_scrapingbee_blocks_private_target():
    with pytest.raises(UnsafeURL):
        ScrapingBeeExtractor("fake")._fetch("http://127.0.0.1/", ["127.0.0.1"])
