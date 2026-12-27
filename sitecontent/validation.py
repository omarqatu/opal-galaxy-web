"""Validation without saving: what a value would look like on the website, and what is wrong.

Used by ``opal_content_validate``. The rendering is produced by the public template on an
unsaved copy of the catalogue row, so nothing is written, nothing is rolled back, and nothing can
become visible.
"""
from __future__ import annotations

import copy

from . import formatting
from .audit import verify_supply_rendering
from .permissions import ContentError, require_view
from .proposals import compile_structured, validate_resource_values
from .resources import resolve


def validate(user, *, resource_id="", values=None, model_groups=None,
             specification_rows=None) -> dict:
    require_view(user)
    values = values or {}
    if not isinstance(values, dict):
        raise ContentError("values must be an object of field: value.")
    if not resource_id:
        # Formatting only, with no resource: the catalogue contract on its own.
        merged, intended, errors = compile_structured("supply", values, model_groups,
                                                      specification_rows)
        analysis = formatting.validate_supply_values({**merged, "_model_groups": intended}
                                                     if intended else merged)
        return _answer(merged, analysis, errors, structure_valid=None)
    resolved = resolve(resource_id)
    merged, intended, errors = compile_structured(resolved.resource_type, values, model_groups,
                                                  specification_rows)
    structure_error = None
    analysis, warnings, canonical = {}, [], {}
    try:
        canonical, analysis, warnings = validate_resource_values(resolved, merged,
                                                                 intended_groups=intended)
    except ContentError as problem:
        structure_error = str(problem)
    out = _answer(canonical or merged, analysis, errors, structure_valid=structure_error is None)
    out["resource_id"] = resolved.resource_id
    out["structure_error"] = structure_error
    out["warnings"] = warnings
    if resolved.resource_type == "supply" and structure_error is None and not errors:
        row = copy.copy(resolved.obj)
        for name, value in canonical.items():
            from .registry import from_canonical, model_field
            setattr(row, name, from_canonical(model_field("supply", name), value))
        out["expected_public_rendering"] = verify_supply_rendering(row)
    return out


def _answer(values, analysis, errors, *, structure_valid):
    formatting_ok = not errors and not formatting.has_errors(analysis)
    return {"canonical_values": {k: v for k, v in values.items() if not k.startswith("_")},
            "formatting": analysis, "compile_errors": errors,
            "formatting_valid": formatting_ok, "structure_valid": structure_valid,
            "evidence": "not assessed: formatting and structure checks never prove technical "
                        "accuracy",
            "saved": False}
