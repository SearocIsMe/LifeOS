"""Device -> instance identity map for the seam layer (T-104).

Decision anchors (P1 plan §4):
- Q-1: one device is bound to exactly ONE ``life_id``
  (``MAPPING_STRATEGY = "device_bound_single"``). A family member is another
  ``subject_id`` inside the same instance, never another instance.
- Q-3: unknown device/lookup failure fails closed - the store's
  ``IsolationError`` propagates, callers translate it to HTTP 403.
- SE-2: the same (device_id, client_id) pair always resolves to the same
  ``life_id`` for the lifetime of the deployment.

Statelessness (SE-1 / guard G2): this module holds NO persistent state of its
own. The authoritative map lives in the store (``InMemoryStore`` today, the
``device_identity_map`` table when PG arrives). Rebuilding it after a restart
is therefore automatic - nothing here survives a process beyond what the
authoritative store already holds. No process-level cache is added (F-C
discussion in the P1 review): HK lookups hit the store directly, which is O(1)
in-memory and trivially indexed in PG.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lifeos.context import DEFAULT_TENANT
from lifeos.store.memory_store import InMemoryStore, IsolationError

#: Q-1 decision constant. Changing it requires an ADR + data migration.
MAPPING_STRATEGY = "device_bound_single"


class DeviceNotMappedError(IsolationError):
    """Raised when the device has no binding in this tenant (HTTP 403 upstream)."""


class DeviceBindConflict(ValueError):
    """Raised when a device is re-bound while bindings are immutable (Q-1)."""


@dataclass(frozen=True)
class DeviceBinding:
    tenant_id: str
    device_id: str
    client_id: str
    life_id: str
    bound_at: datetime


class IdentityMapper:
    """Read/write access to the device -> instance binding.

    The store owns the authoritative rows; this class only normalizes access
    (default tenant, error typing) so seam handlers stay thin. It is stateless
    apart from holding the store reference, which SE-1 permits because the
    store is the authoritative persistence, not seam-owned state.
    """

    def __init__(self, store: InMemoryStore) -> None:
        self._store = store

    def bind(
        self,
        *,
        tenant_id: str,
        device_id: str,
        life_id: str,
        client_id: str = "",
        at: datetime,
    ) -> DeviceBinding:
        """Bind a device to an instance within one tenant (idempotent).

        Re-binding to a DIFFERENT life is rejected per Q-1; re-binding to the
        same life is a no-op returning the existing binding (idempotent
        retries, e.g. a device re-connecting after a network blip).
        """
        existing = self._store.get_device_binding(
            tenant_id=tenant_id, device_id=device_id
        )
        if existing is not None:
            if existing.life_id == life_id:
                return existing
            raise DeviceBindConflict(
                f"device {device_id!r} already bound to {existing.life_id!r}; "
                f"re-binding to {life_id!r} requires F11 export/import"
            )
        if self._store.get_instance(life_id=life_id, tenant_id=tenant_id) is None:
            raise IsolationError(
                f"cannot bind device {device_id!r} to unknown instance {life_id!r}"
            )
        binding = DeviceBinding(
            tenant_id=tenant_id,
            device_id=device_id,
            client_id=client_id,
            life_id=life_id,
            bound_at=at,
        )
        self._store.put_device_binding(binding)
        return binding

    def resolve_life(
        self,
        *,
        tenant_id: str,
        device_id: str,
    ) -> str:
        """Fail-closed life lookup (SE-2/SE-3): unknown device raises."""
        binding = self._store.get_device_binding(
            tenant_id=tenant_id, device_id=device_id
        )
        if binding is None:
            raise DeviceNotMappedError(
                f"device {device_id!r} is not mapped to any instance in "
                f"tenant {tenant_id!r}"
            )
        return binding.life_id

    def resolve_context(self, *, tenant_id: str, device_id: str):
        """Convenience: build the RequestContext without importing cycles here.

        Returns the context; any missing instance raises IsolationError via
        the store's own predicate.
        """
        from lifeos.context import RequestContext

        life_id = self.resolve_life(tenant_id=tenant_id, device_id=device_id)
        return RequestContext(tenant_id=tenant_id or DEFAULT_TENANT, life_id=life_id)
