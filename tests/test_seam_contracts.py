"""S2 tests: OpenAI-compatible wire contracts for the S1 seam."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from lifeos.seam.contracts import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
)


def _msg(role: str = "user", content: str = "hi") -> dict:
    return {"role": role, "content": content}


# --------------------------------------------------------------------------- #
# Request parsing
# --------------------------------------------------------------------------- #
def test_parse_minimal_request() -> None:
    req = ChatCompletionRequest.model_validate(
        {"model": "gpt-x", "messages": [_msg()]}
    )
    assert req.model == "gpt-x"
    assert req.stream is False  # OpenAI default
    assert req.messages[0].role == "user"


def test_parse_streaming_request() -> None:
    req = ChatCompletionRequest.model_validate(
        {"messages": [_msg()], "stream": True}
    )
    assert req.stream is True


def test_tools_field_rejected() -> None:
    # Decision Q-5: P1 seam handles no tools; extra="forbid" makes the
    # unsupported field fail loudly instead of silently dropping.
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {"messages": [_msg()], "tools": [{"type": "function"}]}
        )


def test_unknown_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate(
            {"messages": [_msg()], "logit_bias": {"x": 1}}
        )


def test_empty_messages_rejected() -> None:
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate({"messages": []})


def test_missing_content_defaults_empty() -> None:
    msg = ChatMessage(role="system")
    assert msg.content == ""


# --------------------------------------------------------------------------- #
# Response construction
# --------------------------------------------------------------------------- #
def test_response_roundtrip_shape() -> None:
    res = ChatCompletionResponse(
        id="cmpl-1",
        created=1700000000,
        model="model-a",
        choices=[{"index": 0, "message": _msg("assistant", "hi there")}],
    )
    data = res.model_dump()
    assert data["object"] == "chat.completion"
    assert data["choices"][0]["finish_reason"] == "stop"
    assert data["usage"]["total_tokens"] == 0


def test_chunk_shape() -> None:
    chunk = ChatCompletionChunk(
        id="cmpl-1",
        created=1700000000,
        model="model-a",
        choices=[{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    )
    assert chunk.choices[0].finish_reason is None
