import datetime
import re
import uuid

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.http import Http404
from django.shortcuts import get_object_or_404
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import (FieldPanel, FieldRowPanel, InlinePanel, MultiFieldPanel,
                                  MultipleChooserPanel, ObjectList, TabbedInterface)
from wagtail.contrib.routable_page.models import RoutablePageMixin, path
from wagtail.contrib.settings.models import BaseGenericSetting, BaseSiteSetting, register_setting
from wagtail.models import Orderable, Page

from django.conf import settings

from catalog import preview
from catalog.models import Brand, ProductCategory, bi
from .i18n import current_lang, tr
from .video import media_problem, mmss, video_url


# ---------------------------------------------------------------- settings
@register_setting(icon="site")
class CompanySettings(BaseGenericSetting):
    """Who the company is. Everything a visitor uses to reach it — numbers, email, address and
    working hours — moved to ContactNumbers («إعدادات التواصل · Contact settings») in core 0017-0019."""
    legal_name = models.CharField(max_length=120, default="Opal Galaxy Air Condition Trading L.L.C")
    short_name = models.CharField(max_length=60, default="OPAL GALAXY")
    tagline_en = models.CharField(max_length=80, blank=True)
    tagline_ar = models.CharField(max_length=80, blank=True)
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
                         FieldPanel("domain_label")], heading="Company",
                        help_text="The numbers, email, address and working hours are under "
                                  "Settings → إعدادات التواصل · Contact settings."),
        MultiFieldPanel([bi("licence"), bi("footer_about"), bi("quote_reply")], heading="Texts"),
        MultiFieldPanel([FieldPanel("facebook_url"), FieldPanel("instagram_url"), FieldPanel("linkedin_url"),
                         FieldPanel("tiktok_url")], heading="Social media (footer icons)"),
    ]

    def social_links(self):
        return [(name, getattr(self, f"{name}_url")) for name in ("facebook", "instagram", "linkedin", "tiktok")]

    class Meta:
        verbose_name = "Company details"


# ---------------------------------------------------------------- site copy
# ---------------------------------------------------------------- contact settings
# The shape of the numbers already stored when this setting held UAE mobiles only. Kept so that
# call_display can go on grouping those numbers exactly as it always has.
UAE_MOBILE = r"^9715\d{8}$"
# Any international number, digits only and without the leading +, as E.164 writes it: a country
# code that cannot start with 0, then the national number, 8 to 15 digits in all. Landlines
# (97143551234) pass as readily as mobiles (971541981593). Digits only is not cosmetic: the page
# script builds https://wa.me/<number> straight from the stored value.
INTL_NUMBER = r"^[1-9]\d{7,14}$"
intl_number = RegexValidator(
    INTL_NUMBER,
    "اكتب الرقم بالصيغة الدولية بأرقام فقط، دون علامة + ودون صفر أو مسافات: رمز الدولة ثم الرقم، "
    "مثل 971541981593 للجوال أو 97143551234 للهاتف الأرضي. "
    "(Digits only, international format without +: country code then the number, "
    "e.g. 971541981593 or 97143551234.)")

# Saturday first, the working week as the UAE reads it. The stored value is this index, never a
# weekday name, so the order is the same in the admin, on the site and in the structured data.
WEEKDAYS = [(0, _("Saturday")), (1, _("Sunday")), (2, _("Monday")), (3, _("Tuesday")),
            (4, _("Wednesday")), (5, _("Thursday")), (6, _("Friday"))]
# Python counts Monday 0 … Sunday 6; this setting counts Saturday 0 … Friday 6.
PY_WEEKDAY_TO_INDEX = {0: 2, 1: 3, 2: 4, 3: 5, 4: 6, 5: 0, 6: 1}
# schema.org day names, for openingHoursSpecification. Never translated: they are identifiers.
SCHEMA_DAYS = {0: "Saturday", 1: "Sunday", 2: "Monday", 3: "Tuesday", 4: "Wednesday",
               5: "Thursday", 6: "Friday"}

LTR = {"dir": "ltr", "class": "opal-ltr"}   # numbers, addresses and links stay readable in the Arabic admin


def bi_named(name):
    """Like catalog.models.bi, but keeping each field's own label instead of the field name.

    The settings an editor opens every week deserve their written labels («ملخص أوقات العمل (EN)»)
    rather than "hours_short (EN)"; the older panels keep bi() and are untouched."""
    return FieldRowPanel([FieldPanel(f"{name}_en"), FieldPanel(f"{name}_ar")])


@register_setting(icon="mobile-alt")
class ContactNumbers(ClusterableModel, BaseSiteSetting):
    """The one source of every public contact detail: the numbers, the email, the office address
    and the working hours. Every button, link and structured-data block on the site reads it here.

    The class name is unchanged on purpose. It carries the permission codename
    (`core.change_contactnumbers`, granted to the Admin group in migration 0015) and the admin
    address, so renaming the model would quietly take Omar's own access away.
    """
    call_number = models.CharField("رقم الاتصال · Telephone", max_length=15, blank=True,
                                   validators=[intl_number], help_text="مثال: 971541981593")
    whatsapp_number = models.CharField("رقم الواتساب · WhatsApp", max_length=15, blank=True,
                                       validators=[intl_number], help_text="مثال: 971541981593")
    whatsapp_enabled = models.BooleanField("تفعيل زر الواتساب", default=True,
                                           help_text="عند الإيقاف يختفي زر الواتساب من الموقع كله.")
    email = models.EmailField("البريد الإلكتروني · Email", blank=True)
    address_en = models.CharField("العنوان (EN)", max_length=200, blank=True)
    address_ar = models.CharField("العنوان (AR)", max_length=200, blank=True,
                                  help_text="يُترك فارغاً إلى أن يُكتب العنوان بالعربية؛ عندها يظهر العنوان الإنجليزي.")
    google_maps_url = models.URLField("رابط خرائط جوجل · Google Maps", blank=True,
                                      help_text="عند تعبئته يصبح العنوان رابطاً. اتركه فارغاً ليظهر العنوان نصاً.")

    # The summary is editorial and permanent: Omar writes it, and nothing here ever rewrites or
    # clears it. It is the only form of the working hours the footer shows.
    hours_short_en = models.CharField("ملخص أوقات العمل (EN)", max_length=120, blank=True,
                                      help_text="سطر واحد مختصر، مثل: Saturday – Thursday 8:00 – 18:00")
    hours_short_ar = models.CharField("ملخص أوقات العمل (AR)", max_length=120, blank=True)
    mark_summary_reviewed = models.BooleanField(
        "تمت مراجعة الملخص · Mark as reviewed", default=False,
        help_text="ضع العلامة واحفظ لتأكيد أن الملخص ما زال صحيحاً بعد تعديل الجدول الأسبوعي، "
                  "دون تغيير نصه. تُزال العلامة تلقائياً بعد الحفظ.")
    working_hours_note_en = models.TextField("ملاحظات وعطلات (EN)", blank=True,
                                             help_text="اختياري، مثل العطل الرسمية أو دوام رمضان.")
    working_hours_note_ar = models.TextField("ملاحظات وعطلات (AR)", blank=True)

    # Set by save(): when the weekly schedule last changed, and when the summary was last written
    # or confirmed. Together they drive the reminder; neither is edited by hand.
    schedule_changed_at = models.DateTimeField(null=True, blank=True, editable=False)
    summary_reviewed_at = models.DateTimeField(null=True, blank=True, editable=False)

    contact_panels = [
        FieldPanel("call_number", widget=forms.TextInput(attrs=LTR)),
        FieldPanel("whatsapp_number", widget=forms.TextInput(attrs=LTR)),
        FieldPanel("whatsapp_enabled"),
        FieldPanel("email", widget=forms.EmailInput(attrs=LTR)),
        FieldRowPanel([FieldPanel("address_en", widget=forms.TextInput(attrs=LTR)),
                       FieldPanel("address_ar")]),  # labels come from the fields themselves
        FieldPanel("google_maps_url", widget=forms.URLInput(attrs=LTR)),
    ]
    hours_panels = [
        MultiFieldPanel([bi_named("hours_short"), FieldPanel("mark_summary_reviewed")],
                        heading="ملخص أوقات العمل · Working hours summary",
                        help_text="هذا النص وحده هو ما يظهر في الفوتر. يُكتب يدوياً ولا يُولَّد من الجدول."),
        InlinePanel("working_hours", heading="الجدول الأسبوعي · Weekly schedule", label="يوم · Day",
                    max_num=7, help_text="يظهر في صفحة «تواصل معنا» وفي بيانات الموقع المنظمة (JSON-LD). "
                                         "اليوم الواحد لا يتكرر."),
        MultiFieldPanel([bi_named("working_hours_note")], heading="ملاحظات وعطلات · Notes and holidays"),
    ]
    edit_handler = TabbedInterface([
        ObjectList(contact_panels, heading="بيانات التواصل · Contact details"),
        ObjectList(hours_panels, heading="أوقات العمل · Working hours"),
    ])

    class Meta:
        verbose_name = "إعدادات التواصل · Contact settings"
        verbose_name_plural = "إعدادات التواصل · Contact settings"

    # ------------------------------------------------------------ loading
    @classmethod
    def current(cls, request=None):
        """The contact settings of the request's site (or the default site). Never raises: a site
        with no record yet, or no site at all, gets empty values and so shows no buttons."""
        from wagtail.models import Site
        try:
            site = Site.find_for_request(request) if request is not None else None
            site = site or Site.objects.filter(is_default_site=True).first() or Site.objects.first()
            return cls.for_site(site) if site else cls()
        except Exception:  # noqa: BLE001 — contact buttons must never take a page down
            return cls()

    # ------------------------------------------------------------ numbers, email, address
    @property
    def whatsapp_on(self):
        return bool(self.whatsapp_enabled and re.match(INTL_NUMBER, self.whatsapp_number or ""))

    @property
    def call_tel(self):
        """+<number> for tel: links, or "" until a valid number is saved."""
        return f"+{self.call_number}" if re.match(INTL_NUMBER, self.call_number or "") else ""

    @property
    def call_display(self):
        """The number as it is shown, derived from the stored digits so the text can never disagree
        with the link. UAE mobiles and landlines are grouped the way they are read locally; any
        other country is shown as +<digits>, which is always correct if not idiomatic."""
        n = self.call_number
        if not self.call_tel:
            return ""
        if re.match(UAE_MOBILE, n):
            return f"+{n[:3]} {n[3:5]} {n[5:8]} {n[8:]}"          # +971 54 198 1593
        if n.startswith("971") and len(n) == 11:
            return f"+971 {n[3]} {n[4:7]} {n[7:]}"                 # +971 4 355 1234
        return f"+{n}"

    @property
    def same_number(self):
        return self.whatsapp_on and self.whatsapp_number == self.call_number

    @property
    def wa_link(self):
        """https://wa.me/<digits>, or "" when there is no usable number. The buttons on the site
        build their own address at the moment of the click; this is for anything that cannot."""
        return f"https://wa.me/{self.whatsapp_number}" if self.whatsapp_on else ""

    @property
    def mailto_link(self):
        return f"mailto:{self.email}" if self.email else ""

    @property
    def maps_link(self):
        return self.google_maps_url or ""

    @property
    def address(self):
        """The address in the page language, falling back to English, as every other text does."""
        return tr(self, "address")

    @property
    def address_dir_class(self):
        """"ltr" while the English address is what is on screen, "" once an Arabic one is being
        shown on an Arabic page, so a Latin address stays readable inside an RTL column and an
        Arabic one is not forced the wrong way round."""
        return "" if (current_lang() == "ar" and self.address_ar) else "ltr"

    # ------------------------------------------------------------ working hours
    _schedule_cache = None

    def schedule(self):
        """The weekly schedule, Saturday first. Empty while nothing has been entered.

        Held for the life of this object, which is one request: a contact page asks for the
        schedule once per row it draws, and one query is enough for all of them. save() drops it."""
        if self._schedule_cache is None:
            self._schedule_cache = list(self.working_hours.all()) if self.pk else []
        return self._schedule_cache

    @property
    def hours_known(self):
        return bool(self.schedule())

    @property
    def hours_summary(self):
        """The editorial one-line summary in the page language, English as the fallback."""
        return tr(self, "hours_short")

    @property
    def hours_note(self):
        return tr(self, "working_hours_note")

    @staticmethod
    def _now(now=None):
        return now or timezone.localtime()

    @property
    def today_weekday(self):
        """Today in this setting's own weekday numbering (Saturday 0 … Friday 6)."""
        return PY_WEEKDAY_TO_INDEX[self._now().weekday()]

    def today_hours(self, now=None):
        """The row for today, or None when today has no row (an incomplete schedule stays unknown)."""
        index = PY_WEEKDAY_TO_INDEX[self._now(now).weekday()]
        return next((row for row in self.schedule() if row.weekday == index), None)

    def open_now(self, now=None):
        """True, False, or None when it cannot be known.

        None is returned whenever the schedule is missing or says nothing about today, so a site
        whose hours have not been entered never tells a visitor the company is closed."""
        if not self.hours_known:
            return None
        row = self.today_hours(now)
        if row is None:
            return None
        return row.covers(self._now(now).time())

    def next_opening(self, now=None):
        """When the company opens next, as an aware datetime, or None when it cannot be worked out.

        Returns None while it is open, and None when the schedule is unknown or every day of it is
        closed; it never guesses past the seven days it has been given."""
        if not self.hours_known or self.open_now(now) is not False:
            return None
        moment = self._now(now)
        by_weekday = {row.weekday: row for row in self.schedule()}
        for ahead in range(8):
            day = moment + datetime.timedelta(days=ahead)
            row = by_weekday.get(PY_WEEKDAY_TO_INDEX[day.weekday()])
            if row is None:
                continue
            after = day.time() if ahead == 0 else None
            opening = row.next_opening_time(after)
            if opening is not None:
                return day.replace(hour=opening.hour, minute=opening.minute, second=0, microsecond=0)
        return None

    def compact_hours(self):
        """The schedule with runs of neighbouring days that keep the same hours merged into one
        line: [{"first": row, "last": row, "row": row}, …], in Saturday-first order.

        Used by the contact page and the dashboard. The footer never calls it: there the summary
        Omar wrote is the only text shown."""
        groups = []
        for row in self.schedule():
            key = row.shift_key()
            if groups and groups[-1]["key"] == key and groups[-1]["last"].weekday == row.weekday - 1:
                groups[-1]["last"] = row
            else:
                groups.append({"key": key, "first": row, "last": row, "row": row})
        return groups

    def weekly_schedule(self):
        """Every entered day, one line each, for the contact page."""
        return self.schedule()

    def opening_hours_specification(self):
        """schema.org openingHoursSpecification, built from the entered rows alone.

        A closed day is left out rather than written as a zero-length opening, and the editorial
        summary is never read here: structured data states only what was entered as structure."""
        spec = []
        for row in self.schedule():
            for opens, closes in row.shifts():
                spec.append({"@type": "OpeningHoursSpecification",
                             "dayOfWeek": f"https://schema.org/{SCHEMA_DAYS[row.weekday]}",
                             "opens": opens.strftime("%H:%M"), "closes": closes.strftime("%H:%M")})
        return spec

    # ------------------------------------------------------------ the review reminder
    @property
    def summary_needs_review(self):
        """True when the weekly schedule changed after the summary was last written or confirmed.

        It is a reminder and nothing more: it never blocks a save and never changes the summary."""
        if not (self.schedule_changed_at and self.hours_short_en or self.schedule_changed_at and self.hours_short_ar):
            return False
        return self.summary_reviewed_at is None or self.summary_reviewed_at < self.schedule_changed_at

    def _schedule_signature(self):
        """What the stored weekly schedule looks like right now, read from the database so that the
        comparison in save() sees the rows themselves and not the form's copy of them."""
        if not self.pk:
            return ()
        return tuple(WorkingHours.objects.filter(settings_id=self.pk).order_by("weekday").values_list(
            "weekday", "is_closed", "opens_at", "closes_at", "opens_at_2", "closes_at_2"))

    def clean(self):
        super().clean()
        seen = set()
        for row in self.working_hours.all():
            if row.weekday in seen:
                raise ValidationError(
                    "لا يجوز تكرار اليوم نفسه في الجدول الأسبوعي. "
                    "(Each weekday may appear only once in the weekly schedule.)")
            seen.add(row.weekday)

    def save(self, *args, **kwargs):
        """Save, then stamp the two review timestamps from what actually changed.

        The schedule is compared before and after, so editing an unrelated contact field, or saving
        the same schedule again, leaves the reminder alone, while adding, changing or deleting a day
        raises it. When the summary and the schedule are edited in one submission both are stamped
        with the same moment, which leaves no reminder behind."""
        moment = timezone.now()
        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        summary_edited = previous is None or (
            (previous.hours_short_en, previous.hours_short_ar) != (self.hours_short_en, self.hours_short_ar))
        acknowledged = self.mark_summary_reviewed
        self.mark_summary_reviewed = False          # a tick is an action, not a stored state
        before = previous._schedule_signature() if previous is not None else ()
        super().save(*args, **kwargs)               # writes the inline rows too (ClusterableModel)
        self._schedule_cache = None                 # the rows may have just changed
        changed = {}
        if self._schedule_signature() != before:
            self.schedule_changed_at = moment
            changed["schedule_changed_at"] = moment
        if summary_edited or acknowledged:
            self.summary_reviewed_at = moment
            changed["summary_reviewed_at"] = moment
        if changed:
            type(self).objects.filter(pk=self.pk).update(**changed)


class WorkingHours(Orderable):
    """One weekday of the working week, with an optional second shift.

    Times are naive clock times in the site's own timezone (Asia/Dubai, opal/settings.py), which is
    what opening hours are: 8:00 is 8:00 in the office, whatever the server is set to."""
    settings = ParentalKey(ContactNumbers, on_delete=models.CASCADE, related_name="working_hours")
    weekday = models.PositiveSmallIntegerField("اليوم · Day", choices=WEEKDAYS)
    is_closed = models.BooleanField("مغلق · Closed", default=False)
    opens_at = models.TimeField("من · Opens", null=True, blank=True)
    closes_at = models.TimeField("إلى · Closes", null=True, blank=True)
    opens_at_2 = models.TimeField("فترة ثانية: من · Second shift opens", null=True, blank=True)
    closes_at_2 = models.TimeField("فترة ثانية: إلى · Second shift closes", null=True, blank=True)

    panels = [
        FieldRowPanel([FieldPanel("weekday"), FieldPanel("is_closed")]),
        FieldRowPanel([FieldPanel("opens_at"), FieldPanel("closes_at")]),
        FieldRowPanel([FieldPanel("opens_at_2"), FieldPanel("closes_at_2")]),
    ]

    class Meta:
        # Always Saturday first, whatever order the rows were entered in.
        ordering = ["weekday"]
        constraints = [models.UniqueConstraint(fields=["settings", "weekday"],
                                               name="core_workinghours_one_per_weekday")]
        verbose_name = "يوم عمل · Working day"
        verbose_name_plural = "أيام العمل · Working days"

    def __str__(self):
        return str(dict(WEEKDAYS).get(self.weekday, ""))

    def shifts(self):
        """[(opens, closes), …] — empty on a closed day or one not filled in."""
        if self.is_closed:
            return []
        pairs = [(self.opens_at, self.closes_at), (self.opens_at_2, self.closes_at_2)]
        return [(opens, closes) for opens, closes in pairs if opens and closes]

    def shift_key(self):
        """What makes two days identical for the compact summary."""
        return (self.is_closed, self.opens_at, self.closes_at, self.opens_at_2, self.closes_at_2)

    def covers(self, moment):
        """Is this clock time inside one of the day's shifts? Closing time itself counts as closed."""
        return any(opens <= moment < closes for opens, closes in self.shifts())

    def next_opening_time(self, after=None):
        """The day's first opening at or after `after` (the whole day when None), or None."""
        for opens, _closes in self.shifts():
            if after is None or opens > after:
                return opens
        return None

    def clean(self):
        super().clean()
        errors = {}
        if self.is_closed:
            if any([self.opens_at, self.closes_at, self.opens_at_2, self.closes_at_2]):
                errors["is_closed"] = ("اليوم المغلق لا يأخذ أوقاتاً: امسح الأوقات أو أزل علامة «مغلق». "
                                       "(A closed day takes no times.)")
        else:
            if not self.opens_at or not self.closes_at:
                errors["opens_at"] = ("اكتب وقت الفتح والإغلاق، أو ضع علامة «مغلق». "
                                      "(Enter an opening and a closing time, or tick “Closed”.)")
            elif self.closes_at <= self.opens_at:
                errors["closes_at"] = ("وقت الإغلاق يجب أن يكون بعد وقت الفتح. "
                                       "(The closing time must be after the opening time.)")
            if bool(self.opens_at_2) != bool(self.closes_at_2):
                errors["opens_at_2"] = ("الفترة الثانية تحتاج وقت فتح ووقت إغلاق معاً. "
                                        "(A second shift needs both times.)")
            elif self.opens_at_2 and self.closes_at_2:
                if self.closes_at_2 <= self.opens_at_2:
                    errors["closes_at_2"] = ("وقت إغلاق الفترة الثانية يجب أن يكون بعد وقت فتحها. "
                                             "(The second shift must close after it opens.)")
                elif self.closes_at and self.opens_at_2 < self.closes_at:
                    errors["opens_at_2"] = ("الفترة الثانية يجب أن تبدأ بعد انتهاء الفترة الأولى. "
                                            "(The second shift must start after the first one ends.)")
        if errors:
            raise ValidationError(errors)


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
    ("Brand pages", "brand_cta", "Request a quote for {name}", "طلب عرض سعر لمنتجات {name}"),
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

    # ---- brand video, between the hero and the equipment categories ----
    # Off until an editor turns it on, and off on every page that existed before these fields did.
    video_enabled = models.BooleanField(default=False, verbose_name="Show the brand video section",
                                        help_text="Off: the section is not rendered at all. Needs a poster "
                                                  "and at least one video.")
    video_eyebrow_en = models.CharField(max_length=120, blank=True, default="DISCOVER OPAL GALAXY",
                                        verbose_name="Eyebrow (EN)",
                                        help_text="Small line above the heading; shown in capitals in English only")
    video_eyebrow_ar = models.CharField(max_length=120, blank=True, default="تعرّف على أوبال جالاكسي",
                                        verbose_name="Eyebrow (AR)")
    video_title_a_en = models.CharField(max_length=120, blank=True, default="Cooling solutions.",
                                        verbose_name="Heading, first part (EN)",
                                        help_text="First part of the heading, in navy")
    video_title_a_ar = models.CharField(max_length=120, blank=True, default="حلول تكييف.",
                                        verbose_name="Heading, first part (AR)")
    video_title_b_en = models.CharField(max_length=120, blank=True, default="Delivered at scale.",
                                        verbose_name="Heading, second part (EN)",
                                        help_text="Second part of the heading, in the accent colour")
    video_title_b_ar = models.CharField(max_length=120, blank=True, default="بحجم مشاريعكم.",
                                        verbose_name="Heading, second part (AR)")
    video_text_en = models.TextField(blank=True, verbose_name="Description (EN)",
                                     default="From individual AC units to large-scale HVAC projects, "
                                                         "see how we support contractors and businesses "
                                                         "across the UAE.")
    video_text_ar = models.TextField(blank=True, verbose_name="Description (AR)",
                                     default="من أجهزة التكييف الفردية إلى أنظمة التكييف المركزية "
                                                         "للمشاريع الكبرى، اكتشف كيف ندعم المقاولين والشركات "
                                                         "في مختلف أنحاء الإمارات.")
    video_cta_en = models.CharField(max_length=80, blank=True, default="Explore our equipment",
                                    verbose_name="Link text (EN)",
                                    help_text="Link text to the equipment categories below")
    video_cta_ar = models.CharField(max_length=80, blank=True, default="استكشف منتجاتنا",
                                    verbose_name="Link text (AR)")
    video_play_label_en = models.CharField(max_length=160, blank=True,
                                           default="Play the Opal Galaxy introduction video",
                                           verbose_name="Play button label (EN)",
                                           help_text="Read out by screen readers; not shown on screen")
    video_play_label_ar = models.CharField(max_length=160, blank=True,
                                           default="تشغيل الفيديو التعريفي لشركة أوبال جالاكسي",
                                           verbose_name="Play button label (AR)")
    video_dialog_title_en = models.CharField(max_length=160, blank=True, default="Discover Opal Galaxy",
                                             verbose_name="Video window title (EN)",
                                             help_text="Name of the video window; separate from the play button")
    video_dialog_title_ar = models.CharField(max_length=160, blank=True, default="تعرّف على أوبال جالاكسي",
                                             verbose_name="Video window title (AR)")
    video_poster = models.ForeignKey("wagtailimages.Image", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+", verbose_name="Poster image",
                                     help_text="Landscape 16:9, used on every screen")
    video_landscape = models.ForeignKey("wagtaildocs.Document", null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+", verbose_name="Landscape video (MP4)",
                                        help_text="16:9 file, used on desktop, tablets and landscape phones")
    video_seconds_landscape = models.PositiveSmallIntegerField(default=0, verbose_name="Landscape length (seconds)",
                                                               help_text="Shown on the poster, e.g. 46 → 0:46. "
                                                                         "0 hides the badge.")
    video_portrait = models.ForeignKey("wagtaildocs.Document", null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name="+", verbose_name="Portrait video (MP4)",
                                       help_text="Optional 9:16 file for phones held upright")
    video_seconds_portrait = models.PositiveSmallIntegerField(default=0, verbose_name="Portrait length (seconds)")
    video_landscape_captions_en = models.ForeignKey("wagtaildocs.Document", null=True, blank=True,
                                                    on_delete=models.SET_NULL, related_name="+",
                                                    verbose_name="Landscape captions, English (WebVTT)")
    video_landscape_captions_ar = models.ForeignKey("wagtaildocs.Document", null=True, blank=True,
                                                    on_delete=models.SET_NULL, related_name="+",
                                                    verbose_name="Landscape subtitles, Arabic (WebVTT)")
    video_portrait_captions_en = models.ForeignKey("wagtaildocs.Document", null=True, blank=True,
                                                   on_delete=models.SET_NULL, related_name="+",
                                                   verbose_name="Portrait captions, English (WebVTT)")
    video_portrait_captions_ar = models.ForeignKey("wagtaildocs.Document", null=True, blank=True,
                                                   on_delete=models.SET_NULL, related_name="+",
                                                   verbose_name="Portrait subtitles, Arabic (WebVTT)")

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
        MultiFieldPanel([
            FieldPanel("video_enabled"),
            bi_named("video_eyebrow"), bi_named("video_title_a"), bi_named("video_title_b"),
            bi_named("video_text"), bi_named("video_cta"),
            bi_named("video_play_label"), bi_named("video_dialog_title"),
            FieldPanel("video_poster"),
            FieldRowPanel([FieldPanel("video_landscape"), FieldPanel("video_seconds_landscape")]),
            FieldRowPanel([FieldPanel("video_portrait"), FieldPanel("video_seconds_portrait")]),
            bi_named("video_landscape_captions"), bi_named("video_portrait_captions"),
        ], heading="Homepage brand video"),
    ]
    promote_panels = Page.promote_panels + [
        MultiFieldPanel([bi("seo_title"), bi("meta_description")], heading="Bilingual SEO"),
    ]

    HOME_GALLERY_LIMIT = 8

    def approved_gallery(self):
        """Photos a visitor may see as entries of their own, manual order first, then newest.

        One rule, read from ``core.visibility``: approved, wanted in the feed, not archived.
        """
        from .visibility import feed_photos
        return feed_photos()

    def home_gallery(self):
        """Up to eight cards marked "Show on homepage": albums and photographs, in their order.

        Eight **cards**, not eight photographs -- an album of forty takes one slot. The selection
        comes from ``core.albums.homepage_cards``, which is also what works out what an
        unpublication would do to the home page, so the two cannot disagree about which card
        occupies which slot.
        """
        from .albums import homepage_cards
        return homepage_cards(self.HOME_GALLERY_LIMIT)

    def home_faqs(self):
        """Questions shown on the home page; every question stays on the FAQ page."""
        return [f for f in self.faqs.all() if f.featured]

    def about_paragraphs(self):
        return [p.strip() for p in tr(self, "about_text").split("\n\n") if p.strip()]

    # ---------------------------------------------------------- brand video
    # Phones held upright get the portrait cut; everything else gets the landscape one. 640 px is the
    # repository's own phone breakpoint, so the choice follows the rest of the stylesheets.
    VIDEO_MOBILE_QUERY = "(max-width: 640px) and (orientation: portrait)"

    @property
    def brand_video_ready(self):
        """Enabled, with a poster and at least one video. Anything less renders no section at all."""
        return bool(self.video_enabled and self.video_poster_id
                    and (self.video_landscape_id or self.video_portrait_id))

    def brand_video_documents(self):
        """Every document the section may hand out: the videos and their caption files."""
        names = ("video_landscape", "video_portrait", "video_landscape_captions_en",
                 "video_landscape_captions_ar", "video_portrait_captions_en", "video_portrait_captions_ar")
        return [doc for doc in (getattr(self, name) for name in names) if doc is not None]

    def _video_variant(self, key, lang):
        """One playable variant: its address, its badge, and the caption tracks for this language."""
        document = getattr(self, f"video_{key}")
        if document is None:
            return None
        tracks = []
        for code in ("en", "ar"):
            captions = getattr(self, f"video_{key}_captions_{code}")
            if captions is None:
                continue
            tracks.append({
                # The narration is English, so an English file is a caption track and Arabic is a subtitle track.
                "kind": "captions" if code == "en" else "subtitles",
                "src": video_url(captions), "srclang": code,
                "label": "English" if code == "en" else "العربية",
                "default": code == lang,
            })
        seconds = getattr(self, f"video_seconds_{key}")
        return {"src": video_url(document), "type": "video/mp4", "badge": mmss(seconds),
                "seconds": seconds, "portrait": key == "portrait", "tracks": tracks}

    def brand_video_config(self):
        """What the player needs, printed once as JSON. No file is named in a src until a visitor asks."""
        lang = current_lang()
        return {"mobileQuery": self.VIDEO_MOBILE_QUERY,
                "landscape": self._video_variant("landscape", lang),
                "portrait": self._video_variant("portrait", lang)}

    def brand_video_fallback(self):
        """Where the play button points without JavaScript: the landscape cut, or the only one there is."""
        document = self.video_landscape or self.video_portrait
        return video_url(document)

    def brand_video_badge(self):
        """The badge printed on the server: the landscape length, or the portrait one when it is alone."""
        if self.video_landscape_id:
            return mmss(self.video_seconds_landscape)
        return mmss(self.video_seconds_portrait)

    def clean(self):
        """A section cannot be switched on half-built: the editor is told exactly what is missing."""
        super().clean()
        if not self.video_enabled:
            return
        errors = {}
        if not self.video_poster_id:
            errors["video_poster"] = "Choose a 16:9 poster image before turning the section on."
        if not (self.video_landscape_id or self.video_portrait_id):
            errors["video_landscape"] = ("Choose at least one video. A landscape file alone, a portrait file "
                                         "alone, or both: with both, phones held upright get the portrait cut.")
        for name, label in (("video_title_a", "first part of the heading"), ("video_title_b", "second part"),
                            ("video_text", "description"), ("video_cta", "link text"),
                            ("video_play_label", "play button label"), ("video_dialog_title", "window title")):
            if not (getattr(self, f"{name}_en") or "").strip():
                errors[f"{name}_en"] = f"English {label} is needed: English is the fallback for both languages."
        for name in ("video_landscape", "video_portrait"):
            problem = media_problem(getattr(self, name), "video")
            if problem:
                errors[name] = problem
        for name in ("video_landscape_captions_en", "video_landscape_captions_ar",
                     "video_portrait_captions_en", "video_portrait_captions_ar"):
            problem = media_problem(getattr(self, name), "captions")
            if problem:
                errors[name] = problem
        if errors:
            raise ValidationError(errors)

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
        """Only categories that have at least one photo a visitor can see are offered to them.

        The rule itself lives in ``core.visibility`` and is read from there, so a category can
        never be offered on a rule that disagrees with the one the grid below it uses.
        """
        from .visibility import feed_photos, public_albums
        return cls.objects.filter(
            models.Q(pk__in=feed_photos().values("category_id"))
            | models.Q(pk__in=public_albums().values("category_id"))).distinct()


def _usage_panel():
    """The "Where used" panel, imported when the class body runs rather than at module top.

    ``core.panels`` pulls in the admin panel machinery, and ``core.models`` is imported very
    early; deferring the import by one step keeps that order from mattering.
    """
    from .panels import PhotoUsagePanel
    return PhotoUsagePanel(heading="Where used · أين تُستخدم")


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
        help_text="The privacy check, and the gate on every public appearance: nothing is shown to a "
                  "visitor without it. Tick it after checking that the photo shows no identifiable face "
                  "or vehicle number plate, or that permission was given or the photo was redacted.")
    show_in_feed = models.BooleanField(
        "Show as its own gallery entry", default=True,
        help_text="Give this photo a card of its own in the gallery and on the home page. Untick it to "
                  "keep the photo approved and reusable without it appearing on its own. It is only ever "
                  "shown when 'Approved for publication' is ticked as well.")
    archived_at = models.DateTimeField(
        "Archived", null=True, blank=True, editable=False,
        help_text="When set, the photo is hidden everywhere and no file is deleted.")
    pending_image = models.ForeignKey(
        "wagtailimages.Image", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        verbose_name="Replacement image awaiting approval",
        help_text="Upload the new photograph as a new image and choose it here. The photo keeps "
                  "showing its approved image until somebody who can approve photographs applies "
                  "the replacement from the Photos list.")
    pending_image_set_at = models.DateTimeField(null=True, blank=True, editable=False)
    pending_image_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", editable=False)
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
        FieldPanel("pending_image"),
        bi("alt"), bi("title"), bi("caption"),
        FieldRowPanel([FieldPanel("category"), FieldPanel("featured")]),
        FieldRowPanel([FieldPanel("show_on_homepage"), FieldPanel("home_order")]),
        FieldPanel("sort_order"),
        FieldPanel("approved_for_publication", permission="core.approve_fieldphoto"),
        # Which public placements the photo gets is the same kind of decision as whether it may
        # be public at all, so it sits behind the same permission rather than a weaker one.
        FieldPanel("show_in_feed", permission="core.approve_fieldphoto"),
        _usage_panel(),
    ]

    class Meta:
        ordering = [models.F("sort_order").asc(nulls_last=True), "-created", "-pk"]
        verbose_name = "Field photo"
        verbose_name_plural = "Field photos"
        permissions = [("approve_fieldphoto", "Can approve field photos for publication")]

    def __str__(self):
        return self.title_en or self.alt_en or self.image.title

    #: Everything a prepared unpublication is bound to. Named once so the fingerprint and the
    #: audit record can never describe different sets of fields.
    #: ``show_in_feed`` is appended rather than inserted: the order is part of the fingerprint,
    #: and keeping the first four where they were means only the new field moves the hash.
    PUBLICATION_SETTINGS = ("featured", "show_on_homepage", "home_order", "sort_order",
                            "show_in_feed")

    def fingerprint(self) -> str:
        """The identity of this photograph as it is published right now.

        A prepared unpublication is bound to this, so anything that moved in between is refused
        rather than swept along. Three kinds of change have to be caught:

        * the **text or the settings**, which is what somebody summarising the photograph saw;
        * the **file**, which can be replaced while the Wagtail image id stays the same -- so the
          image's own hash and size are in here, not merely its primary key;
        * the **publication state itself**, including a photograph unpublished and published again
          between preparation and execution. ``updated`` is ``auto_now``, so any save moves it,
          which is the conservative direction: a request is invalidated by a change that turns out
          to be harmless far more readily than one is honoured after a change that was not.

        The file is identified three ways rather than one, because each catches what the others
        miss. Wagtail's ``file_hash`` and ``file_size`` are recomputed when an image is replaced
        through the admin form, which is how a replacement actually happens; the stored file name
        changes too, because Wagtail gives a new upload a new name. Bytes swapped on disk
        underneath Wagtail, keeping the same name and never saving the row, would move none of
        them -- nothing in this project does that, and no code here claims these prove more than
        they do. Hashing the file itself on every call would be a real answer to that and a
        prohibitive one for a listing.
        """
        import hashlib
        image = self.image
        parts = [str(self.pk), str(self.image_id),
                 getattr(image, "file_hash", "") or "", str(getattr(image, "file_size", "") or ""),
                 getattr(getattr(image, "file", None), "name", "") or "",
                 str(getattr(image, "width", "") or ""), str(getattr(image, "height", "") or ""),
                 str(self.category_id or ""), str(self.approved_for_publication)]
        parts += [(getattr(self, f) or "") for f in
                  ("title_en", "title_ar", "alt_en", "alt_ar", "caption_en", "caption_ar")]
        parts += [str(getattr(self, f)) for f in self.PUBLICATION_SETTINGS]
        # Archiving hides the photograph everywhere, so a request prepared before it must not
        # survive it. ``updated`` would catch it on its own; naming it is cheaper than making a
        # reader work that out.
        parts.append(self.archived_at.isoformat() if self.archived_at else "")
        parts.append(self.updated.isoformat() if self.updated else "")
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]

    def publication_settings(self) -> dict:
        """The display settings, in the shape the audit record and the summaries both store."""
        return {field: getattr(self, field) for field in self.PUBLICATION_SETTINGS}

    def thumbnail(self):
        return self.image.get_rendition("fill-96x96|format-webp").img_tag({"loading": "lazy"})
    thumbnail.short_description = "Photo"

    def replacement_state(self):
        """Admin column: whether a replacement image is waiting on this photo."""
        if self.pending_image_id is None:
            return ""
        return "Replacement waiting · بديل بانتظار الاعتماد"
    replacement_state.short_description = "Replacement?"

    def clean(self):
        """An approved photograph's image is not changed in place; a replacement is applied."""
        super().clean()
        from .replacement import validate
        validate(self)

    def visibility_state(self):
        """One admin column that answers "can a visitor see this?" without reading tick boxes.

        The two booleans beside it say *why*; this says *what*, in the same words the MCP tools
        and the Where used panel use, because three vocabularies for one fact is two too many.
        """
        from .visibility import STATE_LABELS, state_of
        english, arabic = STATE_LABELS[state_of(self)]
        return f"{english} · {arabic}"
    visibility_state.short_description = "On the site?"

    def visibility_key(self):
        """The bare state name, for somewhere that needs to style by it rather than read it."""
        from .visibility import state_of
        return state_of(self)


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
    # The complete <title> of the page in that language; empty keeps the automatic title. The two
    # languages are independent. db_default: the previous release can still insert rows.
    seo_title_en = models.CharField("SEO title (EN)", max_length=160, blank=True, default="", db_default="",
                                    help_text="Optional. The complete browser and search title of the English "
                                              "page; nothing is added to it. Empty: the automatic title.")
    seo_title_ar = models.CharField("SEO title (AR)", max_length=160, blank=True, default="", db_default="",
                                    help_text="Optional. The complete browser and search title of the Arabic "
                                              "page; nothing is added to it. Empty: the automatic title.")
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
    promote_panels = Page.promote_panels + [MultiFieldPanel([bi("seo_title")], heading="Bilingual SEO")]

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
    # Albums are the only thing that may live under a content page, and GalleryAlbumPage
    # narrows it further to the gallery one -- this list cannot express "only when kind is
    # gallery", so can_create_at does (see GalleryAlbumPage). Not a database field: no migration.
    subpage_types = ["core.GalleryAlbumPage"]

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
            ctx.update(self.gallery_context(request.GET.get("category", ""),
                                            request.GET.get("page", 1),
                                            request.GET.get("type", "")))
        return ctx

    def text_sections(self):
        """Sections that have something to show. A section left blank in the editor draws nothing,
        so a page without text (the gallery, for one) gets no empty band under its heading."""
        return [s for s in self.sections.all()
                if any((getattr(s, f) or "").strip() for f in ("heading_en", "heading_ar", "body_en", "body_ar"))]

    GALLERY_LEADS = 2
    GALLERY_PAGE_SIZE = 24

    #: The media-type filter, in the order it is shown. "All" is the default and carries no
    #: parameter, so the plain gallery address keeps meaning the whole gallery.
    GALLERY_TYPES = (("", "All"), ("albums", "Albums"), ("photos", "Photos"))
    GALLERY_TYPE_KINDS = {"": ("album", "photo"), "albums": ("album",), "photos": ("photo",)}

    @classmethod
    def gallery_context(cls, category_slug="", page_number=1, media_type=""):
        """One page of the gallery: albums and standalone photographs, as cards.

        An album of forty photographs is **one** card, so the page size counts cards and not
        underlying assets. On the first page up to two featured cards lead the grid; a single
        featured card is paired with the next one so the leading row is never lopsided.

        The cards are built once, by ``core.albums``, which is also what the home page and the
        impact calculations read -- the feed cannot disagree with them about what is on the site.
        """
        from django.core.paginator import Paginator
        from . import albums as album_services
        media_type = media_type if media_type in cls.GALLERY_TYPE_KINDS else ""
        categories = list(GalleryCategory.with_approved_photos())
        active = next((c for c in categories if c.slug == category_slug), None)
        # Paginate the index in the database -- LIMIT 24 -- and build cards for that page only.
        index = album_services.card_index(category=active,
                                          kinds=cls.GALLERY_TYPE_KINDS[media_type])
        page = Paginator(index, cls.GALLERY_PAGE_SIZE).get_page(page_number)
        shown = album_services.cards_for(page.object_list)
        leads = []
        if page.number == 1:
            leads = [card for card in shown if card.featured][:cls.GALLERY_LEADS]
            if len(leads) == 1:
                partner = next((c for c in shown if c is not leads[0]), None)
                leads += [partner] if partner else []
        lead_ids = {(c.kind, c.pk) for c in leads}
        rest = [c for c in shown if (c.kind, c.pk) not in lead_ids]
        for card in leads:
            card.is_lead = True
        # What an album link carries so that "back to the gallery" returns to this exact view.
        back = [f"category={active.slug}"] if active else []
        back += [f"type={media_type}"] if media_type else []
        back += [f"page={page.number}"] if page.number > 1 else []
        return {"cards": leads + rest, "gallery_categories": categories,
                "active_category": active, "gallery_page": page,
                "gallery_types": cls.GALLERY_TYPES, "active_type": media_type,
                "gallery_back": "&".join(back),
                "albums_enabled": album_services.visibility.albums_enabled()}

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


# ---------------------------------------------------------------- gallery albums
class GalleryAlbumPage(Page):
    """A group of field photographs under one title, with a public address of its own.

    A Wagtail page rather than a snippet, and the reasons are all things that would otherwise
    have to be built and maintained: ``/gallery/<slug>/`` and ``/ar/gallery/<slug>/`` come from
    the page tree, slugs are unique under their parent and auto-suffixed, changing one leaves a
    permanent redirect behind, drafts and revisions and preview are native, and the editor /
    publisher split is Wagtail's own page permissions rather than a second scheme beside them.

    What an album deliberately does **not** have: a description, a project, a customer, a
    location, a date, or any technical specification. The client shares a group of photographs
    under one title, and the model says exactly that and nothing more.
    """
    parent_page_types = ["core.ContentPage"]
    subpage_types = []
    page_description = "A group of field photographs under one title"

    # Either one is enough. The client writes a title in whichever language comes to hand, and
    # being made to produce the other before anything can be saved is the kind of friction that
    # ends with an English placeholder on the Arabic site.
    title_en = models.CharField("Title (EN)", max_length=160, blank=True)
    title_ar = models.CharField("Title (AR)", max_length=160, blank=True)
    category = models.ForeignKey("core.GalleryCategory", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="albums")
    featured = models.BooleanField("Featured album", default=False,
                                   help_text="Shown larger in the gallery.")
    show_on_homepage = models.BooleanField(
        "Show on homepage", default=False,
        help_text="The home page shows up to eight cards in all, albums and photos together.")
    home_order = models.PositiveIntegerField("Homepage order", default=0,
                                             help_text="Lower numbers come first on the home page")
    sort_order = models.IntegerField(
        "Manual order", null=True, blank=True,
        help_text="Optional. Albums and photos with a number come first, lowest first; "
                  "the rest follow, newest first.")

    # Wagtail's own title field is deliberately not on this form. It is set from the bilingual
    # pair below, so an editor fills one title (or two) rather than three, and the one Wagtail
    # keeps for the page tree can never drift from the ones the site shows.
    content_panels = [
        bi("title"),
        FieldPanel("category"),
        MultipleChooserPanel("items", chooser_field_name="photo",
                             heading="Photographs · الصور", classname="album-items",
                             help_text="Add several at once, drag to reorder, and tick one as "
                                       "the cover — with none ticked the first is used. Adding "
                                       "a photo here never changes where else it appears."),
        MultiFieldPanel([FieldRowPanel([FieldPanel("featured"), FieldPanel("sort_order")]),
                         FieldRowPanel([FieldPanel("show_on_homepage"), FieldPanel("home_order")])],
                        heading="Where it appears"),
    ]
    promote_panels = Page.promote_panels

    class Meta:
        verbose_name = "Gallery album"
        verbose_name_plural = "Gallery albums"

    # ---------------------------------------------------------- where it may live
    @classmethod
    def can_create_at(cls, parent):
        """Only under the gallery page. ``subpage_types`` can say "under a content page" and no
        more, and an album under Privacy Policy would be a live page at a nonsense address."""
        return super().can_create_at(parent) and cls._is_gallery(parent)

    def can_move_to(self, parent):
        """The same rule for a move. Without it the admin's move view is a way round creation."""
        return super().can_move_to(parent) and self._is_gallery(parent)

    @staticmethod
    def _is_gallery(parent) -> bool:
        return getattr(parent.specific_deferred, "kind", "") == "gallery"

    # ---------------------------------------------------------- titles and the slug
    def display_title(self, lang=None):
        """The title to show, in either language, falling back to the one that exists.

        ``core.i18n.tr`` falls back from Arabic to English and not the other way, which is right
        for editorial copy that is always written in English first. An album may be written in
        Arabic only, and an English page showing an empty heading would be worse than showing
        the Arabic title.
        """
        from .i18n import current_lang
        lang = lang or current_lang()
        first = self.title_ar if lang == "ar" else self.title_en
        return (first or self.title_en or self.title_ar or self.title or "").strip()

    def _set_core_field_defaults(self):
        """Fill Wagtail's title and slug before anything is validated.

        Wagtail needs a ``title`` and a ``slug`` and generates the second from the first, which
        it does before field validation -- so this has to run there too, and not in ``clean``.

        The slug prefers the **English** title even when the page's title came from the Arabic
        one, because it is shared by both addresses and an ASCII slug travels better through
        the places these links get pasted. With no English title Wagtail's own behaviour stands
        and the slug is the Arabic title, which works and which an editor can replace by hand.
        """
        from django.utils.text import slugify
        if not self.title:
            self.title = (self.title_en or self.title_ar or "").strip()
        if not self.slug and (self.title_en or "").strip():  # noqa: E501 (see full_clean below)
            base = slugify(self.title_en, allow_unicode=False)
            if base:
                self.slug = self._get_autogenerated_slug(base)
        super()._set_core_field_defaults()

    def full_clean(self, exclude=None, *args, **kwargs):
        """Keep Wagtail's own ``title`` out of field validation.

        It is derived from the bilingual pair and is not on the form, so Django's "this field
        cannot be blank" would name a box the editor cannot see. ``clean`` below reports the
        same problem against ``title_en``, in words that say what to do about it. Nothing is
        lost: the value it would have validated came from fields that were validated already.
        """
        self._require_a_title()
        exclude = list(exclude or [])
        if "title" not in exclude:
            exclude.append("title")
        super().full_clean(exclude=exclude, *args, **kwargs)

    def minimal_clean(self):
        """Wagtail's shortcut validation, which checks ``title`` directly and so needs the
        same help: left alone it reports "this field cannot be blank" about a box that is not
        on the form."""
        self._require_a_title()
        super().minimal_clean()

    def _require_a_title(self):
        if not (self.title_en or "").strip() and not (self.title_ar or "").strip():
            raise ValidationError({"title_en": (
                "Give the album a title in English or in Arabic. One is enough.")})

    # ---------------------------------------------------------- content
    def cover_photo(self):
        from .albums import cover_photo
        return cover_photo(self)

    def eligible_items(self):
        from .albums import eligible_items
        return eligible_items(self)

    def photo_count(self):
        from .albums import photo_count
        return photo_count(self)

    def is_public(self):
        from .visibility import is_album_public
        return is_album_public(self)

    def clean(self):
        """An album is published with something in it, and stays live when it empties.

        The check fires only on the save that **turns a page live**, which is every publication
        path there is -- the admin's Publish, publishing a revision, and the scheduled publisher
        all set ``live`` and call ``save()``, and ``Page.save`` calls ``full_clean``.

        It deliberately does not fire on a page that is already live. When the last eligible
        photograph is withdrawn the album keeps its address and shows an empty state rather
        than vanishing, and an editor must still be able to save it -- refusing every later edit
        would leave the one page nobody can fix.
        """
        super().clean()
        self._require_a_title()
        if not self.live:
            return                      # drafts may be as incomplete as the editor likes
        from .albums import eligible_items
        if eligible_items(self):
            return
        was_live = (type(self).objects.filter(pk=self.pk).values_list("live", flat=True).first()
                    if self.pk else False)
        if was_live and not self._live_items_are_eligible():
            # Already empty before this save, so this is not what emptied it -- a photograph was
            # withdrawn somewhere else. The album keeps its address and shows an empty state,
            # and it has to stay editable or it would be the one page nobody could repair.
            return
        raise ValidationError({"items": (
            "Add at least one approved photograph before publishing this album. A photo counts "
            "only when it is approved for publication and not archived. An album that is "
            "already published cannot be emptied by publishing a revision: withdraw the "
            "photographs, or unpublish the album.")})

    def _live_items_are_eligible(self) -> bool:
        """Whether the album **as published** still has something to show.

        Read from the table rather than from ``self``, which during a publish holds the revision
        being published. That difference is the whole point: it separates "a photograph was
        withdrawn and this album emptied by itself" from "this publication is what empties it".
        """
        from .visibility import placeable_photos
        return GalleryAlbumItem.objects.filter(
            album_id=self.pk, photo__in=placeable_photos()).exists()

    def get_context(self, request, *args, **kwargs):
        from .albums import cover_item, eligible_items
        context = super().get_context(request, *args, **kwargs)
        items = eligible_items(self)
        # Where "back to the gallery" goes. The filters a visitor arrived with are carried on
        # the link they followed, so returning puts them where they were rather than at the top
        # of an unfiltered first page.
        back = request.GET.get("from", "") if request else ""
        context.update({"page_kind": "album", "album_items": items,
                        "album_cover": cover_item(self),
                        "album_back_suffix": (f"?{back}#photos" if back.startswith(
                            ("category=", "type=", "page=")) else "#photos")})
        if not items:
            # Live, and every photograph in it withdrawn. The address keeps working because it
            # may have been shared, but there is nothing here worth a search result.
            context["site_noindex"] = True
        return context

    def serve(self, request, *args, **kwargs):
        """Nothing about albums is public until the feature is switched on.

        The flag has to gate the page itself and not only the listings, or an album built in the
        admin before launch would already be reachable by anyone who guessed its address --
        "off" would mean "unlisted", which is not the same thing. An editor's preview still
        works, because that is how an album gets reviewed before any of this goes live.
        """
        from .visibility import albums_enabled
        if not albums_enabled() and not getattr(request, "is_preview", False):
            raise Http404
        response = super().serve(request, *args, **kwargs)
        # Revalidated on every request, exactly as the gallery page is: a photograph whose
        # approval is withdrawn has to be gone at once, not when a cache feels like it.
        response["Cache-Control"] = "no-cache"
        return response


class GalleryAlbumItem(Orderable):
    """One photograph's place in one album.

    A placement, not an asset: removing it deletes nothing, and the same photograph may be
    placed in as many albums as anyone likes. ``on_delete=PROTECT`` means a photograph in use
    cannot be deleted out from under an album.

    ``video`` is not here yet. P3 adds it beside ``photo`` with a constraint that exactly one is
    set; nothing in this phase pretends otherwise with a column that is always null.
    """
    album = ParentalKey(GalleryAlbumPage, on_delete=models.CASCADE, related_name="items")
    photo = models.ForeignKey("core.FieldPhoto", on_delete=models.PROTECT,
                              related_name="album_items")
    #: No help_text: the panel above says this once, and a field's help text is repeated under
    #: every row -- nine photographs meant nine copies of the same sentence.
    is_cover = models.BooleanField("Cover", default=False)

    panels = [FieldPanel("photo"), FieldPanel("is_cover")]

    class Meta(Orderable.Meta):
        verbose_name = "Album photograph"
        verbose_name_plural = "Album photographs"
        constraints = [
            models.UniqueConstraint(fields=["album", "photo"], name="unique_photo_per_album"),
        ]

    def __str__(self):
        return str(self.photo)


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
    phone = models.CharField(max_length=40,
                             help_text="Mobile number, stored as digits in international format with "
                                       "no plus sign, e.g. 971501234567 or 966501234567")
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


class PhotoUploadReceipt(models.Model):
    """What came of one file in one bulk upload, so sending it twice cannot make two.

    The bulk uploader posts one file per request. If the server saves the photograph and the
    answer never arrives -- a phone losing signal between the commit and the response, which
    is the ordinary way thirty uploads from a site visit go wrong -- the uploader marks that
    file failed and the person presses Retry. Without this, the retry makes a second image
    and a second photograph out of the same file.

    So each file carries an id that stays the same across its own retries, and the first
    request to arrive with that id writes down what it made. A later one reads the receipt
    and hands back the photograph that already exists.

    Scoped to the person and to one run of the uploader. Reopening the chooser and uploading
    the same file again is a new deliberate act and makes a new photograph; retrying inside
    one run is not and does not.
    """
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                    related_name="+")
    #: One run of the uploader: a new value each time the chooser's upload tab is opened.
    session = models.CharField(max_length=64)
    #: One file within that run, stable across its retries.
    upload_id = models.CharField(max_length=64)
    photo = models.ForeignKey("core.FieldPhoto", on_delete=models.CASCADE,
                              related_name="upload_receipts")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # The thing that makes a repeat impossible rather than merely unlikely: two
            # requests racing both try to write this, and the loser reads the winner's row.
            models.UniqueConstraint(fields=["uploaded_by", "session", "upload_id"],
                                    name="one_receipt_per_file_per_upload"),
        ]

    def __str__(self):
        return f"{self.session}/{self.upload_id} -> photo {self.photo_id}"


#: FieldPhoto's admin form refuses a change to a published photograph's text or placement from
#: an account that cannot approve one. ``base_form_class`` is Wagtail's own extension point, so
#: no view is overridden; the bulk actions are covered separately in wagtail_hooks. Assigned
#: here rather than in the class body because photo_guard imports this module's siblings.
from .photo_guard import GuardedFieldPhotoForm  # noqa: E402  (after FieldPhoto is defined)

FieldPhoto.base_form_class = GuardedFieldPhotoForm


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
        # Both publication fields keep their defaults: approved_for_publication is false, so the
        # photo is invisible whatever else is set, and show_in_feed is true, so ticking approval
        # later puts it on the gallery exactly as it always did.
        FieldPhoto.objects.create(image=instance)


def _connect_upload_signal():
    from django.db.models.signals import post_save
    from wagtail.images import get_image_model
    post_save.connect(photo_for_uploaded_image, sender=get_image_model(), dispatch_uid="field-photo-for-upload")


_connect_upload_signal()
