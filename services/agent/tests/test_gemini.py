import asyncio
import json

import httpx2
import pytest

from app import gemini
from app.gemini import GEMINI_ORIGIN, GeminiProvider
from app.llm import ReviewEvent
from app.prompts import SYSTEM_PROMPT
from app.schemas import ContextSnippet

MODEL = "gemini-2.5-flash"
API_KEY = "local-test-only"
DIFF = "--- a/test.py\n+++ b/test.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
SNIPPET = ContextSnippet(path="caller.py", start_line=1, end_line=2, content="def caller(): pass")


class Fragments(httpx2.AsyncByteStream):
    def __init__(self, body: bytes, width: int) -> None:
        self.body = body
        self.width = width
        self.closed = False

    async def __aiter__(self):
        for offset in range(0, len(self.body), self.width):
            yield self.body[offset : offset + self.width]

    async def aclose(self) -> None:
        self.closed = True


def frame(payload, newline=b"\n"):
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode() + newline * 2


def response(body, *, width=40):
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream; charset=utf-8"},
        stream=Fragments(body, width),
    )


def client(handler):
    return httpx2.AsyncClient(
        base_url="https://fallback.invalid",
        headers={"x-goog-api-key": API_KEY},
        follow_redirects=True,
        transport=httpx2.MockTransport(handler),
    )


def collect(handler):
    async def review():
        async with client(handler) as http:
            provider = GeminiProvider(http, MODEL, 500)
            return [event async for event in provider.stream_review(DIFF, "check math", [SNIPPET])]

    return asyncio.run(review())


def test_gemini_streams_fragmented_unicode_with_usage_and_shared_prompt():
    body = b": keepalive\r\n\r\n" + frame(
        {
            "candidates": [
                {"content": {"parts": [{"text": "sensitive reasoning", "thought": True}]}}
            ],
            "usageMetadata": {"promptTokenCount": 72},
        },
        b"\r\n",
    )
    body += (
        b'data: {"candidates":\r\ndata: [{"content":{"parts":[{"text":"caf\xc3\xa9"}]}}]}\r\n\r\n'
    )
    body += frame(
        {
            "candidates": [{"content": {"parts": [{"text": " ready"}]}, "finishReason": "STOP"}],
            "modelVersion": "gemini-2.5-flash-001",
        }
    )
    body += frame({"usageMetadata": {"candidatesTokenCount": 12, "thoughtsTokenCount": 9}})
    body += b"data: [DONE]\n\n"

    def handle(request):
        assert request.method == "POST"
        assert (
            str(request.url)
            == f"{GEMINI_ORIGIN}/v1beta/models/{MODEL}:streamGenerateContent?alt=sse"
        )
        assert request.headers["x-goog-api-key"] == API_KEY
        assert request.headers["accept"] == "text/event-stream"
        payload = json.loads(request.content)
        assert payload["systemInstruction"]["parts"][0]["text"] == SYSTEM_PROMPT
        user_content = payload["contents"][0]["parts"][0]["text"]
        assert DIFF in user_content
        assert "check math" in user_content
        assert "caller.py" in user_content
        assert payload["generationConfig"] == {"maxOutputTokens": 500, "candidateCount": 1}
        assert "tools" not in payload
        return response(body, width=1)

    events = collect(handle)
    assert events[:2] == [
        ReviewEvent("text", {"text": "café"}),
        ReviewEvent("text", {"text": " ready"}),
    ]
    assert events[-1] == ReviewEvent(
        "done",
        {
            "stop_reason": "end_turn",
            "truncated": False,
            "model": "gemini-2.5-flash-001",
            "usage": {"input_tokens": 72, "output_tokens": 12},
        },
    )


def test_truncated_review_retains_partial_text():
    body = frame(
        {
            "candidates": [
                {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "partial"}]}}
            ]
        }
    )
    first, last = collect(lambda _request: response(body))
    assert first == ReviewEvent("text", {"text": "partial"})
    assert last.type == "done"
    assert last.data["truncated"] is True
    assert last.data["stop_reason"] == "max_tokens"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "refused"),
        (
            {
                "candidates": [
                    {"finishReason": "SAFETY", "content": {"parts": [{"text": "blocked"}]}}
                ]
            },
            "refused",
        ),
        ({"candidates": [{"finishReason": "UNEXPECTED_TOOL_CALL"}]}, "llm_error"),
        ({"error": {"status": "RESOURCE_EXHAUSTED", "message": API_KEY}}, "llm_rate_limited"),
        ({"error": {"status": "UNAUTHENTICATED", "message": API_KEY}}, "llm_auth"),
        ({"candidates": [{}, {}]}, "llm_error"),
    ],
)
def test_gemini_sse_errors_are_explicit_and_redacted(payload, code):
    (event,) = collect(lambda _request: response(frame(payload)))
    assert event.type == "error"
    assert event.data["code"] == code
    assert API_KEY not in event.data["message"]


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (400, {"details": [{"reason": "API_KEY_INVALID"}]}, "llm_auth"),
        (400, {}, "llm_error"),
        (401, {}, "llm_auth"),
        (403, {}, "llm_auth"),
        (429, {}, "llm_rate_limited"),
        (503, {}, "llm_error"),
    ],
)
def test_gemini_http_errors_do_not_expose_provider_response(status, body, code):
    (event,) = collect(
        lambda _request: httpx2.Response(status, json={"error": {**body, "message": API_KEY}})
    )
    assert event.type == "error"
    assert event.data["code"] == code
    assert API_KEY not in event.data["message"]


def test_gemini_does_not_follow_redirects():
    def handle(request):
        assert request.url.host == "generativelanguage.googleapis.com"
        return httpx2.Response(307, headers={"location": "https://untrusted.invalid/"})

    (event,) = collect(handle)
    assert event.data["code"] == "llm_error"


def test_gemini_network_error_is_generic():
    def handle(request):
        raise httpx2.ConnectError(f"untrusted details {API_KEY}", request=request)

    (event,) = collect(handle)
    assert event.type == "error"
    assert event.data["code"] == "llm_unreachable"
    assert API_KEY not in event.data["message"]


def test_gemini_incomplete_frame_does_not_look_finished():
    body = frame({"candidates": [{"content": {"parts": [{"text": "first chunk"}]}}]})
    body += b'data: {"candidates":[{"finishReason":"STOP"}]}\n'
    first, last = collect(lambda _request: response(body))
    assert first.type == "text"
    assert last.type == "error"
    assert "before it finished" in last.data["message"]


@pytest.mark.parametrize(
    "handler",
    [
        lambda _request: response(b"data: broken\n\n"),
        lambda _request: httpx2.Response(200, json={"message": API_KEY}),
        lambda _request: httpx2.Response(400, text=API_KEY),
        lambda _request: httpx2.Response(400, text=API_KEY * gemini.MAX_ERROR_BYTES),
    ],
)
def test_unexpected_gemini_response_fails_closed(handler):
    (event,) = collect(handler)
    assert event.type == "error"
    assert event.data["code"] == "llm_error"
    assert API_KEY not in event.data["message"]


@pytest.mark.parametrize(
    ("limit", "body", "width"),
    [
        ("MAX_FRAME_BYTES", b"data: " + b"a" * 129 + b"\n\n", 500),
        ("MAX_FRAME_BYTES", b"data: " + b"a" * 129, 8),
        ("MAX_FRAME_BYTES", b"data: " + b"a" * 100 + b"\ndata: " + b"b" * 100 + b"\n\n", 16),
        ("MAX_STREAM_BYTES", b": comment\n" * 20, 16),
    ],
)
def test_gemini_stream_limits(limit, body, width, monkeypatch):
    monkeypatch.setattr(gemini, limit, 128)
    (event,) = collect(lambda _request: response(body, width=width))
    assert event.type == "error"
    assert event.data["code"] == "llm_error"


def test_cancelling_iteration_closes_provider_stream():
    first_frame = frame({"candidates": [{"content": {"parts": [{"text": "first"}]}}]})
    upstream = response(first_frame)
    provider_stream = upstream.stream

    async def verify():
        async with client(lambda _request: upstream) as http:
            stream = GeminiProvider(http, MODEL, 100).stream_review(DIFF, None)
            assert (await anext(stream)).type == "text"
            await stream.aclose()
            assert provider_stream.closed

    asyncio.run(verify())


@pytest.mark.parametrize(("model", "max_tokens"), [("models/gemini", 1), (MODEL, 0)])
def test_gemini_constructor_validates_bounds(model, max_tokens):
    with pytest.raises(ValueError, match=r"Gemini model|max_tokens"):
        GeminiProvider(None, model, max_tokens)
