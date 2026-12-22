"""The privacy notice shown before every upload, and the confirmation it requires.

The notice is versioned and its text lives here rather than in a template, because what a person
agreed to has to be reconstructable later: PhotoBatch stores the version string, and the text for
that version stays in this file. Changing the wording means adding a version, never editing one.

Nothing in this project inspects photographs for faces, plates or personal information. The notice
says so plainly, and no code anywhere may claim otherwise.
"""
from django.utils.translation import gettext_lazy as _

CURRENT_VERSION = "2026-12-22"

NOTICE_EN = (
    "Please ensure that all photographs are ready for publication. Identifiable faces, vehicle "
    "registration plates and personal information must be removed or obscured beforehand unless "
    "appropriate permission has been obtained.\n\n"
    "You are responsible for ensuring that you have the necessary rights to upload and publish "
    "these photographs."
)

NOTICE_AR = (
    "يرجى التأكد من أن جميع الصور جاهزة للنشر، وأن وجوه الأشخاص القابلة للتعرّف ولوحات المركبات "
    "والبيانات الشخصية قد أُخفيت مسبقاً، إلا في حال الحصول على الإذن المناسب.\n\n"
    "يتحمّل المستخدم مسؤولية التأكد من امتلاكه الصلاحيات اللازمة لرفع هذه الصور ونشرها."
)

CONFIRMATION_EN = ("I confirm that these photographs are suitable for publication and that I am "
                   "authorised to upload and publish them.")

CONFIRMATION_AR = "أؤكد أن هذه الصور مناسبة للنشر وأنني مخوّل برفعها ونشرها."

#: Every released version of the notice, so a stored version can always be rendered again.
VERSIONS = {
    CURRENT_VERSION: {
        "notice_en": NOTICE_EN, "notice_ar": NOTICE_AR,
        "confirmation_en": CONFIRMATION_EN, "confirmation_ar": CONFIRMATION_AR,
    },
}


def notice(version: str = CURRENT_VERSION) -> dict:
    """The notice text for a version. An unknown version is an error, not a silent fallback."""
    try:
        return VERSIONS[version]
    except KeyError:
        raise ValueError(f"unknown privacy notice version {version!r}") from None


def as_dict(version: str = CURRENT_VERSION) -> dict:
    """The notice in the shape the MCP tools and the upload page both return."""
    text = notice(version)
    return {
        "version": version,
        "english": {"notice": text["notice_en"], "confirmation": text["confirmation_en"]},
        "arabic": {"notice": text["notice_ar"], "confirmation": text["confirmation_ar"]},
        "automated_privacy_inspection": False,
        "note": _("Photographs are not inspected automatically for faces, vehicle plates or "
                  "personal information. The person uploading is responsible for preparing them."),
    }
