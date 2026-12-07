import pytest

import app.integrations.web_search as web_search
from app.exceptions import ServiceUnavailableError


def test_search_web_returns_only_valid_public_urls(monkeypatch):
    captured = {}
    monkeypatch.setattr(web_search, "TAVILY_API_KEY", "test-key")

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {
                        "title": "Public source",
                        "url": "https://example.com/article",
                        "content": "Relevant snippet.",
                    },
                    {
                        "title": "Unsafe URL",
                        "url": "javascript:alert(1)",
                        "content": "Do not include this.",
                    },
                    {
                        "title": "Credential URL",
                        "url": "https://user:pass@example.com/",
                        "content": "Do not include this either.",
                    },
                ]
            }

    def post(url, *, json, timeout):
        captured.update(url=url, payload=json, timeout=timeout)
        return Response()

    monkeypatch.setattr(web_search.httpx, "post", post)

    result = web_search.search_web("  public source  ")

    assert result == [{
        "title": "Public source",
        "url": "https://example.com/article",
        "snippet": "Relevant snippet.",
    }]
    assert captured["payload"]["query"] == "public source"
    assert captured["payload"]["api_key"] == "test-key"


def test_search_web_requires_api_key(monkeypatch):
    monkeypatch.setattr(web_search, "TAVILY_API_KEY", "")

    with pytest.raises(ServiceUnavailableError, match="TAVILY_API_KEY"):
        web_search.search_web("a public query")


def test_search_web_reports_provider_failures(monkeypatch):
    monkeypatch.setattr(web_search, "TAVILY_API_KEY", "test-key")
    monkeypatch.setattr(
        web_search.httpx,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            web_search.httpx.ConnectError("offline")
        ),
    )

    with pytest.raises(ServiceUnavailableError, match="temporarily unavailable"):
        web_search.search_web("a public query")
