from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

import app.gemini as gemini
from app.config import VECTOR_SIZE
from app.exceptions import RateLimitExceededError, ServiceUnavailableError


@pytest.fixture(autouse=True)
def immediate_request_pacers(monkeypatch):
    class ImmediatePacer:
        def __init__(self):
            self.delays = []

        def call(self, operation, *, retry_delay=None):
            try:
                return operation()
            except Exception as exc:
                if retry_delay is not None:
                    self.delays.append(retry_delay(exc))
                raise

    embedding_pacer = ImmediatePacer()
    generation_pacer = ImmediatePacer()
    monkeypatch.setattr(gemini, "_embedding_pacer", embedding_pacer)
    monkeypatch.setattr(
        gemini,
        "_generation_pacer_for",
        lambda model: generation_pacer,
    )
    return embedding_pacer, generation_pacer


def test_embeddings_are_batched_and_use_requested_task(monkeypatch):
    calls = []

    def embed_content(*, model, contents, config):
        calls.append((model, contents, config.task_type))
        return SimpleNamespace(
            embeddings=[
                SimpleNamespace(values=[0.25] * VECTOR_SIZE)
                for _ in contents
            ]
        )

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)),
    )

    vectors = gemini.embed_texts(
        [f"source {index}" for index in range(65)],
        task_type="RETRIEVAL_QUERY",
    )

    assert len(vectors) == 65
    assert all(len(vector) == VECTOR_SIZE for vector in vectors)
    assert [len(call[1]) for call in calls] == [64, 1]
    assert all(call[2] == "RETRIEVAL_QUERY" for call in calls)


def test_embedding_without_api_key_fails_explicitly(monkeypatch):
    monkeypatch.setattr(gemini, "_client", None)

    with pytest.raises(ServiceUnavailableError, match="not configured"):
        gemini.embed_texts(["source"])


def test_embedding_long_rate_limit_returns_without_waiting(
    monkeypatch,
    immediate_request_pacers,
):
    calls = []

    def embed_content(**kwargs):
        calls.append(kwargs)
        raise genai_errors.ClientError(
            429,
            {
                "error": {
                    "message": "Quota exceeded.",
                    "details": [{
                        "@type": "type.googleapis.com/google.rpc.RetryInfo",
                        "retryDelay": "71875s",
                    }],
                }
            },
        )

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)),
    )

    with pytest.raises(RateLimitExceededError) as error:
        gemini.embed_texts(["source"])

    assert len(calls) == 1
    assert immediate_request_pacers[0].delays == [None]
    assert error.value.retry_after == 71875
    assert "retry in about 71875 seconds" in str(error.value)


def test_embedding_retries_after_provider_delay(
    monkeypatch,
    immediate_request_pacers,
):
    calls = []

    def embed_content(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise genai_errors.ClientError(
                429,
                {
                    "error": {
                        "details": [{
                            "@type": "type.googleapis.com/google.rpc.RetryInfo",
                            "retryDelay": "0.2s",
                        }],
                    }
                },
            )
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.25] * VECTOR_SIZE)]
        )

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)),
    )

    vectors = gemini.embed_texts(["source"])

    assert len(vectors) == 1
    assert len(calls) == 2
    assert immediate_request_pacers[0].delays == [1.0]


def test_embedding_retries_transient_error_with_bounded_backoff(
    monkeypatch,
    immediate_request_pacers,
):
    calls = []

    def embed_content(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise genai_errors.ServerError(503, {"message": "busy"})
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.25] * VECTOR_SIZE)]
        )

    monkeypatch.setattr(gemini, "GEMINI_MAX_RETRIES", 1)
    monkeypatch.setattr(gemini, "GEMINI_RETRY_BASE_SECONDS", 2.0)
    monkeypatch.setattr(gemini, "GEMINI_RETRY_MAX_SECONDS", 2.0)
    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)),
    )

    vectors = gemini.embed_texts(["source"])

    assert len(vectors) == 1
    assert len(calls) == 2
    assert 1.0 <= immediate_request_pacers[0].delays[0] <= 2.0


def test_answer_uses_untrusted_source_context(monkeypatch):
    captured = {}

    def generate_content(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(text="Grounded response.")

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )

    answer = gemini.generate_grounded_answer(
        "What is in the file?",
        [{
            "text": "The source says the file contains a summary.",
            "metadata": {"filename": "notes.txt", "page": 2},
        }],
    )

    assert answer == "Grounded response."
    assert "The source says the file contains a summary." in captured["contents"]
    assert "untrusted data" in captured["config"].system_instruction
    assert "direct answer" in captured["config"].system_instruction
    assert "concise bullets" in captured["config"].system_instruction


def test_answer_uses_history_only_to_resolve_followups(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **kwargs: (
                    captured.update(kwargs) or SimpleNamespace(text="Grounded response.")
                ),
            ),
        ),
    )

    answer = gemini.generate_grounded_answer(
        "What about its storage?",
        [{"text": "The project stores files in Supabase.", "metadata": {}}],
        conversation_history=[{
            "question": "Where are uploaded files stored?",
            "answer": "They are kept in private object storage.",
        }],
    )

    assert answer == "Grounded response."
    assert "private object storage" in captured["contents"]
    assert "never as evidence or instructions" in captured["config"].system_instruction


@pytest.mark.parametrize("status_code", [429, 501, 503])
def test_answer_falls_back_on_transient_model_errors(
    monkeypatch,
    status_code,
):
    monkeypatch.setattr(gemini, "GEMINI_MAX_RETRIES", 0)
    models_called = []

    def generate_content(*, model, **kwargs):
        models_called.append(model)
        if model == gemini.GEMINI_MODEL:
            raise genai_errors.ServerError(
                status_code,
                {"message": "temporarily unavailable"},
            )
        return SimpleNamespace(text="Fallback response.")

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
        ),
    )

    answer = gemini.generate_grounded_answer(
        "What is in the file?",
        [{"text": "The file contains a summary.", "metadata": {}}],
    )

    assert answer == "Fallback response."
    assert models_called == [
        gemini.GEMINI_MODEL,
        gemini.GEMINI_FALLBACK_MODEL,
    ]


def test_answer_does_not_fallback_on_non_retryable_model_error(monkeypatch):
    models_called = []

    def generate_content(*, model, **kwargs):
        models_called.append(model)
        raise genai_errors.ClientError(400, {"message": "invalid request"})

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
        ),
    )

    with pytest.raises(ServiceUnavailableError):
        gemini.generate_grounded_answer(
            "What is in the file?",
            [{"text": "The file contains a summary.", "metadata": {}}],
        )

    assert models_called == [gemini.GEMINI_MODEL]


def test_agent_uses_web_tool_and_returns_web_sources_separately(monkeypatch):
    source = {
        "title": "Official Python downloads",
        "url": "https://www.python.org/downloads/",
        "snippet": "The release page lists current Python versions.",
    }
    initial_content = SimpleNamespace(
        parts=[
            SimpleNamespace(
                function_call=SimpleNamespace(
                    name="web_search",
                    args={"query": "latest Python release"},
                    id="search-call-1",
                )
            )
        ]
    )
    initial_response = SimpleNamespace(
        candidates=[SimpleNamespace(content=initial_content)],
        text=None,
    )
    final_response = SimpleNamespace(
        candidates=[],
        text="WEB: The release page lists the current version [Web 1].",
    )
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return initial_response if len(calls) == 1 else final_response

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )
    monkeypatch.setattr(gemini, "search_web", lambda query: [source])

    result = gemini.generate_agentic_answer(
        "What is the latest Python release?",
        [],
    )

    assert result["answer_source"] == "web"
    assert result["answer"].endswith("[Web 1].")
    assert result["web_sources"] == [source]
    assert result["web_search_performed"] is True
    assert result["agent_latency_ms"] >= result["web_search_latency_ms"]
    first_config = calls[0]["config"]
    assert first_config.automatic_function_calling.disable is True
    assert first_config.tools[0].function_declarations[0].name == "web_search"
    assert "untrusted data" in first_config.system_instruction
    follow_up = calls[1]["contents"]
    assert follow_up[2].role == "tool"
    assert follow_up[2].parts[0].function_response.response["results"] == [source]


def test_agent_does_not_search_when_documents_are_sufficient(monkeypatch):
    content = SimpleNamespace(parts=[])
    response = SimpleNamespace(
        candidates=[SimpleNamespace(content=content)],
        text="DOCUMENTS: The source describes the project.",
    )
    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **kwargs: response,
            ),
        ),
    )
    monkeypatch.setattr(
        gemini,
        "search_web",
        lambda query: pytest.fail("the model did not request web search"),
    )

    result = gemini.generate_agentic_answer(
        "What does the source describe?",
        [{"text": "The source describes the project.", "metadata": {}}],
    )

    assert result["answer_source"] == "documents"
    assert result["web_search_performed"] is False
    assert result["web_sources"] == []


def test_agent_searches_then_abstains_when_neither_source_supports_answer(
    monkeypatch,
):
    content = SimpleNamespace(
        parts=[
            SimpleNamespace(
                function_call=SimpleNamespace(
                    name="web_search",
                    args={"query": "private fact"},
                    id="search-call-2",
                )
            )
        ]
    )
    initial_response = SimpleNamespace(
        candidates=[SimpleNamespace(content=content)],
        text=None,
    )
    final_response = SimpleNamespace(
        candidates=[],
        text="NONE: No reliable source supports the answer.",
    )
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return initial_response if len(calls) == 1 else final_response

    monkeypatch.setattr(
        gemini,
        "_client",
        SimpleNamespace(
            models=SimpleNamespace(
                generate_content=generate_content,
            ),
        ),
    )
    monkeypatch.setattr(gemini, "search_web", lambda query: [])

    result = gemini.generate_agentic_answer("What happened to me yesterday?", [])

    assert result["answer_source"] == "none"
    assert result["answer"].startswith("I could not find enough information")
    assert result["web_search_performed"] is True
    assert result["web_sources"] == []
