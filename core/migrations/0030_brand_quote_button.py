"""Brand pages: "Request a {name} quote" becomes "Request a quote for {name}" (English only).

The button text is stored in Settings -> Site texts, so changing the default is not enough. The stored
text is replaced only while it is exactly the old default, and put back on reversal only while it is
exactly the new one. A text somebody has edited is never touched, in either direction.
"""
from django.db import migrations, models

OLD = "Request a {name} quote"
NEW = "Request a quote for {name}"


def forwards(apps, schema_editor):
    apps.get_model("core", "SiteCopy").objects.filter(brand_cta_en=OLD).update(brand_cta_en=NEW)


def backwards(apps, schema_editor):
    apps.get_model("core", "SiteCopy").objects.filter(brand_cta_en=NEW).update(brand_cta_en=OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0029_service_seo_titles"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sitecopy",
            name="brand_cta_en",
            field=models.CharField(default=NEW, max_length=300, verbose_name="brand_cta (EN)"),
        ),
        migrations.RunPython(forwards, backwards),
    ]
