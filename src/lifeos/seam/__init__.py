"""Seam Layer: the ONLY contact surface between Idensona and its ecosystem.

Three seams (architecture v0.9.2 §5):

- S1 LLM seam: OpenAI-compatible ``/v1/chat/completions`` (xiaozhi-server LLM provider)
- S2 Context seam: ``GET /seam/context`` (xiaozhi-server ``context_providers``)
- S3 Memory seam: ``POST /memories/{op}`` (reuses kernel API)
- S4 Audio-feature seam: reserved (Q-4 decision 2026-11-30), contract pending

Guards (architecture §5.5, enforced by tests/test_seam_*.py):

- ``G1`` external components touch the kernel ONLY through this package
- ``G2`` the seam is stateless - nothing here is authoritative, everything is
  derivable from the authoritative store after a restart
- ``G3`` the seam is independently load-testable without the full ecosystem

Routers (FastAPI ``APIRouter``) live in the sibling ``routers`` submodule so
``app.py`` stays a thin composition root.
"""
