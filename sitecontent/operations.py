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

from . import engine, expansion, formatting, registry
from .models import (ContentBatch, ContentChange, ContentOperation, ContentOperationItem,
                     TechnicalSource)
from .permissions import (ContentConflict, ContentDisabled, ContentError, ContentNotFound,
                          ContentPermissionRefused, expansion_refusal, may_publish_expansion,
                          may_restore, may_see_others, require_publish, require_restore,
                          require_view, visible_to)
from .proposals import get_batch
from .registry import RESOURCES
from .resources import faq_locations, public_locations, resolve_object

_RESOLVED = contextvars.ContextVar("content_resolution_cache", default=None)

logger = logging.getLogger(__name__)

SUPERSEDED_PREFIX = "Superseded by"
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
    A proposed NEW catalogue entry needs evidence for each of its technical claims
    (:func:`sitecontent.expansion.creation_evidence`).
    """
    if expansion.is_creation(change):
        return expansion.creation_evidence(change, list(sources))[0]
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
    relevant = relevant_sources(change, sources)
    statuses = [s.status for s in relevant]
    if TechnicalSource.CONFLICTING in statuses:
        return ("A linked source for this field is marked conflicting. The existing information is "
                "kept; resolve the conflict (record a newer source that supersedes it) before "
                "publishing.")
    if evidence_basis(change, sources):
        return None
    if sources and not relevant:
        return (f"The linked source(s) apply to another field or entry, not to {change.field}. "
                "Record and link a source for this field.")
    return ("This is a new or materially changed technical claim and no linked source for it is "
            "verified or partially verified. Record the source with opal_content_record_source "
            "and link it to this change.")


def relevant_sources(change, sources):
    """Sources that can speak for this change: recorded for the same catalogue entry (a source
    whose entry was deleted no longer counts), for this field or for the whole entry. Research
    recorded for exactly this entry's category and brand before the entry existed counts too
    when it is linked to the change (its recorder or a publisher reused it deliberately);
    publication then moves it into the entry's evidence."""
    out, cell = [], None
    for s in sources:
        if s.applies_to_field not in ("", change.field):
            continue
        if s.supply_id == change.object_pk:
            out.append(s)
        elif s.supply_id is None and s.category_id is not None and s.brand_id is not None \
                and change.resource_type == "supply" and change.object_pk:
            if cell is None:  # looked up only when such a source is linked
                from catalog.models import Supply
                cell = Supply.objects.filter(pk=change.object_pk).values_list(
                    "category_id", "brand_id").first() or ()
            if (s.category_id, s.brand_id) == tuple(cell):
                out.append(s)
    return out


def evidence_basis(change, sources) -> str | None:
    """'verified' or 'partially_verified' when the sources establish this change, else None.

    A verified source for the field or the whole entry establishes it. A partially verified one
    is accepted too (as before), but never silently: the publication summary marks the change as
    resting on partial evidence, because the server cannot tell which claims of the text the
    source covers, and the publisher must check them before confirming.
    """
    if expansion.is_creation(change):
        return expansion.creation_evidence(change, list(sources))[1]
    relevant = relevant_sources(change, sources)
    if any(s.status == TechnicalSource.VERIFIED for s in relevant):
        return TechnicalSource.VERIFIED
    if any(s.status == TechnicalSource.PARTIAL for s in relevant):
        return TechnicalSource.PARTIAL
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


def _evidence_facts(change_ids, patches=()):
    """What the confirmation is bound to about evidence: exactly the sources linked to each
    selected change, with their status and what they point at. Publication links only these
    (explicit association), so research nobody linked -- anyone's -- neither changes what is
    published nor invalidates a confirmation; a change to the approved evidence does."""
    changes = ContentChange.objects.filter(uuid__in=change_ids).prefetch_related("sources")
    # What each source points at is bound too (a source re-pointed or orphaned since
    # preparation invalidates the confirmation); execution also re-validates on locked rows.
    return {str(c.uuid): sorted((s.reference, s.status, s.supply_id, s.category_id, s.brand_id,
                                 s.applies_to_field) for s in c.sources.all())
            for c in changes}


def _evidence_recheck(patches) -> list[str]:
    """Re-establish, from the current (locked) rows, that every selected change is still
    eligible on its evidence, and still on the same basis (verified / partially verified) the
    preparation found. Returns the problems; a matching fingerprint never stands in for this."""
    ids = [p["change_id"] for p in patches if p.get("change_id")]
    if not ids:
        return []
    changes = {str(c.uuid): c for c in ContentChange.objects.filter(
        uuid__in=ids).prefetch_related("sources")}
    problems = []
    for patch in patches:
        change = changes.get(patch.get("change_id"))
        if change is None:
            continue
        sources = list(change.sources.all())
        problem = evidence_problem(change, sources)
        partial = (evidence_basis(change, sources) == TechnicalSource.PARTIAL
                   and evidence_problem(change, []) is not None)
        if problem:
            problems.append(f"{patch['resource_id']} {patch['field']}: the evidence changed and "
                            f"no longer supports it ({problem})")
        elif partial != (patch.get("_evidence") == TechnicalSource.PARTIAL):
            problems.append(f"{patch['resource_id']} {patch['field']}: the evidence basis changed "
                            "(verified / partially verified) since it was checked")
    return problems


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
        self.targets = expansion.TARGETS.set({})

    def __exit__(self, *exc):
        _RESOLVED.reset(self.token)
        expansion.TARGETS.reset(self.targets)


def _location_for(patch):
    if expansion.is_creation(patch):
        cat, brand = expansion.target_objects(patch)
        return expansion.public_locations_for(cat, brand) if cat and brand else []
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
    if expansion.is_creation(patch):
        values = patch["new"] or {}
        groups = formatting.analyse_models_text(values.get("models_text") or "")
        rows = formatting.analyse_specs(values.get("specs") or "",
                                        pending=bool(values.get("pending")))
        return {"rendered_groups": groups["rendered_groups"],
                "rendered_rows": rows["rendered_rows"],
                "issues": [i for i in groups["issues"] + rows["issues"]
                           if i["severity"] != "info"]}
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


def _catalogue_summary(included, excluded):
    """Sections A-E of a publication summary for the catalogue, with calculated counts."""
    creations = [i for i in included if i.get("creation")]
    updates = [i for i in included if i["resource_type"] == "supply" and i["kind"] == "set"]
    updated_entries = sorted({i["resource_id"] for i in updates})
    categories = sorted({c["creation"]["category"] for c in creations
                         if c["creation"].get("category")})
    partial = [i for i in included if any("only partially verified" in w
                                          for w in i.get("warnings", []))
               or (i.get("creation") or {}).get("evidence_status") == "partially_verified"]
    unverified = [e for e in excluded if e.get("code") == "evidence_required"]
    pending = ([{"resource_id": c["resource_id"], "label": c["label"], "kind": "create",
                 "pending": True} for c in creations if c["creation"].get("pending")]
               + [{"resource_id": u["resource_id"], "label": u["label"], "kind": "set",
                   "pending": u["after"]} for u in updates if u["field"] == "pending"])

    def plural(n, one, many):
        return f"{n} {one if n == 1 else many}"

    sentence = (f"{plural(len(updated_entries), 'existing catalogue entry', 'existing catalogue entries')} "
                f"will be updated. "
                f"{plural(len(creations), 'new brand-category relationship', 'new brand-category relationships')} "
                f"will be created. "
                + (f"{plural(len(categories), 'catalogue category', 'catalogue categories')} "
                   f"will contain {'a new brand' if len(creations) == 1 else 'new brands'}. "
                   if creations else "")
                + "No existing catalogue entry will be deleted.")
    return {
        "human_readable": sentence,
        "A_existing_catalogue_updates": {"entries": updated_entries, "field_changes": len(updates)},
        "B_new_commercial_relationships": {
            "count": len(creations), "categories_receiving_new_brands": categories,
            "relationships": [{"change_id": c["change_id"], "label": c["label"],
                               **c["creation"]} for c in creations],
            "confirmation_meaning": (
                "Confirming this publication approves these new commercial catalogue "
                "relationships together with their technical content (Policy 2: one explicit "
                "confirmation). It is the person confirming who decides that Opal Galaxy offers "
                "these brands in these categories; the server has not verified commercial "
                "availability or any document.") if creations else None},
        "C_excluded": [{"change_id": e.get("change_id"), "resource_id": e["resource_id"],
                        "code": e["code"], "reason": e["reason"],
                        "new_commercial_relationship": bool(e.get("new_commercial_relationship"))}
                       for e in excluded],
        "D_unverified_or_conflicting": {
            "excluded_for_evidence": [{"resource_id": e["resource_id"], "field": e["field"],
                                       "reason": e["reason"]} for e in unverified],
            "included_on_partial_evidence": [{"resource_id": i["resource_id"],
                                              "field": i["field"]} for i in partial]},
        "E_pending_specification_states": pending,
        "deletions": 0,
        "restrictions": [e["reason"] for e in excluded
                         if e.get("code") == "expansion_not_authorised"][:1],
    }


def _summarise(operation, included, excluded, state, policy):
    boundaries = sorted({p["boundary"] for p in included})
    creations = sum(1 for i in included if i.get("creation"))
    out = {
        "operation_id": str(operation.uuid), "reference": operation.reference,
        "operation": operation.operation, "policy": policy,
        "confirmation_reference": confirmation_reference(operation),
        "expires_at": operation.expires.isoformat(),
        "included_count": len(included), "excluded_count": len(excluded),
        "included": included, "excluded": excluded,
        "boundaries": boundaries, "draft_preservation": _boundary_notes(state),
        "baseline": {k: {kk: vv for kk, vv in v.items() if kk != "values"}
                     for k, v in state.items()},
        "expected_impact": (f"{len(included) - creations} field change(s) and {creations} new "
                            f"catalogue relationship(s) on {len(boundaries)} item(s) become "
                            "visible on the website immediately after execution. Excluded changes "
                            "stay as proposals. Nothing is deleted."
                            if creations else
                            f"{len(included)} field change(s) on {len(boundaries)} item(s) become "
                            "visible on the website immediately after execution. Excluded changes "
                            "stay as proposals."),
        "approval_mechanism": APPROVAL_MECHANISM,
    }
    if any(i["resource_type"] == "supply" for i in included) or any(
            e.get("resource_type") == "supply" for e in excluded):
        out["catalogue"] = _catalogue_summary(included, excluded)
    return out


def _describe_patch(patch, sources=()):
    out = {"change_id": patch.get("change_id"), "resource_id": patch["resource_id"],
           "resource_type": patch["resource_type"], "boundary": patch["boundary"],
           "label": _label(patch), "field": patch["field"],
           "kind": patch["kind"], "before": patch["expected"], "after": patch["new"],
           "public_locations": _location_for(patch),
           "source_references": list(sources),
           "rendering": _rendering(patch),
           "warnings": _patch_warnings(patch)}
    if expansion.is_creation(patch):
        out["creation"] = expansion.creation_details(patch, list(_patch_sources(patch)))
    if patch["field"] == "sort_order" and patch["kind"] == "set":
        # Stored 0-based; people count from 1.
        out["position_before"] = (patch["expected"] + 1) if patch["expected"] is not None else None
        out["position_after"] = patch["new"] + 1
    return out


def _patch_sources(patch):
    if not patch.get("change_id"):
        return []
    cache = expansion.TARGETS.get()
    if cache is not None and ("sources", patch["change_id"]) in cache:
        return cache[("sources", patch["change_id"])]
    return list(TechnicalSource.objects.filter(changes__uuid=patch["change_id"]).order_by("pk"))


def _warm_sources(change_ids):
    """The linked sources of every change of a summary, in two queries instead of one each."""
    cache = expansion.TARGETS.get()
    if cache is None or not change_ids:
        return
    for change in ContentChange.objects.filter(uuid__in=change_ids).prefetch_related("sources"):
        cache[("sources", str(change.uuid))] = sorted(change.sources.all(), key=lambda s: s.pk)


def _label(patch):
    """A human name for the item, so the person approving does not read bare ids."""
    from .resources import label_for
    if expansion.is_creation(patch):
        return expansion.creation_label(patch)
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
    if patch.get("_evidence") == "partially_verified":
        warnings.append("The evidence for this technical change is only partially verified. The "
                        "server cannot tell which claims of the text the source covers: check "
                        "every figure and model against the source before confirming.")
    if expansion.is_creation(patch):
        warnings.append("NEW COMMERCIAL CATALOGUE RELATIONSHIP: publishing this adds the brand to "
                        "the category on the website. " + expansion.COMMERCIAL_NOTE)
        if (patch["new"] or {}).get("pending"):
            warnings.append("Specifications pending: the page will show 'confirmed on the quote' "
                            "instead of specifications for this entry.")
        category, _ = expansion.target_objects(patch)
        if category is not None and category.capacity_range:
            warnings.append(f"The {category.name_en} category's capacity range "
                            f"({category.capacity_range!r}) is NOT changed by adding a brand; "
                            "check that it still describes the category.")
    if patch["resource_type"] == "category" and patch["field"] == "capacity_range":
        warnings.append("capacity_range is a technical claim shown on category cards. It is not "
                        "linked to sources automatically; check it against the brand rows' "
                        "evidence before confirming.")
    if patch["field"].startswith("working_hours_note_") and patch["new"]:
        warnings.append("This note never expires automatically; it stays until removed.")
    rendering = _rendering(patch) or {}
    warnings += [i["message"] for i in rendering.get("issues", []) if i.get("severity") ==
                 "warning"]
    return warnings


# ---------------------------------------------------------------- publication
def prepare_publication(user, **kwargs) -> dict:
    with _resolution_cache():
        try:
            return _prepare_publication(user, **kwargs)
        except ContentError as problem:
            # Asking for a different selection retires the earlier confirmation even when the
            # new one produced nothing: the person no longer wants the old selection, and an
            # agent must not fall back on its confirmation by mistake.
            try:
                batch = get_batch(user, kwargs.get("batch_id"))
            except ContentError:
                raise problem from None
            _retire_earlier(user, ContentOperation.PUBLISH, kwargs.get("oauth_client"),
                            batch=batch)
            raise


def _prepare_publication(user, *, batch_id, include_change_ids=None, exclude_change_ids=None,
                        exclude_categories=None, exclude_brands=None,
                        exclude_resource_types=None, oauth_client=None, channel="mcp",
                        expansion_scope=None) -> dict:
    require_publish(user)
    policy = active_policy()
    batch = get_batch(user, batch_id)
    changes = list(batch.changes.filter(status=ContentChange.PROPOSED).prefetch_related("sources")
                   .order_by("created", "pk"))
    if include_change_ids is not None:
        if not isinstance(include_change_ids, list) or not include_change_ids or \
                not all(isinstance(c, str) for c in include_change_ids):
            raise ContentError("include_change_ids must be a non-empty list of change ids.")
        wanted = {str(c) for c in include_change_ids}
        unknown = wanted - {str(c.uuid) for c in changes}
        if unknown:
            raise ContentError(f"Not proposed changes of batch {batch.reference}: "
                               f"{', '.join(sorted(unknown))}.")
        changes = [c for c in changes if str(c.uuid) in wanted]
    _warm_supplies([c.object_pk for c in changes if c.resource_type == "supply"
                    and c.object_pk])
    expansion.warm_targets([c for c in changes if expansion.is_creation(c)])
    excluded = []

    def exclude(change, reason, code):
        excluded.append({"change_id": str(change.uuid), "resource_id": change.resource_id,
                         "resource_type": change.resource_type, "kind": change.kind,
                         "field": change.field, "code": code, "reason": reason,
                         **({"new_commercial_relationship": True}
                            if expansion.is_creation(change) else {})})

    # An empty exclusion list excludes nothing. A name that matches nothing is refused: a typo in
    # an exclusion would otherwise publish exactly what the publisher meant to hold back.
    slugs = [_catalogue_slugs(c) for c in changes]
    drop_ids = _exclusion(exclude_change_ids, "exclude_change_ids",
                          {str(c.uuid) for c in changes}, "proposed change of this selection")
    drop_cats = _exclusion(exclude_categories, "exclude_categories",
                           {cat for cat, _ in slugs if cat}, "category slug of this selection")
    drop_brands = _exclusion(exclude_brands, "exclude_brands",
                             {brand for _, brand in slugs if brand},
                             "brand slug of this selection")
    drop_types = _exclusion(exclude_resource_types, "exclude_resource_types", set(RESOURCES),
                            "resource type")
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
        elif expansion.is_creation(change) and not may_publish_expansion(user, expansion_scope):
            # Never silently: the summary lists it, with the reason, before anyone confirms.
            exclude(change, (expansion_refusal(user, expansion_scope) or
                             "This account cannot publish new catalogue relationships.")
                    + " Ordinary updates in this selection can still be published.",
                    "expansion_not_authorised")
        else:
            problem = evidence_problem(change, change.sources.all())
            if problem:
                exclude(change, problem, "evidence_required")
            else:
                kept.append(change)
    if len(kept) > MAX_PATCHES:
        raise ContentError(f"At most {MAX_PATCHES} changes per publication; exclude some or "
                           "publish in parts.")
    patches = []
    for change in kept:
        patch = _patch_from_change(change)
        if evidence_basis(change, change.sources.all()) == TechnicalSource.PARTIAL and \
                evidence_problem(change, []) is not None:
            patch["_evidence"] = TechnicalSource.PARTIAL
        patches.append(patch)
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


def _exclusion(value, name, known, noun) -> set:
    if value is None:
        return set()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ContentError(f"{name} must be a list of strings.")
    unknown = sorted(set(value) - known)
    if unknown:
        raise ContentError(f"{name}: not a {noun}: {', '.join(unknown)}. Nothing was prepared.")
    return set(value)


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
    if expansion.is_creation(change):
        cat, brand = expansion.target_objects(change)
        return (cat.slug if cat else None), (brand.slug if brand else None)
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
    """Exclude every patch with a problem. Excluding one patch can make another invalid (one end
    of a range left alone), so this repeats until the remaining selection is clean."""
    while True:
        before = len(patches)
        patches = _drop_once(user, patches, excluded)
        if len(patches) == before or not patches:
            return patches


def _forbidden_problems(patches):
    """Patches whose new value contains a configured forbidden term. Checked when preparing and
    again when executing, for publications and restorations alike (an old value being restored
    may predate the rule, and the setting may have changed since preparation). The term itself
    is never repeated in the message."""
    from .proposals import forbidden_term
    problems = []
    for patch in patches:
        value = patch["new"]
        texts = value.values() if isinstance(value, dict) else [value]
        if any(isinstance(t, str) and forbidden_term(t) for t in texts):
            problems.append(engine.PatchProblem(
                patch, "forbidden_term", "The new value contains a term that must never appear "
                                         "on the website (OPAL_CONTENT_FORBIDDEN_TERMS)."))
    return problems


def _drop_once(user, patches, excluded):
    _state, problems = engine.check_patches(user, patches)
    problems += _forbidden_problems(patches)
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
                             "label": _label(patch), "resource_type": patch["resource_type"],
                             "kind": patch["kind"],
                             **({"new_commercial_relationship": True}
                                if expansion.is_creation(patch) else {}),
                             "field": patch["field"], "code": problem.code,
                             "reason": problem.message,
                             **({"restores_item": patch["restores_item"]}
                                if patch.get("restores_item") else {})})
    return kept


def lock_workflow_parent(kind, *, batch=None, restores=None):
    """Lock the row every preparation and execution of one workflow shares.

    For a publication it is the batch; for a restoration, the operation being restored. Both
    exist before the first confirmation does, so two simultaneous *first* preparations queue
    here, where locking the (still empty) set of earlier confirmations would let both through.
    Lock order everywhere: this parent row, then operation rows, then publication boundaries.
    Proposal writers lock the same batch row, so a change cannot be withdrawn or replaced while
    an execution that includes it is between its status check and its commit."""
    if kind == ContentOperation.PUBLISH and batch is not None:
        ContentBatch.objects.select_for_update().filter(pk=batch.pk).first()
    elif kind == ContentOperation.RESTORE and restores is not None:
        ContentOperation.objects.select_for_update().filter(pk=restores.pk).first()


def _earlier_scope(user, kind, client_id, *, batch=None, restores=None):
    scope = ContentOperation.objects.select_for_update().filter(
        operation=kind, user=user, oauth_client_id=client_id,
        state=ContentOperation.PREPARED)
    return scope.filter(batch=batch) if kind == ContentOperation.PUBLISH else \
        scope.filter(restores=restores)


def _retire_earlier(user, kind, oauth_client, *, batch=None, restores=None):
    """Cancel earlier preparations of this workflow after a re-preparation that failed."""
    if user is None or not getattr(user, "pk", None):
        return
    with transaction.atomic():
        lock_workflow_parent(kind, batch=batch, restores=restores)
        for old in _earlier_scope(user, kind, _client(oauth_client)[0], batch=batch,
                                  restores=restores).order_by("pk"):
            old.state = ContentOperation.CANCELLED
            old.failure = (f"{SUPERSEDED_PREFIX} a newer preparation of the same selection "
                           "workflow, which produced nothing executable; this confirmation is "
                           "no longer valid.")
            old.save(update_fields=["state", "failure"])


def _create_operation(user, kind, policy, patches, excluded, *, oauth_client, channel,
                      batch=None, restores=None, selection=()):
    state, problems = engine.check_patches(user, patches)
    if problems:  # pragma: no cover - _drop_problems removed them a moment ago
        raise ContentConflict(problems[0].message)
    client_id, client_name = _client(oauth_client)
    with transaction.atomic():
        # One actionable confirmation per workflow: a new preparation of the same batch (or of
        # the restoration of the same operation), by the same person through the same
        # connection, replaces the earlier one. Other people's and other connections'
        # preparations, other batches, and executed operations are untouched. The workflow's
        # parent row is locked first (it exists even before the first confirmation), then the
        # earlier rows, so simultaneous preparations queue and the later one supersedes the
        # earlier, and an execution either finished before this (and stays executed) or waits
        # and then finds its confirmation superseded.
        lock_workflow_parent(kind, batch=batch, restores=restores)
        gone = _no_longer_proposed(patches)
        if gone:
            # An execution or a proposal writer committed while this was being prepared.
            raise ContentConflict("A selected change was published, withdrawn or replaced while "
                                  "this was being prepared: " + ", ".join(gone) + ". Nothing "
                                  "was prepared; prepare the publication again.")
        earlier = list(_earlier_scope(user, kind, client_id, batch=batch,
                                      restores=restores).order_by("pk"))
        # The evidence that decided eligibility, the evidence shown, and the evidence bound to
        # the confirmation are one snapshot: the linked sources are locked (after the parent and
        # operation rows, the execution's order), eligibility is checked again on them, and the
        # fingerprint is read from the same locked rows. Linking needs the batch lock (held), and
        # superseding a source needs its row lock, so nothing can change in between.
        _lock_evidence(patches)
        changed = _evidence_recheck(patches)
        if changed:
            raise ContentConflict("The evidence of a selected change changed while this was being "
                                  "prepared: " + "; ".join(changed) + ". Nothing was prepared; "
                                  "prepare the publication again.")
        evidence = _evidence_facts([p["change_id"] for p in patches if p.get("change_id")],
                                   patches)
        operation = ContentOperation.objects.create(
            operation=kind, policy=policy, batch=batch, restores=restores, user=user,
            username=user.get_username(), oauth_client_id=client_id,
            oauth_client_name=client_name, channel=channel,
            approval_mechanism=APPROVAL_MECHANISM, selection=list(selection), patches=patches,
            impact=_impact(user, oauth_client, kind, patches, state, evidence),
            expires=timezone.now() + lifetime())
        for old in earlier:
            old.state = ContentOperation.CANCELLED
            old.failure = (f"{SUPERSEDED_PREFIX} {operation.reference}: a newer preparation of "
                           "the same selection workflow replaced this one, so its confirmation "
                           "is no longer valid.")
            old.save(update_fields=["state", "failure"])
        _warm_sources([p["change_id"] for p in patches if expansion.is_creation(p)])
        included = [_describe_patch(p, [fact[0] for fact in evidence.get(p.get("change_id"), [])])
                    for p in patches]
        summary = _summarise(operation, included, excluded, state, policy)
        if earlier:
            summary["supersedes"] = [o.reference for o in earlier]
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


def execute(user, *, operation_id, confirmation_reference_given, kind, oauth_client=None,
            expansion_scope=None) -> dict:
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
        # Same lock order as preparation: the workflow's parent row, then the operation.
        lock_workflow_parent(operation.operation, batch=operation.batch,
                             restores=operation.restores)
        operation = ContentOperation.objects.select_for_update().get(pk=operation.pk)
        if operation.state == ContentOperation.EXECUTED and operation.result:
            return {**operation.result, "idempotent_replay": True}
        if operation.state == ContentOperation.PREPARED and \
                any(expansion.is_creation(p) for p in operation.patches) and \
                not may_publish_expansion(user, expansion_scope):
            # Re-checked at execution: the flag, the account's expand_catalogue permission and the
            # connection's content:expand scope. A creation never becomes executable by riding
            # along in an otherwise ordinary publication. Nothing is changed and the operation
            # stays prepared (the authority may be restored and the same summary confirmed).
            refusal_text = expansion_refusal(user, expansion_scope) or (
                "This account cannot publish new catalogue relationships.")
            raise (ContentDisabled if "switched off" in refusal_text
                   else ContentPermissionRefused)(
                f"Nothing was changed. This publication creates new catalogue relationships, "
                f"and: {refusal_text}")
        if operation.state != ContentOperation.PREPARED:
            refusal = (f"Nothing was changed. Operation {operation.reference} is "
                       f"{operation.state}" + (f": {operation.failure}" if operation.failure
                                               else ".")
                       + " Use the confirmation of the latest preparation, or prepare again.")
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
            # Lock order: workflow parent, operation, boundaries by key, then evidence rows by
            # pk -- the order of every other writer (the admin form locks the category before
            # Django nulls its rows' sources; record_source locks the category before the
            # source it supersedes), so a source cannot be superseded or re-pointed between the
            # evidence check below and this transaction's commit, and no cycle exists.
            for key in engine.group_by_boundary(patches):
                engine.load_boundary(key, lock=True)
            _lock_evidence(patches)
            state, problems = engine.check_patches(user, patches, lock=True)
            problems += _forbidden_problems(patches)
            # Eligibility is validated again on the locked evidence, independently of the
            # fingerprint below: a matching fingerprint proves nothing changed, not that what
            # it binds is sufficient.
            evidence_problems = _evidence_recheck(patches)
            evidence = _evidence_facts([p["change_id"] for p in patches if p.get("change_id")],
                                       patches)
            impact = _impact(user, oauth_client, operation.operation, patches, state, evidence)
            if problems or evidence_problems or impact != operation.impact:
                operation.state = ContentOperation.CANCELLED
                operation.failure = "; ".join(
                    [p.message for p in problems] + evidence_problems) or (
                    "Something material changed since preparation (a draft, a live value, a "
                    "revision or linked evidence).")
                operation.save(update_fields=["state", "failure"])
                refusal = (f"Nothing was changed. {operation.failure} Prepare the operation "
                           "again and confirm the new summary.")
            else:
                try:
                    with transaction.atomic():
                        records = engine.apply(user, [dict(p) for p in patches])
                        # Only the evidence linked to the published changes moves.
                        linked = expansion.link_sources_to_created(records)
                        result = _record(user, operation, records, linked)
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


def _lock_evidence(patches):
    """Lock every source linked to the selected changes -- the evidence their eligibility rests
    on and exactly the sources publication will point at their entries -- in primary-key order.
    Linking a new source to these changes needs the batch lock, which the caller holds, so the
    set locked here is complete."""
    ids = [p["change_id"] for p in patches if p.get("change_id")]
    if not ids:
        return
    pks = sorted(set(TechnicalSource.objects.filter(changes__uuid__in=ids).values_list(
        "pk", flat=True)))
    if pks:
        list(TechnicalSource.objects.select_for_update().filter(pk__in=pks).order_by(
            "pk").values_list("pk", flat=True))


def _no_longer_proposed(patches) -> list[str]:
    """Selected changes that were withdrawn or superseded since preparation (restorations carry
    no change ids and are not affected)."""
    ids = [p["change_id"] for p in patches if p.get("change_id")]
    if not ids:
        return []
    return sorted(str(c) for c in ContentChange.objects.filter(uuid__in=ids).exclude(
        status=ContentChange.PROPOSED).values_list("uuid", flat=True))


def _created_resource_id(record):
    if record["resource_type"] == "faq":
        return f"faq:{record['object_pk']}"
    from .resources import resolve_object
    try:
        return resolve_object(record["resource_type"], record["object_pk"]).resource_id
    except ContentError:  # pragma: no cover - verified a moment ago inside this transaction
        return record["resource_id"]


def _record(user, operation, records, linked=None):
    linked = linked or {}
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
            resource_id=(_created_resource_id(record) if record["kind"] == "create"
                         and record.get("object_pk") else record["resource_id"]),
            boundary=record["boundary"], field=record["field"],
            before_value=record["expected"], after_value=record["new"],
            live_revision_before=record.get("live_revision_before"),
            live_revision_after=record.get("live_revision_after"),
            draft_revision_before=record.get("draft_revision_before"),
            draft_revision_after=record.get("draft_revision_after"),
            source_references=(linked.get(record.get("object_pk"))
                               if expansion.is_creation(record) else
                               [s.reference for s in change.sources.all()] if change else [])))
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
        "created": [{"resource_id": i.resource_id, "supply_id": i.object_pk,
                     "change_id": str(i.change.uuid) if i.change else None,
                     "source_references": i.source_references,
                     "new_commercial_relationship": True}
                    for i in items if i.kind == ContentChange.CREATE
                    and i.resource_type == "supply"],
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
    try:
        return _prepare_restoration(user, operation_id=operation_id, resource_ids=resource_ids,
                                    fields=fields, oauth_client=oauth_client, channel=channel)
    except ContentError:
        source_op = _executed_operation(operation_id)
        if source_op is not None and may_restore(user):
            _retire_earlier(user, ContentOperation.RESTORE, oauth_client, restores=source_op)
        raise


def _executed_operation(operation_id):
    import uuid as _uuid
    try:
        return ContentOperation.objects.filter(uuid=_uuid.UUID(str(operation_id)),
                                               state=ContentOperation.EXECUTED).first()
    except ValueError:
        return ContentOperation.objects.filter(reference=str(operation_id).strip(),
                                               state=ContentOperation.EXECUTED).first()


def _prepare_restoration(user, *, operation_id, resource_ids=None, fields=None,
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
    all_items = list(source_op.items.all())
    resource_ids = _selection(resource_ids, "resource_ids",
                              {i.resource_id for i in all_items}, "resource id")
    fields = _selection(fields, "fields", {i.field for i in all_items}, "field")
    items = [i for i in all_items if (resource_ids is None or i.resource_id in resource_ids)
             and (fields is None or i.field in fields)]
    if not items:
        raise ContentError("No item of that operation has both one of the given resource_ids "
                           "and one of the given fields; nothing was prepared.")
    excluded, patches = [], []
    for item in items:
        if item.kind == ContentChange.CREATE and item.resource_type == "supply":
            excluded.append({"resource_id": item.resource_id, "field": item.field,
                             "kind": "create", "resource_type": "supply",
                             "code": "not_restorable", "restores_item": item.pk,
                             "new_commercial_relationship": True,
                             "reason": "This catalogue relationship was created by that "
                                       "publication. Restoring would delete it, and deleting "
                                       "catalogue relationships through Content MCP is not "
                                       "authorised. It stays published; later edits to it can "
                                       "be restored normally, and an administrator can remove "
                                       "it in the Wagtail admin if that is decided."})
            continue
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
    creations_left = [e["resource_id"] for e in excluded if e.get("code") == "not_restorable"
                      and e.get("resource_type") == "supply"]
    if not patches:
        if creations_left and len(creations_left) == len(excluded):
            raise ContentError(
                "Nothing can be restored: every selected item is a catalogue relationship that "
                f"publication created ({', '.join(creations_left)}). Removing created "
                "relationships through Content MCP is not authorised; they stay published.")
        raise ContentError("Nothing can be restored from this selection: "
                           + " ".join(f"[{e['resource_id']} {e['field']}: {e['reason']}]"
                                      for e in excluded))
    summary = _create_operation(user, ContentOperation.RESTORE, policy, patches, excluded,
                                oauth_client=oauth_client, channel=channel, restores=source_op,
                                selection=[p["restores_item"] for p in patches])
    complete = len(patches) == len(all_items)
    summary["restoration_scope"] = {
        "requested": "full" if resource_ids is None and fields is None else "partial",
        "items_in_operation": len(all_items), "items_selected": len(items),
        "items_included": len(patches), "complete": complete,
        "note": ("Every item of the operation is restored." if complete else
                 f"Only {len(patches)} of the operation's {len(all_items)} items are restored; "
                 "this is not a complete restoration. See 'excluded' for the reasons."
                 + (f" {len(creations_left)} catalogue relationship(s) created by that "
                    "operation cannot be removed and stay published: "
                    + ", ".join(creations_left) + "." if creations_left else "")),
        "non_restorable_creations": creations_left,
    }
    summary["intervening_publications"] = _intervening(patches)
    ContentOperation.objects.filter(uuid=summary["operation_id"]).update(summary=summary)
    return summary


def _selection(value, name, known, noun):
    """None (omitted) means every item. An explicit list must be non-empty and name only items of
    the operation: an empty or mistyped selection never widens into a full restoration."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ContentError(f"{name} must be a list of strings, or omitted for every item.")
    if not value:
        raise ContentError(f"{name} is an empty list. Omit it to restore every item of the "
                           f"operation, or name at least one {noun}.")
    unknown = sorted(set(value) - known)
    if unknown:
        raise ContentError(f"Not a {noun} of that operation: {', '.join(unknown)}. Its "
                           f"{name}: {', '.join(sorted(known))}.")
    return set(value)


def _intervening(patches):
    """Publications of the same boundaries since the restored operation, from Wagtail's revision
    history. A value that was changed and then changed back is restorable (the live value is
    what the operation left), but the publisher should know the history was not quiet."""
    out = []
    items = {i.pk: i for i in ContentOperationItem.objects.filter(
        pk__in=[p["restores_item"] for p in patches])}
    seen = set()
    for patch in patches:
        item = items.get(patch["restores_item"])
        if item is None or item.live_revision_after is None or patch["boundary"] in seen:
            continue
        seen.add(patch["boundary"])
        obj = engine.load_boundary(patch["boundary"])
        if obj is not None and obj.live_revision_id != item.live_revision_after:
            out.append({"boundary": patch["boundary"],
                        "live_revision_then": item.live_revision_after,
                        "live_revision_now": obj.live_revision_id,
                        "note": "Published again since the operation (in the Wagtail admin or "
                                "through Content MCP). Fields whose value changed are excluded "
                                "as conflicts; check the revision history before confirming."})
    return out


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
        return {"batch": batch_summary(get_batch(user, batch_id), viewer=user)}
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
