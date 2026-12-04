"""Stream a text-only review from the Gemini Developer API."""

import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final

import httpx2
from pydantic import BaseModel, Field, ValidationError

from .llm import ReviewEvent, error_event
from .prompts import SYSTEM_PROMPT, build_user_message
from .schemas import ContextSnippet

GEMINI_ORIGIN: Final = "https://generativelanguage.googleapis.com"
MODEL_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
MAX_FRAME_BYTES: Final = 1_048_576
MAX_STREAM_BYTES: Final = 16 * MAX_FRAME_BYTES
MAX_ERROR_BYTES: Final = 16_384
FINISH_REASONS: Final = {"STOP": "end_turn", "MAX_TOKENS": "max_tokens"}
REFUSAL_REASONS: Final = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "ESCALATION"}
)


class Part(BaseModel):
    text: str | None = None
    thought: bool = False


class Content(BaseModel):
    parts: list[Part] = Field(default_factory=list)


class Candidate(BaseModel):
    content: Content = Field(default_factory=Content)
    finish_reason: str = Field(default="", alias="finishReason")


class PromptFeedback(BaseModel):
    block_reason: str = Field(default="", alias="blockReason")


class Usage(BaseModel):
    input_tokens: int | None = Field(default=None, ge=0, strict=True, alias="promptTokenCount")
    output_tokens: int | None = Field(default=None, ge=0, strict=True, alias="candidatesTokenCount")


class ErrorDetail(BaseModel):
    reason: str = ""


class ProviderError(BaseModel):
    code: int | None = None
    status: str = ""
    details: list[ErrorDetail] = Field(default_factory=list)


class StreamChunk(BaseModel):
    candidates: list[Candidate] = Field(default_factory=list, max_length=1)
    feedback: PromptFeedback | None = Field(default=None, alias="promptFeedback")
    usage: Usage | None = Field(default=None, alias="usageMetadata")
    model_version: str = Field(default="", alias="modelVersion")
    error: ProviderError | None = None


@dataclass
class Progress:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str = ""

    def update(self, chunk: StreamChunk) -> None:
        if MODEL_ID.fullmatch(chunk.model_version):
            self.model = chunk.model_version
        if chunk.usage is not None:
            if chunk.usage.input_tokens is not None:
                self.input_tokens = chunk.usage.input_tokens
            if chunk.usage.output_tokens is not None:
                self.output_tokens = chunk.usage.output_tokens

    def finish(self) -> ReviewEvent:
        if not self.finish_reason:
            return error_event("llm_error", "The Gemini review ended before it finished.")
        return ReviewEvent(
            "done",
            {
                "stop_reason": FINISH_REASONS[self.finish_reason],
                "truncated": self.finish_reason == "MAX_TOKENS",
                "model": self.model,
                "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens},
            },
        )


class InvalidStreamError(ValueError):
    """The provider violated framing or response size limits."""


async def stream_lines(response: httpx2.Response) -> AsyncIterator[bytes]:
    """Read LF and CRLF lines without an unbounded ``aiter_lines`` buffer."""
    remainder = bytearray()
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_STREAM_BYTES:
            raise InvalidStreamError("Gemini stream exceeded its size limit")
        lines = chunk.split(b"\n")
        for line in lines[:-1]:
            remainder.extend(line)
            if len(remainder) > MAX_FRAME_BYTES:
                raise InvalidStreamError("Gemini stream line exceeded its size limit")
            yield bytes(remainder).removesuffix(b"\r")
            remainder.clear()
        remainder.extend(lines[-1])
        if len(remainder) > MAX_FRAME_BYTES:
            raise InvalidStreamError("Gemini stream line exceeded its size limit")


async def stream_frames(response: httpx2.Response) -> AsyncIterator[bytes]:
    data: list[bytes] = []
    size = 0
    async for line in stream_lines(response):
        if not line:
            if data:
                yield b"\n".join(data)
                data.clear()
                size = 0
        elif line.startswith(b"data:"):
            field = line[5:].removeprefix(b" ")
            size += len(field) + 1
            if size > MAX_FRAME_BYTES:
                raise InvalidStreamError("Gemini stream event exceeded its size limit")
            data.append(field)


def api_error(code: int | None, error: ProviderError | None = None) -> ReviewEvent:
    error = error or ProviderError()
    key_failure = any(detail.reason.startswith("API_KEY_") for detail in error.details)
    auth_failure = code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
    if auth_failure or key_failure or error.status in {"UNAUTHENTICATED", "PERMISSION_DENIED"}:
        return error_event("llm_auth", "The AI provider rejected our API key.")
    if code == HTTPStatus.TOO_MANY_REQUESTS or error.status == "RESOURCE_EXHAUSTED":
        return error_event("llm_rate_limited", "The AI provider is busy. Try again shortly.")
    return error_event("llm_error", "The AI provider returned an error.")


async def http_error(response: httpx2.Response) -> ReviewEvent:
    # The Google API can send an invalid API key as 400 with a structured reason.
    # Never include the error message or another part of the provider body in output.
    if response.status_code != HTTPStatus.BAD_REQUEST:
        return api_error(response.status_code)
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > MAX_ERROR_BYTES:
            return api_error(response.status_code)
        body.extend(chunk)
    try:
        provider_error = StreamChunk.model_validate_json(body).error
    except ValidationError:
        provider_error = None
    return api_error(response.status_code, provider_error)


def refused() -> ReviewEvent:
    return error_event("refused", "The model declined to review this change.")


async def review_events(response: httpx2.Response, model: str) -> AsyncIterator[ReviewEvent]:
    progress = Progress(model)
    async for payload in stream_frames(response):
        if payload == b"[DONE]":
            break
        chunk = StreamChunk.model_validate_json(payload)
        candidate = chunk.candidates[0] if chunk.candidates else None
        error = chunk_error(chunk, candidate)
        if error is not None:
            yield error
            return
        progress.update(chunk)
        if candidate is None:
            continue
        if candidate.finish_reason in FINISH_REASONS:
            progress.finish_reason = candidate.finish_reason
        for part in candidate.content.parts:
            if part.text and not part.thought:
                yield ReviewEvent("text", {"text": part.text})
    yield progress.finish()


def chunk_error(chunk: StreamChunk, candidate: Candidate | None) -> ReviewEvent | None:
    if chunk.error is not None:
        return api_error(chunk.error.code, chunk.error)
    reason = candidate.finish_reason if candidate is not None else ""
    prompt_blocked = chunk.feedback is not None and chunk.feedback.block_reason not in {
        "",
        "BLOCK_REASON_UNSPECIFIED",
    }
    if prompt_blocked or reason in REFUSAL_REASONS:
        return refused()
    if reason and reason != "FINISH_REASON_UNSPECIFIED" and reason not in FINISH_REASONS:
        return error_event("llm_error", "The Gemini review stopped unexpectedly.")
    return None


class GeminiProvider:
    """Use the shared review prompt with stateless, text-only Gemini requests."""

    def __init__(self, client: httpx2.AsyncClient, model: str, max_tokens: int) -> None:
        if not MODEL_ID.fullmatch(model):
            raise ValueError("Gemini model must be a bare model ID")
        if max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        self.client = client
        self.model = model
        self.max_tokens = max_tokens

    async def stream_review(
        self, diff: str, notes: str | None, context: Sequence[ContextSnippet] = ()
    ) -> AsyncIterator[ReviewEvent]:
        request = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [
                {"role": "user", "parts": [{"text": build_user_message(diff, notes, context)}]}
            ],
            "generationConfig": {"maxOutputTokens": self.max_tokens, "candidateCount": 1},
        }
        endpoint = f"{GEMINI_ORIGIN}/v1beta/models/{self.model}:streamGenerateContent"
        try:
            async with self.client.stream(
                "POST",
                endpoint,
                params={"alt": "sse"},
                json=request,
                headers={"accept": "text/event-stream", "accept-encoding": "identity"},
                follow_redirects=False,
            ) as response:
                if not response.is_success:
                    yield await http_error(response)
                    return
                content_type = response.headers.get("content-type", "").split(";", 1)[0]
                if content_type.strip().lower() != "text/event-stream":
                    yield error_event(
                        "llm_error", "The AI provider returned an invalid review stream."
                    )
                    return
                async for event in review_events(response, self.model):
                    yield event
        except httpx2.RequestError:
            yield error_event("llm_unreachable", "Could not reach the AI provider.")
        except (InvalidStreamError, ValidationError):
            yield error_event("llm_error", "The AI provider returned an invalid review stream.")
