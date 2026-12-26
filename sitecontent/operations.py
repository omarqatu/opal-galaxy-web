"""Publishing and restoring content: prepare, then execute. Policy 2 (bulk publishing) only.

**Prepare** works out exactly which field-level patches would be applied, checks every one
against the live and draft state, the evidence rules and the account's permissions, writes it all
down as a :class:`~sitecontent.models.ContentOperation`, and changes nothing public. It returns an
operation id, a ``confirmation_reference`` and a summary meant to be read back to a person.

**Execute** takes that id and reference and nothing that could widen it. Under locks (the
operation row first, then each publication boundary in a fixed order) it re-checks permissions,
the feature flag, the expiry, the bound user and OAuth client, and recomputes the *impact* -- a
hash over the patches, the live and draft revision ids of every boundary, the current value of
every patched field and the evidence linked to every change. Any difference refuses the whole
operation; otherwise every patch is applied in one transaction, or none is.

The confirmation is mediated by the MCP client: the server can prove that the same authenticated
account, through the same OAuth client, executed exactly the selection it prepared, before it
expired. It cannot prove that a human read the summary or said yes in the conversation; the
approval mechanism recorded on every operation says exactly that
(``mcp_client_mediated_confirmation``).

Policies (``OPAL_CONTENT_PUBLISHING_POLICY``): only ``bulk_publishing`` is operational.
``manual_review`` (Policy 1) and ``autonomous_publishing`` (Policy 3) are named so that the
boundary exists, and fail closed, as does any unknown value. No client argument selects a policy
or skips confirmation.
"""
from __future__ import annotations

import contextvars

import hashlib
import json
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import engine, formatting, registry
from .models import ContentBatch, ContentChange, ContentOperation, ContentOperationItem
from .permissions import (ContentConflict, ContentDisabled, ContentError, ContentNotFound,
                          may_see_others, require_publish, require_restore, require_view,
                          visible_to)
from .proposals import get_batch
from .registry import RESOURCES
from .resources import faq_locations, public_locations, resolve_object

_RESOLVED = contextvars.ContextVar("content_resolution_cache", default=None)

logger = logging.getLogger(__name__)

APPROVAL_MECHANISM = "mcp_client_mediated_confirmation"
MAX_PATCHES = 200

POLICIES = {
    "bulk_publishing": {"number": 2, "operational": True,
                        "description": "Prepare many changes, one consolidated summary, one "
                                       "explicit human approval, publish the selection."},
    "manual_review": {"number": 1, "operational": False,
                      "description": "Each change reviewed and approved separately. Not "
                                     "implemented."},
    "autonomous_publishing": {"number": 3, "operational": False,
                              "description": "An authorised agent publishes within a governance "
                                             "policy. Not implemented."},
}


def active_policy() -> str:
    """The operational policy, or a refusal. Unknown and future policies fail closed."""
    name = getattr(settings, "OPAL_CONTENT_PUBLISHING_POLICY", "bulk_publishing")
    policy = POLICIES.get(name)
    if policy is None or not policy["operational"]:
        raise ContentDisabled(
            "The configured content publishing policy is not operational on this site; nothing "
            "can be published through Content MCP. Only 'bulk_publishing' (Policy 2) is "
            "implemented.")
    return name


def lifetime():
    from sitemcp.publication import request_lifetime
    return request_lifetime()


def confirmation_reference(operation: ContentOperation) -> str:
    return hashlib.sha256(
        f"content-{operation.operation}:{operation.uuid}:{operation.created.isoformat()}:"
        f"{operation.impact}".encode()).hexdigest()[:12]


def _client(oauth_client):
    return (getattr(oauth_client, "client_id", "") or "",
            getattr(oauth_client, "name", "") or "")


# ---------------------------------------------------------------- evidence
def evidence_problem(change: ContentChange, sources) -> str | None:
    """Why this change may not be published for lack of evidence, or None.

    Evidence is required only for **new or materially changed technical claims** on a catalogue
    entry. A layout-only edit (separators, spacing, line breaks), clearing a value, or hiding
    specifications (pending=true) needs none, and untouched legacy content is never examined.
    """
    if change.resource_type != "supply" or change.field not in registry.TECHNICAL_FIELDS:
        return None
    before, after = change.baseline_value, change.proposed_value
    if change.field in ("models_text", "specs"):
        if formatting.material_tokens(after) == formatting.material_tokens(before):
            return None
        if not formatting.material_tokens(after):
            return None
    elif change.field == "pending":
        if after is True:
            return None
    elif after is None:
        return None
    statuses = [s.status for s in sources]
    if "conflicting" in statuses:
        return ("A linked source is marked conflicting. The existing information is kept; resolve "
                "the conflict (record a newer source that supersedes it) before publishing.")
    if not any(s in ("verified", "partially_verified") for s in statuses):
        return ("This is a new or materially changed technical claim and no linked source is "
                "verified or partially verified. Record the source with opal_content_record_source "
                "and link it to this change.")
    return None


# ---------------------------------------------------------------- patches
def _patch_from_change(change: ContentChange) -> dict:
    spec = RESOURCES[change.resource_type]
    return {"change_id": str(change.uuid), "kind": change.kind,
            "resource_type": change.resource_type, "resource_id": change.resource_id,
            "object_pk": change.object_pk, "boundary": change.boundary,
            "relation": spec.relation, "field": change.field,
            "expected": change.baseline_value, "new": change.proposed_value,
            "create_key": str(change.uuid) if change.kind == ContentChange.CREATE else None}


def _impact(user, oauth_client, operation, patches, state, evidence) -> str:
    facts = {"user": user.pk, "client": _client(oauth_client)[0], "operation": operation,
             "patches": [{k: v for k, v in p.items() if not k.startswith("_")} for p in patches],
             "state": state, "evidence": evidence}
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()


def _evidence_facts(change_ids):
    changes = ContentChange.objects.filter(uuid__in=change_ids).prefetch_related("sources")
    return {str(c.uuid): sorted((s.reference, s.status) for s in c.sources.all())
            for c in changes}


def _resolved(resource_type, object_pk):
    """resolve_object, memoised for the duration of one preparation (see _resolution_cache)."""
    cache = _RESOLVED.get()
    if cache is None:
        return resolve_object(resource_type, object_pk)
    key = (resource_type, object_pk)
    if key not in cache:
        try:
            cache[key] = resolve_object(resource_type, object_pk)
        except ContentError as problem:
            cache[key] = problem
    if isinstance(cache[key], ContentError):
        raise cache[key]
    return cache[key]


def _warm_supplies(pks):
    """Resolve every catalogue row of a preparation in one query instead of one each."""
    from catalog.models import Supply

    from .resources import Resolved, boundary_key
    cache = _RESOLVED.get()
    if cache is None or not pks:
        return
    for obj in Supply.objects.select_related("category", "brand").filter(pk__in=set(pks)):
        cache[("supply", obj.pk)] = Resolved("supply", obj, obj.category,
                                             boundary_key(obj.category), "supplies")


class _resolution_cache:
    """One preparation resolves each object once, however many of its fields change."""

    def __enter__(self):
        self.token = _RESOLVED.set({})

    def __exit__(self, *exc):
        _RESOLVED.reset(self.token)


def _location_for(patch):
    if patch["resource_type"] == "faq":
        featured = patch["new"].get("featured") if patch["kind"] == "create" else None
        if patch["field"] == "featured":
            featured = patch["new"]
        if featured is None:
            try:
                featured = _resolved("faq", patch["object_pk"]).obj.featured
            except ContentError:
                featured = False
        return faq_locations(bool(featured))
    try:
        return public_locations(_resolved(patch["resource_type"], patch["object_pk"]))
    except ContentError:
        return []


def _rendering(patch):
    if patch["resource_type"] != "supply" or patch["field"] not in ("models_text", "specs"):
        return None
    if patch["field"] == "models_text":
        result = formatting.analyse_models_text(patch["new"] or "")
        return {"rendered_groups": result["rendered_groups"],
                "issues": [i for i in result["issues"] if i["severity"] != "info"]}
    result = formatting.analyse_specs(patch["new"] or "")
    return {"rendered_rows": result["rendered_rows"], "issues": result["issues"]}


def _boundary_notes(state):
    notes = []
    for key, facts in state.items():
        if facts.get("has_draft"):
            notes.append({"boundary": key, "note": (
                "This item has an unpublished draft in the Wagtail admin. Only the selected fields "
                "are published, built from the live version; the draft is kept as the latest "
                "revision, unpublished, with the same selected changes carried into it.")})
    return notes


def _summarise(operation, included, excluded, state, policy):
    boundaries = sorted({p["boundary"] for p in included})
    return {
        "operation_id": str(operation.uuid), "reference": operation.reference,
        "operation": operation.operation, "policy": policy,
        "confirmation_reference": confirmation_reference(operation),
        "expires_at": operation.expires.isoformat(),
        "included_count": len(included), "excluded_count": len(excluded),
        "included": included, "excluded": excluded,
        "boundaries": boundaries, "draft_preservation": _boundary_notes(state),
        "baseline": {k: {kk: vv for kk, vv in v.items() if kk != "values"}
                     for k, v in state.items()},
        "expected_impact": (f"{len(included)} field change(s) on {len(boundaries)} item(s) become "
                            "visible on the website immediately after execution. Excluded changes "
                            "stay as proposals."),
        "approval_mechanism": APPROVAL_MECHANISM,
    }


def _describe_patch(patch, sources=()):
    out = {"change_id": patch.get("change_id"), "resource_id": patch["resource_id"],
           "resource_type": patch["resource_type"], "boundary": patch["boundary"],
           "label": _label(patch), "field": patch["field"],
           "kind": patch["kind"], "before": patch["expected"], "after": patch["new"],
           "public_locations": _location_for(patch),
           "source_references": list(sources),
           "rendering": _rendering(patch),
           "warnings": _patch_warnings(patch)}
    if patch["field"] == "sort_order" and patch["kind"] == "set":
        # Stored 0-based; people count from 1.
        out["position_before"] = (patch["expected"] + 1) if patch["expected"] is not None else None
        out["position_after"] = patch["new"] + 1
    return out


def _label(patch):
    """A human name for the item, so the person approving does not read bare ids."""
    from .resources import label_for
    if patch["kind"] == "create":
        return f"New FAQ: {patch['new'].get('question_en', '')}"
    try:
        return label_for(_resolved(patch["resource_type"], patch["object_pk"]))
    except ContentError:
        return patch["resource_id"]


def _patch_warnings(patch):
    """Warnings raised at proposal time, recomputed so the approver sees them too."""
    from .proposals import _language_warnings
    values = patch["new"] if patch["kind"] == "create" else {patch["field"]: patch["new"]}
    warnings = _language_warnings(values) if isinstance(values, dict) else []
    if patch["field"].startswith("working_hours_note_") and patch["new"]:
        warnings.append("This note never expires automatically; it stays until removed.")
    rendering = _rendering(patch) or {}
    warnings += [i["message"] for i in rendering.get("issues", []) if i.get("severity") ==
                 "warning"]
    return warnings


# ---------------------------------------------------------------- publication
def prepare_publication(user, **kwargs) -> dict:
    with _resolution_cache():
        return _prepare_publication(user, **kwargs)


def _prepare_publication(user, *, batch_id, include_change_ids=None, exclude_change_ids=None,
                        exclude_categories=None, exclude_brands=None,
                        exclude_resource_types=None, oauth_client=None, channel="mcp") -> dict:
    require_publish(user)
    policy = active_policy()
    batch = get_batch(user, batch_id)
    changes = list(batch.changes.filter(status=ContentChange.PROPOSED).prefetch_related("sources")
                   .order_by("created", "pk"))
    if include_change_ids is not None:
        if not isinstance(include_change_ids, list) or not include_change_ids:
            raise ContentError("include_change_ids must be a non-empty list of change ids.")
        wanted = {str(c) for c in include_change_ids}
        unknown = wanted - {str(c.uuid) for c in changes}
        if unknown:
            raise ContentError(f"Not proposed changes of batch {batch.reference}: "
                               f"{', '.join(sorted(unknown))}.")
        changes = [c for c in changes if str(c.uuid) in wanted]
    _warm_supplies([c.object_pk for c in changes if c.resource_type == "supply"])
    excluded = []

    def exclude(change, reason, code):
        excluded.append({"change_id": str(change.uuid), "resource_id": change.resource_id,
                         "field": change.field, "code": code, "reason": reason})

    drop_ids = {str(c) for c in (exclude_change_ids or [])}
    drop_cats = set(exclude_categories or [])
    drop_brands = set(exclude_brands or [])
    drop_types = set(exclude_resource_types or [])
    kept = []
    for change in changes:
        cat, brand = _catalogue_slugs(change)
        if str(change.uuid) in drop_ids:
            exclude(change, "Excluded by request.", "excluded_by_request")
        elif change.resource_type in drop_types:
            exclude(change, f"Resource type {change.resource_type} excluded by request.",
                    "excluded_by_request")
        elif cat and cat in drop_cats:
            exclude(change, f"Category {cat} excluded by request.", "excluded_by_request")
        elif brand and brand in drop_brands:
            exclude(change, f"Brand {brand} excluded by request.", "excluded_by_request")
        else:
            problem = evidence_problem(change, change.sources.all())
            if problem:
                exclude(change, problem, "evidence_required")
            else:
                kept.append(change)
    if len(kept) > MAX_PATCHES:
        raise ContentError(f"At most {MAX_PATCHES} changes per publication; exclude some or "
                           "publish in parts.")
    patches = [_patch_from_change(c) for c in kept]
    patches = _drop_problems(user, patches, excluded)
    patches = _keep_faq_order_whole(patches, excluded, batch.changes.filter(
        status=ContentChange.PROPOSED, resource_type="faq", field="sort_order").count())
    if not patches:
        raise ContentError("Nothing can be published from this selection: "
                           + " ".join(f"[{e['resource_id']} {e['field']}: {e['reason']}]"
                                      for e in excluded))
    return _create_operation(user, ContentOperation.PUBLISH, policy, patches, excluded,
                             oauth_client=oauth_client, channel=channel, batch=batch,
                             selection=[p["change_id"] for p in patches])


def _keep_faq_order_whole(patches, excluded, expected):
    """An FAQ order is one decision: publish (or restore) every position of it or none. Half an
    order leaves duplicate or unintended positions on the page."""
    order = [p for p in patches if p["resource_type"] == "faq" and p["field"] == "sort_order"
             and p["kind"] == "set"]
    if not order or len(order) == expected:
        return patches
    for p in order:
        excluded.append({"change_id": p.get("change_id"), "resource_id": p["resource_id"],
                         "label": _label(p), "field": p["field"], "code": "partial_reorder",
                         "reason": "Part of an FAQ reorder could not be included, so none of the "
                                   "reorder is; an order is published whole or not at all."})
    return [p for p in patches if p not in order]


def _catalogue_slugs(change):
    if change.resource_type not in ("supply", "category", "know_item"):
        return None, None
    try:
        resolved = _resolved(change.resource_type, change.object_pk)
    except ContentError:
        return None, None
    obj = resolved.obj
    if change.resource_type == "supply":
        return obj.category.slug, obj.brand.slug
    if change.resource_type == "category":
        return obj.slug, None
    return obj.category.slug, None


def _drop_problems(user, patches, excluded):
    _state, problems = engine.check_patches(user, patches)
    bad = {}
    for problem in problems:
        bad.setdefault(engine.patch_key(problem.patch), problem)
    kept = []
    for patch in patches:
        problem = bad.get(engine.patch_key(patch))
        if problem is None:
            kept.append(patch)
        else:
            excluded.append({"change_id": patch.get("change_id"), "resource_id": patch["resource_id"],
                             "label": _label(patch),
                             "field": patch["field"], "code": problem.code,
                             "reason": problem.message,
                             **({"restores_item": patch["restores_item"]}
                                if patch.get("restores_item") else {})})
    return kept


def _create_operation(user, kind, policy, patches, excluded, *, oauth_client, channel,
                      batch=None, restores=None, selection=()):
    state, problems = engine.check_patches(user, patches)
    if problems:  # pragma: no cover - _drop_problems removed them a moment ago
        raise ContentConflict(problems[0].message)
    evidence = _evidence_facts([p["change_id"] for p in patches if p.get("change_id")])
    client_id, client_name = _client(oauth_client)
    operation = ContentOperation.objects.create(
        operation=kind, policy=policy, batch=batch, restores=restores, user=user,
        username=user.get_username(), oauth_client_id=client_id, oauth_client_name=client_name,
        channel=channel, approval_mechanism=APPROVAL_MECHANISM, selection=list(selection),
        patches=patches, impact=_impact(user, oauth_client, kind, patches, state, evidence),
        expires=timezone.now() + lifetime())
    included = [_describe_patch(p, [r for r, _ in evidence.get(p.get("change_id"), [])])
                for p in patches]
    summary = _summarise(operation, included, excluded, state, policy)
    operation.summary = summary
    operation.save(update_fields=["summary"])
    return summary


def _load_operation(user, operation_id, kind, oauth_client):
    import uuid as _uuid
    try:
        key = _uuid.UUID(str(operation_id).strip())
        operation = ContentOperation.objects.filter(uuid=key).first()
    except ValueError:
        operation = ContentOperation.objects.filter(reference=str(operation_id).strip()).first()
    # Another account's operation, or one of the other kind, reads as not found.
    if operation is None or operation.user_id != user.pk or operation.operation != kind:
        raise ContentNotFound(f"No prepared {'publication' if kind == 'publish' else 'restoration'}"
                              f" {operation_id}.")
    if operation.oauth_client_id != _client(oauth_client)[0]:
        raise ContentError("This operation was prepared through a different connection (OAuth "
                           "client). Prepare it again from this connection.")
    return operation


def execute(user, *, operation_id, confirmation_reference_given, kind, oauth_client=None) -> dict:
    """Execute a prepared publication or restoration, all-or-nothing, idempotently."""
    (require_publish if kind == ContentOperation.PUBLISH else require_restore)(user)
    active_policy()
    operation = _load_operation(user, operation_id, kind, oauth_client)
    if confirmation_reference(operation) != str(confirmation_reference_given or "").strip():
        raise ContentError("The confirmation reference does not match this operation. Use the "
                           "confirmation_reference the preparation returned.")
    if operation.state == ContentOperation.EXECUTED and operation.result:
        return {**operation.result, "idempotent_replay": True}

    refusal = None
    with transaction.atomic():
        operation = ContentOperation.objects.select_for_update().get(pk=operation.pk)
        if operation.state == ContentOperation.EXECUTED and operation.result:
            return {**operation.result, "idempotent_replay": True}
        if operation.state != ContentOperation.PREPARED:
            refusal = (f"Operation {operation.reference} is {operation.state}; prepare it again.")
        elif operation.expired:
            operation.state = ContentOperation.EXPIRED
            operation.save(update_fields=["state"])
            refusal = (f"Operation {operation.reference} expired at "
                       f"{operation.expires.isoformat()}. Prepare it again.")
        elif _no_longer_proposed(operation.patches):
            operation.state = ContentOperation.CANCELLED
            operation.failure = ("A selected change was withdrawn or replaced after preparation: "
                                 + ", ".join(_no_longer_proposed(operation.patches)) + ".")
            operation.save(update_fields=["state", "failure"])
            refusal = (f"Nothing was changed. {operation.failure} Prepare the publication again "
                       "and confirm the new summary.")
        else:
            patches = operation.patches
            state, problems = engine.check_patches(user, patches, lock=True)
            evidence = _evidence_facts([p["change_id"] for p in patches if p.get("change_id")])
            impact = _impact(user, oauth_client, operation.operation, patches, state, evidence)
            if problems or impact != operation.impact:
                operation.state = ContentOperation.CANCELLED
                operation.failure = "; ".join(p.message for p in problems) or (
                    "Something material changed since preparation (a draft, a live value, a "
                    "revision or linked evidence).")
                operation.save(update_fields=["state", "failure"])
                refusal = (f"Nothing was changed. {operation.failure} Prepare the operation "
                           "again and confirm the new summary.")
            else:
                try:
                    with transaction.atomic():
                        records = engine.apply(user, [dict(p) for p in patches])
                        result = _record(user, operation, records)
                except Exception as problem:  # noqa: BLE001 - any failure leaves nothing applied
                    # The inner savepoint has rolled back every write of the patches; only the
                    # operation's own failed state is committed, so the failure is on record.
                    if not isinstance(problem, ContentError):
                        logger.exception("Content operation %s failed", operation.reference)
                    operation.state = ContentOperation.FAILED
                    operation.failure = (str(problem) if isinstance(problem, ContentError)
                                         else "An unexpected error occurred; it was logged "
                                              f"under {operation.reference}.")
                    operation.save(update_fields=["state", "failure"])
                    refusal = f"Nothing was changed: {operation.failure}"
                else:
                    return result
    raise ContentError(refusal)


def _no_longer_proposed(patches) -> list[str]:
    """Selected changes that were withdrawn or superseded since preparation (restorations carry
    no change ids and are not affected)."""
    ids = [p["change_id"] for p in patches if p.get("change_id")]
    if not ids:
        return []
    return sorted(str(c) for c in ContentChange.objects.filter(uuid__in=ids).exclude(
        status=ContentChange.PROPOSED).values_list("uuid", flat=True))


def _record(user, operation, records):
    items = []
    by_change = {c.uuid.hex: c for c in ContentChange.objects.filter(
        uuid__in=[r["change_id"] for r in records if r.get("change_id")]).prefetch_related(
        "sources")}
    for record in records:
        change = by_change.get((record.get("change_id") or "").replace("-", ""))
        items.append(ContentOperationItem(
            operation=operation, change=change,
            restores_item_id=record.get("restores_item"), kind=record["kind"],
            resource_type=record["resource_type"], object_pk=record.get("object_pk"),
            resource_id=(f"faq:{record['object_pk']}" if record["kind"] == "create"
                         and record.get("object_pk") else record["resource_id"]),
            boundary=record["boundary"], field=record["field"],
            before_value=record["expected"], after_value=record["new"],
            live_revision_before=record.get("live_revision_before"),
            live_revision_after=record.get("live_revision_after"),
            draft_revision_before=record.get("draft_revision_before"),
            draft_revision_after=record.get("draft_revision_after"),
            source_references=[s.reference for s in change.sources.all()] if change else []))
    ContentOperationItem.objects.bulk_create(items)
    if by_change:
        ContentChange.objects.filter(pk__in=[c.pk for c in by_change.values()]).update(
            status=ContentChange.PUBLISHED, published_in=operation)
    operation.state = ContentOperation.EXECUTED
    operation.executed_at = timezone.now()
    result = {
        "operation_id": str(operation.uuid), "reference": operation.reference,
        "operation": operation.operation, "state": "executed",
        "executed_at": operation.executed_at.isoformat(),
        "applied": [{"resource_id": i.resource_id, "field": i.field, "before": i.before_value,
                     "after": i.after_value, "live_revision_after": i.live_revision_after,
                     "draft_preserved_as_revision": i.draft_revision_after}
                    for i in items],
        "applied_count": len(items),
        "restores": operation.restores.reference if operation.restores_id else None,
        "approval_mechanism": operation.approval_mechanism,
        "verification": "Application-level: values re-read from the database inside the same "
                        "transaction and unrelated content verified unchanged. Not verified: the "
                        "externally served website or any CDN. Use opal_content_audit with this "
                        "operation_id for a post-publication audit.",
        "idempotent_replay": False,
    }
    operation.result = result
    operation.save(update_fields=["state", "executed_at", "result"])
    return result


# ---------------------------------------------------------------- restoration
def prepare_restoration(user, *, operation_id, resource_ids=None, fields=None,
                        oauth_client=None, channel="mcp") -> dict:
    require_restore(user)
    policy = active_policy()
    require_view(user)
    import uuid as _uuid
    try:
        source_op = ContentOperation.objects.filter(uuid=_uuid.UUID(str(operation_id))).first()
    except ValueError:
        source_op = ContentOperation.objects.filter(reference=str(operation_id).strip()).first()
    if source_op is None or source_op.state != ContentOperation.EXECUTED:
        raise ContentNotFound(f"No executed operation {operation_id}.")
    items = list(source_op.items.all())
    if resource_ids:
        items = [i for i in items if i.resource_id in set(resource_ids)]
    if fields:
        items = [i for i in items if i.field in set(fields)]
    if not items:
        raise ContentError("No item of that operation matches the given resource_ids/fields.")
    excluded, patches = [], []
    for item in items:
        if item.kind == ContentChange.CREATE:
            excluded.append({"resource_id": item.resource_id, "field": item.field,
                             "code": "not_restorable", "restores_item": item.pk,
                             "reason": "Restoring a created FAQ would delete it, and deleting "
                                       "FAQs is not supported. Unfeature or edit it instead."})
            continue
        try:
            resolved = resolve_object(item.resource_type, item.object_pk)
        except ContentError:
            excluded.append({"resource_id": item.resource_id, "field": item.field,
                             "code": "deleted", "restores_item": item.pk,
                             "reason": "The item no longer exists; it is not recreated."})
            continue
        patches.append({"change_id": None, "restores_item": item.pk, "kind": "set",
                        "resource_type": item.resource_type, "resource_id": resolved.resource_id,
                        "object_pk": item.object_pk, "boundary": resolved.boundary_key,
                        "relation": RESOURCES[item.resource_type].relation, "field": item.field,
                        "expected": item.after_value, "new": item.before_value,
                        "create_key": None})
    patches = _drop_problems(user, patches, excluded)
    patches = _keep_faq_order_whole(patches, excluded, source_op.items.filter(
        resource_type="faq", field="sort_order").count())
    for entry in excluded:
        if entry.get("code") == "live_changed":
            entry["reason"] = ("This field changed after the selected operation; restoring would "
                               "overwrite the newer edit. " + entry["reason"])
    if not patches:
        raise ContentError("Nothing can be restored from this selection: "
                           + " ".join(f"[{e['resource_id']} {e['field']}: {e['reason']}]"
                                      for e in excluded))
    return _create_operation(user, ContentOperation.RESTORE, policy, patches, excluded,
                             oauth_client=oauth_client, channel=channel, restores=source_op,
                             selection=[p["restores_item"] for p in patches])


# ---------------------------------------------------------------- history
def history(user, *, operation_id="", batch_id="", resource_id="", page=1, page_size=20) -> dict:
    require_view(user)
    from .resources import _page_bounds, resolve
    if operation_id:
        import uuid as _uuid
        try:
            op = ContentOperation.objects.filter(uuid=_uuid.UUID(str(operation_id))).first()
        except ValueError:
            op = ContentOperation.objects.filter(reference=str(operation_id).strip()).first()
        if op is None or not visible_to(user, op.user_id):
            raise ContentNotFound(f"No operation {operation_id}.")
        return {"operation": operation_detail(op, user)}
    if batch_id:
        from .proposals import batch_summary
        return {"batch": batch_summary(get_batch(user, batch_id))}
    page, size, offset = _page_bounds(page, page_size)
    if resource_id:
        resolved = resolve(resource_id)
        items = ContentOperationItem.objects.filter(
            resource_type=resolved.resource_type, object_pk=resolved.obj.pk,
            operation__state=ContentOperation.EXECUTED).select_related("operation").order_by("-pk")
        total = items.count()
        return {"resource_id": resolved.resource_id, "total": total, "page": page,
                "items": [{"operation": i.operation.reference, "operation_id": str(i.operation.uuid),
                           "type": i.operation.operation,
                           "executed_at": i.operation.executed_at.isoformat(),
                           "by": (i.operation.username if may_see_others(user) else None),
                           "field": i.field,
                           "before": i.before_value, "after": i.after_value}
                          for i in items[offset:offset + size]]}
    ops = ContentOperation.objects.select_related("restores").order_by("-created")
    batches = ContentBatch.objects.order_by("-created")
    if not may_see_others(user):
        ops, batches = ops.filter(user=user), batches.filter(created_by=user)
    total = ops.count()
    batches = batches[:10]
    return {"operations": [_op_line(o, user) for o in ops[offset:offset + size]], "total": total,
            "page": page, "has_more": offset + size < total,
            "recent_batches": [{"batch_id": str(b.uuid), "reference": b.reference,
                                "title": b.title, "status": b.status} for b in batches]}


def _op_line(op, viewer=None):
    people = viewer is None or visible_to(viewer, op.user_id)
    return {"operation_id": str(op.uuid), "reference": op.reference, "type": op.operation,
            "state": op.state, "by": op.username if people else None,
            "client": op.oauth_client_name if people else None,
            "created": op.created.isoformat(),
            "executed_at": op.executed_at.isoformat() if op.executed_at else None,
            "restores": op.restores.reference if op.restores_id else None}


def operation_detail(op, viewer=None) -> dict:
    return {**_op_line(op, viewer), "policy": op.policy, "approval_mechanism": op.approval_mechanism,
            "batch": op.batch.reference if op.batch_id else None, "failure": op.failure,
            "items": [{"item_id": i.pk, "resource_id": i.resource_id, "field": i.field,
                       "kind": i.kind, "before": i.before_value, "after": i.after_value,
                       "live_revision_before": i.live_revision_before,
                       "live_revision_after": i.live_revision_after,
                       "draft_revision_before": i.draft_revision_before,
                       "draft_revision_after": i.draft_revision_after,
                       "source_references": i.source_references,
                       "restores_item": i.restores_item_id}
                      for i in op.items.all()],
            "restored_by": [r.reference for r in op.restorations.filter(
                state=ContentOperation.EXECUTED)],
            "summary_excluded": (op.summary or {}).get("excluded", [])}
