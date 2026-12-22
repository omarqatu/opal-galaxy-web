"""Language for the batch pages.

The public site picks a language from the URL prefix; the Wagtail admin picks it from the user's
profile. Neither fits here. These pages are used on site, on a phone, often by whoever happens to
be holding it, and the person uploading photographs is frequently not the person whose Wagtail
profile is set to English. So the pages carry their own switch.

The order is: an explicit ``?lang=`` wins, then what this person last chose, then the language the
admin is already running in. The choice is remembered in the session so it survives the upload
POSTs and the redirect after an action.
"""
from __future__ import annotations

from django.utils import translation

LANGUAGES = ("en", "ar")
SESSION_KEY = "sitemcp-language"


def requested(request) -> str:
    """The language these pages should use for this request."""
    asked = (request.GET.get("lang") or "").strip()[:2].lower()
    if asked in LANGUAGES:
        request.session[SESSION_KEY] = asked
        return asked
    stored = request.session.get(SESSION_KEY)
    if stored in LANGUAGES:
        return stored
    current = (translation.get_language() or "en")[:2].lower()
    return current if current in LANGUAGES else "en"


def activate(request) -> str:
    """Activate the language and return it, with its writing direction available to templates."""
    language = requested(request)
    translation.activate(language)
    request.LANGUAGE_CODE = language
    return language


def direction(language: str) -> str:
    return "rtl" if language == "ar" else "ltr"


def context(request) -> dict:
    """What every batch template needs in order to render in the right language and direction."""
    language = activate(request)
    return {
        "lang": language,
        "dir": direction(language),
        "other_lang": "en" if language == "ar" else "ar",
        "other_lang_label": "English" if language == "ar" else "العربية",
    }
