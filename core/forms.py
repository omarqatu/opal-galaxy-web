"""The quote form: one form class for every page that shows it (templates/includes/contact.html).

Only the phone number is required. Everything is validated here, on the server: the browser's own
checks are a convenience, and hidden fields are treated like any other text a stranger typed."""
import re

import phonenumbers
from django import forms
from phonenumbers import NumberParseException, PhoneNumberFormat, PhoneNumberType

from catalog.models import Brand, ProductCategory
from . import i18n
from .models import Attribution, Lead

# Arabic-Indic (٠-٩) and Eastern Arabic-Indic (۰-۹) digits, as phone keyboards in the region type them.
_DIGITS = {ord(c): str(i) for digits in ("٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹") for i, c in enumerate(digits)}
_PHONE_PUNCTUATION = re.compile(r"[\s\-().‎‏‪-‮⁦-⁩]+")
# Where a number carries no country code it is read as a UAE one, so a visitor in Dubai keeps
# typing 050 123 4567 exactly as before. Anyone abroad writes the country code.
DEFAULT_REGION = "AE"
# FIXED_LINE_OR_MOBILE is a real mobile in the many countries whose plan does not separate the two
# (the United States among them); leaving it out would refuse every mobile number there.
_MOBILE_TYPES = frozenset({PhoneNumberType.MOBILE, PhoneNumberType.FIXED_LINE_OR_MOBILE})
_LETTER = re.compile(r"[A-Za-z]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_URL = re.compile(
    r"(?:https?|ftp)\s*:|www\.|"
    r"\b[a-z0-9-]{2,}\.(?:com|net|org|ae|info|biz|io|co|me|ru|cn|xyz|top|online|site|shop|store|link|click|ly|app|dev)\b",
    re.IGNORECASE)

CUSTOMER_TYPES = ("contractor", "company", "owner")
# All seven emirates, the four Opal sells into most kept at the front, then an explicit last entry
# for a customer who is not in the country at all — the quote form takes a mobile number from any
# country, so a request from abroad is to be expected and should say so rather than pick an emirate.
# "Other" is gone: it meant "an emirate that is not one of the four listed", which the three added
# emirates now cover. Rows already stored as "Other" keep that value; it is not the same answer as
# "Outside the UAE" and must not be read as one.
EMIRATES = ("Dubai", "Sharjah", "Ajman", "Abu Dhabi", "Umm Al Quwain", "Ras Al Khaimah", "Fujairah",
            "Outside the UAE")
REF_CODE = re.compile(r"^[A-HJ-NP-Z2-9]{4,5}$")
SESSION_ID = re.compile(r"^[A-Za-z0-9-]{8,36}$")

MESSAGES = {
    "phone": {"en": "Please enter a valid mobile number, for example 050 123 4567, or with its "
                    "country code, such as +966 50 123 4567.",
              "ar": "يُرجى إدخال رقم هاتف متحرك صحيح، مثل 0501234567، أو مع رمز الدولة "
                    "مثل ‎+966501234567."},
    "link": {"en": "Please remove web links from your message.",
             "ar": "يُرجى حذف الروابط الإلكترونية من الرسالة."},
    "long": {"en": "This text is too long. Please shorten it.",
             "ar": "هذا النص طويل جدًا. يُرجى اختصاره."},
    "quantity": {"en": "Please enter the quantity as a whole number.",
                 "ar": "يُرجى إدخال الكمية رقمًا صحيحًا."},
    "check": {"en": "We could not complete the security check. Please try again.",
              "ar": "تعذّر إتمام التحقق الأمني. يُرجى المحاولة مرة أخرى."},
    "limit": {"en": "Too many requests have been sent from this connection. Please try again later, "
                    "or reach us directly via WhatsApp or phone.",
              "ar": "تم إرسال عدد كبير من الطلبات من هذا الاتصال. يُرجى المحاولة لاحقًا، "
                    "أو التواصل معنا مباشرة عبر واتساب أو الهاتف."},
    "duplicate": {"en": "We have already received your request, and our team will contact you shortly. You can "
                        "submit a new request in one hour, or reach us directly via WhatsApp or phone.",
                  "ar": "تم استلام طلبك سابقًا، وسيتواصل معك فريقنا قريبًا. يمكنك إرسال طلب جديد بعد ساعة، "
                        "أو التواصل معنا مباشرة عبر واتساب أو الهاتف."},
}


def message(key, lang=None):
    return MESSAGES[key]["ar" if (lang or i18n.current_lang()) == "ar" else "en"]


def to_ascii_digits(value):
    return str(value or "").translate(_DIGITS)


def normalize_mobile(value):
    """Any valid mobile number, written any usual way, as digits in international format.

    '050 123 4567', '+971 (0)50 123 4567', '٠٥٠١٢٣٤٥٦٧', '00971501234567' → '971501234567';
    '+966 50 123 4567' → '966501234567'. Anything that is not a valid mobile number → ''.

    The stored shape did not change when foreign numbers were allowed in: still digits only, no
    plus sign, country code first, exactly as the UAE numbers were already kept."""
    raw = to_ascii_digits(value)
    if _LETTER.search(raw):
        # No real number carries letters, and libphonenumber would otherwise read '0501234567 ext 5'
        # as a number with an extension and quietly drop the tail.
        return ""
    digits = _PHONE_PUNCTUATION.sub("", raw)
    if not digits:
        return ""
    # First as written, which is how the library recognises a trunk zero and a '(0)' after the
    # country code; then, for a number given with the country code but no plus sign, as one.
    candidates = [(raw, DEFAULT_REGION)]
    if digits.isdigit():
        candidates.append(("+" + digits, None))
    for text, region in candidates:
        try:
            parsed = phonenumbers.parse(text, region)
        except NumberParseException:
            continue
        if not phonenumbers.is_valid_number(parsed):
            continue
        if phonenumbers.number_type(parsed) not in _MOBILE_TYPES:
            continue
        return phonenumbers.format_number(parsed, PhoneNumberFormat.E164).lstrip("+")
    return ""


def clean_line(value, limit):
    """Untrusted single-line text: no control characters or line breaks, trimmed, cut to the column length."""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", str(value or ""))).strip()[:limit]


class LeadForm(forms.Form):
    """Field names are the ones the form has always posted (unit, qty, type, install)."""
    phone = forms.CharField(max_length=40, strip=True)
    name = forms.CharField(max_length=120, required=False, strip=True)
    type = forms.CharField(max_length=20, required=False)
    unit = forms.CharField(max_length=120, required=False)
    brand = forms.CharField(max_length=80, required=False)
    qty = forms.CharField(max_length=12, required=False, strip=True)
    emirate = forms.CharField(max_length=40, required=False)
    install = forms.CharField(max_length=5, required=False)
    notes = forms.CharField(max_length=4000, required=False, strip=True)

    VISIBLE = ("name", "phone", "type", "unit", "brand", "qty", "emirate", "install", "notes")

    def __init__(self, *args, lang=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.lang = lang or i18n.current_lang()
        for name, field in self.fields.items():
            field.error_messages["max_length"] = message("long", self.lang)
            field.error_messages["required"] = message("phone", self.lang)

    def clean_phone(self):
        phone = normalize_mobile(self.cleaned_data["phone"])
        if not phone:
            raise forms.ValidationError(message("phone", self.lang))
        return phone

    def _free_text(self, name):
        value = _CONTROL.sub(" ", self.cleaned_data.get(name, "")).strip()
        if _URL.search(value):
            raise forms.ValidationError(message("link", self.lang))
        return value

    def clean_name(self):
        return re.sub(r"\s+", " ", self._free_text("name"))

    def clean_notes(self):
        return self._free_text("notes")

    def clean_qty(self):
        raw = to_ascii_digits(self.cleaned_data.get("qty", "")).replace(",", "").replace(" ", "")
        if not raw:
            return None
        if not raw.isdigit() or not 1 <= int(raw) <= 100000:
            raise forms.ValidationError(message("quantity", self.lang))
        return int(raw)

    # Choices: a value that is not one the form offers was not picked by a person. It is dropped, not
    # stored and not reported, so the request itself is never lost over it.
    def clean_type(self):
        value = self.cleaned_data.get("type", "")
        return value if value in CUSTOMER_TYPES else ""

    def clean_emirate(self):
        value = self.cleaned_data.get("emirate", "")
        return value if value in EMIRATES else ""

    def clean_install(self):
        return {"yes": True, "no": False}.get(self.cleaned_data.get("install", ""))

    def clean_unit(self):
        from .models import ServicePage
        value = self.cleaned_data.get("unit", "")
        if value and (ProductCategory.objects.live().filter(slug=value).exists()
                      or ServicePage.objects.live().filter(form_value=value).exists()):
            return value
        return ""

    def clean_brand(self):
        value = self.cleaned_data.get("brand", "")
        return value if value == "other" or (value and Brand.objects.filter(slug=value).exists()) else ""

    def lead_fields(self):
        """The cleaned form as Lead field values."""
        d = self.cleaned_data
        return {"phone": d["phone"], "name": d["name"], "customer_type": d["type"], "product": d["unit"],
                "brand": d["brand"], "quantity": d["qty"], "emirate": d["emirate"], "installation": d["install"],
                "notes": d["notes"]}


def hidden_fields(data):
    """The hidden fields the page script fills in (attribution and the correlation codes), cleaned and
    cut to their column lengths. page_url, page_product and page_brand are not taken from here at all:
    the view works them out itself."""
    out = {f: clean_line(data.get(f), Lead._meta.get_field(f).max_length)
           for f in Attribution.ATTRIBUTION_FIELDS if f != "page_url"}
    ref_code, session_id = str(data.get("ref_code", "")), str(data.get("session_id", ""))
    out["ref_code"] = ref_code if REF_CODE.match(ref_code) else ""
    out["session_id"] = session_id if SESSION_ID.match(session_id) else ""
    return out
