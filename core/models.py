import re
import uuid

from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from django.http import Http404
from django.shortcuts import get_object_or_404
from modelcluster.fields import ParentalKey
from wagtail.admin.panels import FieldPanel, FieldRowPanel, InlinePanel, MultiFieldPanel
from wagtail.contrib.routable_page.models import RoutablePageMixin, path
from wagtail.contrib.settings.models import BaseGenericSetting, BaseSiteSetting, register_setting
from wagtail.models import Orderable, Page

from django.conf import settings

from catalog import preview
from catalog.models import Brand, ProductCategory, bi
from .i18n import current_lang, tr


# ---------------------------------------------------------------- settings
@register_setting(icon="site")
class CompanySettings(BaseGenericSetting):
    # `phone`, `phone_display` and `whatsapp` below are legacy columns: kept in the database, no longer
    # edited or read. The public numbers live in ContactNumbers («أرقام التواصل»), the single source.
    legal_name = models.CharField(max_length=120, default="Opal Galaxy Air Condition Trading L.L.C")
    short_name = models.CharField(max_length=60, default="OPAL GALAXY")
    tagline_en = models.CharField(max_length=80, blank=True)
    tagline_ar = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=20, help_text="International format, e.g. +971541981593")
    phone_display = models.CharField(max_length=30, blank=True)
    whatsapp = models.CharField(max_length=20, help_text="Digits only, e.g. 971541981593")
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=200, blank=True)
    hours_short_en = models.CharField(max_length=120, blank=True)
    hours_short_ar = models.CharField(max_length=120, blank=True)
    hours_full_en = models.CharField(max_length=160, blank=True)
    hours_full_ar = models.CharField(max_length=160, blank=True)
    licence_en = models.CharField(max_length=160, blank=True)
    licence_ar = models.CharField(max_length=160, blank=True)
    footer_about_en = models.TextField(blank=True)
    footer_about_ar = models.TextField(blank=True)
    domain_label = models.CharField(max_length=80, blank=True, help_text="Shown in the footer")
    quote_reply_en = models.CharField(max_length=200, blank=True, help_text="Reply-time promise under the form title")
    quote_reply_ar = models.CharField(max_length=200, blank=True)
    facebook_url = models.URLField(blank=True, help_text="Leave empty to show the icon without a link")
    instagram_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    tiktok_url = models.URLField(blank=True)

    panels = [
        MultiFieldPanel([FieldPanel("legal_name"), FieldPanel("short_name"), bi("tagline"),
                         FieldPanel("domain_label")], heading="Company"),
        MultiFieldPanel([FieldPanel("email"), FieldPanel("address")], heading="Contact",
                        help_text="The WhatsApp and call numbers are under Settings → أرقام التواصل."),
        MultiFieldPanel([bi("hours_short"), bi("hours_full"), bi("licence"), bi("footer_about"),
                         bi("quote_reply")], heading="Texts"),
        MultiFieldPanel([FieldPanel("facebook_url"), FieldPanel("instagram_url"), FieldPanel("linkedin_url"),
                         FieldPanel("tiktok_url")], heading="Social media (footer icons)"),
    ]

    def social_links(self):
        return [(name, getattr(self, f"{name}_url")) for name in ("facebook", "instagram", "linkedin", "tiktok")]

    class Meta:
        verbose_name = "Company details"


# ---------------------------------------------------------------- site copy
# ---------------------------------------------------------------- contact numbers
UAE_MOBILE = r"^9715\d{8}$"
uae_mobile = RegexValidator(
    UAE_MOBILE,
    "اكتب الرقم بالصيغة الدولية دون + ودون مسافات: 9715 ثم ثمانية أرقام، مثل 971541981593. "
    "(Digits only: 9715 followed by eight digits, e.g. 971541981593.)")


@register_setting(icon="mobile-alt")
class ContactNumbers(BaseSiteSetting):
    """The only source of the public WhatsApp and call numbers: every button and link reads them here."""
    whatsapp_number = models.CharField("رقم الواتساب", max_length=12, blank=True, validators=[uae_mobile],
                                       help_text="مثال: 971541981593")
    call_number = models.CharField("رقم الاتصال", max_length=12, blank=True, validators=[uae_mobile],
                                   help_text="مثال: 971541981593")
    whatsapp_enabled = models.BooleanField("تفعيل زر الواتساب", default=True,
                                           help_text="عند الإيقاف يختفي زر الواتساب من الموقع كله.")

    panels = [FieldPanel("whatsapp_number"), FieldPanel("call_number"), FieldPanel("whatsapp_enabled")]

    class Meta:
        verbose_name = "أرقام التواصل"
        verbose_name_plural = "أرقام التواصل"

    @classmethod
    def current(cls, request=None):
        """The numbers of the request's site (or the default site). Never raises: a site with no
        record yet, or no site at all, gets empty numbers and so shows no buttons."""
        from wagtail.models import Site
        try:
            site = Site.find_for_request(request) if request is not None else None
            site = site or Site.objects.filter(is_default_site=True).first() or Site.objects.first()
            return cls.for_site(site) if site else cls()
        except Exception:  # noqa: BLE001 — contact buttons must never take a page down
            return cls()

    @property
    def whatsapp_on(self):
        return bool(self.whatsapp_enabled and re.match(UAE_MOBILE, self.whatsapp_number or ""))

    @property
    def call_tel(self):
        """+9715XXXXXXXX for tel: links, or "" until a valid number is saved."""
        return f"+{self.call_number}" if re.match(UAE_MOBILE, self.call_number or "") else ""

    @property
    def call_display(self):
        """+971 5X XXX XXXX, derived from the stored number so the shown text can never disagree with the link."""
        n = self.call_number
        return f"+{n[:3]} {n[3:5]} {n[5:8]} {n[8:]}" if self.call_tel else ""

    @property
    def same_number(self):
        return self.whatsapp_on and self.whatsapp_number == self.call_number


# Short texts shared by every page: menu, buttons, quote section, footer headings.
# (group, field, English default, Arabic default). Defaults fill the texts on first use;
# from then on they are edited in the admin under Settings → Site texts.
SITE_COPY = [
    ("Menu", "nav_products", "Products", "المنتجات"),
    ("Menu", "nav_brands", "Brands", "العلامات التجارية"),
    ("Menu", "nav_contractors", "Contractors", "المقاولون والمشاريع"),
    ("Menu", "nav_services", "Services", "الخدمات"),
    ("Menu", "nav_maintenance", "Maintenance and parts", "الصيانة وقطع الغيار"),
    ("Menu", "nav_duct", "Duct cleaning", "تنظيف مجاري التكييف"),
    ("Menu", "nav_about", "About", "عن الشركة"),
    ("Menu", "nav_contact", "Contact", "تواصل معنا"),
    ("Menu", "nav_quote", "Request a quote", "طلب عرض سعر"),
    ("Quote section", "quote_title", "Request a project quote", "طلب عرض سعر لمشروعكم"),
    ("Quote section", "quote_whatsapp", "Send your BOQ on WhatsApp", "إرسال جدول الكميات عبر واتساب"),
    ("Quote section", "quote_email_label", "Or by email:", "أو عبر البريد الإلكتروني:"),
    ("Quote section", "quote_submit", "Send request", "إرسال الطلب"),
    ("Quote section", "quote_success", "Your request has been sent. Thank you.", "تم إرسال طلبكم، وشكراً لكم."),
    ("Quote section", "quote_error", "Please enter a phone number we can reach you on.",
     "يُرجى إدخال رقم هاتف صحيح للتواصل معكم."),
    ("Quote section", "quote_privacy", "We never share your details.", "لن تتم مشاركة بياناتكم مع أي جهة."),
    ("Footer", "footer_products", "Products", "المنتجات"),
    ("Footer", "footer_brands", "Brands", "العلامات التجارية"),
    ("Footer", "footer_services", "Services", "الخدمات"),
    ("Footer", "footer_contact", "Contact", "تواصل معنا"),
    ("Footer", "footer_hours", "Business hours", "ساعات العمل"),
    ("Footer", "footer_whatsapp", "Chat on WhatsApp", "تواصل عبر واتساب"),
    ("Footer", "footer_faq", "Frequently asked questions", "الأسئلة الشائعة"),
    ("Footer", "footer_privacy", "Privacy Policy", "سياسة الخصوصية"),
    ("Footer", "footer_company", "Company", "الشركة"),
    # {name} is replaced by the category or brand name.
    ("Product pages", "cat_cta", "Request a quote for this equipment", "طلب عرض سعر لهذه المعدات"),
    ("Product pages", "cat_know_title", "Good to know before you order", "ما ينبغي معرفته قبل الطلب"),
    ("Product pages", "cat_brands_title", "Available from these brands", "متوفرة من هذه العلامات التجارية"),
    ("Product pages", "cat_brands_lead",
     "Series and ranges as published by each manufacturer for the Gulf. The quote states the exact model, "
     "capacity and refrigerant.",
     "السلاسل والنطاقات كما تنشرها كل شركة مصنّعة لمنطقة الخليج. يُذكر الطراز الدقيق والسعة ونوع غاز التبريد "
     "في عرض السعر."),
    ("Product pages", "cat_pending", "Ranges and model numbers are confirmed on the quote.",
     "النطاقات والطرازات تؤكَّد في عرض السعر."),
    ("Product pages", "cat_brand_link", "All {name} products", "جميع منتجات {name}"),
    ("Product pages", "cat_other", "Other equipment categories", "فئات معدات أخرى"),
    ("Brand pages", "brand_title", "{name} from Opal Galaxy", "{name} من Opal Galaxy"),
    ("Brand pages", "brand_cta", "Request a {name} quote", "طلب عرض سعر لمنتجات {name}"),
    ("Brand pages", "brand_supply_title", "What we supply from {name}", "ما نورّده من {name}"),
    ("Brand pages", "brand_pending", "Models and capacities are confirmed on the quote.",
     "الطرازات والسعات تؤكَّد في عرض السعر."),
    ("Brand pages", "brand_cat_link", "About this equipment", "عن هذه المعدات"),
    ("Brand pages", "brand_note",
     "Model availability changes by season and by distributor stock. Every quote names the exact model, "
     "capacity, refrigerant and lead time.",
     "يتغير توفر الطرازات بحسب الموسم ومخزون الوكيل. يُحدَّد في كل عرض سعر الطراز الدقيق والسعة ونوع غاز "
     "التبريد ومدة التوريد."),
    ("Brand pages", "brand_other", "Other brands", "علامات تجارية أخرى"),
]


@register_setting(icon="edit")
class SiteCopy(BaseGenericSetting):
    class Meta:
        verbose_name = "Site texts"


for _group, _name, _en, _ar in SITE_COPY:
    SiteCopy.add_to_class(f"{_name}_en", models.CharField(f"{_name} (EN)", max_length=300, default=_en))
    SiteCopy.add_to_class(f"{_name}_ar", models.CharField(f"{_name} (AR)", max_length=300, default=_ar))
SiteCopy.panels = [
    MultiFieldPanel([bi(n) for g, n, _e, _a in SITE_COPY if g == group], heading=group)
    for group in dict.fromkeys(g for g, *_ in SITE_COPY)
]


# ---------------------------------------------------------------- home page
class HomePage(RoutablePageMixin, Page):
    """The home page, plus the product and brand pages served under it."""
    max_count = 1
    parent_page_types = ["wagtailcore.Page"]

    seo_title_en = models.CharField(max_length=160, blank=True)
    seo_title_ar = models.CharField(max_length=160, blank=True)
    meta_description_en = models.TextField(blank=True)
    meta_description_ar = models.TextField(blank=True)

    hero_title_en = models.CharField(max_length=160, help_text="Put *asterisks* around the words to show in the accent colour")
    hero_title_ar = models.CharField(max_length=160, blank=True)
    hero_lead_en = models.TextField(blank=True)
    hero_lead_ar = models.TextField(blank=True)
    hero_image = models.ForeignKey("wagtailimages.Image", null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    hero_eyebrow_en = models.CharField(max_length=120, blank=True, default="HVAC supply · Installation · Project support",
                                       help_text="Small line above the headline")
    hero_eyebrow_ar = models.CharField(max_length=120, blank=True, default="توريد أنظمة التكييف · التركيب · دعم المشاريع")
    hero_image_mobile = models.ForeignKey("wagtailimages.Image", null=True, blank=True, on_delete=models.SET_NULL,
                                          related_name="+", help_text="Optional crop for phones (about 4:3). "
                                                                      "Empty: the main image is used.")
    hero_alt_en = models.CharField(max_length=200, blank=True)
    hero_alt_ar = models.CharField(max_length=200, blank=True)
    hero_caption_en = models.CharField(max_length=120, blank=True)
    hero_caption_ar = models.CharField(max_length=120, blank=True)
    hero_subcaption_en = models.CharField(max_length=120, blank=True)
    hero_subcaption_ar = models.CharField(max_length=120, blank=True)
    hero_cta_primary_en = models.CharField(max_length=80, blank=True, help_text="Button to the equipment section")
    hero_cta_primary_ar = models.CharField(max_length=80, blank=True)
    hero_cta_secondary_en = models.CharField(max_length=80, blank=True, help_text="Button to the quote form")
    hero_cta_secondary_ar = models.CharField(max_length=80, blank=True)

    products_title_en = models.CharField(max_length=120, default="Products")
    products_title_ar = models.CharField(max_length=120, blank=True)
    products_lead_en = models.TextField(blank=True)
    products_lead_ar = models.TextField(blank=True)
    brands_title_en = models.CharField(max_length=120, default="Brands we supply")
    brands_title_ar = models.CharField(max_length=120, blank=True)
    brands_lead_en = models.TextField(blank=True)
    brands_lead_ar = models.TextField(blank=True)
    contractors_title_en = models.CharField(max_length=160, blank=True)
    contractors_title_ar = models.CharField(max_length=160, blank=True)
    contractors_lead_en = models.TextField(blank=True)
    contractors_lead_ar = models.TextField(blank=True)
    contractors_cta_en = models.CharField(max_length=80, blank=True)
    contractors_cta_ar = models.CharField(max_length=80, blank=True)
    contractors_image = models.ForeignKey("wagtailimages.Image", null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="+")
    contractors_image_alt_en = models.CharField(max_length=200, blank=True)
    contractors_image_alt_ar = models.CharField(max_length=200, blank=True)
    services_title_en = models.CharField(max_length=160, blank=True)
    services_title_ar = models.CharField(max_length=160, blank=True)
    services_lead_en = models.TextField(blank=True)
    services_lead_ar = models.TextField(blank=True)
    duct_title_en = models.CharField(max_length=160, blank=True)
    duct_title_ar = models.CharField(max_length=160, blank=True)
    duct_text_en = models.TextField(blank=True)
    duct_text_ar = models.TextField(blank=True)
    duct_cta_en = models.CharField(max_length=80, blank=True)
    duct_cta_ar = models.CharField(max_length=80, blank=True)
    duct_page = models.ForeignKey("wagtailcore.Page", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+", help_text="Empty: the button leads to the quote form")
    install_title_en = models.CharField(max_length=160, blank=True)
    install_title_ar = models.CharField(max_length=160, blank=True)
    install_lead_en = models.TextField(blank=True)
    install_lead_ar = models.TextField(blank=True)
    install_link_en = models.CharField(max_length=200, blank=True, help_text="Link text to the maintenance page")
    install_link_ar = models.CharField(max_length=200, blank=True)
    projects_title_en = models.CharField(max_length=120, blank=True)
    projects_title_ar = models.CharField(max_length=120, blank=True)
    projects_lead_en = models.TextField(blank=True)
    projects_lead_ar = models.TextField(blank=True)
    about_title_en = models.CharField(max_length=120, blank=True)
    about_title_ar = models.CharField(max_length=120, blank=True)
    about_text_en = models.TextField(blank=True, help_text="Blank line between paragraphs")
    about_text_ar = models.TextField(blank=True)
    about_cta_en = models.CharField(max_length=80, blank=True)
    about_cta_ar = models.CharField(max_length=80, blank=True)
    about_page = models.ForeignKey("wagtailcore.Page", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+", help_text="Empty: no button is shown")
    faq_title_en = models.CharField(max_length=120, blank=True)
    faq_title_ar = models.CharField(max_length=120, blank=True)
    faq_lead_en = models.TextField(blank=True)
    faq_lead_ar = models.TextField(blank=True)
    faq_cta_en = models.CharField(max_length=80, blank=True)
    faq_cta_ar = models.CharField(max_length=80, blank=True)
    faq_page = models.ForeignKey("wagtailcore.Page", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="+", help_text="Empty: no button is shown")

    content_panels = Page.content_panels + [
        MultiFieldPanel([bi("hero_eyebrow"), bi("hero_title"), bi("hero_lead"), FieldPanel("hero_image"),
                         FieldPanel("hero_image_mobile"), bi("hero_alt"),
                         bi("hero_caption"), bi("hero_subcaption"), bi("hero_cta_primary"),
                         bi("hero_cta_secondary")], heading="Hero"),
        InlinePanel("highlights", heading="Highlights under the hero", label="Highlight"),
        InlinePanel("facts", heading="Facts (kept for reference; not shown on the home page)", label="Fact"),
        MultiFieldPanel([bi("products_title"), bi("products_lead")], heading="Products section"),
        MultiFieldPanel([bi("brands_title"), bi("brands_lead")], heading="Brands section"),
        MultiFieldPanel([bi("contractors_title"), bi("contractors_lead"), bi("contractors_cta"),
                         FieldPanel("contractors_image"), bi("contractors_image_alt")],
                        heading="Contractors section"),
        InlinePanel("contractor_points", heading="Contractor points", label="Point"),
        MultiFieldPanel([bi("services_title"), bi("services_lead")], heading="Services section"),
        InlinePanel("services", heading="Services", label="Service"),
        MultiFieldPanel([bi("duct_title"), bi("duct_text"), bi("duct_cta"), FieldPanel("duct_page")],
                        heading="Duct cleaning feature"),
        MultiFieldPanel([bi("install_title"), bi("install_lead"), bi("install_link")], heading="Installation section"),
        InlinePanel("install_steps", heading="Installation steps", label="Step"),
        MultiFieldPanel([bi("projects_title"), bi("projects_lead")], heading="Gallery section"),
        MultiFieldPanel([bi("about_title"), bi("about_text"), bi("about_cta"), FieldPanel("about_page")],
                        heading="About"),
        MultiFieldPanel([bi("faq_title"), bi("faq_lead"), bi("faq_cta"), FieldPanel("faq_page")],
                        heading="FAQ section"),
        InlinePanel("faqs", heading="Questions", label="Question"),
    ]
    promote_panels = Page.promote_panels + [
        MultiFieldPanel([bi("seo_title"), bi("meta_description")], heading="Bilingual SEO"),
    ]

    HOME_GALLERY_LIMIT = 8

    def approved_gallery(self):
        """Photos a visitor may see: approved field photos, manual order first, then newest."""
        return FieldPhoto.objects.filter(approved_for_publication=True)

    def home_gallery(self):
        """Up to eight approved photos explicitly marked "Show on homepage", in their homepage order."""
        photos = (self.approved_gallery().filter(show_on_homepage=True).select_related("image")
                  .order_by("home_order", models.F("sort_order").asc(nulls_last=True), "-created", "-pk"))
        return list(photos[:self.HOME_GALLERY_LIMIT])

    def home_faqs(self):
        """Questions shown on the home page; every question stays on the FAQ page."""
        return [f for f in self.faqs.all() if f.featured]

    def about_paragraphs(self):
        return [p.strip() for p in tr(self, "about_text").split("\n\n") if p.strip()]

    @path("")
    def home(self, request):
        return self.render(request, context_overrides={"page_kind": "home"})

    @staticmethod
    def _draft_context(request, kind, slug):
        """Draft copy for review: only where a draft exists, only with ?draft=1, only for a reviewer.
        Anyone else asking for ?draft=1 gets a 404, the same whether a draft exists or not."""
        if request.GET.get("draft") == "1":
            if not preview.may_preview(request):
                raise Http404
            demo = preview.demo_for(kind, slug, current_lang())
            if demo:
                return {"draft_mode": True, "demo": demo}
        return {"draft_mode": False, "demo": {}}

    def render(self, request, *args, **kwargs):
        response = super().render(request, *args, **kwargs)
        if (kwargs.get("context_overrides") or {}).get("draft_mode"):
            response["Cache-Control"] = "private, no-store"   # a reviewer's preview is never cached or shared
            response["X-Robots-Tag"] = "noindex, nofollow"
        elif not response.has_header("Cache-Control"):
            response["Cache-Control"] = "no-cache"            # pages are revalidated, so withdrawn photos never linger
        return response

    @path("products/<slug:slug>/")
    def product(self, request, slug):
        category = get_object_or_404(ProductCategory.objects.live(), slug=slug)
        return self.render(request, template="catalog/category.html", context_overrides={
            **self._draft_context(request, "category", category.slug),
            "page_kind": "category", "category": category,
            "supplies": category.supplies.select_related("brand").order_by("brand__sort_order"),
            "all_categories": ProductCategory.objects.live(),
        })

    @path("brands/<slug:slug>/")
    def brand(self, request, slug):
        brand = get_object_or_404(Brand, slug=slug)
        supplies = brand.live_supplies().select_related("category").order_by("category__sort_order")
        return self.render(request, template="catalog/brand.html", context_overrides={
            **self._draft_context(request, "brand", brand.slug),
            "page_kind": "brand", "brand": brand, "supplies": supplies,
            "all_brands": Brand.objects.all(),
        })


class _Bi(Orderable):
    class Meta:
        abstract = True
        ordering = ["sort_order"]


class HomeFact(_Bi):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="facts")
    title_en = models.CharField(max_length=120)
    title_ar = models.CharField(max_length=120, blank=True)
    text_en = models.CharField(max_length=200, blank=True)
    text_ar = models.CharField(max_length=200, blank=True)
    panels = [bi("title"), bi("text")]


class ContractorPoint(_Bi):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="contractor_points")
    title_en = models.CharField(max_length=120)
    title_ar = models.CharField(max_length=120, blank=True)
    text_en = models.CharField(max_length=240, blank=True)
    text_ar = models.CharField(max_length=240, blank=True)
    panels = [bi("title"), bi("text")]


SERVICE_ICONS = [
    ("supply", "Equipment supply"), ("install", "Installation"), ("parts", "Maintenance and spare parts"),
    ("duct-cleaning", "Duct cleaning"), ("quote", "Project quotations"), ("project", "Project support"),
]


class HomeHighlight(_Bi):
    """Short service highlight shown under the hero."""
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="highlights")
    icon = models.CharField(max_length=20, choices=SERVICE_ICONS, blank=True)
    title_en = models.CharField(max_length=80)
    title_ar = models.CharField(max_length=80, blank=True)
    panels = [FieldPanel("icon"), bi("title")]


class HomeService(_Bi):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="services")
    icon = models.CharField(max_length=20, choices=SERVICE_ICONS, blank=True)
    title_en = models.CharField(max_length=120)
    title_ar = models.CharField(max_length=120, blank=True)
    text_en = models.CharField(max_length=240, blank=True)
    text_ar = models.CharField(max_length=240, blank=True)
    link_page = models.ForeignKey("wagtailcore.Page", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+", help_text="Empty: the card is not a link")
    panels = [FieldPanel("icon"), bi("title"), bi("text"), FieldPanel("link_page")]


class InstallStep(_Bi):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="install_steps")
    title_en = models.CharField(max_length=120)
    title_ar = models.CharField(max_length=120, blank=True)
    text_en = models.CharField(max_length=240, blank=True)
    text_ar = models.CharField(max_length=240, blank=True)
    panels = [bi("title"), bi("text")]


class GalleryCategory(models.Model):
    """A group of gallery photos (for example installations or maintenance). Created and edited in the admin."""
    name_en = models.CharField("Name (EN)", max_length=80)
    name_ar = models.CharField("Name (AR)", max_length=80, blank=True)
    slug = models.SlugField(unique=True, help_text="Used in the gallery address, e.g. installations")
    sort_order = models.PositiveIntegerField(default=0, help_text="Lower numbers come first")

    panels = [bi("name"), FieldRowPanel([FieldPanel("slug"), FieldPanel("sort_order")])]

    class Meta:
        ordering = ["sort_order", "name_en"]
        verbose_name = "Gallery category"
        verbose_name_plural = "Gallery categories"

    def __str__(self):
        return self.name_en

    @classmethod
    def with_approved_photos(cls):
        """Only categories that have at least one approved photo are offered to visitors."""
        return cls.objects.filter(field_photos__approved_for_publication=True).distinct()


class FieldPhoto(models.Model):
    """One field photograph, managed on its own under Field gallery in the admin.

    The file lives once, in Wagtail Images; this record adds the bilingual texts, the category and
    the publication controls. legacy_item_id is the id a photo had in the former home page gallery.
    """
    image = models.ForeignKey("wagtailimages.Image", on_delete=models.PROTECT, related_name="+")
    alt_en = models.CharField("Alt text (EN)", max_length=200, blank=True,
                              help_text="What the photo shows, for screen readers and search engines")
    alt_ar = models.CharField("Alt text (AR)", max_length=200, blank=True)
    title_en = models.CharField("Title (EN)", max_length=120, blank=True)
    title_ar = models.CharField("Title (AR)", max_length=120, blank=True)
    caption_en = models.CharField("Caption (EN)", max_length=200, blank=True)
    caption_ar = models.CharField("Caption (AR)", max_length=200, blank=True)
    category = models.ForeignKey("core.GalleryCategory", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="field_photos")
    approved_for_publication = models.BooleanField(
        "Approved for publication", default=False,
        help_text="The photo appears on the site only when this is ticked. Tick it after checking that the "
                  "photo shows no identifiable face or vehicle number plate, or that permission was given "
                  "or the photo was redacted.")
    featured = models.BooleanField("Featured photo", default=False,
                                   help_text="Shown larger in the gallery. Only the first two featured photos lead.")
    show_on_homepage = models.BooleanField(
        "Show on homepage", default=False,
        help_text="The home page shows up to eight approved photos that have this ticked.")
    home_order = models.PositiveIntegerField("Homepage order", default=0, help_text="Lower numbers come first on the home page")
    sort_order = models.IntegerField(
        "Manual order", null=True, blank=True,
        help_text="Optional. Photos with a number come first, lowest first; the rest follow, newest first.")
    created = models.DateTimeField(default=timezone.now, editable=False)
    updated = models.DateTimeField(auto_now=True)
    legacy_item_id = models.PositiveIntegerField(
        null=True, blank=True, unique=True, editable=False,
        help_text="The id this photo had in the former home page gallery, if any")

    panels = [
        FieldPanel("image"),
        bi("alt"), bi("title"), bi("caption"),
        FieldRowPanel([FieldPanel("category"), FieldPanel("featured")]),
        FieldRowPanel([FieldPanel("show_on_homepage"), FieldPanel("home_order")]),
        FieldPanel("sort_order"),
        FieldPanel("approved_for_publication", permission="core.approve_fieldphoto"),
    ]

    class Meta:
        ordering = [models.F("sort_order").asc(nulls_last=True), "-created", "-pk"]
        verbose_name = "Field photo"
        verbose_name_plural = "Field photos"
        permissions = [("approve_fieldphoto", "Can approve field photos for publication")]

    def __str__(self):
        return self.title_en or self.alt_en or self.image.title

    def thumbnail(self):
        return self.image.get_rendition("fill-96x96|format-webp").img_tag({"loading": "lazy"})
    thumbnail.short_description = "Photo"


class FaqItem(_Bi):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name="faqs")
    question_en = models.CharField(max_length=200)
    question_ar = models.CharField(max_length=200, blank=True)
    answer_en = models.TextField()
    answer_ar = models.TextField(blank=True)
    featured = models.BooleanField("Show on the home page", default=True)
    panels = [bi("question"), bi("answer"), FieldPanel("featured")]


# ---------------------------------------------------------------- service page
class ServicePage(Page):
    parent_page_types = ["core.HomePage"]
    subpage_types = []

    title_en = models.CharField(max_length=160)
    title_ar = models.CharField(max_length=160, blank=True)
    lead_en = models.TextField(blank=True)
    lead_ar = models.TextField(blank=True)
    cta_en = models.CharField(max_length=120, blank=True)
    cta_ar = models.CharField(max_length=120, blank=True)
    list_title_en = models.CharField(max_length=120, blank=True)
    list_title_ar = models.CharField(max_length=120, blank=True)
    form_value = models.CharField(max_length=40, default="maintenance",
                                  help_text="Value pre-selected in the quote form on this page")
    form_label_en = models.CharField(max_length=80, blank=True, help_text="Name of this service in the quote form")
    form_label_ar = models.CharField(max_length=80, blank=True)
    icon = models.CharField(max_length=20, choices=SERVICE_ICONS, default="parts",
                            help_text="Shown in the heading panel when there is no photo")
    hero_image = models.ForeignKey(
        "wagtailimages.Image", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        verbose_name="Heading photo",
        help_text="Optional. Fills the panel beside the page heading at 4:3, cropped around the image's "
                  "focal point. At least 640×480 px (1600×1200 recommended); a smaller image is not "
                  "used and the icon stays.")

    content_panels = Page.content_panels + [
        bi("title"), bi("lead"), bi("cta"), bi("list_title"), FieldPanel("form_value"), bi("form_label"),
        FieldRowPanel([FieldPanel("hero_image"), FieldPanel("icon")]),
        InlinePanel("items", heading="What is covered", label="Item"),
    ]

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ctx["page_kind"] = "service"
        return ctx


class ServiceItem(_Bi):
    page = ParentalKey(ServicePage, on_delete=models.CASCADE, related_name="items")
    title_en = models.CharField(max_length=120)
    title_ar = models.CharField(max_length=120, blank=True)
    text_en = models.TextField(blank=True)
    text_ar = models.TextField(blank=True)
    panels = [bi("title"), bi("text")]


# ---------------------------------------------------------------- content pages
CONTENT_KINDS = [
    ("text", "Text only (About, Privacy Policy)"),
    ("faq", "Text, then every question from the home page"),
    ("contact", "Text, then the company's contact details"),
    ("gallery", "Text, then the gallery of approved photos"),
]


class ContentPage(Page):
    """A simple bilingual page: heading, lead and titled text sections."""
    parent_page_types = ["core.HomePage"]
    subpage_types = []

    kind = models.CharField(max_length=10, choices=CONTENT_KINDS, default="text")
    title_en = models.CharField(max_length=160)
    title_ar = models.CharField(max_length=160, blank=True)
    lead_en = models.TextField(blank=True)
    lead_ar = models.TextField(blank=True)
    show_quote_form = models.BooleanField(default=True, help_text="Show the quote form at the bottom of the page")

    content_panels = Page.content_panels + [
        FieldPanel("kind"), bi("title"), bi("lead"), FieldPanel("show_quote_form"),
        InlinePanel("sections", heading="Sections", label="Section"),
    ]

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ctx["page_kind"] = "content"
        if self.kind == "faq":
            home = HomePage.objects.live().first()
            ctx["faqs"] = home.faqs.all() if home else []
        if self.kind == "gallery":
            ctx.update(self.gallery_context(request.GET.get("category", ""), request.GET.get("page", 1)))
        return ctx

    def text_sections(self):
        """Sections that have something to show. A section left blank in the editor draws nothing,
        so a page without text (the gallery, for one) gets no empty band under its heading."""
        return [s for s in self.sections.all()
                if any((getattr(s, f) or "").strip() for f in ("heading_en", "heading_ar", "body_en", "body_ar"))]

    GALLERY_LEADS = 2
    GALLERY_PAGE_SIZE = 24

    @classmethod
    def gallery_context(cls, category_slug="", page_number=1):
        """One page of approved field photos, optionally narrowed to one category.

        Only the requested page is read from the database. On the first page up to two featured
        photos lead the grid; a single featured photo is paired with the next photo so the leading
        row is never lopsided, and with no featured photo the grid is uniform.
        """
        from django.core.paginator import Paginator
        approved = FieldPhoto.objects.filter(approved_for_publication=True)
        categories = list(GalleryCategory.with_approved_photos())
        active = next((c for c in categories if c.slug == category_slug), None)
        if active:
            approved = approved.filter(category=active)
        approved = approved.select_related("image").prefetch_related("image__renditions")
        page = Paginator(approved, cls.GALLERY_PAGE_SIZE).get_page(page_number)
        photos = list(page.object_list)
        leads = []
        if page.number == 1:
            leads = list(approved.filter(featured=True)[:cls.GALLERY_LEADS])
            if len(leads) == 1:
                partner = next((g for g in photos if g.pk != leads[0].pk), None)
                leads += [partner] if partner else []
        lead_ids = {g.pk for g in leads}
        rest = [g for g in photos if g.pk not in lead_ids]
        for g in leads:
            g.is_lead = True
        return {"photos": leads + rest, "gallery_categories": categories, "active_category": active,
                "gallery_page": page}

    def serve(self, request, *args, **kwargs):
        response = super().serve(request, *args, **kwargs)
        if self.kind == "gallery":
            response["Cache-Control"] = "no-cache"   # always revalidated: a photo whose approval is withdrawn is gone at once
        return response


class ContentSection(_Bi):
    page = ParentalKey(ContentPage, on_delete=models.CASCADE, related_name="sections")
    heading_en = models.CharField(max_length=160, blank=True)
    heading_ar = models.CharField(max_length=160, blank=True)
    body_en = models.TextField(blank=True, help_text="Blank line between paragraphs. A line starting with - is a list item.")
    body_ar = models.TextField(blank=True)
    panels = [bi("heading"), bi("body")]

    def blocks(self):
        """[("p", text) | ("ul", [items])] for the current language."""
        out = []
        for chunk in tr(self, "body").replace("\r", "").split("\n\n"):
            lines = [ln.strip() for ln in chunk.split("\n") if ln.strip()]
            if not lines:
                continue
            if all(ln.startswith("- ") for ln in lines):
                out.append(("ul", [ln[2:] for ln in lines]))
            else:
                out.append(("p", " ".join(lines)))
        return out


# ---------------------------------------------------------------- attribution and click log
class Attribution(models.Model):
    """Where a visitor came from. First touch of the browser session (landing page, referrer, campaign
    parameters) plus the page they were on. Sent by the browser, so it is cleaned and never trusted."""
    page_url = models.CharField(max_length=500, blank=True)
    landing_url = models.CharField(max_length=500, blank=True)
    referrer = models.CharField(max_length=500, blank=True)
    utm_source = models.CharField(max_length=150, blank=True)
    utm_medium = models.CharField(max_length=150, blank=True)
    utm_campaign = models.CharField(max_length=150, blank=True)
    utm_term = models.CharField(max_length=150, blank=True)
    utm_content = models.CharField(max_length=150, blank=True)
    gclid = models.CharField(max_length=200, blank=True)

    ATTRIBUTION_FIELDS = ("page_url", "landing_url", "referrer", "utm_source", "utm_medium", "utm_campaign",
                          "utm_term", "utm_content", "gclid")

    class Meta:
        abstract = True


class ClickLog(Attribution):
    """One click on a WhatsApp or call button. The conversation itself never passes through the site."""
    CHANNELS = [("whatsapp", "WhatsApp"), ("call", "Call")]
    channel = models.CharField(max_length=10, choices=CHANNELS)
    # ref_code and session_id only tie a click to a WhatsApp message or a later request.
    # They are made in the browser: not secrets, not proof of anything, and not guaranteed unique.
    ref_code = models.CharField(max_length=5)
    session_id = models.CharField(max_length=36)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "click"
        verbose_name_plural = "click log"
        indexes = [models.Index(fields=["session_id", "ref_code", "channel", "created_at"], name="clicklog_dedupe"),
                   models.Index(fields=["ip", "created_at"], name="clicklog_ip_cap"),
                   models.Index(fields=["created_at"], name="clicklog_created")]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} · {self.channel} · #{self.ref_code}"


# ---------------------------------------------------------------- leads (quote requests)
class Lead(Attribution):
    """One request sent through the quote form. Only the phone number is required.

    The table is the former QuoteRequest table: its rows are all kept. Rows from before the
    notification pipeline have the status "legacy" and are never sent to the webhook."""
    PENDING, SENT, LEGACY = "pending", "sent", "legacy"
    STATUSES = [(PENDING, "Pending"), (SENT, "Sent"), (LEGACY, "Legacy (before notifications)")]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False,
                            help_text="Sent to the webhook as the Idempotency-Key")
    created_at = models.DateTimeField(default=timezone.now)
    name = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=40, help_text="UAE mobile, stored as 9715XXXXXXXX")
    customer_type = models.CharField(max_length=20, blank=True)
    # product and brand are what the customer chose in the form; page_product and page_brand are what
    # the page they sent it from is about, worked out on the server from the page address.
    product = models.CharField(max_length=120, blank=True)
    brand = models.CharField(max_length=80, blank=True)
    page_product = models.CharField(max_length=120, blank=True)
    page_brand = models.CharField(max_length=80, blank=True)
    quantity = models.PositiveIntegerField(null=True, blank=True)
    emirate = models.CharField(max_length=40, blank=True)
    installation = models.BooleanField(null=True, blank=True, help_text="Yes: supply and install. No: supply only")
    notes = models.TextField(blank=True)
    language = models.CharField(max_length=2, blank=True, default="en")
    # Correlation only (made in the browser): the same code ends the WhatsApp message of that page view.
    ref_code = models.CharField(max_length=5, blank=True)
    session_id = models.CharField(max_length=36, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    notification_status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    notified_at = models.DateTimeField(null=True, blank=True, help_text="When the webhook accepted it")
    forwarded = models.BooleanField(default=False, editable=False,
                                    help_text="Legacy: sent by the old, unsigned forwarder")

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["phone", "created_at"], name="lead_phone_recent"),
                   models.Index(fields=["ip", "created_at"], name="lead_ip_recent")]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} · {self.name or self.phone} · {self.product or '-'}"


class DuplicateAttempt(models.Model):
    """A request from a phone number that already sent one in the last hour: recorded, not saved as a lead."""
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL, related_name="duplicate_attempts",
                             help_text="The request this one repeated")
    phone = models.CharField(max_length=40)
    page_url = models.CharField(max_length=500, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["ip", "created_at"], name="dupattempt_ip_recent")]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} · {self.phone}"


# ---------------------------------------------------------------- field gallery uploads
FIELD_GALLERY_COLLECTION = "Field gallery"


def field_gallery_collection(create=False):
    """The image collection that holds field photographs, kept apart from product and brand images."""
    from wagtail.models import Collection
    found = Collection.objects.filter(name=FIELD_GALLERY_COLLECTION).first()
    if found is None and create:
        found = Collection.get_first_root_node().add_child(name=FIELD_GALLERY_COLLECTION)
    return found


def photo_for_uploaded_image(sender, instance, **kwargs):
    """Every image placed in the Field gallery collection gets one field photo, unapproved.

    This is what makes Wagtail's own multi-file upload the gallery's bulk upload: nothing is
    published by uploading, and an image never gets a second photo.
    """
    if kwargs.get("raw"):
        return
    collection = field_gallery_collection()
    if collection and instance.collection_id == collection.pk and not FieldPhoto.objects.filter(image=instance).exists():
        FieldPhoto.objects.create(image=instance)


def _connect_upload_signal():
    from django.db.models.signals import post_save
    from wagtail.images import get_image_model
    post_save.connect(photo_for_uploaded_image, sender=get_image_model(), dispatch_uid="field-photo-for-upload")


_connect_upload_signal()
