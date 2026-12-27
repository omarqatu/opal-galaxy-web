"""The catalogue formatting contract, checked with the production renderer itself.

There is no second parser here. ``model_groups``, ``spec_rows``, ``spec_parts`` and the model
identifier pattern are imported from :mod:`core.templatetags.opal`, the filters the public
technical panel (``templates/catalog/includes/tech_panel.html``) uses. Structured input is
compiled into the stored plain-text format and then **parsed back with that renderer**; if the
round trip does not give back the intended groups and items, the discrepancy is reported rather
than papered over.

Three things are kept apart in every answer, because they are different claims:

* ``formatting_valid`` -- the text renders the way the structure intends;
* ``structure_valid`` -- the field values satisfy the model's own constraints;
* ``evidence`` -- whether the content is technically correct. This module never claims it.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from core.templatetags.opal import _GROUP_LABEL, _MODEL_ID, model_groups, spec_parts, spec_rows

SEPARATOR = " \u00b7 "
MIDDLE_DOT = "\u00b7"
#: Characters that are bullets or look-alike dots, never part of the contract.
_BAD_DOTS = re.compile("[\u2022\u2219\u22c5\u30fb\u2027\u25cf\u25aa]")
_HTML = re.compile(r"<\s*/?\s*[A-Za-z][^>]*>")
_MARKDOWN = re.compile(r"^\s*(?:[-*+]\s|#{1,6}\s|\d+\.\s)|\*\*|__|`")
_HEADING = re.compile(r"^[A-Z][\w &/()\-]{1,40}$")
_REFRIGERANT = re.compile(r"(?<![\w-])R-?\d{2,3}[A-Z]?(?![\w-])")


def _issue(code, message, *, severity="error", **extra):
    return {"code": code, "severity": severity, "message": message, **extra}


def _row(text):
    return SimpleNamespace(models_text=text, specs=text,
                           spec_list=lambda: [s.strip() for s in text.splitlines() if s.strip()])


def identifiers(text: str) -> list[str]:
    return [m.group(0) for m in _MODEL_ID.finditer(text or "")]


def refrigerants(text: str) -> list[str]:
    return [m.group(0) for m in _REFRIGERANT.finditer(text or "")]


# ---------------------------------------------------------------- models_text
def compile_model_groups(groups) -> tuple[str, list[dict]]:
    """Structured groups -> stored text. Returns (text, errors)."""
    errors = []
    if not isinstance(groups, list) or not groups:
        return "", [_issue("model_groups_empty", "model_groups must be a non-empty list of "
                                                 "{heading, items}.")]
    parts = []
    for index, group in enumerate(groups):
        if not isinstance(group, dict):
            errors.append(_issue("model_group_invalid", f"Group {index + 1} must be an object."))
            continue
        heading = group.get("heading") or ""
        items = group.get("items")
        if not isinstance(heading, str):
            errors.append(_issue("heading_invalid", f"Group {index + 1}: heading must be text."))
            heading = ""
        heading = heading.strip().rstrip(":").strip()
        if not isinstance(items, list) or not items or not all(isinstance(i, str) for i in items):
            errors.append(_issue("group_items_invalid",
                                 f"Group {index + 1} needs a non-empty list of item strings."))
            continue
        clean = []
        for item in items:
            text = item.strip()
            if not text:
                errors.append(_issue("empty_item", f"Group {index + 1} has an empty item."))
                continue
            if MIDDLE_DOT in text:
                errors.append(_issue("separator_inside_item",
                                     f"Item {text!r} contains a middle dot; put each item "
                                     "separately in items instead.", item=text))
            if "\n" in text:
                errors.append(_issue("newline_in_item", f"Item {text!r} contains a line break."))
            clean.append(text)
        if heading and not _HEADING.match(heading):
            errors.append(_issue(
                "invalid_heading",
                f"Heading {heading!r} must start with a capital A-Z, be 2-41 characters, and use "
                "only letters, digits, spaces and & / ( ) - _.", heading=heading))
        if index > 0 and not heading:
            errors.append(_issue(
                "missing_heading",
                f"Group {index + 1} has no heading; only the first group may be unlabelled, or "
                "its items would merge into the previous group."))
        body = SEPARATOR.join(clean)
        parts.append(f"{heading}: {body}" if heading else body)
    return SEPARATOR.join(parts), errors


def analyse_models_text(text: str, intended=None) -> dict:
    """How the production renderer reads a models_text value, and anything wrong with it."""
    issues = []
    text = text or ""
    if not text.strip():
        issues.append(_issue("models_empty", "models_text is required and must not be empty."))
    if "\n" in text or "\r" in text:
        issues.append(_issue("models_multiline", "models_text must be one physical line."))
    if _HTML.search(text):
        issues.append(_issue("html_not_allowed", "HTML is not allowed."))
    if _MARKDOWN.search(text):
        issues.append(_issue("markdown_not_allowed", "Markdown or bullets are not allowed."))
    if _BAD_DOTS.search(text):
        issues.append(_issue("bullet_character",
                             "Use only ' · ' (U+00B7) as the separator, not bullets or other dots."))
    for match in re.finditer(MIDDLE_DOT, text):
        start = match.start()
        if text[start - 1:start] != " " or text[start + 1:start + 2] != " ":
            issues.append(_issue("invalid_separator",
                                 "Every middle dot must be written ' · ' with one space either "
                                 "side.", position=start))
            break
    if re.search(r"\s{2,}", text):
        issues.append(_issue("double_space", "Repeated spaces.", severity="warning"))
    stripped = text.strip()
    if stripped.endswith(MIDDLE_DOT) or stripped.startswith(MIDDLE_DOT):
        issues.append(_issue("dangling_separator", "Leading or trailing separator."))
    if f"{MIDDLE_DOT} {MIDDLE_DOT}" in text or f"{MIDDLE_DOT}{MIDDLE_DOT}" in text:
        issues.append(_issue("empty_group", "Empty item between two separators."))

    groups = model_groups(_row(text)) if text.strip() else []
    rendered = []
    for label, items in groups:
        rendered.append({"heading": label, "items": list(items),
                         "highlighted_identifiers": [identifiers(i) for i in items]})
        if label and not items:
            issues.append(_issue("heading_without_content", f"Heading {label!r} has no items."))
        for item in items:
            if SEPARATOR in item:
                issues.append(_issue(
                    "numeric_continuation",
                    f"The renderer joins {item!r} into one item, because the fragment after ' · ' "
                    "looks like a continuation (a bare number or short code). Check that this is "
                    "intended (e.g. '50ZPM 36 · 48 · 60').", severity="warning", item=item))
    # A "Heading:" written in the middle of an item that the renderer did not recognise.
    for chunk in text.split(SEPARATOR):
        candidate = re.match(r"^\s*([A-Za-z][^:]{0,60}):\s", chunk)
        if candidate and not _GROUP_LABEL.match(chunk.strip()):
            issues.append(_issue(
                "unrecognised_heading",
                f"{candidate.group(1)!r} looks like a heading but the renderer will not treat it as "
                "one (it must start with a capital A-Z and be 2-41 supported characters).",
                severity="warning"))
    result = {
        "canonical_text": text,
        "rendered_groups": rendered,
        "group_headings": [g["heading"] for g in rendered if g["heading"]],
        "rendered_items": [i for g in rendered for i in g["items"]],
        "highlighted_identifiers": identifiers(text),
        "refrigerants_not_highlighted": refrigerants(text),
    }
    if intended is not None:
        expected = [(g.get("heading", "").strip().rstrip(":").strip(),
                     [i.strip() for i in g.get("items", [])]) for g in intended
                    if isinstance(g, dict)]
        actual = [(g["heading"], g["items"]) for g in rendered]
        result["round_trip_ok"] = expected == actual
        if not result["round_trip_ok"]:
            issues.append(_issue(
                "round_trip_mismatch",
                "The public renderer would not show these groups and items exactly as given "
                "(items merged or split differently). Nothing was rewritten; adjust the input or "
                "confirm the merge is intended.",
                severity="warning" if all(i["code"] != "invalid_heading" for i in issues)
                else "error",
                expected=[{"heading": h, "items": i} for h, i in expected],
                rendered=[{"heading": h, "items": i} for h, i in actual]))
    result["issues"] = issues
    return result


# ---------------------------------------------------------------- specs
def compile_spec_rows(rows) -> tuple[str, list[dict]]:
    if not isinstance(rows, list) or not all(isinstance(r, str) for r in rows):
        return "", [_issue("specification_rows_invalid",
                           "specification_rows must be a list of strings.")]
    errors, clean = [], []
    for row in rows:
        if "\n" in row or "\r" in row:
            errors.append(_issue("newline_in_row", f"Row {row!r} contains a line break; give each "
                                                   "row separately."))
        text = row.strip()
        if not text:
            errors.append(_issue("empty_row", "Empty specification row."))
            continue
        clean.append(text)
    return "\n".join(clean), errors


def analyse_specs(text: str, *, pending: bool = False) -> dict:
    issues = []
    text = (text or "").replace("\r\n", "\n")
    lines = text.split("\n") if text else []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            issues.append(_issue("empty_spec_row", f"Line {number} is empty; remove blank lines.",
                                 line=number))
            continue
        if line != line.strip():
            issues.append(_issue("spec_whitespace", f"Line {number} has leading or trailing "
                                                    "spaces.", severity="warning", line=number))
        if _HTML.search(line):
            issues.append(_issue("html_not_allowed", f"Line {number}: HTML is not allowed.",
                                 line=number))
        if _MARKDOWN.search(line):
            issues.append(_issue("markdown_not_allowed",
                                 f"Line {number}: Markdown or bullets are not allowed.",
                                 line=number))
        if _BAD_DOTS.search(line):
            issues.append(_issue("bullet_character", f"Line {number}: use ' · ' only.",
                                 line=number))
        for match in re.finditer(MIDDLE_DOT, line):
            s = match.start()
            if line[s - 1:s] != " " or line[s + 1:s + 2] != " ":
                issues.append(_issue("invalid_separator", f"Line {number}: a middle dot must be "
                                                          "written ' · '.", line=number))
                break
    row = SimpleNamespace(spec_list=lambda: [s.strip() for s in text.splitlines() if s.strip()])
    rendered = spec_rows(row)
    capacity_rows = [n for n, r in enumerate(rendered) if r["btu"]]
    if capacity_rows and capacity_rows[0] != 0:
        issues.append(_issue("capacity_not_first",
                             "A BTU row exists but is not the first row; the primary cooling "
                             "capacity is preferred first when it is verified.",
                             severity="warning"))
    for n, r in enumerate(rendered):
        if r["btu"] and not re.search(r"\d", r["text"]):
            issues.append(_issue("unexpected_capacity_highlight",
                                 f"Row {n + 1} mentions BTU without a figure but will be "
                                 "highlighted as a capacity.", severity="warning"))
    return {
        "canonical_text": text,
        "rendered_rows": [{"text": r["text"], "parts": spec_parts(r["text"]),
                           "capacity_highlighted": r["btu"]} for r in rendered],
        "capacity_highlighted_rows": capacity_rows,
        "displayed": bool(rendered) and not pending,
        "display_note": ("pending=true: the specifications are hidden and the 'confirmed on the "
                         "quote' text is shown instead." if pending else
                         ("No specifications: the 'confirmed on the quote' text is shown."
                          if not rendered else "Specifications are shown.")),
        "issues": issues,
    }


# ---------------------------------------------------------------- tonnage
def check_tonnage(minimum, maximum) -> list[dict]:
    issues = []
    values = {}
    for name, value in (("nominal_tons_min", minimum), ("nominal_tons_max", maximum)):
        if value in (None, ""):
            values[name] = None
            continue
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            issues.append(_issue("tonnage_not_a_number", f"{name} must be a number or null."))
            continue
        if number <= 0:
            issues.append(_issue("tonnage_not_positive", f"{name} must be greater than zero."))
        if number.as_tuple().exponent < -2:
            issues.append(_issue("tonnage_precision", f"{name} allows at most 2 decimal places."))
        if abs(number) >= Decimal("10000"):
            issues.append(_issue("tonnage_too_large", f"{name} must be below 10000."))
        values[name] = number
    low, high = values.get("nominal_tons_min"), values.get("nominal_tons_max")
    if low is not None and high is not None and low > high:
        issues.append(_issue("tonnage_range_inverted",
                             "nominal_tons_min is greater than nominal_tons_max."))
    return issues


#: Layout only: runs of whitespace (spaces, line breaks) and the middle-dot separator.
_LAYOUT = re.compile(r"[\s\u00b7]+")


def material_tokens(text) -> list[str]:
    """What a technical text claims, ignoring only what is certainly layout.

    Used to tell a reformat (which needs no evidence) from a new claim (which does), so it is
    conservative: only spacing, line breaks, the ' · ' separator and a list comma or semicolon at
    the end of an item are ignored. Everything else is kept exactly -- case, signs (``-10`` is not
    ``10``), comparison and tolerance symbols (``≤``, ``≥``, ``±``), ``%``, units, and the
    hyphens, slashes, underscores and spacing inside model identifiers -- because any of them can
    change what the text claims. When in doubt the change is treated as material and needs a
    source; nothing is rewritten.
    """
    text = unicodedata.normalize("NFC", str(text or ""))
    tokens = (part.rstrip(",;") for part in _LAYOUT.split(text))
    return [t for t in tokens if t]


def validate_supply_values(values: dict) -> dict:
    """Formatting analysis for any supply fields present in ``values`` (canonical strings)."""
    out = {}
    if "models_text" in values:
        out["models_text"] = analyse_models_text(values["models_text"] or "",
                                                 intended=values.get("_model_groups"))
    if "specs" in values:
        out["specs"] = analyse_specs(values["specs"] or "", pending=bool(values.get("pending")))
    if "nominal_tons_min" in values or "nominal_tons_max" in values:
        out["nominal_tonnage"] = {"issues": check_tonnage(values.get("nominal_tons_min"),
                                                          values.get("nominal_tons_max"))}
    return out


def has_errors(analysis: dict) -> bool:
    return any(issue["severity"] == "error"
               for part in analysis.values() for issue in part.get("issues", []))
