"""Applying field-level patches to their publication boundaries, safely.

This is the module the critical publication requirement lives in. A product category is the
draft/revision/publish boundary for every brand row in it; the home page is the boundary for
every FAQ. Publishing "the latest revision" of such a boundary would publish whatever else an
editor happens to have in a draft. So this module never does that.

**Strategy: publish from the live baseline, then rebase the draft.** For each boundary:

1. Lock the boundary row (``SELECT ... FOR UPDATE``), boundaries in a deterministic order.
2. Read the **live** content (the database row; Wagtail keeps drafts only in revisions) and
   check every patch's expected value against it. A mismatch is a conflict: somebody published
   something else to that field since the change was proposed.
3. Build a new revision = live content + the approved patches, and nothing else. Validate it,
   save it as a revision and publish it with Wagtail's own ``Revision.publish`` (its permission
   check, signals, log entries and history).
4. If the boundary had an unpublished draft before step 3, save a **new draft revision** = that
   draft's content + the same patches, so the editor's draft is still the latest revision, still
   unpublished, and now contains the published change instead of silently reverting it. If the
   draft had changed the same field to something else, or removed the item, that is a conflict
   and nothing is done.
5. Verify, inside the transaction, that every field the patches did not name is byte-for-byte
   what it was before (a digest over the whole serialised object minus bookkeeping fields). Any
   difference raises and rolls everything back.

Non-revisioned data (brands, contact settings) is updated in place: lock, compare, write only the
allowlisted fields, verify, and the transaction commits or nothing does.

Refused outright (never worked around): a boundary that is not live, a boundary with a scheduled
publication, a page locked by someone else, a page in a moderation workflow.
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict

from django.core.exceptions import ValidationError
from django.utils import timezone

from . import registry
from .permissions import ContentConflict, ContentError, native_publish_allowed
from .registry import RESOURCES, from_canonical, to_canonical

#: Keys of a serialised object that are bookkeeping, not content.
VOLATILE = {
    "pk", "path", "depth", "numchild", "url_path", "translation_key", "locale", "latest_revision",
    "live", "has_unpublished_changes", "first_published_at", "last_published_at", "live_revision",
    "draft_title", "latest_revision_created_at", "locked", "locked_at", "locked_by", "owner",
    "wagtail_admin_comments", "comments", "go_live_at", "expire_at", "expired", "alias_of",
    "content_type", "schedule_changed_at", "summary_reviewed_at", "mark_summary_reviewed",
}


class PatchProblem(Exception):
    def __init__(self, patch, code, message):
        super().__init__(message)
        self.patch, self.code, self.message = patch, code, message


# ---------------------------------------------------------------- loading
def _boundary_model(key: str):
    from catalog.models import Brand, ProductCategory
    from core.models import ContactNumbers
    from wagtail.models import Page
    kind, _, pk = key.partition(":")
    return {"productcategory": ProductCategory, "page": Page, "brand": Brand,
            "contactnumbers": ContactNumbers}[kind], int(pk)


def load_boundary(key: str, *, lock: bool = False):
    from wagtail.models import Page
    model, pk = _boundary_model(key)
    qs = model.objects.all()
    if lock:
        qs = qs.select_for_update()
    obj = qs.filter(pk=pk).first()
    if obj is None:
        return None
    if isinstance(obj, Page):
        # Locking the base row is what serialises writers; the specific object is read after.
        obj = obj.specific_class.objects.get(pk=obj.pk)
    return obj


def is_revisioned(obj) -> bool:
    return hasattr(obj, "live_revision_id")


def has_draft(obj) -> bool:
    return bool(is_revisioned(obj) and obj.has_unpublished_changes and obj.latest_revision_id
                and obj.latest_revision_id != obj.live_revision_id)


def _field(patch):
    return registry.model_field(patch["resource_type"], patch["field"])


def _canonical_from(f, raw):
    """Canonical value from a model attribute or from revision JSON."""
    if raw is None:
        return to_canonical(f, None)
    try:
        return to_canonical(f, f.to_python(raw))
    except ValidationError:
        return to_canonical(f, raw)


# ---------------------------------------------------------------- reading values
def _child_rows(obj, relation, content=None):
    if content is not None:
        return {row.get("pk"): row for row in content.get(relation, [])}
    # Cached on the loaded instance: one query per relation per boundary, not per patch. Every
    # read after a write uses a freshly loaded instance, so the cache never outlives the state.
    cache = obj.__dict__.setdefault("_content_child_rows", {})
    if relation not in cache:
        cache[relation] = {row.pk: row for row in getattr(obj, relation).all()}
    return cache[relation]


#: A field missing from a draft's stored JSON (the field was added to the model after the draft
#: was saved). The draft does not change it, so it is no conflict.
ABSENT = object()


def current_value(boundary, patch, *, content=None):
    """The value of the patched field in the live object (or in ``content`` if given).

    Returns ``(found, value)``; ``found`` is False when the item no longer exists.
    """
    f = _field(patch) if patch["kind"] == "set" else None
    relation = patch.get("relation") or ""
    if patch["kind"] == "create":
        return True, None
    if not relation:
        if content is not None and patch["field"] not in content:
            return True, ABSENT
        raw = content.get(patch["field"]) if content is not None else getattr(boundary,
                                                                               patch["field"])
        return True, _canonical_from(f, raw)
    rows = _child_rows(boundary, relation, content)
    row = rows.get(patch["object_pk"])
    if row is None:
        return False, None
    if content is not None and patch["field"] not in row:
        return True, ABSENT
    raw = row.get(patch["field"]) if content is not None else getattr(row, patch["field"])
    return True, _canonical_from(f, raw)


# ---------------------------------------------------------------- checks
def _scheduled(obj) -> bool:
    now = timezone.now()
    if getattr(obj, "go_live_at", None) and obj.go_live_at > now:
        return True
    if is_revisioned(obj) and obj.revisions.filter(approved_go_live_at__isnull=False).exists():
        return True
    if has_draft(obj):
        from django.utils.dateparse import parse_datetime
        raw = (obj.latest_revision.content or {}).get("go_live_at")
        when = parse_datetime(raw) if isinstance(raw, str) else None
        if when is not None and timezone.is_naive(when):
            when = timezone.make_aware(when)
        if when is not None and when > now:
            return True
    return False


def boundary_blockers(user, obj) -> list[tuple[str, str]]:
    """Reasons this boundary cannot be published through Content MCP right now."""
    from wagtail.models import Page
    problems = []
    if is_revisioned(obj) and not obj.live:
        problems.append(("not_live", "This item is not live on the website. Publishing it for the "
                                     "first time is done in the Wagtail admin."))
    if is_revisioned(obj) and _scheduled(obj):
        problems.append(("scheduled", "A scheduled publication is set in the Wagtail admin. Clear "
                                      "or complete it there first."))
    if isinstance(obj, Page):
        lock = obj.get_lock()
        if lock is not None and lock.for_user(user):
            problems.append(("locked", "The page is locked in the Wagtail admin."))
        if obj.workflow_in_progress:
            problems.append(("workflow", "The page is in a moderation workflow; it is published or "
                                         "rejected there, not through Content MCP."))
        if obj.alias_of_id:
            problems.append(("alias", "The page is an alias; edit the original page."))
        if registry.is_legal_page(obj):
            problems.append(("legal_page", "Legal notices are never changed through Content MCP."))
        if obj.get_view_restrictions().exists():
            problems.append(("restricted", "The page is behind a view restriction."))
    if user is not None and not native_publish_allowed(user, obj):
        problems.append(("native_permission", "This account does not hold the Wagtail permission "
                                              "needed to publish this item."))
    return problems


def check_patches(user, patches, *, lock=False) -> tuple[dict, list[PatchProblem]]:
    """Check every patch against the live and draft state. Changes nothing.

    Returns ``(state, problems)``. ``state`` maps boundary keys to the facts that a confirmation
    is bound to (revision ids, draft presence and a digest of the current live values of every
    patched field).
    """
    state, problems = OrderedDict(), []
    for key, group in group_by_boundary(patches).items():
        obj = load_boundary(key, lock=lock)
        if obj is None:
            for patch in group:
                problems.append(PatchProblem(patch, "deleted", f"{patch['resource_id']} no longer "
                                                               "exists; it is not recreated."))
            continue
        blockers = boundary_blockers(user, obj)
        for patch in group:
            for code, message in blockers:
                problems.append(PatchProblem(patch, code, message))
        draft = obj.latest_revision.content if has_draft(obj) else None
        values = {}
        for patch in group:
            found, value = current_value(obj, patch)
            values[patch_key(patch)] = value
            if not found:
                problems.append(PatchProblem(patch, "deleted", f"{patch['resource_id']} no longer "
                                                               "exists; it is not recreated."))
                continue
            if patch["kind"] == "create" and patch["resource_type"] == "supply":
                problem = _creation_problem(obj, patch, draft)
                if problem:
                    problems.append(problem)
                continue
            if patch["kind"] == "set" and value != patch["expected"]:
                problems.append(PatchProblem(
                    patch, "live_changed",
                    f"{patch['resource_id']} {patch['field']} changed after this was prepared "
                    f"(expected {patch['expected']!r}, live is now {value!r}). Prepare it again "
                    "from the current value."))
                continue
            if draft is not None and patch["kind"] == "set":
                found_d, draft_value = current_value(obj, patch, content=draft)
                if not found_d:
                    problems.append(PatchProblem(
                        patch, "draft_removed_item",
                        f"An unpublished draft of {key} removes {patch['resource_id']}. Publish or "
                        "discard that draft in the Wagtail admin first."))
                elif draft_value is not ABSENT and draft_value not in (patch["expected"],
                                                                       patch["new"]):
                    problems.append(PatchProblem(
                        patch, "draft_conflict",
                        f"An unpublished draft of {key} also changes {patch['resource_id']} "
                        f"{patch['field']} (draft value {draft_value!r}). Resolve the draft in the "
                        "Wagtail admin first; nothing was changed."))
        if not blockers:
            ok = [p for p in group if not any(pr.patch is p for pr in problems)]
            problems += candidate_problems(obj, ok)
        state[key] = {
            "live_revision_id": getattr(obj, "live_revision_id", None),
            "latest_revision_id": getattr(obj, "latest_revision_id", None),
            "has_draft": has_draft(obj),
            "values": values,
        }
    return state, problems


def _creation_problem(obj, patch, draft):
    """Why a proposed NEW catalogue relationship cannot be created in this category now, or None.

    Read under the category's row lock at execution, so nobody publishing through Content MCP or
    saving the admin form (which takes the same lock, see admin_guard) can add the same brand
    between this check and the commit; the database's one_supply_per_cell constraint is the last
    line behind it."""
    from catalog.models import Brand
    brand_pk = (patch.get("new") or {}).get("brand")
    if not isinstance(brand_pk, int) or not Brand.objects.filter(pk=brand_pk).exists():
        return PatchProblem(patch, "brand_missing", "The brand of this proposed catalogue entry no "
                                                    "longer exists; it is not recreated.")
    rows = _child_rows(obj, patch["relation"])
    existing = [pk for pk, row in rows.items() if row.brand_id == brand_pk]
    if existing:
        return PatchProblem(
            patch, "already_exists",
            f"This brand is already listed in {boundary_label(obj)} (supply id {existing[0]}), "
            "created after this was proposed (in the Wagtail admin or by another publication). "
            "Nothing is created twice and the existing entry is not overwritten; update it with "
            "opal_content_propose_changes instead.")
    if draft is not None:
        same = [row for row in draft.get(patch["relation"], [])
                if row.get("brand") == brand_pk]
        if same:
            return PatchProblem(
                patch, "draft_same_relationship",
                f"An unpublished draft of {boundary_label(obj)} in the Wagtail admin already adds "
                "this brand to the category. Creating it here would create a second, conflicting "
                "entry or overwrite that draft. Publish or discard that draft in the Wagtail admin "
                "first; nothing was changed.")
    return None


# ---------------------------------------------------------------- the final candidate
#: Supply fields whose combination the formatting contract checks.
_SUPPLY_CHECKED = ("models_text", "specs", "pending", "nominal_tons_min", "nominal_tons_max")


def candidate_problems(obj, patches) -> list[PatchProblem]:
    """Validate what the live record would become with exactly these patches applied.

    Proposals are validated when written, but selection, exclusion and conflicts can leave only
    part of a related set (one end of a tonnage range, one time of a shift). This checks the
    **final effective candidate** of every touched row, at preparation and again under the
    execution locks. Only errors the patches introduce block: an error that the live row already
    has (legacy content) is not this publication's doing and does not block it.
    """
    rows = OrderedDict()
    problems = []
    for patch in patches:
        if patch["kind"] == "create" and patch["resource_type"] == "supply":
            message = _creation_candidate(patch)
            if message:
                problems.append(PatchProblem(patch, "invalid_result", message))
        if patch["kind"] == "set":
            rows.setdefault((patch["resource_type"], patch.get("relation") or "",
                             patch.get("object_pk")), []).append(patch)
    for (rtype, relation, pk), group in rows.items():
        if rtype == "supply":
            message = _supply_candidate(obj, relation, pk, group)
        elif rtype == "working_day":
            message = _day_candidate(obj, relation, pk, group)
        else:
            message = None
        if message:
            problems += [PatchProblem(p, "invalid_result", message) for p in group]
    order = [p for p in patches if p["resource_type"] == "faq" and p["field"] == "sort_order"
             and p["kind"] == "set"]
    if order:
        live = {pk: r.sort_order for pk, r in _child_rows(obj, order[0]["relation"]).items()}
        after = {**live, **{p["object_pk"]: p["new"] for p in order}}
        if len(set(after.values())) < len(after) and len(set(live.values())) == len(live):
            problems += [PatchProblem(p, "invalid_result", "The selected positions would give "
                                      "two questions the same place in the FAQ order; a "
                                      "reorder is published whole or not at all.")
                         for p in order]
    return problems


def _supply_candidate(obj, relation, pk, group):
    from . import formatting
    row = _child_rows(obj, relation).get(pk)
    if row is None:
        return None
    live = {n: to_canonical(registry.model_field("supply", n), getattr(row, n))
            for n in _SUPPLY_CHECKED}
    after = {**live, **{p["field"]: p["new"] for p in group}}

    def errors(values):
        analysis = formatting.validate_supply_values(dict(values))
        return {(part, i["code"]): i["message"] for part, a in analysis.items()
                for i in a["issues"] if i["severity"] == "error"}

    new = {k: m for k, m in errors(after).items() if k not in errors(live)}
    if not new:
        return None
    return ("With only the selected changes applied, the catalogue entry would be invalid: "
            + " ".join(sorted(set(new.values())))
            + " Publish the related changes together, or none of them.")


def _creation_candidate(patch):
    """The full value set of a new catalogue entry, against the formatting contract and the
    model's own field rules: a creation is published whole, so it is validated whole."""
    from . import formatting
    from .expansion import FIELDS
    values = {k: v for k, v in (patch.get("new") or {}).items() if k in FIELDS}
    if set(values) != set(FIELDS):
        return "The proposed catalogue entry is incomplete; propose it again."
    if not str(values.get("models_text") or "").strip():
        return "A new catalogue entry needs its series/models (models_text)."
    analysis = formatting.validate_supply_values(dict(values))
    errors = sorted({i["message"] for a in analysis.values() for i in a["issues"]
                     if i["severity"] == "error"})
    if errors:
        return "The new catalogue entry would be invalid: " + " ".join(errors)
    return None


def _day_candidate(obj, relation, pk, group):
    row = _child_rows(obj, relation).get(pk)
    if row is None:
        return None
    probe = type(row)(**{f.attname: getattr(row, f.attname) for f in row._meta.concrete_fields})
    for patch in group:
        setattr(probe, patch["field"], from_canonical(_field(patch), patch["new"]))
    try:
        probe.clean()
    except ValidationError as problem:
        return ("With only the selected changes applied, the day would be invalid: "
                + _validation_text(problem))
    return None


def patch_key(patch) -> str:
    return f"{patch['resource_id']}|{patch.get('object_pk')}|{patch['field']}|{patch['kind']}"


def group_by_boundary(patches):
    groups = OrderedDict()
    for patch in sorted(patches, key=lambda p: (p["boundary"].split(":")[0],
                                                int(p["boundary"].split(":")[1]))):
        groups.setdefault(patch["boundary"], []).append(patch)
    return groups


# ---------------------------------------------------------------- applying to content dicts
def _apply_to_content(content, patches, *, created_pks=None):
    """Apply patches to a serialised object (a dict), in place."""
    for patch in patches:
        relation = patch.get("relation") or ""
        if patch["kind"] == "create":
            rows = content.setdefault(relation, [])
            new = dict(patch["new"])
            pk = (created_pks or {}).get(patch["create_key"])
            row = {"pk": pk, **new}
            if "sort_order" not in row or row["sort_order"] is None:
                row["sort_order"] = (max([r.get("sort_order") or 0 for r in rows] or [-1]) + 1)
            rows.append(row)
            continue
        f = _field(patch)
        value = from_canonical(f, patch["new"])
        if not relation:
            content[patch["field"]] = value
            continue
        for row in content.get(relation, []):
            if row.get("pk") == patch["object_pk"]:
                row[patch["field"]] = value
                break


def _with_created_positions(fresh, patches, created_map):
    """Created rows carry the position they were given live, so the rebased draft does not
    compute a different one from its own rows."""
    out = []
    for patch in patches:
        if patch["kind"] == "create" and created_map.get(patch["create_key"]):
            pk = created_map[patch["create_key"]]
            for row in getattr(fresh, patch["relation"]).all():
                if row.pk == pk and hasattr(row, "sort_order"):
                    patch = {**patch, "new": {**patch["new"], "sort_order": row.sort_order}}
        out.append(patch)
    return out


def _digest(content, patches) -> str:
    """A digest of everything in ``content`` that the patches do not name."""
    touched = _touched(patches)

    def norm(value):
        return json.loads(json.dumps(value, sort_keys=True, default=str))

    out = {}
    for key, value in content.items():
        if key in VOLATILE:
            continue
        # An empty list is an empty child relation (modelcluster writes [] for one), and must
        # compare equal to a relation whose only rows are the ones this publication created.
        if isinstance(value, list) and (not value or (isinstance(value[0], dict)
                                                      and "pk" in value[0])):
            rows = {}
            for row in value:
                if row.get("pk") is None or _is_created(row, patches):
                    continue
                rows[str(row.get("pk"))] = {
                    k: norm(v) for k, v in row.items()
                    if k not in VOLATILE and (key, row.get("pk"), k) not in touched}
            out[key] = rows
            continue
        if ("", None, key) in touched:
            continue
        out[key] = norm(value)
    return hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()


def _touched(patches):
    """(relation, child pk, field) for every patched value; top-level fields have no child pk."""
    return {(p.get("relation") or "", p.get("object_pk") if p.get("relation") else None,
             p["field"]) for p in patches}


def _is_created(row, patches):
    return any(p["kind"] == "create" and p.get("_created_pk") == row.get("pk") for p in patches)


def _validate_children(obj, patches):
    """full_clean each touched child row once. Relations the patches never change (the parental
    key, the brand of a catalogue row) are excluded: they are not ours to validate, and checking
    them costs a query per row."""
    from django.db.models import ForeignKey
    touched = {}
    for patch in patches:
        relation = patch.get("relation") or ""
        if relation:
            touched.setdefault(relation, {}).setdefault(
                None if patch["kind"] == "create" else patch.get("object_pk"), set()).add(
                patch["field"])
    for relation, by_pk in touched.items():
        for child in getattr(obj, relation).all():
            key = None if child.pk is None else child.pk
            if key not in by_pk:
                continue
            fields = by_pk[key]
            exclude = ["id", child._meta.get_field(_parental_name(child)).name]
            exclude += [f.name for f in child._meta.concrete_fields
                        if isinstance(f, ForeignKey) and f.name not in fields
                        and f.attname not in fields]
            child.full_clean(exclude=exclude)


def _parental_name(child):
    from modelcluster.fields import ParentalKey
    for f in child._meta.get_fields():
        if isinstance(f, ParentalKey):
            return f.name
    raise ContentError("No parental key")


# ---------------------------------------------------------------- applying for real
def apply(user, patches) -> list[dict]:
    """Apply patches. Must run inside ``transaction.atomic()`` with boundaries already locked
    and checked by :func:`check_patches` in the same transaction. Returns per-patch records."""
    records = []
    for key, group in group_by_boundary(patches).items():
        obj = load_boundary(key, lock=True)
        if is_revisioned(obj):
            records += _apply_revisioned(user, obj, group)
        else:
            records += _apply_plain(user, obj, group)
    return records


def _apply_revisioned(user, obj, patches):
    from wagtail.models import Page

    live_revision_before = obj.live_revision_id
    draft_revision_before = obj.latest_revision_id if has_draft(obj) else None
    draft_content = obj.latest_revision.content if draft_revision_before else None

    live_content = obj.serializable_data()
    before_digest = _digest(live_content, patches)
    existing_children = {p.get("relation"): set(_child_rows(obj, p["relation"]))
                         for p in patches if p.get("relation")}
    candidate_content = json.loads(json.dumps(live_content, default=str))
    _apply_to_content(candidate_content, patches)
    candidate = obj.with_content_json(candidate_content)
    try:
        candidate.full_clean()
        _validate_children(candidate, patches)
    except ValidationError as problem:
        raise ContentError(f"The result would not be valid content for {boundary_label(obj)}: "
                           f"{_validation_text(problem)}") from None

    # Validated above; Wagtail's own clean would only repeat it. The revision is logged by the
    # publish action ("wagtail.publish"), as a publication from the admin is.
    revision = candidate.save_revision(user=user, log_action=False, clean=False)
    revision.publish(user=user, log_action=True)

    fresh = load_boundary(f"{boundary_prefix(obj)}:{obj.pk}", lock=False)
    # Items created by this publication, so the draft rebase and the audit record use their ids.
    created_map = {}
    for patch in patches:
        if patch["kind"] == "create" and patch["resource_type"] == "supply":
            # A new catalogue row is identified by what makes it unique -- its category (this
            # boundary) and its brand -- never by the order the database handed out ids.
            created = _created_supply(fresh, patch, existing_children)
            created_map[patch["create_key"]] = created
            patch["_created_pk"] = created
        elif patch["kind"] == "create":
            now_ids = set(_child_rows(fresh, patch["relation"]))
            new_ids = sorted(now_ids - existing_children.get(patch["relation"], set())
                             - set(created_map.values()))
            if new_ids:
                created_map[patch["create_key"]] = new_ids[0]
                patch["_created_pk"] = new_ids[0]

    after_content = fresh.serializable_data()
    if _digest(after_content, patches) != before_digest:
        raise ContentConflict(
            f"Publishing {boundary_label(obj)} would have changed content that was not selected. "
            "Nothing was published.")
    for patch in patches:
        if patch["kind"] == "set":
            found, value = current_value(fresh, patch)
            if not found or value != patch["new"]:
                raise ContentConflict(f"{patch['resource_id']} {patch['field']} did not take the "
                                      "approved value. Nothing was published.")

    for patch in patches:
        if patch["kind"] == "create" and patch["resource_type"] == "supply":
            _verify_created_supply(fresh, patch)

    draft_revision_after = None
    if draft_content is not None:
        rebased = json.loads(json.dumps(draft_content, default=str))
        _apply_to_content(rebased, _with_created_positions(fresh, patches, created_map),
                          created_pks=created_map)
        draft_obj = fresh.with_content_json(rebased)
        # The draft is kept exactly as the editor left it plus the published change. clean=False
        # because a draft is allowed to be incomplete, and it is not ours to validate. Logged as
        # an edit so the page history shows who carried the change into the draft.
        draft_revision = draft_obj.save_revision(user=user, log_action=True, clean=False)
        draft_revision_after = draft_revision.pk

    records = []
    for patch in patches:
        records.append({
            **patch,
            "object_pk": patch.get("object_pk") or created_map.get(patch.get("create_key")),
            "live_revision_before": live_revision_before,
            "live_revision_after": revision.pk,
            "draft_revision_before": draft_revision_before,
            "draft_revision_after": draft_revision_after,
        })
    return records


def _created_supply(fresh, patch, existing_children):
    brand_pk = patch["new"]["brand"]
    rows = _child_rows(fresh, patch["relation"])
    matches = [pk for pk, row in rows.items() if row.brand_id == brand_pk]
    new = [pk for pk in matches if pk not in existing_children.get(patch["relation"], set())]
    if len(matches) != 1 or len(new) != 1:
        raise ContentConflict(
            f"Publishing {patch['resource_id']} did not produce exactly one new catalogue entry "
            f"for that brand in {boundary_label(fresh)}. Nothing was published.")
    return new[0]


def _verify_created_supply(fresh, patch):
    """The created row belongs to this category and this brand and holds exactly the approved
    values, re-read from the database inside the same transaction."""
    from catalog.models import Supply

    from .expansion import FIELDS
    row = Supply.objects.filter(pk=patch["_created_pk"]).first()
    if row is None or row.category_id != fresh.pk or row.brand_id != patch["new"]["brand"]:
        raise ContentConflict(f"{patch['resource_id']} was not created in the right place. "
                              "Nothing was published.")
    if Supply.objects.filter(category_id=fresh.pk, brand_id=patch["new"]["brand"]).count() != 1:
        raise ContentConflict(f"{patch['resource_id']} would exist twice. Nothing was published.")
    for name in FIELDS:
        value = to_canonical(registry.model_field("supply", name), getattr(row, name))
        if value != patch["new"][name]:
            raise ContentConflict(f"{patch['resource_id']} {name} did not take the approved "
                                  "value. Nothing was published.")


def _apply_plain(user, obj, patches):
    from core.models import ContactNumbers

    before = _plain_snapshot(obj)
    for patch in patches:
        if patch.get("relation"):
            continue
        setattr(obj, patch["field"], from_canonical(_field(patch), patch["new"]))
    if isinstance(obj, ContactNumbers):
        rows = list(obj.working_hours.all())
        for patch in patches:
            if patch.get("relation") == "working_hours":
                for row in rows:
                    if row.pk == patch["object_pk"]:
                        setattr(row, patch["field"], from_canonical(_field(patch), patch["new"]))
        try:
            for row in rows:
                row.full_clean(exclude=["settings", "id"])
            obj.working_hours = rows
            obj.clean()
            for patch in patches:
                if not patch.get("relation"):
                    obj.clean_fields(exclude=[f.name for f in obj._meta.fields
                                              if f.name != patch["field"]])
        except ValidationError as problem:
            raise ContentError(f"The result would not be valid: {_validation_text(problem)}") \
                from None
        obj.save()
    else:
        try:
            for patch in patches:
                obj.clean_fields(exclude=[f.name for f in obj._meta.fields
                                          if f.name != patch["field"]])
        except ValidationError as problem:
            raise ContentError(f"The result would not be valid: {_validation_text(problem)}") \
                from None
        obj.save(update_fields=sorted({p["field"] for p in patches}))

    fresh = type(obj).objects.get(pk=obj.pk)
    after = _plain_snapshot(fresh)
    touched = _touched(patches)
    if _strip(before, touched) != _strip(after, touched):
        raise ContentConflict(f"Updating {boundary_label(obj)} would have changed content that "
                              "was not selected. Nothing was changed.")
    records = []
    for patch in patches:
        found, value = current_value(fresh, patch)
        if not found or value != patch["new"]:
            raise ContentConflict(f"{patch['resource_id']} {patch['field']} did not take the "
                                  "approved value. Nothing was changed.")
        records.append({**patch, "live_revision_before": None, "live_revision_after": None,
                        "draft_revision_before": None, "draft_revision_after": None})
    return records


def _plain_snapshot(obj):
    from core.models import ContactNumbers
    snap = {("", None, f.attname): str(getattr(obj, f.attname)) for f in obj._meta.concrete_fields
            if f.attname not in VOLATILE}
    if isinstance(obj, ContactNumbers):
        for row in obj.working_hours.all():
            for f in row._meta.concrete_fields:
                snap[("working_hours", row.pk, f.attname)] = str(getattr(row, f.attname))
    return snap


def _strip(snapshot, touched):
    return {k: v for k, v in snapshot.items() if k not in touched}


def boundary_prefix(obj) -> str:
    from .resources import boundary_key
    return boundary_key(obj).split(":")[0]


def boundary_label(obj) -> str:
    from catalog.models import ProductCategory
    from core.models import ContactNumbers
    if isinstance(obj, ProductCategory):
        return f"the {obj.name_en} category"
    if isinstance(obj, ContactNumbers):
        return "the working hours"
    return str(obj)


def _validation_text(problem: ValidationError) -> str:
    if hasattr(problem, "message_dict"):
        return "; ".join(f"{k}: {' '.join(map(str, v))}" for k, v in problem.message_dict.items())
    return " ".join(map(str, problem.messages))


def native_ok(user, key) -> bool:
    obj = load_boundary(key)
    return obj is not None and native_publish_allowed(user, obj)


__all__ = ["apply", "check_patches", "group_by_boundary", "load_boundary", "PatchProblem",
           "RESOURCES"]
