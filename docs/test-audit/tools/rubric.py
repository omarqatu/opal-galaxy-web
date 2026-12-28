"""Classification rubric used by build_inventory.py.  Rule-based and deterministic: every label it
produces is INFERRED from the test's source (names, docstrings, assertions, calls) -- never from
its execution cost.  The rubric is documented in docs/test-audit/01-audit-scope-and-methodology.md.
"""
import re

# ---------------------------------------------------------------- functional areas
AREAS = {
    "F01": "Public website pages, navigation and design system",
    "F02": "Search-engine indexing control (INDEXABLE_HOSTS, robots, canonical)",
    "F03": "Quote form and lead capture (validation, spam rules, Turnstile, n8n webhook)",
    "F04": "Contact settings, working hours, WhatsApp/call click log",
    "F05": "Analytics tags (GA4, Cloudflare) and their privacy limits",
    "F06": "Home-page brand video (rendering, editor switch, delivery endpoint)",
    "F07": "Gallery visibility rule and published-image immutability",
    "F08": "Gallery albums: models, rules, public album pages",
    "F09": "Album editor in the Wagtail admin and the two gallery roles",
    "F10": "Catalogue models, drafts and catalogue import",
    "F11": "Photo batch upload pipeline, privacy confirmation, AI metadata, retention",
    "F12": "MCP endpoint transport and gallery tools",
    "F13": "OAuth 2.1 authorization server (discovery, registration, PKCE, tokens)",
    "F14": "MCP permissions and role boundaries for ordinary accounts",
    "F15": "Gallery publication (browser review page and MCP two-step publication)",
    "F16": "Gallery unpublication and published-gallery browsing over MCP",
    "F17": "MCP direct attachment upload (experimental)",
    "F18": "Album management over MCP (service, tools, publication, compatibility)",
    "F19": "Content MCP (proposals, audits, bulk publication, restoration)",
    "F20": "Content MCP catalogue expansion (new brand x category rows)",
    "F21": "Schema and data migrations on populated databases",
}
MODULE_AREA = {
    "catalog.tests.test_import": "F10", "catalog.tests.test_models": "F10",
    "core.test_album_admin": "F09", "core.test_albums": "F08", "core.test_analytics": "F05",
    "core.test_brand_video": "F06", "core.test_contact": "F04", "core.test_contact_hours": "F04",
    "core.test_contact_migrations": "F21", "core.test_indexing": "F02", "core.test_leads": "F03",
    "core.test_visibility": "F07", "core.tests": "F01",
    "sitecontent.tests.test_migrations": "F21", "sitemcp.tests.test_migrations": "F21",
    "sitemcp.tests.test_ai_and_commands": "F11", "sitemcp.tests.test_batches": "F11",
    "sitemcp.tests.test_mcp": "F12", "sitemcp.tests.test_oauth": "F13", "sitemcp.tests.test_permissions": "F14",
    "sitemcp.tests.test_publication": "F15", "sitemcp.tests.test_review_findings": "F15",
    "sitemcp.tests.test_unpublication": "F16", "sitemcp.tests.test_attachments": "F17",
    "sitemcp.tests.test_visibility_compat": "F07",
}
CLASS_AREA = [  # (regex on "module.Class", area) -- first match wins, checked before MODULE_AREA
    (r"Migration", "F21"),
    (r"core\.tests\.(FieldGalleryPage|FieldPhoto|GalleryLayout|MediaFiles)", "F07"),
    (r"core\.tests\.CatalogAdmin", "F10"),
    (r"catalog\..*", "F10"),
    (r"sitemcp\.tests\.test_album", "F18"),
    (r"sitecontent\.tests\.test_expansion", "F20"),
    (r"sitecontent\.", "F19"),
]

# ---------------------------------------------------------------- purpose tags
PURPOSE_RULES = [  # (tag, regex over lower-cased "id + docstrings + assertions + facts")
    ("Migration", r"migration|migrationexecutor|forwards|backwards"),
    ("Concurrency", r"concurren|\brace\b|races|simultaneous|select_for_update|row lock|\bthreads?\b|at_once|in_parallel"),
    ("Authentication", r"oauth|pkce|bearer|access.?token|refresh.?token|signed.?out|sign.?in|anonymous|login|logged|authenticat|\b401\b|session"),
    ("Authorization", r"permission|\bscopes?\b|\broles?\b|forbidden|\b403\b|outsider|stranger|nobody|not.allowed|may.not|superuser|consent|privilege|has_perm|unauthori[sz]ed|denied"),
    ("Security", r"xss|escap|csrf|replay|fingerprint|ssrf|traversal|privacy|private|leak|secret|hmac|signature|turnstile|honeypot|spam|rate.?limit|inject|expire|stale|tamper|immutab|exif|metadata_is_dropped|noindex|x-robots|nosniff|frame|redirect_uri|audience|forbidden_term"),
    ("Performance", r"assertnumqueries|query.count|queries|performance|does_not_grow"),
    ("Database integrity", r"integrityerror|constraint|unique|atomic|rollback|rolled.back|transaction|on_commit|savepoint"),
    ("Data integrity", r"preserv|nothing.is.lost|surviv|is.kept|keeps|unchanged|not.changed|draft|revision|restor|idempoten|exactly.once|no.duplicate|deletes.nothing"),
    ("Validation", r"valid|refus|reject|required|missing|malformed|too.long|too.large|empty|blank|must.be|cannot.be|normali[sz]"),
    ("Error handling", r"\berrors?\b|exception|fails?\b|failure|timeout|unavailable|\b404\b|\b500\b|iserror|raises"),
    ("Compatibility", r"compat|backward|as.before|still.works|legacy|old.token|old.client|exactly.as|flag.off|with.it.off|disabled"),
    ("Regression", r"review_findings|hardening|final_review|final_concurrency|\bqa-\d|finding|regression|\bbug\b"),
    ("Localization", r"arabic|_ar\b|\brtl\b|hreflang|bilingual|translat|language|locale|/ar/|both.languages"),
    ("Accessibility", r"\baria\b|aria-|alt.text|\balt_|heading|focus|tabindex|accessib|landmark|label"),
    ("Rendering", r"template|html|markup|assertcontains|assertnotcontains|renders?|stylesheet|\bcss\b|layout|breadcrumb|page.shows|hero|footer|header"),
]
PRIMARY_ORDER = ["Migration", "Concurrency", "Authentication", "Authorization", "Security", "Performance",
                 "Database integrity", "Data integrity", "Validation", "Error handling", "Compatibility",
                 "Localization", "Accessibility", "Rendering", "Regression", "Functional"]

NEGATIVE = r"refus|reject|denied|cannot|can_not|never|invalid|forbidden|without|\b40[0134]\b|fails?_|_fails|error|not_|_no_|unauthori|outsider|stranger|nobody|blocked|rejected|wrong|bad_|missing|expired|stale|disabled|must_not|may_not|does_not|is_not|isnt|only_when|unknown"
EDGE = r"empty|blank|boundary|limit|too_long|too_large|unicode|zero|twice|duplicate|concurrent|race|simultaneous|idempot|replay|again|already|largest|maximum|minimum|thirty|many|long_|rtl|midnight|overlap|edge|at_once|whitespace|trailing|malformed|mixed"

# ---------------------------------------------------------------- business criticality (never from cost)
P_RUBRIC = {
    "P0": "Critical: a regression would expose private or unapproved content, weaken authentication or authorization, "
          "publish or unpublish without a person's approval, lose or corrupt production data (including migrations), "
          "lose a customer lead, or let search engines index a host that must stay unindexed.",
    "P1": "High: a core business workflow stops working (gallery, albums, catalogue, content proposals, contact "
          "details) without a security or data-loss consequence.",
    "P2": "Medium: presentation, wording, localisation, admin ergonomics or analytics would be wrong but the workflow "
          "still completes.",
    "P3": "Low: design-system hygiene, documentation consistency, or measurement-only checks.",
}
P3_CLASSES = r"DesignSystemTests|DocumentationTests|TemplateHygieneTests|BreadcrumbTests|test_performance|test_expansion_performance|FooterAndMotionTests"
P2_AREAS = {"F01", "F05", "F06"}
P0_AREAS = {"F02", "F13", "F14", "F15", "F16", "F21"}
P0_TAGS = {"Authentication", "Authorization", "Security", "Migration", "Concurrency", "Database integrity"}
PRESENTATION_CLASSES = r"BilingualInterface|ReviewPresentation|TranslatedValidation|Instructions|Layout|HeroPhoto|MenuUsability"

SECURITY_CRITICAL = r"oauth|pkce|token|replay|fingerprint|privacy|consent|scope|audience|redirect_uri|expire|ssrf|traversal|hmac|signature|permission|superuser|privilege|forbidden_term|immutab"


def area_of(module, cls):
    key = module + "." + cls
    for rx, area in CLASS_AREA:
        if re.search(rx, key):
            return area
    return MODULE_AREA.get(module, "F01")


def purposes(text):
    low = text.lower()
    tags = [tag for tag, rx in PURPOSE_RULES if re.search(rx, low)]
    return tags or ["Functional"]


def primary(tags):
    for t in PRIMARY_ORDER:
        if t in tags:
            return t
    return "Functional"


def polarity(method, doc):
    low = (method + " " + doc).lower()
    if re.search(EDGE, low) and not re.search(r"refus|reject|denied|forbidden|cannot", low):
        return "Edge case"
    if re.search(NEGATIVE, low):
        return "Negative"
    return "Positive"


def business_criticality(area, tags, key):
    if re.search(P3_CLASSES, key):
        return "P3"
    if re.search(PRESENTATION_CLASSES, key) and not (set(tags) & {"Authentication", "Authorization"}):
        return "P2"
    if area in P0_AREAS:
        return "P0"
    if set(tags) & P0_TAGS and area not in P2_AREAS:
        return "P0"
    if area == "F03":
        return "P0" if set(tags) & {"Validation", "Security", "Data integrity", "Error handling"} else "P1"
    if area in P2_AREAS:
        return "P1" if set(tags) & {"Security", "Authorization", "Data integrity"} else "P2"
    return "P1"


def security_criticality(tags, text):
    low = text.lower()
    core = set(tags) & {"Authentication", "Authorization", "Security"}
    if core and re.search(SECURITY_CRITICAL, low):
        return "Critical"
    if core:
        return "High"
    if set(tags) & {"Concurrency", "Database integrity", "Migration", "Validation"}:
        return "Medium"
    return "Low"
