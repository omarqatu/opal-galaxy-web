"""Catalogue expansion: NEW relationships between an existing brand and an existing category.

A *relationship* is one cell of the product x brand matrix: a :class:`catalog.models.Supply` row.
This module discovers which cells exist and proposes new ones. It never creates a Supply row:
publication does that, through the parent category's Wagtail revision, in
:mod:`sitecontent.engine`, exactly like every other catalogue change.

The business distinction this module is built around, and which every answer spells out:

* ``existing`` -- the website lists the brand in the category today;
* ``not_associated`` -- the website does not. That is a fact about the website only. It is NOT
  evidence that the manufacturer makes such a product, and certainly not that Opal Galaxy
  supplies it (``commercial_availability: not_verified``);
* a manufacturer-documented product -- what a source records, as asserted by whoever recorded it;
* ``proposed`` -- somebody prepared a creation proposal; nothing is public;
* published -- a person confirmed the prepared summary (Policy 2) and the row now exists.

Identities, kept apart on purpose:

* an existing relationship's resource id, ``supply:<category-slug>/<brand-slug>``;
* a proposal's identity, the ``change_id`` (a UUID) of its :class:`ContentChange`, plus its
  ``target_key`` ``productcategory:<pk>/brand:<pk>`` -- primary keys, so a renamed slug never
  redirects a proposal to another cell. A proposal never holds or invents a Supply id;
* the permanent Supply primary key, known only once publication has created the row, and then
  recorded on the operation item.
"""
from __future__ import annotations

import contextvars
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection, transaction

from . import formatting, registry
from .models import ContentBatch, ContentChange, TechnicalSource
from .permissions import (ContentError, ContentNotFound, expansion_enabled, expansion_refusal,
                          may_expand, may_see_others, require_expand, require_view)

#: The Supply fields a creation sets. The relationship itself (category, brand) is the target.
FIELDS = ("models_text", "specs", "pending", "nominal_tons_min", "nominal_tons_max", "source",
          "source_type")
#: Technical claims of a creation that need their own evidence (see creation_claims).
CLAIM_FIELDS = ("models_text", "specs", "nominal_tons_min", "nominal_tons_max")
MAX_ENTRIES_PER_CALL = 50
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 50
COMMERCIAL_NOTE = (
    "A missing relationship only means the website does not list this brand in this category. "
    "It is not evidence that the manufacturer offers such a product in the UAE, nor that Opal "
    "Galaxy supplies it. Adding it is a commercial catalogue decision that the person confirming "
    "the publication makes.")
#: (category, brand) objects of creation targets, memoised for one preparation (set by
#: operations._resolution_cache); also holds each change's linked sources.
TARGETS = contextvars.ContextVar("expansion_targets", default=None)
ENTRY_KEYS = {"category", "brand", "model_groups", "models_text", "specification_rows", "specs",
              "pending", "nominal_tons_min", "nominal_tons_max", "source", "source_type",
              "source_ids", "rationale", "commercial_note"}


# ---------------------------------------------------------------- identity
def target_key(category_pk: int, brand_pk: int) -> str:
    return f"productcategory:{int(category_pk)}/brand:{int(brand_pk)}"


def parse_target_key(key: str) -> tuple[int, int] | None:
    try:
        cat, brand = key.split("/")
        return int(cat.split(":")[1]), int(brand.split(":")[1])
    except (ValueError, IndexError, AttributeError):
        return None


def is_creation(change_or_patch) -> bool:
    """A proposed new catalogue relationship (a ContentChange or a patch dict)."""
    get = (change_or_patch.get if isinstance(change_or_patch, dict)
           else lambda k: getattr(change_or_patch, k, None))
    return get("kind") == ContentChange.CREATE and get("resource_type") == "supply"


def target_of(change_or_patch) -> tuple[int, int] | None:
    """(category pk, brand pk) of a creation, from its stored identity (never from slugs)."""
    if isinstance(change_or_patch, dict):
        boundary, new = change_or_patch.get("boundary", ""), change_or_patch.get("new") or {}
    else:
        boundary, new = change_or_patch.boundary, change_or_patch.proposed_value or {}
    try:
        return int(boundary.split(":")[1]), int(new["brand"])
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        return None


def warm_targets(items):
    """Load the category and brand of every creation target in two queries."""
    from catalog.models import Brand, ProductCategory
    cache = TARGETS.get()
    targets = [t for t in (target_of(i) for i in items) if t]
    if cache is None or not targets:
        return
    cats = ProductCategory.objects.in_bulk({c for c, _ in targets})
    brands = Brand.objects.in_bulk({b for _, b in targets})
    for c, b in targets:
        cache[("target", c, b)] = (cats.get(c), brands.get(b))


def target_objects(change_or_patch):
    """(category, brand) of a creation, either possibly None if it was deleted since."""
    from catalog.models import Brand, ProductCategory
    target = target_of(change_or_patch)
    if target is None:
        return None, None
    cache = TARGETS.get()
    key = ("target",) + target
    if cache is not None and key in cache:
        return cache[key]
    found = (ProductCategory.objects.filter(pk=target[0]).first(),
             Brand.objects.filter(pk=target[1]).first())
    if cache is not None:
        cache[key] = found
    return found


def proposed_resource_id(category, brand) -> str:
    return f"supply:{category.slug}/{brand.slug}"


def public_locations_for(category, brand) -> list[str]:
    """Where a published relationship appears, from the actual public views (core.models
    HomePage.product / HomePage.brand, the category menus and the contact form's brand filter)."""
    return [f"/products/{category.slug}/", f"/ar/products/{category.slug}/",
            f"/brands/{brand.slug}/", f"/ar/brands/{brand.slug}/",
            "the brand filter of the contact form's product menu (all pages)"]


def _resolve_target(category_slug, brand_slug, *, categories=None, brands=None):
    """(category, brand) for two slugs: an existing LIVE category and an existing brand.

    Unpublished categories are reported as not found, exactly as every other Content MCP read
    does: their existence is administrative information."""
    from catalog.models import Brand, ProductCategory
    if not isinstance(category_slug, str) or not category_slug.strip():
        raise ContentError("category (an existing category slug) is required.")
    if not isinstance(brand_slug, str) or not brand_slug.strip():
        raise ContentError("brand (an existing brand slug) is required.")
    category_slug, brand_slug = category_slug.strip(), brand_slug.strip()
    category = (categories.get(category_slug) if categories is not None else
                ProductCategory.objects.filter(slug=category_slug, live=True).first())
    if category is None or not category.live:
        raise ContentNotFound(f"No published product category {category_slug!r}. New product "
                              "categories cannot be created through Content MCP.")
    brand = (brands.get(brand_slug) if brands is not None else
             Brand.objects.filter(slug=brand_slug).first())
    if brand is None:
        raise ContentNotFound(f"No brand {brand_slug!r}. New brands cannot be created through "
                              "Content MCP.")
    return category, brand


def target_for_resource_id(resource_id: str):
    """(category, brand) when ``resource_id`` names a cell that does NOT exist yet between an
    existing live category and an existing brand; None otherwise (not a supply id, unknown
    category or brand, or the row exists)."""
    from catalog.models import Supply
    if not isinstance(resource_id, str) or not resource_id.strip().startswith("supply:"):
        return None
    rest = resource_id.strip()[len("supply:"):]
    if "/" not in rest:
        return None
    cat_slug, _, brand_slug = rest.partition("/")
    try:
        category, brand = _resolve_target(cat_slug, brand_slug)
    except ContentError:
        return None
    if Supply.objects.filter(category=category, brand=brand).exists():
        return None
    return category, brand


# ---------------------------------------------------------------- matrix discovery
RELATIONSHIPS = ("all", "existing", "missing", "proposed")


def _visible_proposals(user, keys):
    """Active creation proposals for these cells that this account may see: its own, or
    everyone's for a publisher (who reviews everyone's work). Never other editors' drafts."""
    if not keys:
        return {}
    qs = ContentChange.objects.filter(kind=ContentChange.CREATE, resource_type="supply",
                                      status=ContentChange.PROPOSED, target_key__in=list(keys)
                                      ).select_related("batch").order_by("created", "pk")
    if not may_see_others(user):
        qs = qs.filter(created_by=user)
    out = {}
    for change in qs:
        out.setdefault(change.target_key, []).append({
            "change_id": str(change.uuid), "batch": change.batch.reference,
            "batch_id": str(change.batch.uuid), "status": "proposed",
            "pending_specifications": bool((change.proposed_value or {}).get("pending"))})
    return out


def catalogue_matrix(user, *, brand="", category="", relationship="all", page=1,
                     page_size=None, scope_granted=None) -> dict:
    """A page of the brand x live-category matrix, filtered, paginated in the database.

    The Cartesian product is never built in Python: one SQL query pages through it (categories
    CROSS JOIN brands LEFT JOIN supplies), one counts it, and the page's categories, brands,
    existing rows and visible proposals are fetched in one query each, however large the page."""
    from catalog.models import Brand, ProductCategory, Supply
    from django.db.models import Count

    from .resources import boundary_state
    require_view(user)
    if relationship not in RELATIONSHIPS:
        raise ContentError(f"relationship must be one of: {', '.join(RELATIONSHIPS)}.")
    try:
        page = max(1, int(page or 1))
        size = max(1, min(MAX_PAGE_SIZE, int(page_size or DEFAULT_PAGE_SIZE)))
    except (TypeError, ValueError):
        raise ContentError("page and page_size must be whole numbers.") from None
    offset = (page - 1) * size

    head_brand = head_category = None
    if brand:
        head_brand = Brand.objects.filter(slug=str(brand).strip()).first()
        if head_brand is None:
            raise ContentNotFound(f"No brand {brand!r}.")
    if category:
        head_category = ProductCategory.objects.filter(slug=str(category).strip(),
                                                       live=True).first()
        if head_category is None:
            raise ContentNotFound(f"No published product category {category!r}.")

    cat_t, brand_t = ProductCategory._meta.db_table, Brand._meta.db_table
    sup_t, chg_t = Supply._meta.db_table, ContentChange._meta.db_table
    where, params = ["c.live"], []
    if head_category is not None:
        where.append("c.id = %s")
        params.append(head_category.pk)
    if head_brand is not None:
        where.append("b.id = %s")
        params.append(head_brand.pk)
    base_where = " AND ".join(where)
    proposal_exists = (f"EXISTS (SELECT 1 FROM {chg_t} cc WHERE cc.kind = 'create' AND "
                       "cc.resource_type = 'supply' AND cc.status = 'proposed' AND "
                       "cc.target_key = ('productcategory:' || c.id || '/brand:' || b.id)"
                       + ("" if may_see_others(user) else " AND cc.created_by_id = %s") + ")")
    proposal_params = [] if may_see_others(user) else [user.pk]
    filters, filter_params = [], []
    if relationship == "existing":
        filters.append("s.id IS NOT NULL")
    elif relationship == "missing":
        filters.append("s.id IS NULL")
    elif relationship == "proposed":
        filters.append("s.id IS NULL")
        filters.append(proposal_exists)
        filter_params += proposal_params
    full_where = " AND ".join([base_where] + filters)
    joins = (f"FROM {cat_t} c CROSS JOIN {brand_t} b LEFT JOIN {sup_t} s "
             "ON s.category_id = c.id AND s.brand_id = b.id")
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT COUNT(*) FILTER (WHERE s.id IS NOT NULL), COUNT(*) FILTER (WHERE s.id IS "
            f"NULL), COUNT(*) FILTER (WHERE s.id IS NULL AND {proposal_exists}) "
            f"{joins} WHERE {base_where}", proposal_params + params)
        existing_count, missing_count, proposed_count = cursor.fetchone()
        cursor.execute(f"SELECT COUNT(*) {joins} WHERE {full_where}", params + filter_params)
        total = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT c.id, b.id, s.id {joins} WHERE {full_where} "
            "ORDER BY c.sort_order, c.name_en, c.id, b.sort_order, b.name, b.id "
            "LIMIT %s OFFSET %s", params + filter_params + [size, offset])
        cells = cursor.fetchall()

    cat_ids = {c for c, _, _ in cells}
    brand_ids = {b for _, b, _ in cells}
    cats = {c.pk: c for c in ProductCategory.objects.filter(pk__in=cat_ids)}
    brands = {b.pk: b for b in Brand.objects.filter(pk__in=brand_ids)}
    supplies = {s.pk: s for s in Supply.objects.filter(
        pk__in=[s for _, _, s in cells if s]).annotate(n_sources=Count("technical_sources"))}
    proposals = _visible_proposals(user, {target_key(c, b) for c, b, s in cells if not s})
    can_propose = may_expand(user, scope_granted)
    rows = []
    for cat_id, brand_id, supply_id in cells:
        cat, br = cats[cat_id], brands[brand_id]
        entry = {"category": cat.slug, "category_name_en": cat.name_en,
                 "category_name_ar": cat.name_ar, "brand": br.slug, "brand_name": br.name,
                 "publication_boundary": f"productcategory:{cat.pk}"}
        if supply_id:
            supply = supplies[supply_id]
            entry.update({
                "relationship": "existing", "resource_id": f"supply:{cat.slug}/{br.slug}",
                "publicly_visible": True, "commercial_availability": "listed_on_website",
                "pending_specifications": supply.pending,
                "structured_source_count": supply.n_sources,
                "public_locations": public_locations_for(cat, br),
                "can_propose": False,
                "how_to_update": "opal_content_propose_changes with this resource_id"})
        else:
            visible = proposals.get(target_key(cat_id, brand_id), [])
            entry.update({
                "relationship": "not_associated", "resource_id": None,
                "proposed_resource_id": f"supply:{cat.slug}/{br.slug}",
                "publicly_visible": False, "commercial_availability": "not_verified",
                "requires_commercial_confirmation": True,
                "proposals": visible, "proposal_status": "proposed" if visible else None,
                "can_propose": can_propose})
        rows.append(entry)
    out = {
        "filters": {"brand": head_brand.slug if head_brand else None,
                    "category": head_category.slug if head_category else None,
                    "relationship": relationship},
        "existing_count": existing_count, "missing_count": missing_count,
        "proposed_count": proposed_count,
        "total": total, "page": page, "page_size": size, "has_more": offset + size < total,
        "cells": rows,
        "terminology": {
            "existing": "The website lists this brand in this category now.",
            "not_associated": "The website does not list it. A fact about the website only.",
            "proposed": "An unpublished creation proposal you may see exists; nothing is public.",
            "commercial_availability": "not_verified for every missing cell: the server never "
                                       "infers that a product exists or that Opal supplies it.",
        },
        "commercial_note": COMMERCIAL_NOTE,
        "scope": "Published categories and all brands only (what the website shows). "
                 "Unpublished categories and other editors' unpublished proposals are not "
                 "listed.",
        "expansion": {"enabled": expansion_enabled(), "you_may_propose": can_propose,
            "restriction": None if can_propose else expansion_refusal(user, scope_granted)},
    }
    if head_brand is not None:
        out["brand"] = {"resource_id": f"brand:{head_brand.slug}", "name": head_brand.name}
    if head_category is not None:
        out["category"] = {"resource_id": f"category:{head_category.slug}",
                           "name_en": head_category.name_en, "name_ar": head_category.name_ar,
                           "capacity_range": head_category.capacity_range,
                           "publication": boundary_state(head_category)}
    return out


# ---------------------------------------------------------------- validation of a creation
def _canonical_creation(entry):
    """Validate one entry's fields; returns (canonical values, intended groups, analysis).

    Reuses the proposal validators (types, lengths, choices, HTML, forbidden terms) and the
    catalogue formatting contract; there is no second parser."""
    from .proposals import _parse_value, compile_structured
    values = {k: entry[k] for k in FIELDS if k in entry}
    values, intended, errors = compile_structured("supply", values, entry.get("model_groups"),
                                                  entry.get("specification_rows"))
    if errors:
        raise ContentError("; ".join(e["message"] for e in errors))
    if not isinstance(values.get("models_text"), str) or not values["models_text"].strip():
        # Checked before the generic validator so the message names the structured option too.
        raise ContentError("models_text (or model_groups) is required for a new catalogue "
                           "entry: the series/models exactly as the manufacturer writes them.")
    defaults = {"specs": "", "pending": False, "nominal_tons_min": None,
                "nominal_tons_max": None, "source": "", "source_type": "unknown"}
    canonical = {}
    for name in FIELDS:
        value = values[name] if name in values else defaults[name]
        canonical[name] = _parse_value("supply", name, value)
    if not canonical["models_text"].strip():
        raise ContentError("models_text cannot be blank.")
    check = dict(canonical)
    if intended is not None:
        check["_model_groups"] = intended
    analysis = formatting.validate_supply_values(check)
    if formatting.has_errors(analysis):
        problems = [i["message"] for part in analysis.values() for i in part["issues"]
                    if i["severity"] == "error"]
        raise ContentError("Formatting errors: " + " ".join(problems))
    return canonical, intended, analysis


def _probe(category, brand, canonical):
    """An unsaved Supply carrying the candidate values (never saved, never public)."""
    from catalog.models import Supply
    row = Supply(category=category, brand=brand)
    for name, value in canonical.items():
        setattr(row, name, registry.from_canonical(registry.model_field("supply", name), value))
    try:
        row.full_clean(exclude=["category", "brand", "sort_order", "id"],
                       validate_constraints=False)
    except ValidationError as problem:
        raise ContentError("The new catalogue entry would be invalid: " + "; ".join(
            f"{k}: {' '.join(map(str, v))}" for k, v in problem.message_dict.items())) from None
    return row


def creation_claims(values: dict) -> list[str]:
    """Which fields of a proposed creation are technical claims needing their own evidence.

    * models_text always (it is required, and model names are claims even when specifications
      are pending);
    * specs when they would be shown (pending=false) and say something material; hidden specs
      (pending=true) show 'confirmed on the quote' instead and need none yet;
    * each nominal tonnage bound that is set.
    pending=true never waives the models_text evidence."""
    claims = []
    if formatting.material_tokens(values.get("models_text") or ""):
        claims.append("models_text")
    if not values.get("pending") and formatting.material_tokens(values.get("specs") or ""):
        claims.append("specs")
    for name in ("nominal_tons_min", "nominal_tons_max"):
        if values.get(name) is not None:
            claims.append(name)
    return claims


def relevant_creation_sources(change_or_patch, sources, field=None):
    """Sources that may speak for a proposed creation: recorded for exactly this category and
    brand (by identity) while the relationship did not exist, and for this field or the whole
    entry. A source of another cell, or of an existing row, never counts."""
    target = target_of(change_or_patch)
    if target is None:
        return []
    cat, brand = target
    return [s for s in sources
            if s.supply_id is None and s.category_id == cat and s.brand_id == brand
            and (field is None or s.applies_to_field in ("", field))]


def creation_evidence(change_or_patch, sources) -> tuple[str | None, str | None, dict]:
    """(problem, basis, per-field basis) for a proposed creation.

    ``problem`` is why it may not be published, or None. Every claim needs a relevant source
    marked verified or partially verified; a relevant conflicting source blocks. ``basis`` is
    'verified' when every claim rests on a verified source, 'partially_verified' when any rests
    only on a partial one (the summary then says so). The server checks records, never
    documents."""
    values = (change_or_patch.get("new") if isinstance(change_or_patch, dict)
              else change_or_patch.proposed_value) or {}
    per_field, missing, conflicting = {}, [], []
    for field in creation_claims(values):
        relevant = relevant_creation_sources(change_or_patch, sources, field)
        statuses = {s.status for s in relevant}
        if TechnicalSource.CONFLICTING in statuses:
            conflicting.append(field)
        if TechnicalSource.VERIFIED in statuses:
            per_field[field] = TechnicalSource.VERIFIED
        elif TechnicalSource.PARTIAL in statuses:
            per_field[field] = TechnicalSource.PARTIAL
        else:
            per_field[field] = None
            missing.append(field)
    if conflicting:
        return (f"A linked source for {', '.join(conflicting)} of this new catalogue entry is "
                "marked conflicting. Resolve it (record a newer source that supersedes it) before "
                "publishing.", None, per_field)
    if missing:
        unrelated = [s.reference for s in sources
                     if s not in relevant_creation_sources(change_or_patch, sources)]
        hint = (f" Linked source(s) {', '.join(unrelated)} belong to another catalogue entry and "
                "do not count." if unrelated else "")
        return (f"This new catalogue entry has no linked verified or partially verified source "
                f"for: {', '.join(missing)}. Record the source for this category and brand with "
                "opal_content_record_source (resource_id supply:<category>/<brand>) and link it "
                "to the proposal." + hint, None, per_field)
    basis = (TechnicalSource.PARTIAL if TechnicalSource.PARTIAL in per_field.values()
             else TechnicalSource.VERIFIED if per_field else None)
    return None, basis, per_field


def _creation_sources(source_ids, category, brand, user):
    if not source_ids:
        return []
    if not isinstance(source_ids, list) or not all(isinstance(s, str) for s in source_ids):
        raise ContentError("source_ids must be a list of source references.")
    from .evidence_access import usable_sources
    # Only sources this person may cite (their own research, or anyone's for a publisher);
    # another editor's private research is "unknown", exactly like a reference that does not
    # exist.
    found, missing = usable_sources(user, source_ids)
    if missing:
        raise ContentError(f"Unknown source reference(s): {', '.join(sorted(missing))}.")
    wrong = [s.reference for s in found
             if not (s.supply_id is None and s.category_id == category.pk
                     and s.brand_id == brand.pk)]
    if wrong:
        raise ContentError(f"Source(s) {', '.join(sorted(wrong))} were not recorded for "
                           f"{brand.name} in {category.name_en}; evidence for one catalogue "
                           "combination never counts for another. Record a source for this "
                           f"combination (resource_id {proposed_resource_id(category, brand)}).")
    return found


def expected_rendering(category, brand, canonical):
    """The public technical panel, rendered in English and Arabic by the production template
    on an unsaved row. Nothing is written."""
    from .audit import verify_supply_rendering
    return verify_supply_rendering(_probe(category, brand, canonical))


def creation_preview(category, brand, canonical, intended=None) -> dict:
    groups = formatting.analyse_models_text(canonical["models_text"], intended)
    rows = formatting.analyse_specs(canonical["specs"], pending=canonical["pending"])
    return {"rendered_groups": groups["rendered_groups"],
            "rendered_specification_rows": rows["rendered_rows"],
            "specifications_shown": not canonical["pending"],
            "expected_public_rendering": expected_rendering(category, brand, canonical)}


def creation_warnings(category, brand, canonical) -> list[str]:
    from .proposals import _language_warnings
    warnings = _language_warnings({k: v for k, v in canonical.items() if isinstance(v, str)})
    warnings.append(COMMERCIAL_NOTE)
    if canonical["pending"]:
        warnings.append("pending=true: the specifications are hidden and the page shows "
                        "'confirmed on the quote'. The series/models are still public claims "
                        "and still need evidence.")
    if category.capacity_range:
        warnings.append(f"The {category.name_en} category's capacity range "
                        f"({category.capacity_range!r}) is NOT changed by adding a brand. Check "
                        "that it still describes the category; propose a change to "
                        f"category:{category.slug} if not.")
    if canonical["source_type"] == "unknown" and not canonical["source"]:
        warnings.append("No short source text is set; the structured sources are the evidence.")
    return warnings


# ---------------------------------------------------------------- proposing creations
def add_supply(user, *, batch_id, entries, validate_only=False, oauth_client=None,
               scope_granted=None) -> dict:
    """Propose (or, with validate_only, only check) new catalogue relationships in a batch.

    Per-entry results; one invalid entry never affects another. Nothing here creates a Supply
    row, touches a category, a brand or the website."""
    from catalog.models import Brand, ProductCategory, Supply

    from .proposals import get_batch
    require_expand(user, scope_granted)
    batch = None if validate_only and not batch_id else get_batch(user, batch_id, for_write=True)
    if not isinstance(entries, list) or not entries:
        raise ContentError("entries must be a non-empty list of {category, brand, model_groups, "
                           "...}.")
    if len(entries) > MAX_ENTRIES_PER_CALL:
        raise ContentError(f"At most {MAX_ENTRIES_PER_CALL} entries per call.")
    slugs_c = {e.get("category").strip() for e in entries
               if isinstance(e, dict) and isinstance(e.get("category"), str)}
    slugs_b = {e.get("brand").strip() for e in entries
               if isinstance(e, dict) and isinstance(e.get("brand"), str)}
    categories = {c.slug: c for c in ProductCategory.objects.filter(slug__in=slugs_c, live=True)}
    brands = {b.slug: b for b in Brand.objects.filter(slug__in=slugs_b)}
    existing = {(s.category_id, s.brand_id): s.pk for s in Supply.objects.filter(
        category__in=categories.values(), brand__in=brands.values()).only(
        "pk", "category_id", "brand_id")}
    results = []
    seen = set()
    for index, entry in enumerate(entries):
        cell = ((entry.get("category"), entry.get("brand")) if isinstance(entry, dict)
                else None)
        if cell is not None and cell in seen:
            # One call names each cell once: a later entry must never silently replace an
            # earlier entry of the same call (whose result would then be stale).
            results.append({"index": index, "category": cell[0], "brand": cell[1],
                            "status": "rejected",
                            "error": "This category and brand already appear earlier in this "
                                     "call; send one entry per relationship."})
            continue
        if cell is not None:
            seen.add(cell)
        try:
            results.append(_add_one(user, batch, entry, categories, brands, existing,
                                    validate_only, oauth_client))
        except ContentError as problem:
            results.append({"index": index,
                            "category": entry.get("category") if isinstance(entry, dict) else None,
                            "brand": entry.get("brand") if isinstance(entry, dict) else None,
                            "status": "rejected", "error": str(problem)})
        else:
            results[-1]["index"] = index
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"batch": batch.reference if batch else None,
            "batch_id": str(batch.uuid) if batch else None,
            "validate_only": bool(validate_only), "counts": counts, "results": results,
            "note": ("Validation only: nothing was stored." if validate_only else
                     "Creation proposals are drafts of intent only: no catalogue entry exists "
                     "yet, nothing on the website or in the Wagtail admin has changed, and no "
                     "Supply id has been allocated. The proposal's change_id is its identity "
                     "until publication creates the entry."),
            "commercial_note": COMMERCIAL_NOTE}


def _add_one(user, batch, entry, categories, brands, existing, validate_only, oauth_client):
    from catalog.models import Supply
    if not isinstance(entry, dict):
        raise ContentError("Each entry must be an object.")
    unknown = set(entry) - ENTRY_KEYS
    if unknown:
        protected = unknown & {"slug", "sort_order", "image", "logo", "name", "category_id",
                               "brand_id", "id", "pk", "supply_id"}
        if protected:
            raise ContentError(f"{', '.join(sorted(protected))} cannot be set: identities, "
                               "ordering and images are not editable through Content MCP.")
        raise ContentError(f"Unexpected key(s): {', '.join(sorted(unknown))}.")
    category, brand = _resolve_target(entry.get("category"), entry.get("brand"),
                                      categories=categories, brands=brands)
    key = target_key(category.pk, brand.pk)
    rid = proposed_resource_id(category, brand)
    if (category.pk, brand.pk) in existing:
        return _already_exists(category, brand)
    canonical, intended, analysis = _canonical_creation(entry)
    _probe(category, brand, canonical)
    sources = _creation_sources(entry.get("source_ids"), category, brand, user)
    rationale = str(entry.get("rationale") or "").strip()[:1500]
    note = entry.get("commercial_note")
    if note is not None and not isinstance(note, str):
        raise ContentError("commercial_note must be text.")
    if note and note.strip():
        rationale = (rationale + "\n" if rationale else "") + \
            f"Commercial note: {note.strip()[:500]}"
    preview = creation_preview(category, brand, canonical, intended)
    warnings = creation_warnings(category, brand, canonical)
    claims = creation_claims(canonical)
    base = {"category": category.slug, "brand": brand.slug,
            "category_name_en": category.name_en, "category_name_ar": category.name_ar,
            "brand_name": brand.name, "proposed_resource_id": rid,
            "relationship": "not_associated", "values": canonical, "formatting": analysis,
            "preview": preview, "warnings": warnings, "claims_needing_evidence": claims,
            "public_locations_after_publication": public_locations_for(category, brand),
            "new_commercial_relationship": True}
    if validate_only:
        return {**base, "status": "valid", "saved": False}
    proposed_value = {"brand": brand.pk, **canonical}
    with transaction.atomic():
        # The batch lock every proposal writer, linker and execution of this batch takes.
        ContentBatch.objects.select_for_update().filter(pk=batch.pk).first()
        if Supply.objects.filter(category=category, brand=brand).exists():
            # Created in the meantime (the Wagtail admin, another publication).
            return _already_exists(category, brand)
        active = list(batch.changes.select_for_update().filter(
            kind=ContentChange.CREATE, status=ContentChange.PROPOSED, target_key=key))
        previous = active[0] if active else None
        from .evidence_access import visible_references
        if previous is not None and previous.proposed_value == proposed_value and \
                previous.rationale == rationale and (
                    not sources or {s.pk for s in sources} == set(
                        previous.sources.values_list("pk", flat=True))):
            # A retried call (same values, same evidence) is idempotent: same change_id.
            return {**base, "status": "unchanged", "change_id": str(previous.uuid),
                    "identity": _identity(previous, rid),
                    "source_references": visible_references(user, previous.sources.all())}
        replaced = []
        for old in active:
            # References of research this person may not read are never echoed (a publisher
            # may have linked someone else's research to their proposal).
            replaced.append({"change_id": str(old.uuid),
                             "source_references": visible_references(user, old.sources.all())})
            old.status = ContentChange.SUPERSEDED
            old.save(update_fields=["status", "updated"])
        change = ContentChange.objects.create(
            batch=batch, kind=ContentChange.CREATE, resource_type="supply", object_pk=None,
            resource_id=rid, boundary=f"productcategory:{category.pk}", target_key=key,
            field="__create__", baseline_value=None, proposed_value=proposed_value,
            baseline_live_revision_id=category.live_revision_id, rationale=rationale,
            created_by=user, created_by_username=user.get_username(),
            oauth_client_id=getattr(oauth_client, "client_id", "") or "")
        if sources:
            change.sources.set(sources)
    if replaced:
        carried = sorted({r for old in replaced for r in old["source_references"]})
        if carried and not sources:
            warnings.append("The replaced proposal's evidence links were NOT carried over "
                            f"to the new proposal: {', '.join(carried)}. Check that "
                            "they cover the new values and link them again (source_ids, or "
                            "opal_content_record_source / opal_content_review_batch).")
    return {**base, "status": "replaced" if replaced else "proposed",
            "change_id": str(change.uuid), "identity": _identity(change, rid),
            "replaced": replaced, "source_references": [s.reference for s in sources],
            "warnings": warnings}


def _identity(change, rid):
    return {"proposal_id": str(change.uuid), "target_key": change.target_key,
            "resource_id_after_publication": rid, "supply_id": None,
            "note": "No catalogue entry exists yet; the permanent Supply id is assigned by "
                    "publication and recorded on the publication operation."}


def _already_exists(category, brand):
    rid = proposed_resource_id(category, brand)
    return {"category": category.slug, "brand": brand.slug, "status": "already_exists",
            "relationship": "existing", "resource_id": rid,
            "explanation": f"{brand.name} is already listed in {category.name_en}. Nothing was "
                           "proposed. To change its models, specifications or sources, use "
                           f"opal_content_propose_changes with resource_id {rid}."}


# ---------------------------------------------------------------- describing creations
def creation_label(patch) -> str:
    if target_of(patch) is None:
        return patch.get("resource_id", "")
    cat, brand = target_objects(patch)
    return (f"New catalogue relationship: {brand.name if brand else '?'} — "
            f"{cat.name_en if cat else '?'}")


def creation_details(patch, sources) -> dict:
    """What the person confirming a publication must see for each new relationship."""
    cat, brand = target_objects(patch)
    values = {k: v for k, v in (patch["new"] or {}).items() if k in FIELDS}
    problem, basis, per_field = creation_evidence(patch, sources)
    out = {"new_commercial_relationship": True,
           "brand": brand.slug if brand else None, "brand_name": brand.name if brand else None,
           "category": cat.slug if cat else None,
           "category_name_en": cat.name_en if cat else None,
           "category_name_ar": cat.name_ar if cat else None,
           "proposed_resource_id": patch["resource_id"],
           "models_text": values.get("models_text"), "specs": values.get("specs"),
           "pending": values.get("pending"),
           "nominal_tons_min": values.get("nominal_tons_min"),
           "nominal_tons_max": values.get("nominal_tons_max"),
           "short_source": values.get("source"), "source_type": values.get("source_type"),
           "sources": [{"source_id": s.reference, "status": s.status,
                        "applies_to_field": s.applies_to_field or "whole entry",
                        "title": s.title, "verification_basis": s.verification_basis}
                       for s in sources],
           "evidence_status": basis or ("missing" if problem else "not_required"),
           "evidence_by_claim": per_field,
           "commercial_availability": "requires_commercial_confirmation",
           "commercial_note": COMMERCIAL_NOTE}
    if cat is not None and brand is not None:
        out["public_locations"] = public_locations_for(cat, brand)
        try:
            out["preview"] = creation_preview(cat, brand, values)
        except ContentError as problem_:
            out["preview_error"] = str(problem_)
        out["category_capacity_range"] = cat.capacity_range
    return out


def link_sources_to_created(records) -> dict:
    """Point the APPROVED evidence at its permanent entry, inside the execution's transaction.

    Only sources explicitly linked to a published proposal move: for a creation, the pending
    sources of its category and brand linked to that proposal go to the created Supply; for an
    ordinary update of an entry, pending research of the entry's category and brand that was
    deliberately linked to the update (by its recorder, or by a publisher, who may cite anyone's
    research) goes to that entry and joins its evidence register. Research nobody linked --
    another editor's, or the same editor's unselected notes -- stays pending and private, never
    becomes evidence of someone else's publication, and is still found (by its recorder and
    publishers) under the entry's resource id. The rows were locked by the execution
    (_lock_evidence); a rollback undoes this with everything else. Linked sources lose their
    pending identity, so they never turn back into research if the entry is deleted later.

    Returns {created supply pk: [source references]} for the creations."""
    from catalog.models import Supply
    targets = {}  # change uuid hex -> (supply pk, (category pk, brand pk) or None, creation?)
    for record in records:
        if not record.get("change_id") or not record.get("object_pk"):
            continue
        if is_creation(record):
            targets[record["change_id"].replace("-", "")] = (
                record["object_pk"], target_of(record), True)
        elif record["resource_type"] == "supply":
            targets[record["change_id"].replace("-", "")] = (record["object_pk"], None, False)
    if not targets:
        return {}
    cells = dict((pk, (cat, brand)) for pk, cat, brand in Supply.objects.filter(
        pk__in={pk for pk, cell, creation in targets.values() if not creation}).values_list(
        "pk", "category_id", "brand_id"))
    through = ContentChange.sources.through
    links = through.objects.filter(contentchange__uuid__in=list(targets)).values_list(
        "contentchange__uuid", "technicalsource_id", "technicalsource__supply_id",
        "technicalsource__category_id", "technicalsource__brand_id",
        "technicalsource__reference").order_by("technicalsource_id")
    move, linked = {}, {}
    for change_uuid, src_pk, supply_id, cat, brand, ref in links:
        pk, cell, creation = targets[change_uuid.hex]
        cell = cell if creation else cells.get(pk)
        if creation:
            linked.setdefault(pk, []).append(ref)
        if supply_id == pk:
            continue
        if supply_id is None and cell is not None and (cat, brand) == tuple(cell):
            move.setdefault(pk, []).append(src_pk)
        elif creation:
            from .permissions import ContentConflict
            raise ContentConflict("Evidence linked to a new catalogue entry belongs to another "
                                  "entry. Nothing was published.")
    for pk, ids in move.items():
        TechnicalSource.objects.filter(pk__in=ids, supply__isnull=True).update(
            supply_id=pk, category=None, brand=None)
    return linked


def as_decimal(value):
    return None if value is None else Decimal(str(value))
