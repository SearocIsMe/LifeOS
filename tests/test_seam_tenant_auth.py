"""P1: seam tenant auth + identity mapping tests (T-104, A-2/A-8/A-9)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from lifeos.context import DEFAULT_TENANT
from lifeos.seam.identity_map import (
    DeviceBindConflict,
    DeviceNotMappedError,
    IdentityMapper,
)
from lifeos.seam.tenant_auth import TenantAuthError, TenantAuthenticator
from lifeos.store.memory_store import InMemoryStore, IsolationError


def _now() -> datetime:
    return datetime(2026, 11, 30, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# S0b-part: tenant auth (F-B4: key -> tenant, no self-reported header)
# --------------------------------------------------------------------------- #
def test_valid_key_resolves_tenant() -> None:
    auth = TenantAuthenticator({"ik-aaa": "tenant-a", "ik-bbb": "tenant-b"})
    assert auth.resolve(authorization="Bearer ik-aaa").tenant_id == "tenant-a"
    assert auth.resolve(authorization="Bearer ik-bbb").tenant_id == "tenant-b"


def test_unknown_key_fails_closed() -> None:
    auth = TenantAuthenticator({"ik-aaa": "tenant-a"})
    with pytest.raises(TenantAuthError):
        auth.resolve(authorization="Bearer ik-unknown")


def test_missing_key_falls_back_to_default_tenant_only_when_allowed() -> None:
    auth = TenantAuthenticator({"ik-aaa": "tenant-a"}, allow_unauthenticated_default_tenant=True)
    assert auth.resolve().tenant_id == "default"

    strict = TenantAuthenticator({"ik-aaa": "tenant-a"}, allow_unauthenticated_default_tenant=False)
    with pytest.raises(TenantAuthError):
        strict.resolve()


def test_debug_header_cannot_override_authenticated_tenant() -> None:
    auth = TenantAuthenticator({"ik-aaa": "tenant-a"})
    # Even if someone passes a debug header claiming tenant-b, the key wins.
    cred = auth.resolve(
        authorization="Bearer ik-aaa", debug_tenant_header="tenant-b"
    )
    assert cred.tenant_id == "tenant-a"


def test_wrong_scheme_rejected() -> None:
    auth = TenantAuthenticator({"ik-aaa": "tenant-a"})
    with pytest.raises(TenantAuthError):
        auth.resolve(authorization="Basic ik-aaa")
    with pytest.raises(TenantAuthError):
        auth.resolve(authorization="Bearer")


def test_blank_key_or_tenant_rejected_at_construction() -> None:
    with pytest.raises(TenantAuthError):
        TenantAuthenticator({"  ": "tenant-a"})
    with pytest.raises(TenantAuthError):
        TenantAuthenticator({"ik-aaa": "  "})


# --------------------------------------------------------------------------- #
# Identity mapping (Q-1: device bound to exactly one life_id)
# --------------------------------------------------------------------------- #
def _bound_store() -> InMemoryStore:
    """Store with tenant-a/life-1 created (no device bound yet)."""
    store = InMemoryStore()
    store.create_instance(
        life_id="life-1",
        personality_seed="seed",
        born_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        schema_version="v1",
        tenant_id="tenant-a",
    )
    return store


def test_bind_and_resolve_life() -> None:
    mapper = IdentityMapper(_bound_store())
    mapper.bind(
        tenant_id="tenant-a",
        device_id="dev-1",
        life_id="life-1",
        client_id="c1",
        at=_now(),
    )
    assert mapper.resolve_life(tenant_id="tenant-a", device_id="dev-1") == "life-1"


def test_bind_is_idempotent_for_same_life() -> None:
    mapper = IdentityMapper(_bound_store())
    b1 = mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    b2 = mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    assert b1 == b2


def test_rebind_to_different_life_rejected() -> None:
    mapper = IdentityMapper(_bound_store())
    mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    with pytest.raises(DeviceBindConflict):
        mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-X", at=_now())


def test_bind_to_unknown_instance_rejected() -> None:
    mapper = IdentityMapper(_bound_store())
    with pytest.raises(IsolationError):
        mapper.bind(
            tenant_id="tenant-a", device_id="dev-9", life_id="ghost", at=_now()
        )


def test_bind_then_unbind_not_supported_message() -> None:
    """Q-1: bindings are immutable; no unbind API exists on purpose."""
    mapper = IdentityMapper(_bound_store())
    mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    assert not hasattr(mapper, "unbind")


def test_unmapped_device_raises_device_not_mapped() -> None:
    mapper = IdentityMapper(_bound_store())
    with pytest.raises(DeviceNotMappedError):
        mapper.resolve_life(tenant_id="tenant-a", device_id="ghost-dev")


def test_identity_map_is_tenant_scoped() -> None:
    mapper = IdentityMapper(_bound_store())
    mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    # Same device id in tenant-b: unbound (different isolation scope).
    with pytest.raises(DeviceNotMappedError):
        mapper.resolve_life(tenant_id="tenant-b", device_id="dev-1")


def test_resolve_context_builds_request_context() -> None:
    from lifeos.context import RequestContext

    mapper = IdentityMapper(_bound_store())
    mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    ctx = mapper.resolve_context(tenant_id="tenant-a", device_id="dev-1")
    assert isinstance(ctx, RequestContext)
    assert ctx.tenant_id == "tenant-a"
    assert ctx.life_id == "life-1"


def test_device_binding_wrapped_by_request_context() -> None:
    """The context predicates produced by the mapper match store lookups."""
    store = _bound_store()
    mapper = IdentityMapper(store)
    mapper.bind(tenant_id="tenant-a", device_id="dev-1", life_id="life-1", at=_now())
    ctx = mapper.resolve_context(tenant_id="tenant-a", device_id="dev-1")
    preds = ctx.as_predicates()
    assert preds == {"tenant_id": "tenant-a", "life_id": "life-1"}
    # Predicates work directly against the store lookup.
    inst = store.get_instance(**preds)
    assert inst is not None and inst.life_id == "life-1"
