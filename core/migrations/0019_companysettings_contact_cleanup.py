"""Remove the contact columns that Company details no longer owns, after archiving what 0018 did not copy.

Dropped from CompanySettings: email, address, hours_short_en/ar (now on «إعدادات التواصل ·
Contact settings», copied by 0018), hours_full_en/ar, and the three long-dead columns phone,
phone_display and whatsapp (unread since 0015, when the public numbers moved).

Before anything is dropped, every value of the five columns that 0018 did *not* copy — the two
hours_full fields and the three legacy number fields — is written to a JSON file under
DATA_DIR/archive, the persistent volume that is backed up nightly. That folder is not served:
MEDIA_ROOT is DATA_DIR/media, and nothing maps a URL onto DATA_DIR/archive. The file is named for
the microsecond it was written, and the migration refuses to overwrite one that already exists, so
a second run never quietly replaces an earlier archive: rolling back and migrating forward again
writes a second file and leaves the first untouched. (Second-resolution names were not enough — on
a fast machine both runs land in the same second.) If the file cannot be written, or cannot be
read back with the same number of rows, the migration raises and, because PostgreSQL runs it in
one transaction, no column is dropped.

Reversing re-creates the nine columns and refills them: email, address and the summary come back
from the default site's contact settings, and the five archived columns from the newest archive
file. Without that file the five come back empty — the three legacy numbers are dead either way,
but the hours_full text would be lost, so keep the archive for as long as a rollback is possible.
"""
import json
from pathlib import Path

from django.conf import settings
from django.db import migrations, models
from django.utils import timezone

ARCHIVED = ("hours_full_en", "hours_full_ar", "phone", "phone_display", "whatsapp")
RESTORED_FROM_CONTACT = (("email", "email"), ("address", "address_en"),
                         ("hours_short_en", "hours_short_en"), ("hours_short_ar", "hours_short_ar"))
ARCHIVE_PREFIX = "company-contact-columns"


def archive_columns(apps, schema_editor):
    CompanySettings = apps.get_model("core", "CompanySettings")
    rows = list(CompanySettings.objects.order_by("pk").values("id", *ARCHIVED))
    if not rows:
        return
    folder = Path(settings.DATA_DIR) / "archive"
    folder.mkdir(parents=True, exist_ok=True)
    # Microseconds, zero padded to six digits: two runs never collide, and because the width is
    # fixed, sorting the names by text still sorts them by time (see newest_archive).
    target = folder / f"{ARCHIVE_PREFIX}-{timezone.now():%Y%m%d-%H%M%S-%f}.json"
    if target.exists():
        raise RuntimeError(f"{target} already exists; nothing was dropped")
    payload = {"table": "core_companysettings", "columns": list(ARCHIVED), "rows": rows}
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    if len(json.loads(target.read_text(encoding="utf-8"))["rows"]) != len(rows):
        raise RuntimeError("the archive of the Company details contact columns could not be verified; "
                           "nothing was dropped")


def newest_archive():
    folder = Path(settings.DATA_DIR) / "archive"
    files = sorted(folder.glob(f"{ARCHIVE_PREFIX}-*.json")) if folder.is_dir() else []
    return files[-1] if files else None


def restore_columns(apps, schema_editor):
    """Reverse only: refill the columns Django has just re-created."""
    Site = apps.get_model("wagtailcore", "Site")
    CompanySettings = apps.get_model("core", "CompanySettings")
    ContactNumbers = apps.get_model("core", "ContactNumbers")

    company = CompanySettings.objects.first()
    if company is None:
        return
    site = Site.objects.filter(is_default_site=True).first() or Site.objects.first()
    contact = ContactNumbers.objects.filter(site=site).first() if site else None
    if contact is not None:
        for target, source in RESTORED_FROM_CONTACT:
            setattr(company, target, getattr(contact, source, "") or "")

    archive = newest_archive()
    if archive is not None:
        by_id = {row["id"]: row for row in json.loads(archive.read_text(encoding="utf-8"))["rows"]}
        row = by_id.get(company.pk) or {}
        for column in ARCHIVED:
            setattr(company, column, row.get(column) or "")
    company.save()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0018_contact_settings_data"),
    ]

    operations = [
        migrations.RunPython(archive_columns, migrations.RunPython.noop),
        # Forward this does nothing. Reversing runs the operations bottom-up, so by the time this
        # one is undone Django has already put the nine columns back and they can be refilled.
        migrations.RunPython(migrations.RunPython.noop, restore_columns),
        # `phone` and `whatsapp` were declared without blank=True, so reversing their removal would
        # try to re-create a NOT NULL column with no default and fail on a table that has a row.
        # Marking them blank first costs no SQL and lets the reverse put them back as "".
        migrations.AlterField(
            model_name="companysettings",
            name="phone",
            field=models.CharField(blank=True, help_text="International format, e.g. +971541981593",
                                   max_length=20),
        ),
        migrations.AlterField(
            model_name="companysettings",
            name="whatsapp",
            field=models.CharField(blank=True, help_text="Digits only, e.g. 971541981593", max_length=20),
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="address",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="email",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="hours_full_ar",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="hours_full_en",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="hours_short_ar",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="hours_short_en",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="phone",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="phone_display",
        ),
        migrations.RemoveField(
            model_name="companysettings",
            name="whatsapp",
        ),
    ]
