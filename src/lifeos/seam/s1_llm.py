"""S1 LLM seam: OpenAI-compatible /v1/chat/completions endpoint.

S3-1 scope (P1 plan §2.3): endpoint skeleton with guard chain only —
  auth (api_key -> tenant) -> device mapping -> RequestContext.
The Assembly/Gateway/Policy/rendition pipeline (S3-3~S3-8) plugs into
``handle_chat`` at the marked seam point; until then the endpoint returns a
well-formed completion with a fixed placeholder body so the guard chain can be
verified end-to-end (A-2/A-8/A-9) without a model.

Fail-closed surface (decisions Q-3/Q-5):
- unknown/missing api key  -> 401 (TenantAuthError)
- unknown device binding   -> 403 (DeviceNotMappedError)
- cross-tenant access      -> 403 (identity map is tenant-scoped, so a foreign
  device never resolves; the 403 is the *visible* consequence of TL-1/TL-2)
- ``tools`` in body        -> 422 (contracts.py has no such field, Q-5)

Zero side effects: this skeleton never writes to the store, so the "denial
leaves zero state change" rule (A-3/A-9) holds structurally.
"""

from __future__ import annotations

import time
from typing import Any, Iterator

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from lifeos.context import RequestContext
from lifeos.seam.contracts import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatCompletionChoice,
    ChatCompletionUsage,
    ChatMessage,
    ChatCompletionChunkChoice,
)
from lifeos.seam.identity_map import DeviceNotMappedError, IdentityMapper
from lifeos.seam.tenant_auth import TenantAuthError, TenantAuthenticator

router = APIRouter()

#: Placeholder reply while the render pipeline (S3-5~S3-8) is not yet wired.
#: A fixed constant, never model-generated (Q-2 spirit applied to skeletons).
PLACEHOLDER_REPLY = "[Idensona seam online - render pipeline pending]"


class _SeamDeps:
    """Collaborators injected once at app composition time (stateless, SE-1).

    Holds only *immutable configuration*: the authenticator table and the
    mapper, which itself merely delegates to the authoritative store. No
    per-request state is kept here.
    """

    def __init__(
        self,
        store: Any,
        authenticator: TenantAuthenticator,
        mapper: IdentityMapper,
    ) -> None:
        self.store = store
        self.auth = authenticator
        self.mapper = mapper


_deps: _SeamDeps | None = None


def configure_seam(deps: _SeamDeps) -> None:
    """Composition root: call once at app startup.

    Idempotent by design (re-calling replaces the config wholesale), which is
    what keeps SE-1 verifiable: there is no accumulated state to rebuild.
    """
    global _deps
    _deps = deps


def _get_deps() -> _SeamDeps:
    if _deps is None:
        raise RuntimeError("seam not configured: call configure_seam() at startup")
    return _deps


def _authenticate(request: Request) -> str:
    deps = _get_deps()
    try:
        return deps.auth.resolve(
            authorization=request.headers.get("authorization"),
            debug_tenant_header=request.headers.get("x-idensona-tenant"),
        ).tenant_id
    except TenantAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def _resolve_context(request: Request, tenant_id: str) -> RequestContext:
    device_id = request.headers.get("device-id", "")
    if not device_id:
        raise HTTPException(status_code=403, detail="missing device-id header")
    deps = _get_deps()
    try:
        return deps.mapper.resolve_context(
            tenant_id=tenant_id, device_id=device_id
        )
    except DeviceNotMappedError as exc:
        # SE-3: a foreign/unmapped device is a hard 403, never a soft None.
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _reject_tools() -> None:
    """Q-5: tool requests fail closed (V-7 detail envelope)."""
    raise HTTPException(
        status_code=422,
        detail={
            "error": "tools_not_supported",
            "message": (
                "S1 seam does not accept tool requests in P1 "
                "(decision Q-5: function_call disabled on the ecosystem side)"
            ),
        },
    )


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Any:
    """S1 entrypoint. Guard chain first (S3-1/S3-2): auth + device mapping run
    before body parsing, so an unauthorized caller learns nothing about the
    payload schema. Body is read here (async) because the guard chain must run
    before validation costs anything.
    """
    tenant_id = _authenticate(request)
    raw = await _json_body(request)
    # Tools check precedes DTO validation so the dedicated envelope (Q-5)
    # wins over the generic extra-field 422.
    if _has_tools(raw):
        _reject_tools()
    try:
        body = ChatCompletionRequest.model_validate(raw)
    except ValidationError as exc:
        # A-1-C4: unknown fields (tools, logit_bias, ...) → OpenAI-compatible
        # error envelope instead of a bare 422 validation dump.
        raise HTTPException(
            status_code=422,
            detail={
                "error": {
                    "message": "invalid request body",
                    "type": "invalid_request_error",
                    "details": exc.errors(include_url=False),
                }
            },
        ) from exc
    ctx = _resolve_context(request, tenant_id)
    return _handle_chat(ctx, body)


def _has_tools(raw: dict[str, Any]) -> bool:
    return "tools" in raw


async def _json_body(request: Request) -> dict[str, Any]:
    import json

    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="empty body")
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    return parsed


def _handle_chat(ctx: RequestContext, body: ChatCompletionRequest) -> Any:
    """Render skeleton (S3-1): fixed placeholder text, guard chain already done.

    S3-5~S3-8 will replace PLACEHOLDER_REPLY with extract->policy->render while
    keeping this response shape (A-1 contract tests are already written
    against it). ModelInvocation rows land in S6; the L0 ingest (Q-6) lands in
    S3-3 - both plug in at the marked SEAM POINT below without changing the
    response contract.
    """
    started = time.monotonic()
    last_user_text = next(
        (m.content for m in reversed(body.messages) if m.role == "user"), ""
    )
    reply = PLACEHOLDER_REPLY if last_user_text else ""
    headers = _seam_headers(ctx)
    if body.stream:
        from fastapi.responses import StreamingResponse

        return StreamingResponse(
            _sse_stream(body, reply),
            media_type="text/event-stream",
            headers=headers,
        )
    _ = started
    resp = ChatCompletionResponse(
        id=f"cmpl-seam-{int(time.time() * 1000)}",
        created=int(time.time()),
        model=body.model or "idensona-seam",
        choices=[
            ChatCompletionChoice(
                index=0, message=ChatMessage(role="assistant", content=reply)
            )
        ],
        usage=ChatCompletionUsage(
            prompt_tokens=len(last_user_text),
            completion_tokens=len(reply),
            total_tokens=len(last_user_text) + len(reply),
        ),
    )
    headers = _seam_headers(ctx)
    # SEAM POINT (S3-3/S3-5/S3-6/S3-7/S6) — pipeline + ledger plug in here.
    _ = started
    from fastapi.responses import JSONResponse

    return JSONResponse(content=resp.model_dump(), headers=headers)


def _seam_headers(ctx: RequestContext) -> dict[str, str]:
    """F-B3: stable, comparable identity used by Verify (P6)."""
    return {
        "X-Idensona-Instance": f"{ctx.tenant_id}/{ctx.life_id}",
        "X-Idensona-Tenant": ctx.tenant_id,
    }


def _sse_stream(body: ChatCompletionRequest, text: str) -> Iterator[str]:
    """Minimal legal SSE sequence (V-16): role frame, content frames, stop, DONE."""
    import json as _json

    base = {
        "id": f"cmpl-seam-{int(time.time() * 1000)}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": body.model or "idensona-seam",
    }

    def _frame(delta: dict[str, str], finish: str | None = None) -> str:
        payload = dict(base)
        payload["choices"] = [
            {"index": 0, "delta": delta, "finish_reason": finish}
        ]
        return f"data: {_json.dumps(payload)}\n\n"

    yield _frame({"role": "assistant"})
    if text:
        for start in range(0, len(text), 64):
            yield _frame({"content": text[start : start + 64]})
    yield _frame({}, finish="stop")
    yield "data: [DONE]\n\n"
