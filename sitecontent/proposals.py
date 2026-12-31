"""Editorial proposals: batches and field-level changes. Nothing here touches public content.

A proposal records the server's own reading of the live value (the baseline) beside the proposed
value. The client never supplies a "before" value, and nothing it says about revisions is
trusted. Validation here is the model's own (types, lengths, choices, required) plus the
catalogue formatting contract; evidence is checked when a publication is prepared.
"""
from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.db import transaction

from . import formatting, registry
from .models import ContentBatch, ContentChange
from .permissions import (ContentError, ContentNotFound, ContentPermissionRefused, may_publish,
                          visible_to,
                          require_propose, require_view)
from .registry import RESOURCES, to_canonical
from .resources import contact_settings, describe, faq_locations, resolve, resolve_object

#: Fields that look like content but are contact destinations or structure, and are refused by
#: name with an explanation rather than a bare "unknown field".
PROTECTED = {
    "call_number": "telephone number", "whatsapp_number": "WhatsApp number",
    "whatsapp_enabled": "WhatsApp button", "email": "email address",
    "address_en": "address", "address_ar": "address", "google_maps_url": "map link",
    "slug": "URL", "sort_order": "ordering", "url_path": "URL", "logo": "logo",
    "image": "image", "hero_image": "image", "icon": "icon", "name": "brand name",
    "title": "page title (admin)", "kind": "page kind",
    "brand": "product-brand relationship; a NEW relationship is proposed with "
             "opal_content_add_supply where catalogue expansion is enabled, and an existing one is "
             "never moved to another brand",
    "category": "product-brand relationship; an existing entry is never moved to another "
                "category",
}
MAX_CHANGES_PER_CALL = 100
_ARABIC = re.compile(r"[\u0600-\u06FF]")


def _client_fields(oauth_client):
    return {"oauth_client_id": getattr(oauth_client, "client_id", "") or "",
            "oauth_client_name": getattr(oauth_client, "name", "") or ""}


# ---------------------------------------------------------------- batches
def create_batch(user, *, title="", notes="", oauth_client=None, channel="mcp") -> dict:
    require_propose(user)
    if not isinstance(title, str) or len(title) > 200:
        raise ContentError("title must be text of at most 200 characters.")
    batch = ContentBatch.objects.create(
        title=title.strip(), notes=str(notes or "")[:5000], created_by=user,
        created_by_username=user.get_username(), channel=channel,
        **_client_fields(oauth_client))
    return batch_summary(batch)


def get_batch(user, batch_id, *, for_write=False) -> ContentBatch:
    (require_propose if for_write else require_view)(user)
    batch = ContentBatch.objects.filter(uuid=_uuid(batch_id)).first() or \
        ContentBatch.objects.filter(reference=str(batch_id).strip()).first()
    if batch is None or not visible_to(user, batch.created_by_id):
        raise ContentNotFound(f"No content batch {batch_id}.")
    if for_write:
        if batch.status != ContentBatch.OPEN:
            raise ContentError(f"Batch {batch.reference} is closed.")
        if batch.created_by_id != user.pk and not may_publish(user):
            raise ContentPermissionRefused(
                f"Batch {batch.reference} belongs to another account; only its author or a "
                "content publisher may change it.")
    return batch


def _uuid(value):
    import uuid
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def change_summary(change: ContentChange, *, live=None, viewer=None) -> dict:
    from .evidence_access import visible_references
    refs = (visible_references(viewer, change.sources.all()) if viewer is not None
            else [s.reference for s in change.sources.all()])
    out = {"change_id": str(change.uuid), "kind": change.kind,
           "resource_id": change.resource_id, "resource_type": change.resource_type,
           "field": change.field, "baseline_value": change.baseline_value,
           "proposed_value": change.proposed_value, "status": change.status,
           "rationale": change.rationale,
           "source_references": refs}
    if live is not None:
        out["live_value_now"] = live
        out["stale"] = change.kind == ContentChange.SET and live != change.baseline_value
    if change.kind == ContentChange.CREATE and change.resource_type == "supply":
        out["new_commercial_relationship"] = True
        out["identity"] = {"proposal_id": str(change.uuid), "target_key": change.target_key,
                           "resource_id_after_publication": change.resource_id,
                           "supply_id": None}
    return out


def batch_summary(batch: ContentBatch, *, status="", viewer=None) -> dict:
    changes = batch.changes.prefetch_related("sources").order_by("created", "pk")
    if status:
        changes = changes.filter(status=status)
    changes = list(changes)
    counts = {}
    for c in batch.changes.values_list("status", flat=True):
        counts[c] = counts.get(c, 0) + 1
    return {"batch_id": str(batch.uuid), "reference": batch.reference, "title": batch.title,
            "status": batch.status, "created_by": batch.created_by_username,
            "created": batch.created.isoformat(), "counts": counts,
            # Source references of private research are listed only to whom may read it.
            "changes": [change_summary(c, viewer=viewer) for c in changes]}


# ---------------------------------------------------------------- validation
def _parse_value(resource_type, name, value):
    """Validate one client value for an allowlisted field; returns the canonical value."""
    f = registry.model_field(resource_type, name)
    kind = registry.field_kind(f)
    if value is None:
        if not f.null and kind != "boolean" and not f.blank:
            raise ContentError(f"{name} is required.")
        return to_canonical(f, None if f.null else "")
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ContentError(f"{name} must be true or false.")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ContentError(f"{name} must be a whole number.")
        return value
    if kind in ("decimal", "time"):
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ContentError(f"{name} must be {'a number' if kind == 'decimal' else 'HH:MM'} "
                               "or null.")
        if kind == "time" and not re.fullmatch(r"\d{1,2}:\d{2}", str(value).strip()):
            raise ContentError(f"{name} must be written HH:MM (24-hour).")
        try:
            python = f.to_python(str(value).strip())
            f.run_validators(python)
        except ValidationError as problem:
            raise ContentError(f"{name}: {' '.join(problem.messages)}") from None
        return to_canonical(f, python)
    if not isinstance(value, str):
        raise ContentError(f"{name} must be text.")
    text = value.replace("\r\n", "\n")
    if name not in ("specs", "models_text"):
        text = text.strip()
    if not text and not f.blank:
        raise ContentError(f"{name} is required and cannot be empty.")
    if f.max_length and len(text) > f.max_length:
        raise ContentError(f"{name} is {len(text)} characters; the limit is {f.max_length}.")
    if f.choices and text not in [c[0] for c in f.choices]:
        raise ContentError(f"{name} must be one of: {', '.join(c[0] for c in f.choices)}.")
    if "<" in text and re.search(r"<\s*/?\s*[A-Za-z][^>]*>", text):
        raise ContentError(f"{name}: HTML is not allowed; these fields are plain text.")
    term = forbidden_term(text)
    if term:
        raise ContentPermissionRefused(
            f"{name} contains a term that must never appear on this website (configured in "
            "OPAL_CONTENT_FORBIDDEN_TERMS). Remove it.")
    return text


def forbidden_term(text) -> str | None:
    """The first configured forbidden term in ``text``, or None. Never echoed back in messages."""
    from django.conf import settings
    lowered = str(text or "").casefold()
    for term in getattr(settings, "OPAL_CONTENT_FORBIDDEN_TERMS", []) or []:
        if term and term.casefold() in lowered:
            return term
    return None


def _language_warnings(values, live=None, model_label=""):
    """Warnings about language and bilingual pairs. ``live`` is the resource's current values,
    when known, so a cleared or one-sided edit can be noticed."""
    warnings = []
    live = live or {}
    for name, value in values.items():
        base, _, lang = name.rpartition("_")
        if lang in ("en", "ar") and isinstance(value, str):
            other = f"{base}_{'ar' if lang == 'en' else 'en'}"
            if other in live and other not in values:
                if not value and (live.get(other) or "").strip():
                    warnings.append(f"{name} would be emptied while {other} keeps its text; the "
                                    f"{'Arabic' if lang == 'ar' else 'English'} page would then "
                                    + ("use its automatic title."
                                       if registry.languages_independent(model_label, base)
                                       else "show a fallback."))
                elif value and (live.get(other) or "").strip():
                    warnings.append(f"Only {name} changes; check that {other} still says the same "
                                    "thing and propose it too if not.")
        if not isinstance(value, str) or not value:
            continue
        if name.endswith("_ar") and not _ARABIC.search(value):
            warnings.append(f"{name} contains no Arabic script; Arabic fields must be formal "
                            "Modern Standard Arabic, not English pasted across.")
        if name.endswith("_en") and _ARABIC.search(value):
            warnings.append(f"{name} contains Arabic script; English fields should be English.")
    return warnings


def compile_structured(resource_type, values, model_groups=None, specification_rows=None):
    """Turn structured catalogue input into stored text; returns (values, analysis, errors)."""
    values = dict(values or {})
    errors, intended = [], None
    if model_groups is not None:
        if resource_type != "supply":
            raise ContentError("model_groups is only for supply resources.")
        if "models_text" in values:
            raise ContentError("Give models_text or model_groups, not both.")
        text, problems = formatting.compile_model_groups(model_groups)
        errors += problems
        values["models_text"] = text
        intended = model_groups
    if specification_rows is not None:
        if resource_type != "supply":
            raise ContentError("specification_rows is only for supply resources.")
        if "specs" in values:
            raise ContentError("Give specs or specification_rows, not both.")
        text, problems = formatting.compile_spec_rows(specification_rows)
        errors += problems
        values["specs"] = text
    return values, intended, errors


def validate_resource_values(resolved, values, *, intended_groups=None):
    """Validate a set of field values for one resource. Returns (canonical, analysis, warnings).

    Raises ContentError on the first invalid field, naming it.
    """
    spec = resolved.spec
    canonical = {}
    for name, value in values.items():
        if name not in spec.fields:
            if name in PROTECTED:
                raise ContentPermissionRefused(
                    f"{name} ({PROTECTED[name]}) is protected and cannot be changed through Content "
                    "MCP. It is changed by an administrator in the Wagtail admin.")
            raise ContentError(f"{name} is not an editable field of {spec.name}. Editable: "
                               f"{', '.join(spec.fields)}.")
        canonical[name] = _parse_value(spec.name, name, value)
    live_text = {n: getattr(resolved.obj, n, None) for n in spec.fields
                 if n.endswith(("_en", "_ar"))}
    warnings = _language_warnings(canonical, live_text, spec.model)
    analysis = {}
    if spec.name == "supply":
        live = {n: to_canonical(registry.model_field("supply", n), getattr(resolved.obj, n))
                for n in spec.fields}
        merged = {**live, **canonical}
        check = {k: merged[k] for k in canonical if k in ("models_text", "specs")}
        if "pending" in canonical and "specs" not in check:
            check["specs"] = merged["specs"]
        check["pending"] = merged["pending"]
        if intended_groups is not None:
            check["_model_groups"] = intended_groups
        if "nominal_tons_min" in canonical or "nominal_tons_max" in canonical:
            check["nominal_tons_min"] = merged["nominal_tons_min"]
            check["nominal_tons_max"] = merged["nominal_tons_max"]
        analysis = formatting.validate_supply_values(check)
    if spec.name == "working_day":
        _check_day(resolved.obj, canonical)
    if spec.name == "working_hours":
        for lang in ("en", "ar"):
            if canonical.get(f"working_hours_note_{lang}"):
                warnings.append("Notes have no automatic expiry: a holiday notice stays on the "
                                "website until somebody removes it. Remember to propose its "
                                "removal when it no longer applies.")
                break
    return canonical, analysis, warnings


def _check_day(row, canonical):
    from core.models import WorkingHours
    f = {n: registry.model_field("working_day", n) for n in RESOURCES["working_day"].fields}
    probe = WorkingHours(settings_id=row.settings_id, weekday=row.weekday,
                         **{n: getattr(row, n) for n in f})
    for name, value in canonical.items():
        setattr(probe, name, registry.from_canonical(f[name], value))
    try:
        probe.clean()
    except ValidationError as problem:
        raise ContentError("The day would be invalid: " + "; ".join(
            " ".join(map(str, v)) for v in problem.message_dict.values())) from None


# ---------------------------------------------------------------- proposing
def propose(user, *, batch_id, changes, oauth_client=None) -> dict:
    """Store proposed values for existing resources. Per-resource results; nothing is public."""
    batch = get_batch(user, batch_id, for_write=True)
    if not isinstance(changes, list) or not changes:
        raise ContentError("changes must be a non-empty list of {resource_id, values}.")
    if len(changes) > MAX_CHANGES_PER_CALL:
        raise ContentError(f"At most {MAX_CHANGES_PER_CALL} resources per call.")
    results = []
    for index, entry in enumerate(changes):
        try:
            results.append(_propose_one(user, batch, entry, oauth_client))
        except ContentError as problem:
            results.append({"index": index, "resource_id": (entry or {}).get("resource_id")
                            if isinstance(entry, dict) else None,
                            "status": "rejected", "error": str(problem)})
    return {"batch": batch.reference, "batch_id": str(batch.uuid),
            "accepted": sum(1 for r in results if r["status"] == "proposed"),
            "rejected": sum(1 for r in results if r["status"] == "rejected"),
            "unchanged": sum(1 for r in results if r["status"] == "unchanged"),
            "withdrawn": sum(1 for r in results if r["status"] == "withdrawn"),
            "results": results,
            "note": "Proposals are drafts of intent only: nothing on the website or in the "
                    "Wagtail admin has changed."}


def _propose_one(user, batch, entry, oauth_client):
    if not isinstance(entry, dict):
        raise ContentError("Each change must be an object.")
    unknown = set(entry) - {"resource_id", "values", "model_groups", "specification_rows",
                            "source_ids", "rationale"}
    if unknown:
        raise ContentError(f"Unexpected key(s): {', '.join(sorted(unknown))}.")
    resolved = resolve(entry.get("resource_id"))
    if "propose" not in resolved.spec.operations:
        raise ContentError(f"{resolved.resource_type} cannot be changed.")
    values = entry.get("values") or {}
    if not isinstance(values, dict):
        raise ContentError("values must be an object of field: value.")
    values, intended, errors = compile_structured(resolved.resource_type, values,
                                                  entry.get("model_groups"),
                                                  entry.get("specification_rows"))
    if errors:
        raise ContentError("; ".join(e["message"] for e in errors))
    if not values:
        raise ContentError("No field values given.")
    canonical, analysis, warnings = validate_resource_values(resolved, values,
                                                             intended_groups=intended)
    if formatting.has_errors(analysis):
        problems = [i["message"] for part in analysis.values() for i in part["issues"]
                    if i["severity"] == "error"]
        raise ContentError("Formatting errors: " + " ".join(problems))
    sources = _sources(entry.get("source_ids"), resolved, user=user)
    created, unchanged, withdrawn = [], [], []
    with transaction.atomic():
        # Serialise writers of one batch: two concurrent proposals for the same field must not
        # both supersede the old one and both stay proposed, and an execution of this batch
        # (which takes the same lock) is never between its status check and its commit here.
        ContentBatch.objects.select_for_update().filter(pk=batch.pk).first()
        # The live value is read after the lock: an execution that was committing a moment ago
        # may have changed it, and the baseline (and "back to live" withdrawal) must use it.
        resolved.obj.refresh_from_db(fields=list(resolved.spec.fields))
        live = describe(resolved, include_pending=False)
        for name, value in canonical.items():
            baseline = live["live_values"][name]
            pending = batch.changes.filter(status=ContentChange.PROPOSED,
                                           resource_type=resolved.resource_type,
                                           object_pk=resolved.obj.pk, field=name)
            if value == baseline:
                # The live value again: this withdraws a pending proposal for the field in this
                # batch (kept on record as withdrawn), or is simply no change.
                ids = [str(u) for u in pending.values_list("uuid", flat=True)]
                if ids:
                    pending.update(status=ContentChange.WITHDRAWN)
                    withdrawn.append({"field": name, "withdrawn_change_ids": ids})
                else:
                    unchanged.append(name)
                continue
            pending.update(status=ContentChange.SUPERSEDED)
            change = ContentChange.objects.create(
                batch=batch, resource_type=resolved.resource_type, object_pk=resolved.obj.pk,
                resource_id=resolved.resource_id, boundary=resolved.boundary_key, field=name,
                baseline_value=baseline, proposed_value=value,
                baseline_live_revision_id=live["publication"].get("live_revision_id"),
                rationale=str(entry.get("rationale") or "")[:2000], created_by=user,
                created_by_username=user.get_username(),
                oauth_client_id=getattr(oauth_client, "client_id", "") or "")
            applicable = [src for src in sources
                          if not src.applies_to_field or src.applies_to_field == name]
            if applicable:
                change.sources.set(applicable)
            created.append(change)
    if sources and resolved.resource_type == "supply":
        for src in sources:
            if src.applies_to_field and src.applies_to_field not in [c.field for c in created]:
                warnings.append(f"Source {src.reference} applies only to {src.applies_to_field}, "
                                "which this proposal does not change; it was not linked.")
    if resolved.resource_type == "working_day" and created:
        warnings.append("The footer summary (working_hours hours_short_en/ar) is written by hand "
                        "and is NOT updated from the weekly schedule. Check it and propose a new "
                        "summary if it no longer matches.")
    status = "proposed" if created else ("withdrawn" if withdrawn else "unchanged")
    return {"resource_id": resolved.resource_id, "status": status,
            "changes": [change_summary(c) for c in created], "unchanged_fields": unchanged,
            "withdrawn": withdrawn,
            "formatting": analysis, "warnings": warnings,
            "public_locations": live["public_locations"],
            "publication": live["publication"]}


def _sources(source_ids, resolved=None, *, user):
    if not source_ids:
        return []
    if not isinstance(source_ids, list):
        raise ContentError("source_ids must be a list of source references.")
    from .evidence_access import usable_sources
    # The one evidence-access rule: another editor's private research reads as unknown.
    found, missing = usable_sources(user, source_ids)
    if missing:
        raise ContentError(f"Unknown source reference(s): {', '.join(sorted(missing))}.")
    if resolved is None or resolved.resource_type != "supply":
        # Pending research belongs to a proposed catalogue relationship; it is never evidence
        # for another kind of change (and must not travel into its operation records).
        pending = [s.reference for s in found if s.supply_id is None]
        if pending:
            raise ContentError(f"Source(s) {', '.join(pending)} are not evidence for this "
                               "change: they do not belong to an existing catalogue entry.")
    if resolved is not None and resolved.resource_type == "supply":
        obj = resolved.obj
        # The entry's own evidence, or research recorded for exactly its category and brand
        # before it existed (deliberately reused by its recorder; publication then moves it into
        # the entry's evidence). A historical source (its entry deleted) is never evidence.
        wrong = [s.reference for s in found if s.supply_id not in (None, obj.pk)
                 or (s.supply_id is None and (s.category_id is None or s.brand_id is None))
                 or (s.supply_id is None
                     and (s.category_id, s.brand_id) != (obj.category_id, obj.brand_id))]
        if wrong:
            raise ContentError(f"Source(s) {', '.join(wrong)} belong to another catalogue entry.")
    return found


# ---------------------------------------------------------------- FAQ
def add_faq(user, *, batch_id, question_en, answer_en, question_ar="", answer_ar="",
            featured=False, rationale="", oauth_client=None) -> dict:
    """Propose a new FAQ in the existing collection, placed last. Not featured unless asked."""
    from core.models import FaqItem, HomePage
    batch = get_batch(user, batch_id, for_write=True)
    home = HomePage.objects.first()
    if home is None:
        raise ContentNotFound("There is no home page, so there is no FAQ collection.")
    values = {"question_en": question_en, "question_ar": question_ar, "answer_en": answer_en,
              "answer_ar": answer_ar, "featured": featured}
    canonical = {}
    for name, value in values.items():
        canonical[name] = _parse_value("faq", name, value)
    probe = FaqItem(page=home, **{k: v for k, v in canonical.items()})
    try:
        probe.full_clean(exclude=["page", "sort_order"])
    except ValidationError as problem:
        raise ContentError("The question would be invalid: " + "; ".join(
            f"{k}: {' '.join(map(str, v))}" for k, v in problem.message_dict.items())) from None
    change = ContentChange.objects.create(
        batch=batch, kind=ContentChange.CREATE, resource_type="faq", object_pk=None,
        resource_id="faq:new", boundary=f"page:{home.pk}", field="__create__",
        baseline_value=None, proposed_value=canonical,
        baseline_live_revision_id=home.live_revision_id, rationale=str(rationale or "")[:2000],
        created_by=user, created_by_username=user.get_username(),
        oauth_client_id=getattr(oauth_client, "client_id", "") or "")
    warnings = _language_warnings(canonical)
    if not canonical["question_ar"] or not canonical["answer_ar"]:
        warnings.append("The Arabic question or answer is empty; the Arabic FAQ page would show "
                        "the English text.")
    return {"batch": batch.reference, "change": change_summary(change),
            "public_locations_after_publication": faq_locations(canonical["featured"]),
            "warnings": warnings,
            "note": "The question is added at the end of the list when published. Nothing is "
                    "public yet."}


def reorder_faq(user, *, batch_id, faq_ids, rationale="", oauth_client=None) -> dict:
    """Propose a new order for every existing FAQ. Positions are never used as ids."""
    from core.models import FaqItem, HomePage
    batch = get_batch(user, batch_id, for_write=True)
    home = HomePage.objects.first()
    current = list(FaqItem.objects.filter(page=home).order_by("sort_order", "pk"))
    if not isinstance(faq_ids, list) or not faq_ids:
        raise ContentError("faq_ids must list every FAQ id (faq:<id> or the number) in the new "
                           "order.")
    wanted = []
    for value in faq_ids:
        text = str(value).strip()
        text = text.split(":", 1)[1] if text.startswith("faq:") else text
        if not text.isdigit():
            raise ContentError(f"{value!r} is not an FAQ id. Use the faq:<id> values from "
                               "opal_content_list; a position is never an id.")
        wanted.append(int(text))
    if sorted(wanted) != sorted(f.pk for f in current) or len(set(wanted)) != len(wanted):
        raise ContentError("faq_ids must contain every existing FAQ exactly once (currently "
                           f"{len(current)}: {', '.join(f'faq:{f.pk}' for f in current)}).")
    by_pk = {f.pk: f for f in current}
    created = []
    with transaction.atomic():
        ContentBatch.objects.select_for_update().filter(pk=batch.pk).first()
        for position, pk in enumerate(wanted):
            faq = by_pk[pk]
            pending = batch.changes.filter(status=ContentChange.PROPOSED, resource_type="faq",
                                           object_pk=pk, field="sort_order")
            if faq.sort_order == position:
                # Back at its live place: an earlier reorder's move for it is withdrawn, or the
                # new order would publish half of each.
                pending.update(status=ContentChange.WITHDRAWN)
                continue
            pending.update(status=ContentChange.SUPERSEDED)
            created.append(ContentChange.objects.create(
                batch=batch, resource_type="faq", object_pk=pk, resource_id=f"faq:{pk}",
                boundary=f"page:{home.pk}", field="sort_order", baseline_value=faq.sort_order,
                proposed_value=position, baseline_live_revision_id=home.live_revision_id,
                rationale=str(rationale or "")[:2000], created_by=user,
                created_by_username=user.get_username(),
                oauth_client_id=getattr(oauth_client, "client_id", "") or ""))
    return {"batch": batch.reference, "new_order": [
        {"position": n + 1, "resource_id": f"faq:{pk}", "question_en": by_pk[pk].question_en,
         "featured": by_pk[pk].featured} for n, pk in enumerate(wanted)],
        "changes": [change_summary(c) for c in created],
        "note": "The order applies to the FAQ page and, for featured questions, the home page."}


# ---------------------------------------------------------------- reviewing
def review_batch(user, *, batch_id, withdraw_change_ids=None, link_source_ids=None,
                 link_to_change_ids=None, close=False) -> dict:
    """Show a batch with live values; optionally withdraw changes, link sources, or close it."""
    writing = bool(withdraw_change_ids or link_source_ids or close)
    batch = get_batch(user, batch_id, for_write=writing)
    if writing:
        with transaction.atomic():
            # The same batch lock as proposals and executions: a change is never withdrawn, or
            # given new evidence, while an execution that includes it is committing.
            ContentBatch.objects.select_for_update().filter(pk=batch.pk).first()
            _review_writes(batch, withdraw_change_ids, link_source_ids, link_to_change_ids,
                           close, user=user)
    return _review_summary(batch, viewer=user)


def _review_writes(batch, withdraw_change_ids, link_source_ids, link_to_change_ids, close, *,
                   user):
    if withdraw_change_ids:
        ids = [_uuid(c) for c in withdraw_change_ids]
        batch.changes.filter(uuid__in=[i for i in ids if i], status=ContentChange.PROPOSED
                             ).update(status=ContentChange.WITHDRAWN)
    if link_source_ids:
        targets = batch.changes.filter(uuid__in=[_uuid(c) for c in (link_to_change_ids or [])
                                                 if _uuid(c)], status=ContentChange.PROPOSED)
        targets = list(targets)
        if not targets:
            raise ContentError("link_to_change_ids must name proposed changes in this batch.")
        links = []
        for change in targets:  # every link is checked before any is written
            if change.kind == ContentChange.CREATE and change.resource_type == "supply":
                links.append((change, _creation_link_sources(change, link_source_ids, user)))
                continue
            resolved = (resolve_object(change.resource_type, change.object_pk)
                        if change.object_pk else None)
            found = _sources(link_source_ids, resolved, user=user)
            wrong = [src.reference for src in found
                     if src.applies_to_field and src.applies_to_field != change.field]
            if wrong:
                raise ContentError(f"Source(s) {', '.join(wrong)} apply to another field than "
                                   f"{change.field}; they cannot be linked to change "
                                   f"{change.uuid}. Nothing was linked.")
            links.append((change, found))
        for change, found in links:
            change.sources.add(*found)
    if close:
        batch.status = ContentBatch.CLOSED
        batch.save(update_fields=["status", "updated"])


def _creation_link_sources(change, link_source_ids, user):
    from catalog.models import Brand, ProductCategory

    from .expansion import _creation_sources, target_of
    cat_pk, brand_pk = target_of(change)
    category = ProductCategory.objects.filter(pk=cat_pk).first()
    brand = Brand.objects.filter(pk=brand_pk).first()
    if category is None or brand is None:
        raise ContentError(f"The category or brand of proposal {change.uuid} no longer exists. "
                           "Nothing was linked.")
    return _creation_sources(list(link_source_ids), category, brand, user)


def _review_summary(batch, viewer=None):
    summary = batch_summary(batch, viewer=viewer)
    _annotate_creations(batch, summary)
    # Live values now, so a reader can see which proposals went stale.
    # One query for the changes and one resolution per object, however many fields it has.
    by_id = {str(c.uuid): c for c in batch.changes.filter(status=ContentChange.PROPOSED,
                                                          kind=ContentChange.SET)}
    resolved_cache = {}
    for entry in summary["changes"]:
        if entry["kind"] != "set" or entry["status"] != ContentChange.PROPOSED:
            continue
        try:
            change = by_id[entry["change_id"]]
            key = (change.resource_type, change.object_pk)
            if key not in resolved_cache:
                resolved_cache[key] = resolve_object(*key)
            resolved = resolved_cache[key]
            now = to_canonical(registry.model_field(resolved.resource_type, entry["field"]),
                               getattr(resolved.obj, entry["field"]))
            entry["live_value_now"] = now
            entry["stale"] = now != entry["baseline_value"]
        except (ContentError, KeyError):
            entry["live_value_now"] = None
            entry["stale"] = True
    return summary


def _annotate_creations(batch, summary):
    """Say, for each proposed creation, whether the relationship exists by now (created in the
    admin or by another batch): such a proposal can no longer be published. One query."""
    from catalog.models import Supply

    from .expansion import parse_target_key
    keys = {c.target_key for c in batch.changes.filter(kind=ContentChange.CREATE,
                                                       status=ContentChange.PROPOSED)
            if c.target_key}
    targets = {k: parse_target_key(k) for k in keys}
    pairs = [t for t in targets.values() if t]
    existing = set()
    if pairs:
        from django.db.models import Q
        query = Q(pk__in=[])
        for cat, brand in pairs:
            query |= Q(category_id=cat, brand_id=brand)
        existing = set(Supply.objects.filter(query).values_list("category_id", "brand_id"))
    by_id = {str(c.uuid): c for c in batch.changes.filter(kind=ContentChange.CREATE,
                                                          status=ContentChange.PROPOSED)}
    for entry in summary["changes"]:
        change = by_id.get(entry["change_id"])
        if change is None:
            continue
        exists = targets.get(change.target_key) in existing
        entry["relationship_now"] = "existing" if exists else "not_associated"
        entry["stale"] = exists
        if exists:
            entry["note"] = ("This brand was added to the category after the proposal (in the "
                             "admin or by another publication). It cannot be created again; "
                             "withdraw it and update the existing entry instead.")


__all__ = ["create_batch", "propose", "add_faq", "reorder_faq", "review_batch", "get_batch",
           "contact_settings"]
