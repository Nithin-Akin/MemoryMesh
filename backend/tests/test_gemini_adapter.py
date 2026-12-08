import json

import httpx
import pytest
from app.integrations.llm.extractor import ExtractionProviderError
from app.integrations.llm.gemini import (
    MAX_OUTPUT_TOKENS,
    MAX_RESPONSE_BYTES,
    GeminiClaimExtractor,
)


def provider_payload(text='{"claims":[]}'):
    return {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {"parts": [{"text": text}]},
            }
        ]
    }


class MockResponse:
    def __init__(self, payload=None, status_code=200, content=None, json_error=None):
        self.payload = payload
        self.status_code = status_code
        self.content = content if content is not None else json.dumps(payload).encode()
        self.json_error = json_error

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.test")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                "provider failure", request=request, response=response
            )

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload


def install_response(monkeypatch, response, captured=None):
    def post(url, **kwargs):
        if captured is not None:
            captured["url"] = url
            captured.update(kwargs)
        return response

    monkeypatch.setattr("app.integrations.llm.gemini.httpx.post", post)


def test_success_returns_json_and_sets_safe_request_configuration(monkeypatch):
    captured = {}
    install_response(monkeypatch, MockResponse(provider_payload()), captured)
    extractor = GeminiClaimExtractor(api_key="test-key", model="gemini-test")

    result = extractor.extract("Alice works at Acme")

    assert result == '{"claims":[]}'
    assert captured["headers"]["x-goog-api-key"] == "test-key"
    assert captured["json"]["contents"][0]["parts"][0]["text"] == "Alice works at Acme"
    assert "untrusted data" in captured["json"]["systemInstruction"]["parts"][0]["text"]
    assert captured["json"]["generationConfig"]["maxOutputTokens"] == MAX_OUTPUT_TOKENS


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"promptFeedback": {"blockReason": "SAFETY"}},
        {"candidates": []},
        {"candidates": [{"finishReason": "STOP"}]},
        {"candidates": [{"finishReason": "STOP", "content": {}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{}]}}]},
        {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": 42}]}}
            ]
        },
    ],
)
def test_missing_or_incomplete_provider_structure_is_rejected(monkeypatch, payload):
    install_response(monkeypatch, MockResponse(payload))
    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="test-key").extract("source")


@pytest.mark.parametrize(
    "finish_reason", ["SAFETY", "MAX_TOKENS", "RECITATION", "OTHER", None]
)
def test_non_success_finish_reasons_are_rejected(monkeypatch, finish_reason):
    payload = provider_payload()
    payload["candidates"][0]["finishReason"] = finish_reason
    install_response(monkeypatch, MockResponse(payload))

    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="test-key").extract("source")


@pytest.mark.parametrize("text", ["", "   ", "not-json", "[]", '{"wrong":[]}'])
def test_empty_or_malformed_model_json_is_rejected(monkeypatch, text):
    install_response(monkeypatch, MockResponse(provider_payload(text)))

    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="test-key").extract("source")


def test_http_error_is_wrapped_without_provider_details(monkeypatch):
    install_response(monkeypatch, MockResponse({}, status_code=503))

    with pytest.raises(ExtractionProviderError) as error:
        GeminiClaimExtractor(api_key="test-key").extract("source")

    assert "test-key" not in str(error.value)
    assert "provider failure" not in str(error.value)


def test_missing_api_key_fails_without_http_request(monkeypatch):
    def unexpected_request(*_args, **_kwargs):
        pytest.fail("HTTP request must not be made without an API key")

    monkeypatch.setattr("app.integrations.llm.gemini.httpx.post", unexpected_request)
    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="").extract("source")


def test_oversized_response_is_rejected_before_json_parsing(monkeypatch):
    response = MockResponse(provider_payload(), content=b"x" * (MAX_RESPONSE_BYTES + 1))
    response.json = lambda: pytest.fail("Oversized response must not be parsed")
    install_response(monkeypatch, response)

    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="test-key").extract("source")


def test_malformed_provider_envelope_json_is_wrapped(monkeypatch):
    response = MockResponse({}, json_error=json.JSONDecodeError("bad", "{", 0))
    install_response(monkeypatch, response)

    with pytest.raises(ExtractionProviderError):
        GeminiClaimExtractor(api_key="test-key").extract("source")
