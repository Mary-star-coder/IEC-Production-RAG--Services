from urllib.parse import urlsplit

import httpx

from app.config import TAVILY_API_KEY
from app.exceptions import ServiceUnavailableError


_TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_MAX_RESULTS = 5
_TIMEOUT_SECONDS = 12.0


def search_web(query: str) -> list[dict[str, str]]:
    """Search public web pages and return only safe, displayable source fields."""

    normalized_query = query.strip()
    if not normalized_query:
        raise ValueError("Web search query cannot be empty.")
    if not TAVILY_API_KEY:
        raise ServiceUnavailableError(
            "Web search was requested but TAVILY_API_KEY is not configured."
        )

    try:
        response = httpx.post(
            _TAVILY_SEARCH_URL,
            json={
                "api_key": TAVILY_API_KEY,
                "query": normalized_query,
                "search_depth": "basic",
                "max_results": _MAX_RESULTS,
                "include_answer": False,
                "include_raw_content": False,
            },
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.RequestError, httpx.HTTPStatusError) as exc:
        raise ServiceUnavailableError(
            "Web search is temporarily unavailable."
        ) from exc
    except ValueError as exc:
        raise ServiceUnavailableError(
            "Web search returned an invalid response."
        ) from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ServiceUnavailableError("Web search returned an invalid response.")

    sources = []
    for result in payload["results"][:_MAX_RESULTS]:
        if not isinstance(result, dict):
            continue

        title = result.get("title")
        url = result.get("url")
        snippet = result.get("content")
        if not all(isinstance(value, str) and value.strip() for value in (title, url, snippet)):
            continue

        parsed_url = urlsplit(url.strip())
        if (
            parsed_url.scheme not in {"http", "https"}
            or not parsed_url.netloc
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            continue

        sources.append({
            "title": title.strip()[:300],
            "url": url.strip(),
            "snippet": snippet.strip()[:2000],
        })

    return sources
