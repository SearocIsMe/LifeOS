"""API-key -> tenant resolution for the seam layer (CH-A prerequisite).

Decision anchors (P1 plan §4): Q-3 fail-closed; spec §7.5 DS-2 (no data leaves
the box for auth); architecture §6.4 TL-2 (an API key is bound to exactly one
tenant and can never name a foreign life_id).

The lookup table is **deployment-injected configuration**, not state the seam
mutates: loading it at construction keeps SE-1 (statelessness) intact as long
as callers treat the resolver as immutable for the process lifetime. Rotating
keys means re-creating the app with a new table - acceptable for P1, replaced
by the ops channel in P6.

The ``X-Idensona-Tenant`` debug header is accepted only when auth is disabled
(local dev); once keys exist, the header can never override them (TL-2).
"""

from __future__ import annotations

from dataclasses import dataclass

from lifeos.entities import DEFAULT_TENANT


class TenantAuthError(PermissionError):
    """Raised when the caller cannot be bound to exactly one tenant."""


@dataclass(frozen=True)
class TenantCredential:
    tenant_id: str

    def __post_init__(self) -> None:
        if not self.tenant_id or not str(self.tenant_id).strip():
            raise TenantAuthError("tenant_id must be non-empty")


class TenantAuthenticator:
    """Resolves a bearer credential to exactly one tenant.

    ``keys`` maps ``api_key -> tenant_id``. Keys are compared verbatim (no
    trimming/case-folding) - a whitespace difference is a different key, which
    keeps the fail-closed posture honest.
    """

    def __init__(
        self,
        keys: dict[str, str] | None = None,
        *,
        allow_unauthenticated_default_tenant: bool = True,
    ) -> None:
        self._keys: dict[str, str] = dict(keys or {})
        self._allow_default = allow_unauthenticated_default_tenant
        for key, tenant in self._keys.items():
            if not key or not str(key).strip():
                raise TenantAuthError("api key must be non-empty")
            if not tenant or not str(tenant).strip():
                raise TenantAuthError(f"api key {key[:6]}... has empty tenant")

    def resolve(
        self,
        *,
        authorization: str | None = None,
        debug_tenant_header: str | None = None,
    ) -> TenantCredential:
        """Return the tenant credential for a request, or raise.

        Resolution order:
        1. ``Authorization: Bearer <key>`` -> exact match in the key table.
        2. If no Authorization header at all and unauthenticated-default mode is
           on (single-tenant/local dev), return the default tenant.
        3. Anything else (wrong scheme, unknown key, debug header alone) fails
           closed.

        ``debug_tenant_header`` is explicitly ignored in every resolved path:
        once keys exist the header can never override them (TL-2 / F-B2).
        """
        if authorization:
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() != "bearer" or not token:
                raise TenantAuthError("authorization must be 'Bearer <api_key>'")
            tenant = self._keys.get(token)
            if tenant is None:
                raise TenantAuthError("unknown api key")
            return TenantCredential(tenant_id=tenant)

        if self._allow_default:
            return TenantCredential(tenant_id=DEFAULT_TENANT)

        raise TenantAuthError("missing bearer credential")

    @property
    def allows_unauthenticated_default(self) -> bool:
        return self._allow_default
