"""Seam-layer DTOs.

S1 mimics the OpenAI Chat Completions wire format because xiaozhi-server's
``openai`` provider (and every OpenAI-compatible client) speaks exactly that
shape; deviating in any field breaks the ecosystem silently. The envelope is
 intentionally small - everything Idensona adds travels in headers
(``X-Idensona-Instance`` / ``X-Idensona-Prompt-Hash``), not in the body, so an
 ordinary OpenAI client stays compatible.

Decision anchors (P1 plan §4):
- Q-2: refusals use a fixed template, never LLM-generated (replayable).
- Q-3: missing provider configuration fails closed (:class:`GatewayError`).
- Q-6: successful turns are converted to L0 events by the caller (S1 handler),
  not here - contracts stay pure data.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    """One OpenAI chat message. ``extra="forbid"`` rejects unknown roles."""

    model_config = ConfigDict(extra="forbid")

    role: str
    content: str = ""


class ChatCompletionRequest(BaseModel):
    """Subset of the OpenAI request body Idensona accepts.

    Unknown fields are rejected (``extra="forbid"``). ``tools`` is *not* in the
    model on purpose: per decision Q-5 the P1 seam fails closed on tool
    requests instead of silently dropping them - the explicit field check is
    how the handler detects the case.
    """

    model_config = ConfigDict(extra="forbid")

    model: str | None = None  # informational; routing uses server-side profile
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatMessage
    finish_reason: str = "stop"


class ChatCompletionUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    """Non-streaming OpenAI-compatible response."""

    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: ChatCompletionUsage = Field(default_factory=ChatCompletionUsage)


class ChatCompletionChunkChoice(BaseModel):
    index: int = 0
    delta: dict[str, str] = Field(default_factory=dict)
    finish_reason: str | None = None


class ChatCompletionChunk(BaseModel):
    """One SSE frame payload (``data: {json}``; the trailing frame is DONE)."""

    id: str
    object: str = "chat.completion.chunk"
    created: int
    model: str
    choices: list[ChatCompletionChunkChoice]
