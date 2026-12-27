"""Finding and reading allowlisted resources.

A resource id names one existing object (``supply:cassette/lg``, ``faq:12``, ``working_day:friday``).
:func:`resolve` turns it into the object, its *publication boundary* (the object whose revision
is published, or the row itself when there are no revisions) and the relation that holds it.

Reads always describe the **live** state -- what a visitor sees -- and say separately whether the
boundary has an unpublished draft. For Wagtail pages and the product categories the database row
is the live version and drafts live only in revisions; that is what makes field-level publication
from the live baseline possible (see :mod:`sitecontent.engine`).
"""
from __future__ import annotations

from dataclasses import dataclass

from django.db import models
from django.db.models import Count, Prefetch, Q

from . import registry
from .permissions import ContentNotFound, ContentError
from .registry import RESOURCES, WEEKDAY_NAMES, to_canonical

MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25


@dataclass
class Resolved:
    resource_type: str
    obj: object
    boundary: object
    boundary_key: str
    relation: str = ""

    @property
    def spec(self):
        return RESOURCES[self.resource_type]

    @property
    def resource_id(self) -> str:
        return resource_id_for(self.resource_type, self.obj)


def boundary_key(obj) -> str:
    from catalog.models import Brand, ProductCategory
    from core.models import ContactNumbers
    from wagtail.models import Page
    if isinstance(obj, Page):
        return f"page:{obj.pk}"
    if isinstance(obj, ProductCategory):
        return f"productcategory:{obj.pk}"
    if isinstance(obj, Brand):
        return f"brand:{obj.pk}"
    if isinstance(obj, ContactNumbers):
        return f"contactnumbers:{obj.pk}"
    raise ContentError(f"Not a publication boundary: {obj!r}")


def resource_id_for(resource_type: str, obj) -> str:
    if resource_type == "category":
        return f"category:{obj.slug}"
    if resource_type == "supply":
        return f"supply:{obj.category.slug}/{obj.brand.slug}"
    if resource_type == "brand":
        return f"brand:{obj.slug}"
    if resource_type.startswith("page_"):
        return f"page:{obj.pk}"
    if resource_type == "working_hours":
        return "working_hours"
    if resource_type == "working_day":
        return f"working_day:{WEEKDAY_NAMES[obj.weekday]}"
    return f"{resource_type}:{obj.pk}"


def contact_settings():
    from core.models import ContactNumbers
    from wagtail.models import Site
    site = Site.objects.filter(is_default_site=True).first() or Site.objects.first()
    if site is None:
        raise ContentNotFound("There is no Wagtail site, so there are no working hours.")
    # Not for_site(): that creates the settings row when it is missing, and reads never write.
    contact = ContactNumbers.objects.filter(site=site).first()
    if contact is None:
        raise ContentNotFound("Working hours have not been set up for this site yet; set them "
                              "up once in the Wagtail admin (Settings).")
    return contact


def page_resource_type(page) -> str | None:
    from core.models import ContentPage, HomePage, ServicePage
    specific = page.specific
    if isinstance(specific, HomePage):
        return "page_home"
    if isinstance(specific, ServicePage):
        return "page_service"
    if isinstance(specific, ContentPage) and not registry.is_legal_page(specific):
        return "page_content"
    return None


def page_is_public(page) -> bool:
    """Live and not behind a Wagtail view restriction (password, login or group). Content MCP
    reads only what the website shows; drafts of unpublished pages stay in the admin."""
    return bool(page.live) and not page.get_view_restrictions().exists()


def _require_public_category(category):
    if not category.live:
        raise ContentNotFound("That product category is not published on the website, so it is "
                              "not available through Content MCP.")


def _int(value, what):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ContentNotFound(f"{what} must be a number.") from None


def resolve(resource_id: str, *, for_update: bool = False) -> Resolved:
    """The object a resource id names. Unknown, unsupported or legal resources are not found."""
    from catalog.models import Brand, KnowItem, ProductCategory, Supply
    from core.models import ContentSection, FaqItem, ServiceItem, WorkingHours
    from wagtail.models import Page

    if not isinstance(resource_id, str) or not resource_id.strip():
        raise ContentNotFound("resource_id must be a non-empty string such as "
                              "'supply:cassette/lg'.")
    rid = resource_id.strip()
    kind, _, rest = rid.partition(":")
    try:
        if kind == "category":
            obj = ProductCategory.objects.get(slug=rest)
            _require_public_category(obj)
            return Resolved("category", obj, obj, boundary_key(obj))
        if kind == "supply":
            if "/" in rest:
                cat, _, brand = rest.partition("/")
                obj = Supply.objects.select_related("category", "brand").get(
                    category__slug=cat, brand__slug=brand)
            else:
                obj = Supply.objects.select_related("category", "brand").get(pk=_int(rest, "id"))
            _require_public_category(obj.category)
            return Resolved("supply", obj, obj.category, boundary_key(obj.category), "supplies")
        if kind == "know_item":
            obj = KnowItem.objects.select_related("category").get(pk=_int(rest, "id"))
            _require_public_category(obj.category)
            return Resolved("know_item", obj, obj.category, boundary_key(obj.category),
                            "know_items")
        if kind == "brand":
            obj = Brand.objects.get(slug=rest)
            return Resolved("brand", obj, obj, boundary_key(obj))
        if kind == "page":
            page = Page.objects.get(pk=_int(rest, "id")).specific
            rtype = page_resource_type(page) if page_is_public(page) else None
            if rtype is None:
                raise ContentNotFound(f"Page {rest} is not editable through Content MCP (only the "
                                      "home page, service pages and non-legal content pages are).")
            return Resolved(rtype, page, page, boundary_key(page))
        if kind == "faq":
            obj = FaqItem.objects.select_related("page").get(pk=_int(rest, "id"))
            return Resolved("faq", obj, obj.page, boundary_key(obj.page), "faqs")
        if kind == "service_item":
            obj = ServiceItem.objects.select_related("page").get(pk=_int(rest, "id"))
            if not page_is_public(obj.page):
                raise ContentNotFound("That page is not public.")
            return Resolved("service_item", obj, obj.page, boundary_key(obj.page), "items")
        if kind == "content_section":
            obj = ContentSection.objects.select_related("page").get(pk=_int(rest, "id"))
            if registry.is_legal_page(obj.page.specific) or not page_is_public(obj.page):
                raise ContentNotFound("Legal notices and non-public pages are not available "
                                      "through Content MCP.")
            return Resolved("content_section", obj, obj.page, boundary_key(obj.page), "sections")
        if rid == "working_hours":
            obj = contact_settings()
            return Resolved("working_hours", obj, obj, boundary_key(obj))
        if kind == "working_day":
            if rest not in WEEKDAY_NAMES:
                raise ContentNotFound(f"working_day must be one of {', '.join(WEEKDAY_NAMES)}.")
            settings_obj = contact_settings()
            obj = WorkingHours.objects.filter(settings=settings_obj,
                                              weekday=WEEKDAY_NAMES.index(rest)).first()
            if obj is None:
                raise ContentNotFound(f"There is no {rest} row in the weekly schedule. Adding days "
                                      "is done in the Wagtail admin.")
            return Resolved("working_day", obj, settings_obj, boundary_key(settings_obj),
                            "working_hours")
    except Supply.DoesNotExist:
        from .expansion import target_for_resource_id
        target = target_for_resource_id(rid)
        if target is not None:
            category, brand = target
            raise ContentNotFound(
                f"No resource {rid}: {brand.name} is not associated with {category.name_en} on "
                "the website (relationship: not_associated). That says nothing about whether the "
                "manufacturer offers such a product or whether Opal supplies it. Where catalogue "
                "expansion is enabled, a new relationship can be proposed with "
                "opal_content_add_supply; see opal_content_catalogue_matrix.") from None
        raise ContentNotFound(f"No resource {rid}.") from None
    except (ProductCategory.DoesNotExist, KnowItem.DoesNotExist,
            Brand.DoesNotExist, Page.DoesNotExist, FaqItem.DoesNotExist,
            ServiceItem.DoesNotExist, ContentSection.DoesNotExist):
        raise ContentNotFound(f"No resource {rid}.") from None
    raise ContentNotFound(f"Unknown or unsupported resource id {rid!r}. See "
                          "opal_content_capabilities for the supported formats.")


def resolve_object(resource_type: str, object_pk: int) -> Resolved:
    """Resolve by primary key, which survives slug changes (proposals store the pk)."""
    from core.models import WorkingHours
    if resource_type == "supply":
        return resolve(f"supply:{object_pk}")
    if resource_type == "category":
        from catalog.models import ProductCategory
        obj = ProductCategory.objects.filter(pk=object_pk).first()
        if obj is None:
            raise ContentNotFound(f"No category {object_pk}.")
        _require_public_category(obj)
        return Resolved("category", obj, obj, boundary_key(obj))
    if resource_type == "brand":
        from catalog.models import Brand
        obj = Brand.objects.filter(pk=object_pk).first()
        if obj is None:
            raise ContentNotFound(f"No brand {object_pk}.")
        return Resolved("brand", obj, obj, boundary_key(obj))
    if resource_type.startswith("page_"):
        return resolve(f"page:{object_pk}")
    if resource_type == "working_hours":
        return resolve("working_hours")
    if resource_type == "working_day":
        row = WorkingHours.objects.filter(pk=object_pk).first()
        if row is None:
            raise ContentNotFound("That weekday row no longer exists.")
        return resolve(f"working_day:{WEEKDAY_NAMES[row.weekday]}")
    return resolve(f"{resource_type}:{object_pk}")


def live_values(resolved: Resolved) -> dict:
    spec = resolved.spec
    model = spec.model_class()
    return {name: to_canonical(model._meta.get_field(name), getattr(resolved.obj, name))
            for name in spec.fields}


def boundary_state(boundary) -> dict:
    """Live/draft facts of a publication boundary, as a reader needs them."""
    if hasattr(boundary, "live_revision_id"):
        draft = bool(boundary.has_unpublished_changes and boundary.latest_revision_id
                     and boundary.latest_revision_id != boundary.live_revision_id)
        return {"boundary": boundary_key(boundary), "revisioned": True, "live": boundary.live,
                "live_revision_id": boundary.live_revision_id,
                "latest_revision_id": boundary.latest_revision_id,
                "has_unpublished_draft": draft}
    return {"boundary": boundary_key(boundary), "revisioned": False, "live": True,
            "has_unpublished_draft": False}


def public_locations(resolved: Resolved) -> list[str]:
    rtype, obj = resolved.resource_type, resolved.obj
    if rtype == "supply":
        return [f"/products/{obj.category.slug}/", f"/ar/products/{obj.category.slug}/",
                f"/brands/{obj.brand.slug}/", f"/ar/brands/{obj.brand.slug}/"]
    if rtype in ("category", "know_item"):
        slug = obj.slug if rtype == "category" else obj.category.slug
        out = [f"/products/{slug}/", f"/ar/products/{slug}/"]
        if rtype == "category":
            out.append("home page category cards, menus and every brand page listing it")
        return out
    if rtype == "brand":
        return [f"/brands/{obj.slug}/", f"/ar/brands/{obj.slug}/"]
    if rtype == "faq":
        return faq_locations(obj.featured)
    if rtype.startswith("page_"):
        return [obj.url or f"/{obj.slug}/", "Arabic version under /ar/"]
    if rtype in ("service_item", "content_section"):
        return [obj.page.url or f"/{obj.page.slug}/", "Arabic version under /ar/"]
    if rtype == "working_hours":
        return ["site footer (summary)", "contact page (notes)"]
    if rtype == "working_day":
        return ["contact page weekly schedule", "open-now indicator",
                "structured data openingHoursSpecification"]
    return []


def faq_locations(featured: bool) -> list[str]:
    from core.models import ContentPage
    faq_page = ContentPage.objects.live().filter(kind="faq").first()
    places = []
    if faq_page is not None:
        places += [f"FAQ page {faq_page.url or '/faq/'}", "Arabic FAQ page under /ar/"]
    else:
        places.append("FAQ page: none is live, so the FAQ list is not currently shown there")
    if featured:
        places += ["home page FAQ section (/ and /ar/)"]
    return places


def describe(resolved: Resolved, *, include_pending=True) -> dict:
    from .models import ContentChange
    out = {
        "resource_id": resolved.resource_id,
        "resource_type": resolved.resource_type,
        "object_id": resolved.obj.pk,
        "label": label_for(resolved),
        "live_values": live_values(resolved),
        "publication": boundary_state(resolved.boundary),
        "public_locations": public_locations(resolved),
    }
    if resolved.resource_type == "supply":
        out["source_count"] = resolved.obj.technical_sources.count()
    if include_pending:
        model = resolved.spec.model_class()
        pending = ContentChange.objects.filter(
            status=ContentChange.PROPOSED, resource_type=resolved.resource_type,
            object_pk=resolved.obj.pk).select_related("batch")
        out["pending_proposals"] = [
            {"change_id": str(c.uuid), "batch": c.batch.reference, "field": c.field,
             "proposed_value": c.proposed_value,
             "stale": c.baseline_value != to_canonical(model._meta.get_field(c.field),
                                                       getattr(resolved.obj, c.field))}
            for c in pending if c.field in resolved.spec.fields]
    return out


def label_for(resolved: Resolved) -> str:
    rtype, obj = resolved.resource_type, resolved.obj
    if rtype == "supply":
        return f"{obj.brand.name} — {obj.category.name_en}"
    if rtype == "category":
        return obj.name_en
    if rtype == "brand":
        return obj.name
    if rtype == "faq":
        return obj.question_en
    if rtype == "know_item":
        return f"{obj.category.name_en}: {obj.title_en}"
    if rtype.startswith("page_"):
        return obj.title
    if rtype == "service_item":
        return f"{obj.page.title}: {obj.title_en}"
    if rtype == "content_section":
        return f"{obj.page.title}: {obj.heading_en}"
    if rtype == "working_day":
        return WEEKDAY_NAMES[obj.weekday].capitalize()
    return "Working hours"


# ---------------------------------------------------------------- listing
def _page_bounds(page, page_size):
    try:
        page = max(1, int(page or 1))
        size = int(page_size or DEFAULT_PAGE_SIZE)
    except (TypeError, ValueError):
        raise ContentError("page and page_size must be whole numbers.") from None
    size = max(1, min(MAX_PAGE_SIZE, size))
    return page, size, (page - 1) * size


def list_resources(resource_type: str, *, brand="", category="", search="", missing="",
                   page=1, page_size=None) -> dict:
    """A page of resources of one type, with filters. Bounded and paginated in the database."""
    from catalog.models import Brand, KnowItem, ProductCategory, Supply
    from core.models import ContentPage, ContentSection, FaqItem, HomePage, ServiceItem, ServicePage
    from core.models import WorkingHours

    if resource_type not in RESOURCES:
        raise ContentError(f"Unknown resource_type {resource_type!r}. One of: "
                           f"{', '.join(RESOURCES)}.")
    page, size, offset = _page_bounds(page, page_size)
    search = (search or "").strip()
    spec = RESOURCES[resource_type]

    if resource_type == "supply":
        qs = Supply.objects.filter(category__live=True).select_related(
            "category", "brand").annotate(n_sources=Count("technical_sources")).order_by(
            "category__sort_order", "category__name_en", "brand__sort_order", "brand__name")
        if brand:
            qs = qs.filter(brand__slug=brand)
        if category:
            qs = qs.filter(category__slug=category)
        if search:
            qs = qs.filter(Q(models_text__icontains=search) | Q(specs__icontains=search)
                           | Q(brand__name__icontains=search)
                           | Q(category__name_en__icontains=search))
        if missing == "specs":
            qs = qs.filter(specs="")
        elif missing == "sources":
            qs = qs.filter(source="", n_sources=0)
        elif missing == "pending":
            qs = qs.filter(pending=True)
        elif missing == "tonnage":
            qs = qs.filter(nominal_tons_min__isnull=True, nominal_tons_max__isnull=True)
        elif missing:
            raise ContentError("missing must be one of specs, sources, pending, tonnage.")
    elif resource_type == "category":
        qs = ProductCategory.objects.filter(live=True)
        if search:
            qs = qs.filter(Q(name_en__icontains=search) | Q(name_ar__icontains=search))
        if brand:
            qs = qs.filter(supplies__brand__slug=brand).distinct()
    elif resource_type == "know_item":
        qs = KnowItem.objects.filter(category__live=True).select_related(
            "category").order_by("category__sort_order",
                                                                  "category_id", "sort_order")
        if category:
            qs = qs.filter(category__slug=category)
    elif resource_type == "brand":
        qs = Brand.objects.all()
        if search:
            qs = qs.filter(name__icontains=search)
        if category:
            qs = qs.filter(supplies__category__slug=category).distinct()
    elif resource_type == "faq":
        home = HomePage.objects.first()
        qs = FaqItem.objects.filter(page=home).order_by("sort_order", "pk")
        if search:
            qs = qs.filter(Q(question_en__icontains=search) | Q(question_ar__icontains=search)
                           | Q(answer_en__icontains=search) | Q(answer_ar__icontains=search))
    elif resource_type == "page_home":
        qs = HomePage.objects.live().public()
    elif resource_type == "page_service":
        qs = ServicePage.objects.live().public().order_by("path")
    elif resource_type == "page_content":
        # Legal pages are detected by title too, so this list is filtered in Python (it is a
        # handful of pages, bounded by the site's structure).
        qs = [p for p in ContentPage.objects.live().public().order_by("path")
              if not registry.is_legal_page(p)]
    elif resource_type == "service_item":
        qs = ServiceItem.objects.filter(page__in=ServicePage.objects.live().public()).select_related(
            "page").order_by("page_id", "sort_order")
    elif resource_type == "content_section":
        public = [p.pk for p in ContentPage.objects.live().public()
                  if not registry.is_legal_page(p)]
        qs = ContentSection.objects.filter(page_id__in=public).select_related(
            "page").order_by("page_id", "sort_order")
    elif resource_type == "working_hours":
        qs = [contact_settings()]
    else:  # working_day
        qs = WorkingHours.objects.filter(settings=contact_settings()).order_by("weekday")

    total = len(qs) if isinstance(qs, list) else qs.count()
    rows = list(qs[offset:offset + size])
    model = spec.model_class()
    fields = {n: model._meta.get_field(n) for n in spec.fields}
    items = []
    for obj in rows:
        entry = {"resource_id": resource_id_for(resource_type, obj), "object_id": obj.pk,
                 "label": label_for(Resolved(resource_type, obj, None, "")),
                 "values": {n: to_canonical(f, getattr(obj, n)) for n, f in fields.items()}}
        if resource_type == "supply":
            entry["structured_source_count"] = obj.n_sources
        if resource_type == "faq":
            entry["position"] = offset + len(items) + 1
            entry["shown_on"] = faq_locations_short(obj.featured)
        items.append(entry)
    return {"resource_type": resource_type, "page": page, "page_size": size, "total": total,
            "has_more": offset + size < total, "items": items}


def faq_locations_short(featured: bool) -> list[str]:
    return ["faq_page", "home_page"] if featured else ["faq_page"]


# ---------------------------------------------------------------- catalogue views
def catalogue(*, category="", brand="", include_values=True) -> dict:
    """The catalogue from a category's side (brands in it) or a brand's side (its categories)."""
    from catalog.models import Brand, ProductCategory, Supply

    if bool(category) == bool(brand):
        raise ContentError("Give exactly one of category (a category slug) or brand (a brand "
                           "slug).")
    supplies = Supply.objects.filter(category__live=True).select_related(
        "category", "brand").annotate(n_sources=Count("technical_sources"))
    if category:
        head = ProductCategory.objects.filter(slug=category, live=True).first()
        if head is None:
            raise ContentNotFound(f"No category {category}.")
        rows = supplies.filter(category=head).order_by("brand__sort_order", "brand__name")
        out = {"perspective": "category", "category": {
            "resource_id": f"category:{head.slug}", "name_en": head.name_en,
            "name_ar": head.name_ar, "live": head.live,
            "publication": boundary_state(head)}}
    else:
        head = Brand.objects.filter(slug=brand).first()
        if head is None:
            raise ContentNotFound(f"No brand {brand}.")
        rows = supplies.filter(brand=head).order_by("category__sort_order", "category__name_en")
        out = {"perspective": "brand", "brand": {"resource_id": f"brand:{head.slug}",
                                                 "name": head.name}}
    entries = []
    for supply in rows:
        entry = {"resource_id": f"supply:{supply.category.slug}/{supply.brand.slug}",
                 "category": supply.category.slug, "category_name_en": supply.category.name_en,
                 "category_live": supply.category.live,
                 "brand": supply.brand.slug, "brand_name": supply.brand.name,
                 "pending": supply.pending, "has_specs": bool(supply.specs.strip()),
                 "short_source": supply.source, "source_type": supply.source_type,
                 "structured_source_count": supply.n_sources}
        if include_values:
            entry.update({"models_text": supply.models_text, "specs": supply.specs,
                          "nominal_tons_min": to_canonical(
                              Supply._meta.get_field("nominal_tons_min"), supply.nominal_tons_min),
                          "nominal_tons_max": to_canonical(
                              Supply._meta.get_field("nominal_tons_max"), supply.nominal_tons_max)})
        entries.append(entry)
    out["entries"] = entries
    out["total"] = len(entries)
    return out


def supplies_for_audit(*, brand="", category="", supply_ids=None):
    from catalog.models import Supply
    qs = Supply.objects.filter(category__live=True).select_related(
        "category", "brand").prefetch_related(
        Prefetch("technical_sources"))
    if brand:
        qs = qs.filter(brand__slug=brand)
    if category:
        qs = qs.filter(category__slug=category)
    if supply_ids is not None:
        qs = qs.filter(pk__in=supply_ids)
    return qs.order_by("category__sort_order", "category_id", "brand__sort_order", "brand_id")


def list_text_objects(scope, supplies, resource_id=""):
    """(resource_id, object, text fields) for every public, editable resource in an audit scope."""
    from catalog.models import Brand, KnowItem, ProductCategory
    from core.models import ContentPage, ContentSection, FaqItem, HomePage, ServiceItem, ServicePage

    def text_fields(rtype):
        model = RESOURCES[rtype].model_class()
        return [n for n in RESOURCES[rtype].fields
                if isinstance(model._meta.get_field(n), (models.CharField, models.TextField))]

    if scope == "resource":
        resolved = resolve(resource_id)
        return [(resolved.resource_id, resolved.obj, text_fields(resolved.resource_type))]
    out = [(f"supply:{s.category.slug}/{s.brand.slug}", s, text_fields("supply"))
           for s in supplies]
    if scope != "all":
        return out
    for c in ProductCategory.objects.filter(live=True):
        out.append((f"category:{c.slug}", c, text_fields("category")))
    for k in KnowItem.objects.filter(category__live=True).select_related("category"):
        out.append((f"know_item:{k.pk}", k, text_fields("know_item")))
    for b in Brand.objects.all():
        out.append((f"brand:{b.slug}", b, text_fields("brand")))
    for h in HomePage.objects.live().public():
        out.append((f"page:{h.pk}", h, text_fields("page_home")))
        for f in FaqItem.objects.filter(page=h):
            out.append((f"faq:{f.pk}", f, text_fields("faq")))
    for p in ServicePage.objects.live().public():
        out.append((f"page:{p.pk}", p, text_fields("page_service")))
    for i in ServiceItem.objects.filter(page__in=ServicePage.objects.live().public()):
        out.append((f"service_item:{i.pk}", i, text_fields("service_item")))
    for p in ContentPage.objects.live().public():
        if registry.is_legal_page(p):
            continue
        out.append((f"page:{p.pk}", p, text_fields("page_content")))
        for sec in ContentSection.objects.filter(page=p):
            out.append((f"content_section:{sec.pk}", sec, text_fields("content_section")))
    try:
        out.append(("working_hours", contact_settings(), text_fields("working_hours")))
    except ContentNotFound:
        pass
    return out
