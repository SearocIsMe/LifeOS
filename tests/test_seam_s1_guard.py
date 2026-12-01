"""S3-1/S3-2 acceptance tests: guard chain of the S1 seam endpoint.

Covers (P1 plan §2.3): A-2 (stable mapping), A-8 (key->tenant), A-9
(cross-tenant denial, one-vote-veto level), plus the OpenAI error envelope for
tools (A-1-C4) and the placeholder contract (S3-1 skeleton scope).

The FastAPI app is built fresh per test via TestClient with configure_seam();
state lives in the InMemoryStore held by the test, so SE-1 (rebuild-from-store)
is exercised every time.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lifeos.seam import s1_llm
from lifeos.seam.identity_map import IdentityMapper
from lifeos.seam.s1_llm import PLACEHOLDER_REPLY, _SeamDeps
from lifeos.seam.tenant_auth import TenantAuthenticator
from lifeos.store.memory_store import InMemoryStore


def _ts() -> datetime:
    return datetime(2026, 12, 1, tzinfo=timezone.utc)


URL = "/v1/chat/completions"


@pytest.fixture()
def client():
    store = InMemoryStore()
    for tenant in ("default", "tenant-a", "tenant-b"):
        store.create_instance(
            life_id="life-1",
            personality_seed=f"seed-{tenant}",
            born_at=_ts(),
            schema_version="v1",
            tenant_id=tenant,
        )
    # CH-A posture: strict — requests without a valid key get 401, and the
    # unauthenticated default-tenant fallback is disabled.
    auth = TenantAuthenticator(
        {"ik-a": "tenant-a", "ik-b": "tenant-b"},
        allow_unauthenticated_default_tenant=False,
    )
    mapper = IdentityMapper(store)
    for tenant, device in (("tenant-a", "dev-a"), ("tenant-b", "dev-b")):
        mapper.bind(
            tenant_id=tenant, device_id=device, life_id="life-1", at=_ts()
        )

    app = FastAPI()
    app.include_router(s1_llm.router)
    s1_llm.configure_seam(_SeamDeps(store, auth, mapper))

    # Hold the store for side-effect assertions.
    app.state.store_ref = store
    with TestClient(app) as tc:
        yield tc, store


def _post(
    client: TestClient,
    *,
    key: str = "ik-a",
    device: str = "dev-a",
    body: dict | None = None,
) -> "TestClient.response":  # type: ignore[name-defined]
    return client.post(
        URL,
        json=body or {"messages": [{"role": "user", "content": "hello"}]},
        headers={"Authorization": f"Bearer {key}", "device-id": device},
    )


# --------------------------------------------------------------------------- #
# A-8: key -> tenant (happy path)
# --------------------------------------------------------------------------- #
def test_a8_tenant_a_key_reaches_tenant_a_instance(client) -> None:
    tc, _ = client
    res = _post(tc, key="ik-a", device="dev-a")
    assert res.status_code == 200
    assert res.headers["X-Idensona-Instance"] == "tenant-a/life-1"
    body = res.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == PLACEHOLDER_REPLY


def test_a8_tenant_b_key_reaches_tenant_b_instance(client) -> None:
    tc, _ = client
    res = _post(tc, key="ik-b", device="dev-b")
    assert res.status_code == 200
    assert res.headers["X-Idensona-Instance"] == "tenant-b/life-1"


# --------------------------------------------------------------------------- #
# A-2: mapping stability
# --------------------------------------------------------------------------- #
def test_a2_same_device_maps_stable(client) -> None:
    tc, _ = client
    inst1 = _post(tc).headers["X-Idensona-Instance"]
    inst2 = _post(tc).headers["X-Idensona-Instance"]
    assert inst1 == inst2 == "tenant-a/life-1"


# --------------------------------------------------------------------------- #
# Guards: fail closed (A-2 reject / A-9 cross-tenant)
# --------------------------------------------------------------------------- #
def test_missing_auth_401(client) -> None:
    tc, _ = client
    res = tc.post(
        URL,
        json={"messages": [{"role": "user", "content": "x"}]},
        headers={"device-id": "dev-a"},
    )
    assert res.status_code == 401


def test_wrong_key_401(client) -> None:
    tc, _ = client
    res = _post(tc, key="ik-nope")
    assert res.status_code == 401


def test_unmapped_device_403(client) -> None:
    tc, store = client
    res = _post(tc, key="ik-a", device="dev-ghost")
    assert res.status_code == 403
    assert store.raw_events == []  # zero side effects


def test_a9_cross_tenant_device_denied_403(client) -> None:
    tc, store = client
    # tenant-a key asks for tenant-b's bound device -> denied, zero writes.
    res = _post(tc, key="ik-a", device="dev-b")
    assert res.status_code == 403
    assert store.raw_events == []
    assert store.memories == []
    assert store.l2_events == []


def test_missing_device_header_403(client) -> None:
    tc, store = client
    res = tc.post(
        URL,
        json={"messages": [{"role": "user", "content": "x"}]},
        headers={"Authorization": "Bearer ik-a"},
    )
    assert res.status_code == 403
    assert store.raw_events == []


# --------------------------------------------------------------------------- #
# Q-5: tools fail closed (OpenAI-compatible error envelope, A-1-C4)
# --------------------------------------------------------------------------- #
def test_tools_request_422_no_side_effects(client) -> None:
    tc, store = client
    res = _post(
        tc,
        body={
            "messages": [{"role": "user", "content": "x"}],
            "tools": [{"type": "function", "function": {"name": "f"}}],
        },
    )
    assert res.status_code == 422
    assert res.json()["detail"]["error"] == "tools_not_supported"
    assert store.raw_events == []  # rejected before any ingest


# --------------------------------------------------------------------------- #
# Skeleton contract: streaming flag accepted, response headers present
# --------------------------------------------------------------------------- #
def test_stream_true_returns_sse_frames(client) -> None:
    tc, _ = client
    res = tc.post(
        URL,
        json={"messages": [{"role": "user", "content": "hello"}], "stream": True},
        headers={"Authorization": "Bearer ik-a", "device-id": "dev-a"},
    )
    assert res.status_code == 200
    assert res.text.startswith("data: ")
    assert "assistant" in res.text
    assert "data: [DONE]" in res.text
