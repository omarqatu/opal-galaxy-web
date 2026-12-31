"""Deterministic content audits and post-publication verification. Read-only, always.

Nothing in this module writes to the database. An audit can *suggest* a correction; preparing it
is a separate, separately authorised write (``opal_content_propose_changes``).

What an audit can and cannot say. It checks what is stored in the CMS against rules that can be
evaluated without outside knowledge: missing values, missing translations, the formatting
contract, evidence records, tonnage ranges, the summary-review reminder. It **cannot** tell
whether a model number or a capacity is correct for a manufacturer's Gulf range; that needs
research by a person or an AI client against the manufacturer's documents, and every audit says
so. There are no confidence scores. The one percentage reported is defined exactly in
``completeness`` below.
"""
from __future__ import annotations

from collections import defaultdict

from django.template.loader import render_to_string
from django.utils import timezone, translation
from html import unescape

from django.utils.html import strip_tags

from . import formatting, registry
from .models import ContentOperation, ContentOperationItem, TechnicalSource
from .permissions import ContentError, ContentNotFound, may_see_others, require_view, visible_to
from .registry import to_canonical
from .resources import (boundary_state, faq_locations, resolve, resolve_object,
                        supplies_for_audit)

MAX_FINDINGS = 500
LIMITATION = ("Deterministic CMS checks only. Technical accuracy against manufacturer "
              "documentation was NOT assessed; that requires independent research by a person or "
              "an AI client, recorded as sources.")


def _finding(severity, resource_id, field, code, category, explanation, action, *,
             auto_safe=False, review=True):
    return {"severity": severity, "resource_id": resource_id, "field": field, "code": code,
            "category": category, "explanation": explanation, "suggested_action": action,
            "automatic_correction_safe": auto_safe, "human_review_required": review}


# ---------------------------------------------------------------- catalogue
def audit_supply(supply, sources=None) -> list[dict]:
    rid = f"supply:{supply.category.slug}/{supply.brand.slug}"
    out = []
    sources = list(supply.technical_sources.all()) if sources is None else sources
    if not (supply.models_text or "").strip():
        out.append(_finding("error", rid, "models_text", "models_missing", "missing",
                            "No series or models are recorded.",
                            "Research the manufacturer's current Gulf range and propose models."))
    else:
        for issue in formatting.analyse_models_text(supply.models_text)["issues"]:
            out.append(_finding(
                "error" if issue["severity"] == "error" else "warning", rid, "models_text",
                issue["code"], "invalid" if issue["severity"] == "error" else "invalid",
                issue["message"],
                "Propose a corrected models_text (structured model_groups recommended); never "
                "alter an official model identifier to satisfy formatting.",
                auto_safe=issue["code"] in ("double_space", "invalid_separator"),
                review=issue["code"] not in ("double_space",)))
    if not (supply.specs or "").strip():
        if not supply.pending:
            out.append(_finding("warning", rid, "specs", "specs_missing", "missing",
                                "No specifications: the site shows 'confirmed on the quote'.",
                                "Research verified specifications, or leave as is if "
                                "intentionally unconfirmed."))
    else:
        for issue in formatting.analyse_specs(supply.specs, pending=supply.pending)["issues"]:
            out.append(_finding("error" if issue["severity"] == "error" else "warning", rid,
                                "specs", issue["code"], "invalid", issue["message"],
                                "Propose corrected specification rows.",
                                auto_safe=issue["code"] in ("spec_whitespace", "empty_spec_row")))
    if supply.pending:
        out.append(_finding("info", rid, "pending", "awaiting_confirmation", "unverified",
                            "Marked 'confirmed on the quote': specifications are hidden.",
                            "Confirm the range with evidence, then propose pending=false."))
    for issue in formatting.check_tonnage(supply.nominal_tons_min, supply.nominal_tons_max):
        out.append(_finding("error", rid, "nominal_tons_min", issue["code"], "invalid",
                            issue["message"], "Correct the nominal tonnage from the catalogue."))
    if (supply.nominal_tons_min is None) != (supply.nominal_tons_max is None):
        out.append(_finding("info", rid, "nominal_tons_max", "tonnage_single_bound",
                            "not_automatically_assessable",
                            "Only one nominal tonnage bound is recorded.",
                            "Check whether the catalogue states a range."))
    if not supply.source.strip() and not sources:
        out.append(_finding("warning", rid, "source", "source_missing", "unverified",
                            "No source is recorded for this entry (neither the short source nor "
                            "a structured source).",
                            "Record the manufacturer document with opal_content_record_source."))
    statuses = {s.status for s in sources}
    if TechnicalSource.CONFLICTING in statuses:
        out.append(_finding("warning", rid, "", "conflicting_evidence", "conflicting",
                            "At least one recorded source is marked conflicting.",
                            "Resolve with a newer source that supersedes the conflicting one."))
    elif sources and not statuses & set(TechnicalSource.SUPPORTING):
        out.append(_finding("info", rid, "", "evidence_unconfirmed", "unverified",
                            "Recorded sources all require confirmation or are superseded.",
                            "Confirm against the manufacturer document."))
    if not supply.category.live:
        out.append(_finding("info", rid, "", "category_not_live", "not_applicable",
                            "The category is not live, so this entry is not public.",
                            "None needed through Content MCP.", review=False))
    return out


def _duplicates(supplies) -> list[dict]:
    out = []
    seen = defaultdict(list)
    for s in supplies:
        if (s.models_text or "").strip():
            seen[(s.category_id, s.models_text.strip())].append(s)
    for (_cat, _text), group in seen.items():
        if len(group) > 1:
            names = ", ".join(f"supply:{s.category.slug}/{s.brand.slug}" for s in group)
            for s in group:
                out.append(_finding("warning", f"supply:{s.category.slug}/{s.brand.slug}",
                                    "models_text", "duplicate_models_text", "invalid",
                                    f"Identical models text in the same category: {names}.",
                                    "Check that each brand row lists its own models."))
    return out


def _bilingual(resource_id, obj, fields) -> list[dict]:
    out = []
    pairs = sorted({f[:-3] for f in fields if f.endswith("_en") and f"{f[:-3]}_ar" in fields})
    for base in pairs:
        en, ar = getattr(obj, f"{base}_en") or "", getattr(obj, f"{base}_ar") or ""
        if registry.languages_independent(obj._meta.label, base):
            # Both empty is the normal state. One alone is worth a look, but nothing falls back
            # to the other language: the empty side shows its automatic title.
            if bool(en.strip()) != bool(ar.strip()):
                empty = "ar" if en.strip() else "en"
                out.append(_finding("info", resource_id, f"{base}_{empty}", "seo_title_one_language",
                                    "missing", "Only one language has its own SEO title; the other "
                                               "page keeps its automatic title.",
                                    "Propose the other language's title, or leave it empty."))
            continue
        if en.strip() and not ar.strip():
            out.append(_finding("warning", resource_id, f"{base}_ar", "translation_missing",
                                "missing", "The English text has no Arabic version; the Arabic "
                                           "page shows the English text.",
                                "Propose a formal Modern Standard Arabic translation."))
        if ar.strip() and not en.strip():
            out.append(_finding("warning", resource_id, f"{base}_en", "english_missing",
                                "missing", "Arabic text without the English default.",
                                "Propose the English text."))
    return out


def completeness(supplies) -> dict:
    total = len(supplies)
    with_specs = sum(1 for s in supplies if (s.specs or "").strip() and not s.pending)
    with_source = sum(1 for s in supplies if s.source.strip() or
                      list(s.technical_sources.all()))
    pct = (lambda n: round(100 * n / total, 1) if total else None)
    return {"catalogue_entries": total, "entries_showing_specifications": with_specs,
            "entries_with_any_source": with_source,
            "specifications_shown_percent": pct(with_specs),
            "any_source_percent": pct(with_source),
            "definition": ("specifications_shown_percent = entries with non-empty specs and "
                           "pending=false, divided by all entries in scope, × 100, one decimal. "
                           "any_source_percent = entries with a non-empty short source or at least "
                           "one structured source, divided by all entries in scope, × 100. Neither "
                           "says anything about accuracy.")}


SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def audit(user, *, scope="all", brand="", category="", resource_id="", operation_id="",
          days=7, min_severity="info") -> dict:
    require_view(user)
    if scope == "operation" or operation_id:
        return audit_publication(user, operation_id=operation_id)
    findings, supplies = [], []
    if scope == "resource":
        resolved = resolve(resource_id)
        findings += _audit_resolved(resolved)
        if resolved.resource_type == "supply":
            supplies = [resolved.obj]
    elif scope in ("all", "brand", "category", "recent"):
        supply_ids = None
        if scope == "recent":
            since = timezone.now() - timezone.timedelta(days=max(1, min(int(days or 7), 90)))
            items = ContentOperationItem.objects.filter(
                operation__state=ContentOperation.EXECUTED, operation__executed_at__gte=since)
            supply_ids = list(items.filter(resource_type="supply").values_list("object_pk",
                                                                                 flat=True))
            seen = set()
            for item in items.exclude(resource_type="supply").order_by("pk"):
                if (item.resource_type, item.object_pk) in seen:
                    continue
                seen.add((item.resource_type, item.object_pk))
                try:
                    findings += _audit_resolved(resolve_object(item.resource_type, item.object_pk))
                except ContentError:
                    pass
        if scope == "brand" and not brand:
            raise ContentError("scope=brand needs brand (a brand slug).")
        if scope == "category" and not category:
            raise ContentError("scope=category needs category (a category slug).")
        supplies = list(supplies_for_audit(brand=brand if scope == "brand" else "",
                                           category=category if scope == "category" else "",
                                           supply_ids=supply_ids))
        for s in supplies:
            findings += audit_supply(s, list(s.technical_sources.all()))
        findings += _duplicates(supplies)
        if scope == "all":
            findings += _audit_everything_else()
        elif scope == "category":
            findings += _audit_categories(category)
    else:
        raise ContentError("scope must be all, brand, category, resource, recent or operation.")
    findings += _forbidden_findings(scope, supplies, resource_id)
    by_severity = defaultdict(int)
    for f in findings:
        by_severity[f["severity"]] += 1
    if min_severity not in SEVERITY_ORDER:
        raise ContentError("min_severity must be error, warning or info.")
    findings = [f for f in findings
                if SEVERITY_ORDER[f["severity"]] <= SEVERITY_ORDER[min_severity]]
    # Most severe first, so truncation drops information, never errors.
    findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    truncated = len(findings) > MAX_FINDINGS
    return {"scope": scope, "findings": findings[:MAX_FINDINGS], "truncated": truncated,
            "complete": not truncated,
            "truncation_note": (f"This audit is not complete: only the first {MAX_FINDINGS} of "
                                f"{len(findings)} findings (most severe first) are returned. "
                                "Do not report it as a complete audit; narrow the scope or "
                                "raise min_severity." if truncated else None),
            "counts": dict(by_severity), "total_findings": len(findings),
            "completeness": completeness(supplies) if supplies else None,
            "read_only": True, "limitation": LIMITATION}


def _forbidden_findings(scope, supplies, resource_id) -> list[dict]:
    """Configured forbidden terms (e.g. the founder's name) anywhere in editable text."""
    from django.conf import settings

    from .proposals import forbidden_term
    from .resources import list_text_objects
    if not getattr(settings, "OPAL_CONTENT_FORBIDDEN_TERMS", None):
        return []
    out = []
    for rid, obj, fields in list_text_objects(scope, supplies, resource_id):
        for name in fields:
            if forbidden_term(getattr(obj, name, "")):
                out.append(_finding("error", rid, name, "forbidden_term", "invalid",
                                    "This field contains a term configured as never to appear "
                                    "on the website (OPAL_CONTENT_FORBIDDEN_TERMS).",
                                    "Propose the text without it."))
    return out


def _audit_resolved(resolved) -> list[dict]:
    if resolved.resource_type == "supply":
        return audit_supply(resolved.obj)
    if resolved.resource_type == "working_hours":
        return _audit_hours(resolved.obj)
    out = _bilingual(resolved.resource_id, resolved.obj, resolved.spec.fields)
    if resolved.resource_type == "page_home":
        out += _audit_seo(resolved.obj)
    return out


def _audit_categories(slug=""):
    from catalog.models import KnowItem, ProductCategory
    out = []
    cats = ProductCategory.objects.filter(live=True)
    if slug:
        cats = cats.filter(slug=slug)
    for c in cats:
        out += _bilingual(f"category:{c.slug}", c, registry.RESOURCES["category"].fields)
        if not c.capacity_range.strip():
            out.append(_finding("info", f"category:{c.slug}", "capacity_range",
                                "capacity_missing", "missing", "No capacity range on the card.",
                                "Propose a verified range, or leave empty."))
    for k in KnowItem.objects.filter(category__in=cats).select_related("category"):
        out += _bilingual(f"know_item:{k.pk}", k, registry.RESOURCES["know_item"].fields)
    return out


def _audit_seo(home):
    out = []
    for name in ("seo_title_en", "seo_title_ar", "meta_description_en", "meta_description_ar"):
        if not (getattr(home, name) or "").strip():
            out.append(_finding("warning", f"page:{home.pk}", name, "seo_empty", "missing",
                                f"{name} is empty (the template falls back to the page title or an "
                                "empty description).", "Propose the SEO text."))
    return out


def _audit_hours(contact):
    rid = "working_hours"
    out = _bilingual(rid, contact, registry.RESOURCES["working_hours"].fields)
    if contact.summary_needs_review:
        out.append(_finding("warning", rid, "hours_short_en", "summary_needs_review",
                            "not_automatically_assessable",
                            "The weekly schedule changed after the footer summary was last written "
                            "or confirmed. The summary is prose and is not compared with the "
                            "schedule automatically.",
                            "Read the schedule and the summary; propose a new summary if needed."))
    if contact.hours_known and not (contact.hours_short_en or "").strip():
        out.append(_finding("warning", rid, "hours_short_en", "summary_missing", "missing",
                            "A weekly schedule exists but the footer summary is empty.",
                            "Propose a one-line summary in both languages."))
    if (contact.working_hours_note_en or "").strip() or (contact.working_hours_note_ar or
                                                          "").strip():
        out.append(_finding("info", rid, "working_hours_note_en", "note_present",
                            "not_automatically_assessable",
                            "A notes/holiday text is published and never expires automatically.",
                            "Check whether it still applies; propose removal when it does not."))
    return out


def _audit_everything_else():
    from core.models import ContentPage, FaqItem, HomePage, ServiceItem, ServicePage
    from catalog.models import Brand
    out = _audit_categories()
    for b in Brand.objects.all():
        out += _bilingual(f"brand:{b.slug}", b, registry.RESOURCES["brand"].fields)
    home = HomePage.objects.live().public().first()
    if home is not None:
        out += _bilingual(f"page:{home.pk}", home, registry.RESOURCES["page_home"].fields)
        out += _audit_seo(home)
        for f in FaqItem.objects.filter(page=home):
            out += _bilingual(f"faq:{f.pk}", f, registry.RESOURCES["faq"].fields)
    for p in ServicePage.objects.live().public():
        out += _bilingual(f"page:{p.pk}", p, registry.RESOURCES["page_service"].fields)
    for i in ServiceItem.objects.filter(page__live=True).select_related("page"):
        out += _bilingual(f"service_item:{i.pk}", i, registry.RESOURCES["service_item"].fields)
    for p in [p for p in ContentPage.objects.live().public() if not registry.is_legal_page(p)]:
        out += _bilingual(f"page:{p.pk}", p, registry.RESOURCES["page_content"].fields)
    try:
        out += _audit_hours(resolve("working_hours").obj)
    except ContentNotFound:
        pass
    return out


# ---------------------------------------------------------------- rendering
def render_supply(supply, lang: str) -> str:
    """The technical panel HTML exactly as the public category page includes it."""
    from core.i18n import tr
    from core.models import SiteCopy
    # Not SiteCopy.load(): that creates the row when it is missing, and audits never write.
    copy = SiteCopy.objects.first() or SiteCopy()
    with translation.override(lang):
        return render_to_string("catalog/includes/tech_panel.html", {
            "row": supply, "anchor": f"brand-{supply.brand.slug}", "head": supply.brand.name,
            "head_url": supply.brand.get_url(lang),
            "pending_text": tr(copy, "cat_pending", lang), "link_label": "", "logo": None,
            "lang": lang})


def verify_supply_rendering(supply) -> dict:
    out = {}
    groups = formatting.analyse_models_text(supply.models_text or "")["rendered_groups"]
    rows = formatting.analyse_specs(supply.specs or "", pending=supply.pending)["rendered_rows"]
    for lang in ("en", "ar"):
        html = render_supply(supply, lang)
        text = " ".join(unescape(strip_tags(html)).split())
        missing_items = [i for g in groups for i in g["items"] if " ".join(i.split()) not in text]
        specs_shown = 'class="tech__specs"' in html
        out[lang] = {
            "models_block_ltr_english": 'class="tech__data" dir="ltr" lang="en"' in html,
            "specs_block_ltr_english": ('<ul class="tech__specs" dir="ltr" lang="en">' in html)
            if specs_shown else None,
            "specifications_shown": specs_shown,
            "pending_text_shown": 'class="tech__pending"' in html,
            "rendered_item_count": len([i for g in groups for i in g["items"]]),
            "items_missing_from_html": missing_items,
            "capacity_highlighted_rows": sum(1 for r in rows if r["capacity_highlighted"])
            if specs_shown else 0,
        }
    return out


# ---------------------------------------------------------------- post-publication
def audit_publication(user, *, operation_id="", render=True) -> dict:
    """Verify an executed operation against the application state, read-only."""
    require_view(user)
    if not operation_id:
        latest = ContentOperation.objects.filter(state=ContentOperation.EXECUTED)
        if not may_see_others(user):
            latest = latest.filter(user=user)
        operation = latest.order_by("-executed_at").first()
        if operation is None:
            raise ContentNotFound("No content operation has been executed yet.")
    else:
        import uuid
        try:
            operation = ContentOperation.objects.filter(uuid=uuid.UUID(str(operation_id))).first()
        except ValueError:
            operation = ContentOperation.objects.filter(reference=str(operation_id).strip()).first()
        if operation is None or not visible_to(user, operation.user_id):
            raise ContentNotFound(f"No operation {operation_id}.")
    if operation.state != ContentOperation.EXECUTED:
        return {"operation": operation.reference, "state": operation.state,
                "failure": operation.failure, "applied": False,
                "note": "This operation was not executed, so nothing it describes is public."}
    results, ok = [], True
    rendered = {}  # one render per catalogue row, however many of its fields changed
    for item in operation.items.all():
        entry = {"resource_id": item.resource_id, "field": item.field, "kind": item.kind,
                 "before": item.before_value, "intended_after": item.after_value,
                 "source_references": item.source_references,
                 "live_revision_after_publication": item.live_revision_after}
        try:
            resolved = resolve_object(item.resource_type, item.object_pk)
        except ContentError:
            entry.update({"persisted": False, "status": "resource_missing"})
            results.append(entry)
            ok = False
            continue
        if item.kind == "create" and item.resource_type == "supply":
            ok = _audit_created_supply(entry, item, resolved) and ok
        elif item.kind == "create":
            entry["persisted"] = True
            entry["current_value"] = {n: to_canonical(registry.model_field("faq", n),
                                                      getattr(resolved.obj, n))
                                      for n in ("question_en", "question_ar", "answer_en",
                                                "answer_ar", "featured")}
        else:
            now = to_canonical(registry.model_field(item.resource_type, item.field),
                               getattr(resolved.obj, item.field))
            entry["current_value"] = now
            entry["persisted"] = now == item.after_value
            entry["changed_since"] = now != item.after_value
        state = boundary_state(resolved.boundary)
        entry["boundary"] = state
        if state.get("revisioned"):
            entry["live_revision_now"] = state["live_revision_id"]
            entry["published_again_since"] = (item.live_revision_after is not None and
                                              state["live_revision_id"] != item.live_revision_after)
            if item.draft_revision_after:
                entry["preserved_draft_revision"] = item.draft_revision_after
                entry["preserved_draft_still_latest"] = (state["latest_revision_id"] ==
                                                         item.draft_revision_after)
        if item.resource_type == "supply":
            if not render:
                entry["rendering"] = None
            else:
                if item.object_pk not in rendered:
                    rendered[item.object_pk] = verify_supply_rendering(resolved.obj)
                entry["rendering"] = rendered[item.object_pk]
        if item.resource_type == "supply" and entry.get("rendering") is not None:
            if not all(v["models_block_ltr_english"] and not v["items_missing_from_html"]
                       for v in entry["rendering"].values()):
                ok = False
        if item.resource_type == "faq":
            entry["public_locations"] = faq_locations(resolved.obj.featured)
        if entry.get("changed_since"):
            entry["status"] = "changed_after_publication"
        else:
            entry["status"] = "verified_in_application" if entry["persisted"] else "not_persisted"
        if not entry["persisted"] and not entry.get("changed_since"):
            ok = False
        results.append(entry)
    return {"operation": operation.reference, "operation_id": str(operation.uuid),
            "type": operation.operation, "executed_at": operation.executed_at.isoformat(),
            "executed_by": operation.username if visible_to(user, operation.user_id) else None,
            "oauth_client": (operation.oauth_client_name if visible_to(user, operation.user_id)
                             else None),
            "approval_mechanism": operation.approval_mechanism,
            "restores": operation.restores.reference if operation.restores_id else None,
            "restored_by": [r.reference for r in operation.restorations.filter(
                state=ContentOperation.EXECUTED)],
            "items": results, "all_application_checks_passed": ok,
            "excluded_at_preparation": (operation.summary or {}).get("excluded", []),
            "verification_scope": ("Application-level: database values, Wagtail live and draft "
                                   "revisions, and the public technical-panel template rendered "
                                   "in English and Arabic inside the application. NOT verified: "
                                   "the externally served website, caches or any CDN."),
            "read_only": True, "limitation": LIMITATION}


def _audit_created_supply(entry, item, resolved) -> bool:
    """A catalogue relationship created by publication: still there, in the right category and
    brand, once, with the approved values and its evidence pointed at it. Returns whether every
    check passed (a later edit is reported as changed_after_publication, not as a failure)."""
    from catalog.models import Supply

    from .expansion import FIELDS, public_locations_for
    obj = resolved.obj
    intended = {k: v for k, v in (item.after_value or {}).items() if k in FIELDS}
    now = {n: to_canonical(registry.model_field("supply", n), getattr(obj, n)) for n in FIELDS}
    identity = (obj.brand_id == (item.after_value or {}).get("brand")
                and f"productcategory:{obj.category_id}" == item.boundary)
    rows = Supply.objects.filter(category_id=obj.category_id, brand_id=obj.brand_id).count()
    linked = set(obj.technical_sources.values_list("reference", flat=True))
    entry.update({
        "current_value": now, "persisted": True, "changed_since": now != intended,
        "new_commercial_relationship": True, "supply_id": obj.pk,
        "identity_verified": identity, "duplicate_rows": rows - 1,
        "sources_linked_to_entry": sorted(linked),
        "sources_verified": set(item.source_references or []) <= linked,
        "public_locations": public_locations_for(obj.category, obj.brand),
        "editorial_findings": ([{
            "code": "category_capacity_range_review", "severity": "info",
            "explanation": f"The {obj.category.name_en} category's capacity range "
                           f"({obj.category.capacity_range!r}) was not changed when "
                           f"{obj.brand.name} was added. Check it still describes the category.",
            "human_review_required": True}] if obj.category.capacity_range else []),
    })
    return identity and rows == 1 and entry["sources_verified"]


def compare(user, *, operation_id) -> dict:
    """Before/after of an executed operation, field by field (a lighter post-publication view)."""
    data = audit_publication(user, operation_id=operation_id, render=False)
    return {"operation": data["operation"], "items": [
        {"resource_id": i["resource_id"], "field": i["field"], "before": i["before"],
         "after": i["intended_after"], "now": i.get("current_value"), "status": i["status"]}
        for i in data.get("items", [])]}
