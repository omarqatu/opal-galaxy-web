"""Copy the contact details that lived in Company details into «إعدادات التواصل · Contact settings».

Safe on existing data and safe to run twice:
- a value is written only into an empty field, so anything already entered in the admin wins;
- the source columns in Company details are read, never changed — 0019 is what removes them;
- the one Company details row feeds every Wagtail site's own record, and a site that has no
  record yet gets one;
- the editorial working-hours summary (hours_short_en / hours_short_ar) is carried across exactly
  as written. It stays a permanent, hand-edited field; nothing here or later rewrites it.

No WorkingHours row is created. The seeded hours text contradicts itself ("Saturday – Thursday
8:00 – 18:00" against "Sunday closed", and Sunday falls inside Saturday – Thursday), so the weekly
schedule cannot be derived from it and is left for an editor to enter. Until then the site shows
the summary text, says nothing about being open or closed, and publishes no openingHoursSpecification.

Reversing does nothing, and loses nothing: this migration only copies, and 0019 is where the
source columns are archived and dropped.
"""
from django.db import migrations

# (source field on CompanySettings, target field on ContactNumbers)
COPIED = (("email", "email"), ("address", "address_en"),
          ("hours_short_en", "hours_short_en"), ("hours_short_ar", "hours_short_ar"))


def apply(apps, schema_editor):
    Site = apps.get_model("wagtailcore", "Site")
    CompanySettings = apps.get_model("core", "CompanySettings")
    ContactNumbers = apps.get_model("core", "ContactNumbers")

    company = CompanySettings.objects.first()
    if company is None:                      # a fresh installation: nothing to copy from yet
        return
    for site in Site.objects.all():
        contact, _created = ContactNumbers.objects.get_or_create(site=site)
        changed = []
        for source, target in COPIED:
            if not getattr(contact, target, "") and getattr(company, source, ""):
                setattr(contact, target, getattr(company, source))
                changed.append(target)
        if changed:
            contact.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0017_contact_settings"),
    ]

    operations = [
        migrations.RunPython(apply, migrations.RunPython.noop),
    ]
