"""The content capability matrix: every resource and field Content MCP may touch, and nothing else.

This is an **allowlist**. A field is reachable only if it is named here; a field added to a model
later is unreachable until someone adds it here deliberately. Django introspection is used only
to read the *properties* of an allowlisted field (type, length, required), never to discover
fields.

What is deliberately absent, so the absence reads as a decision:

* contact destinations: telephone, WhatsApp, email, address, map link (``ContactNumbers``);
* ``CompanySettings`` and ``SiteCopy`` (global labels, footer, social links, legal name);
* slugs, URLs, ``sort_order`` of brands and categories, images, icons, logos, page tree fields;
* the privacy policy page (a legal notice) and the gallery and album pages;
* home-page child collections other than the FAQ (highlights, services, steps, points, facts) and
  the brand-video fields: listed by ``opal_content_capabilities`` as not supported.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.db import models

#: ContentPage slugs that are legal notices and are never editable through Content MCP.
LEGAL_PAGE_SLUGS = ("privacy", "privacy-policy", "terms", "terms-and-conditions", "cookies",
                    "cookie-policy", "legal", "imprint")
_LEGAL_TITLE = re.compile(r"privacy|terms|cookie|legal|imprint|الخصوصية|الشروط|الأحكام",
                          re.IGNORECASE)


def is_legal_page(page) -> bool:
    """A legal notice, by slug or by title, whatever its slug is renamed to later. Never editable
    or readable through Content MCP."""
    if getattr(page, "slug", "") in LEGAL_PAGE_SLUGS:
        return True
    titles = " ".join(str(getattr(page, n, "") or "") for n in ("title", "title_en", "title_ar"))
    return bool(_LEGAL_TITLE.search(titles))

#: Fields whose new or materially changed values are technical claims needing evidence.
TECHNICAL_FIELDS = ("models_text", "specs", "nominal_tons_min", "nominal_tons_max", "pending")


@dataclass(frozen=True)
class ResourceType:
    name: str
    model: str
    description: str
    fields: tuple
    parent: str = ""
    #: The relation name on the boundary object for child resources.
    relation: str = ""
    #: revisioned_snippet | page | plain
    boundary_kind: str = "plain"
    operations: tuple = ("read", "propose", "publish", "restore")
    public_locations: str = ""
    shared_impact: str = ""
    id_format: str = ""
    language_note: str = ""
    extra: dict = field(default_factory=dict)

    def model_class(self):
        return apps.get_model(self.model)


_BI_NOTE = "Every *_en field has an *_ar twin; English is the default and both should be filled."
_SEO_NOTE = ("seo_title is the complete <title> of its language's page, with no suffix added; empty "
             "keeps the automatic title. The two languages are independent.")

#: Models whose seo_title pair has no English fallback (the home page's has one).
_INDEPENDENT_SEO_TITLE = ("catalog.Brand", "catalog.ProductCategory", "core.ServicePage")


def languages_independent(model_label: str, base: str) -> bool:
    """True when an empty *_ar (or *_en) of this pair never shows the other language's text."""
    return base == "seo_title" and model_label in _INDEPENDENT_SEO_TITLE


RESOURCES = {
    "category": ResourceType(
        name="category", model="catalog.ProductCategory",
        description="A product category (e.g. Cassette). Draft/revision/publish boundary for its "
                    "brand rows and 'good to know' points.",
        fields=("name_en", "name_ar", "capacity_range", "lead_en", "lead_ar", "seo_title_en",
                "seo_title_ar"),
        boundary_kind="revisioned_snippet", id_format="category:<slug>",
        public_locations="/products/<slug>/ and /ar/products/<slug>/; name also on home-page "
                         "category cards, menus and brand pages; capacity also on category cards, "
                         "never on brand pages. " + _SEO_NOTE,
        shared_impact="Name changes appear on every brand page that lists this category.",
        language_note=_BI_NOTE),
    "supply": ResourceType(
        name="supply", model="catalog.Supply", parent="category", relation="supplies",
        description="One brand row inside a category (the product × brand matrix cell): "
                    "series/models, specifications and source.",
        fields=("models_text", "specs", "pending", "nominal_tons_min", "nominal_tons_max",
                "source", "source_type"),
        boundary_kind="revisioned_snippet", id_format="supply:<category-slug>/<brand-slug>",
        public_locations="Technical panel on /products/<category>/ and /brands/<brand>/, both "
                         "languages. models_text and specs render LTR in English on Arabic pages.",
        shared_impact="Publishing is done on the parent category's revision; other brand rows "
                      "and any unpublished category draft are preserved.",
        language_note="models_text and specs are English-only technical text, shown LTR on both "
                      "language pages. There are no Arabic twins."),
    "know_item": ResourceType(
        name="know_item", model="catalog.KnowItem", parent="category", relation="know_items",
        description="One 'Good to know before you order' point of a category.",
        fields=("title_en", "title_ar", "text_en", "text_ar"),
        boundary_kind="revisioned_snippet", id_format="know_item:<id>",
        public_locations="'Good to know' list on /products/<category>/.",
        language_note=_BI_NOTE),
    "brand": ResourceType(
        name="brand", model="catalog.Brand",
        description="A brand's editorial text. Name, slug, logo and ordering are not editable.",
        fields=("line_en", "line_ar", "about_en", "about_ar", "seo_title_en", "seo_title_ar"),
        boundary_kind="plain", id_format="brand:<slug>",
        public_locations="/brands/<slug>/ (about is also the page description). " + _SEO_NOTE,
        shared_impact="Brands have no drafts: a published change is live immediately.",
        language_note=_BI_NOTE),
    "page_home": ResourceType(
        name="page_home", model="core.HomePage",
        description="Home-page editorial section texts and bilingual SEO fields.",
        fields=("seo_title_en", "seo_title_ar", "meta_description_en", "meta_description_ar",
                "hero_eyebrow_en", "hero_eyebrow_ar", "hero_title_en", "hero_title_ar",
                "hero_lead_en", "hero_lead_ar",
                "products_title_en", "products_title_ar", "products_lead_en", "products_lead_ar",
                "brands_title_en", "brands_title_ar", "brands_lead_en", "brands_lead_ar",
                "contractors_title_en", "contractors_title_ar", "contractors_lead_en",
                "contractors_lead_ar", "services_title_en", "services_title_ar",
                "services_lead_en", "services_lead_ar", "duct_title_en", "duct_title_ar",
                "duct_text_en", "duct_text_ar", "install_title_en", "install_title_ar",
                "install_lead_en", "install_lead_ar", "projects_title_en", "projects_title_ar",
                "projects_lead_en", "projects_lead_ar", "about_title_en", "about_title_ar",
                "about_text_en", "about_text_ar", "faq_title_en", "faq_title_ar",
                "faq_lead_en", "faq_lead_ar"),
        boundary_kind="page", id_format="page:<id>",
        public_locations="/ and /ar/ (seo_title is the <title>, meta_description the description).",
        shared_impact="The home page is also the FAQ collection's publication boundary; "
                      "unpublished home-page drafts are preserved.",
        language_note=_BI_NOTE + " hero_title uses *asterisks* to mark accent-coloured words.",
        extra={"not_supported": ["highlights", "facts", "contractor_points", "services",
                                 "install_steps", "video_* fields", "images", "CTA labels",
                                 "linked pages"]}),
    "page_service": ResourceType(
        name="page_service", model="core.ServicePage",
        description="A service page's heading, lead, list title and SEO title.",
        fields=("title_en", "title_ar", "lead_en", "lead_ar", "list_title_en", "list_title_ar",
                "seo_title_en", "seo_title_ar"),
        boundary_kind="page", id_format="page:<id>",
        public_locations="/<slug>/ and /ar/<slug>/ (lead is also the description). "
                         + _SEO_NOTE,
        language_note=_BI_NOTE),
    "service_item": ResourceType(
        name="service_item", model="core.ServiceItem", parent="page_service", relation="items",
        description="One 'What is covered' item of a service page.",
        fields=("title_en", "title_ar", "text_en", "text_ar"),
        boundary_kind="page", id_format="service_item:<id>",
        public_locations="The list on the parent service page.", language_note=_BI_NOTE),
    "page_content": ResourceType(
        name="page_content", model="core.ContentPage",
        description="A content page's heading and lead (About, FAQ, Contact, Gallery). The privacy "
                    "policy is a legal notice and is not editable here.",
        fields=("title_en", "title_ar", "lead_en", "lead_ar"),
        boundary_kind="page", id_format="page:<id>",
        public_locations="/<slug>/ and /ar/<slug>/.", language_note=_BI_NOTE),
    "content_section": ResourceType(
        name="content_section", model="core.ContentSection", parent="page_content",
        relation="sections",
        description="One titled text section of a content page. Plain text: blank line between "
                    "paragraphs, a line starting with '- ' is a list item.",
        fields=("heading_en", "heading_ar", "body_en", "body_ar"),
        boundary_kind="page", id_format="content_section:<id>",
        public_locations="The parent content page.", language_note=_BI_NOTE),
    "faq": ResourceType(
        name="faq", model="core.FaqItem", parent="page_home", relation="faqs",
        description="One frequently asked question. Every FAQ is shown on the FAQ page; "
                    "featured=true also shows it on the home page. featured=false does NOT remove "
                    "it from the website.",
        fields=("question_en", "question_ar", "answer_en", "answer_ar", "featured", "sort_order"),
        boundary_kind="page", id_format="faq:<id>",
        operations=("read", "propose", "create", "reorder", "publish", "restore"),
        public_locations="FAQ page (/faq/) always; home page FAQ section when featured.",
        shared_impact="FAQs are children of the home page; publishing preserves unrelated "
                      "home-page drafts.",
        language_note=_BI_NOTE),
    "working_hours": ResourceType(
        name="working_hours", model="core.ContactNumbers",
        description="Working-hours summary (footer) and notes/holiday text of the contact "
                    "settings. Contact numbers, email, address and map link are NOT editable.",
        fields=("hours_short_en", "hours_short_ar", "working_hours_note_en",
                "working_hours_note_ar"),
        boundary_kind="plain", id_format="working_hours",
        public_locations="Summary: site footer. Notes: contact page. Both languages.",
        shared_impact="Settings have no drafts: a published change is live immediately. The "
                      "summary is written by hand and never generated from the weekly schedule.",
        language_note=_BI_NOTE),
    "working_day": ResourceType(
        name="working_day", model="core.WorkingHours", parent="working_hours",
        relation="working_hours",
        description="One existing weekday row of the weekly schedule (Saturday first).",
        fields=("is_closed", "opens_at", "closes_at", "opens_at_2", "closes_at_2"),
        boundary_kind="plain", id_format="working_day:<saturday|sunday|...|friday>",
        public_locations="Contact page weekly schedule, open-now indicator and the site's "
                         "structured data (openingHoursSpecification).",
        shared_impact="Changing the schedule does not change the footer summary; the summary must "
                      "be reviewed separately."),
}

WEEKDAY_NAMES = ("saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday")


# ---------------------------------------------------------------- field properties
def model_field(resource_type: str, name: str) -> models.Field:
    spec = RESOURCES[resource_type]
    if name not in spec.fields:
        raise KeyError(name)
    return spec.model_class()._meta.get_field(name)


def field_kind(f: models.Field) -> str:
    if isinstance(f, models.BooleanField):
        return "boolean"
    if isinstance(f, models.DecimalField):
        return "decimal"
    if isinstance(f, models.TimeField):
        return "time"
    if isinstance(f, (models.IntegerField,)):
        return "integer"
    if isinstance(f, models.TextField):
        return "text"
    return "string"


def field_language(name: str) -> str:
    if name.endswith("_ar"):
        return "ar"
    if name.endswith("_en") or name in ("models_text", "specs", "capacity_range", "source"):
        return "en"
    return "n/a"


def describe_field(resource_type: str, name: str) -> dict:
    f = model_field(resource_type, name)
    out = {
        "field": name,
        "type": field_kind(f),
        "required": not (f.blank or f.null) and not isinstance(f, models.BooleanField),
        "nullable": bool(f.null),
        "max_length": getattr(f, "max_length", None),
        "language": field_language(name),
        "technical_claim": name in TECHNICAL_FIELDS,
        "label": str(f.verbose_name),
    }
    if f.choices:
        out["choices"] = [c[0] for c in f.choices]
    if isinstance(f, models.DecimalField):
        out["max_digits"], out["decimal_places"] = f.max_digits, f.decimal_places
    if name == "models_text":
        out["format"] = ("One line. Items separated by exactly ' · ' (space, U+00B7, space). "
                         "Optional group headings 'Heading: ' (capital A-Z first, 2-41 chars). "
                         "Prefer structured input: model_groups.")
    if name == "specs":
        out["format"] = ("One specification row per line, plain English text, no blank lines, no "
                         "bullets/HTML/Markdown. ' · ' may join related values in a row. Prefer "
                         "structured input: specification_rows.")
    if name in ("nominal_tons_min", "nominal_tons_max"):
        out["format"] = ("Manufacturer's nominal TR class exactly as printed; never derived from "
                         "BTU/h, kW or HP. null when not documented.")
    if name in ("opens_at", "closes_at", "opens_at_2", "closes_at_2"):
        out["format"] = "HH:MM (24-hour, Asia/Dubai) or null."
    return out


def capability_matrix() -> list[dict]:
    rows = []
    for spec in RESOURCES.values():
        rows.append({
            "resource_type": spec.name,
            "model": spec.model,
            "resource_id_format": spec.id_format,
            "parent": spec.parent or None,
            "description": spec.description,
            "fields": [describe_field(spec.name, n) for n in spec.fields],
            "operations": _operations(spec),
            "revision_support": spec.boundary_kind in ("revisioned_snippet", "page"),
            "publication_boundary": {
                "revisioned_snippet": "parent product category revision",
                "page": "Wagtail page revision (parent page for child items)",
                "plain": "the row itself (no drafts or revisions)",
            }[spec.boundary_kind] if spec.parent or spec.boundary_kind != "plain" else
            "the row itself (no drafts or revisions)",
            "permission_boundary": _permission_boundary(spec),
            "public_rendering": spec.public_locations,
            "shared_content_impact": spec.shared_impact,
            "language": spec.language_note,
            **({"not_supported": spec.extra["not_supported"]} if "not_supported" in spec.extra
               else {}),
        })
    return rows


def _operations(spec: ResourceType) -> list:
    """The resource's operations; a supply also lists 'create' (catalogue expansion: a NEW brand x
    category relationship) while that capability is switched on, and never 'delete'."""
    from .permissions import expansion_enabled
    ops = list(spec.operations)
    if spec.name == "supply" and expansion_enabled():
        ops.insert(2, "create")
    return ops


def _permission_boundary(spec: ResourceType) -> str:
    base = ("read: sitecontent.view_content; propose: sitecontent.propose_content; "
            "publish: sitecontent.publish_content + ")
    native = {
        "revisioned_snippet": "catalog.publish_productcategory",
        "page": "Wagtail publish permission on the page",
        "plain": ("catalog.change_brand" if spec.model == "catalog.Brand"
                  else "core.change_contactnumbers"),
    }[spec.boundary_kind]
    out = base + native + "; restore: sitecontent.restore_content + the same native permission"
    if spec.name == "supply":
        out += ("; create (new relationship): sitecontent.expand_catalogue + propose_content and "
                "the content:expand scope; publishing it also publish_content + "
                "catalog.publish_productcategory")
    return out


# ---------------------------------------------------------------- canonical values
def to_canonical(f: models.Field, value):
    """The JSON value stored in proposals and audit records for a field value.

    Comparisons are always made on canonical values, whichever side they came from (a model
    attribute, a revision's JSON, or a client argument after validation).
    """
    if value is None or value == "" and isinstance(f, (models.DecimalField, models.TimeField)):
        return None
    if isinstance(f, models.BooleanField):
        if isinstance(value, str):
            return value.lower() in ("true", "1")
        return bool(value)
    if isinstance(f, models.DecimalField):
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            return str(value)
        return str(number.quantize(Decimal(1).scaleb(-f.decimal_places)))
    if isinstance(f, models.TimeField):
        parsed = f.to_python(value)
        return parsed.strftime("%H:%M") if parsed else None
    if isinstance(f, models.IntegerField):
        return int(value)
    return str(value).replace("\r\n", "\n")


def from_canonical(f: models.Field, value):
    """The Python value to set on a model or into revision content."""
    if value is None:
        return None if f.null else ("" if not isinstance(f, models.BooleanField) else False)
    return f.to_python(value)
