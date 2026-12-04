"""Fill «أرقام التواصل» from the numbers already in Company details, and create the Admin group.

Safe on existing data and safe to run twice:
- a number is copied only into an empty field, and only if it is a valid UAE mobile (9715 + 8 digits);
  anything else is left empty for Omar to enter, never guessed;
- the old columns on Company details are read, not changed;
- the Admin group is created if missing and only gains permissions; no user is added to it.
"""
import re

from django.db import migrations

UAE_MOBILE = re.compile(r"^9715\d{8}$")
ADMIN_GROUP = "Admin"
# (app_label, model, codename, name): the names Django itself gives these permissions.
ADMIN_PERMISSIONS = (
    ("core", "contactnumbers", "change_contactnumbers", "Can change أرقام التواصل"),
    ("core", "clicklog", "view_clicklog", "Can view click"),
)


def _valid(value):
    digits = re.sub(r"\D", "", value or "")
    return digits if UAE_MOBILE.match(digits) else ""


def apply(apps, schema_editor):
    Site = apps.get_model("wagtailcore", "Site")
    CompanySettings = apps.get_model("core", "CompanySettings")
    ContactNumbers = apps.get_model("core", "ContactNumbers")
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")

    company = CompanySettings.objects.first()
    if company is not None:
        for site in Site.objects.all():
            numbers, _ = ContactNumbers.objects.get_or_create(site=site)
            numbers.whatsapp_number = numbers.whatsapp_number or _valid(company.whatsapp)
            numbers.call_number = numbers.call_number or _valid(company.phone)
            numbers.save()

    group, _ = Group.objects.get_or_create(name=ADMIN_GROUP)
    # Permissions are normally created after all migrations have run, so make sure these exist now.
    for app_label, model, codename, name in ADMIN_PERMISSIONS:
        content_type, _ = ContentType.objects.get_or_create(app_label=app_label, model=model)
        permission, _ = Permission.objects.get_or_create(content_type=content_type, codename=codename,
                                                         defaults={"name": name})
        group.permissions.add(permission)
    access = Permission.objects.filter(content_type__app_label="wagtailadmin", codename="access_admin").first()
    if access:
        group.permissions.add(access)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0014_contact_numbers_click_log"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("wagtailadmin", "0001_create_admin_access_permissions"),
    ]

    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
