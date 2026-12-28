"""Hard guards. These exist so that an authorisation rule cannot be broken by accident.

Two rules are enforced here, before any image is read or any request is sent:

1. No client photograph may ever leave this machine. Phase 1 is authorised for
   non-client evaluation data only, until Opal Galaxy gives written approval.
   The repository itself contains Opal project photographs (``seed/images/gal-*.jpg``
   are the real field gallery), so the repository tree is refused wholesale.

2. No paid API call may run before the benchmark budget is approved. The remote
   providers refuse to start unless the operator passes an explicit, dated
   approval token on the command line.

Both guards fail closed: if the check cannot be completed, the run stops.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Directories that hold client material. Nothing under these is ever read as
#: evaluation data, whatever a manifest claims.
FORBIDDEN_ROOTS = (
    REPO_ROOT / "seed",
    REPO_ROOT / "review",
    REPO_ROOT / "static",
    REPO_ROOT / "data",
)


class AuthorisationError(RuntimeError):
    """Raised when a guard refuses. Never caught inside the harness."""


def assert_not_client_material(path: Path) -> None:
    """Refuse any evaluation image that lives inside the project repository."""
    resolved = Path(path).resolve()
    for root in FORBIDDEN_ROOTS:
        if root == resolved or root in resolved.parents:
            raise AuthorisationError(
                f"Refused: {resolved} is inside {root}, which holds Opal client material. "
                "Phase 1 is authorised for non-client evaluation data only."
            )
    if REPO_ROOT in resolved.parents and "benchmark/datasets" not in resolved.as_posix():
        raise AuthorisationError(
            f"Refused: {resolved} is inside the repository but not under benchmark/datasets/."
        )


def assert_dataset_authorised(manifest: dict, manifest_path: Path) -> None:
    """Every evaluation image must carry a licence and a consent statement.

    ``provenance`` must be one of:
      - ``open_licence``   : a licence that permits this use, named in ``licence``
      - ``synthetic``      : generated; no real person or real plate is depicted
      - ``operator_owned`` : photographed by Omar Digital, with consent recorded
    ``client_photograph`` must be false for every image until Opal approves.
    """
    allowed = {"open_licence", "synthetic", "operator_owned"}
    for entry in manifest.get("images", []):
        image_id = entry.get("image_id", "<missing id>")
        provenance = entry.get("provenance")
        if provenance not in allowed:
            raise AuthorisationError(
                f"{manifest_path}: image {image_id} has provenance {provenance!r}; "
                f"expected one of {sorted(allowed)}."
            )
        if entry.get("client_photograph"):
            raise AuthorisationError(
                f"{manifest_path}: image {image_id} is marked as a client photograph. "
                "Opal Galaxy's written approval is pending; this image may not be used."
            )
        if provenance == "open_licence" and not entry.get("licence"):
            raise AuthorisationError(
                f"{manifest_path}: image {image_id} is open_licence but names no licence."
            )
        if provenance == "operator_owned" and not entry.get("consent_reference"):
            raise AuthorisationError(
                f"{manifest_path}: image {image_id} is operator_owned but records no consent."
            )


#: Set by the operator once the budget in the Phase 1 report has been approved.
#: Format: ``YYYY-MM-DD:<approver>``, e.g. ``2026-12-23:omar``.
BUDGET_APPROVAL_ENV = "OPAL_BENCHMARK_BUDGET_APPROVAL"


def assert_paid_execution_approved(provider_name: str, approval: str | None = None) -> str:
    """Refuse to run a billable provider without an explicit approval token."""
    token = approval or os.environ.get(BUDGET_APPROVAL_ENV, "")
    if not token or ":" not in token:
        raise AuthorisationError(
            f"Refused: provider {provider_name!r} bills for every call, and the benchmark "
            f"budget has not been approved. Set {BUDGET_APPROVAL_ENV}=YYYY-MM-DD:<approver> "
            "or pass --budget-approved, only after the estimate has been accepted."
        )
    return token


def load_manifest(manifest_path: Path) -> dict:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert_dataset_authorised(manifest, manifest_path)
    base = Path(manifest_path).parent
    for entry in manifest.get("images", []):
        assert_not_client_material(base / entry["file"])
    return manifest
