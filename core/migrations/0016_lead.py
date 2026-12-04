"""QuoteRequest becomes Lead, in place: the table is renamed and every existing row is kept.

- `created` is renamed `created_at`, `source_page` is renamed `page_url`; no value changes.
- New columns are added empty. Each existing row gets its own UUID.
- Existing rows get notification_status "legacy" and keep notified_at NULL: they come from before the
  notification pipeline, no timestamp is invented for them, and the resend command never sends them.
  The old `forwarded` column is kept as it is, so it is still known which of them the old forwarder sent.
- The Admin group gains "view lead". Nothing is deleted.
"""
import uuid

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


def keep_history(apps, schema_editor):
    Lead = apps.get_model("core", "Lead")
    for pk in Lead.objects.filter(uuid__isnull=True).values_list("pk", flat=True):
        Lead.objects.filter(pk=pk).update(uuid=uuid.uuid4(), notification_status="legacy", notified_at=None)

    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    group, _ = Group.objects.get_or_create(name="Admin")
    content_type, _ = ContentType.objects.get_or_create(app_label="core", model="lead")
    permission, _ = Permission.objects.get_or_create(content_type=content_type, codename="view_lead",
                                                     defaults={"name": "Can view lead"})
    group.permissions.add(permission)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_contact_numbers_data"),
    ]

    operations = [
        migrations.RenameModel(old_name="QuoteRequest", new_name="Lead"),
        migrations.RenameField(model_name="lead", old_name="created", new_name="created_at"),
        migrations.RenameField(model_name="lead", old_name="source_page", new_name="page_url"),
        migrations.AlterModelOptions(name="lead", options={"ordering": ["-created_at", "-pk"]}),
        migrations.AlterField(model_name="lead", name="created_at",
                              field=models.DateTimeField(default=django.utils.timezone.now)),
        migrations.AlterField(model_name="lead", name="page_url", field=models.CharField(blank=True, max_length=500)),
        migrations.AlterField(model_name="lead", name="phone",
                              field=models.CharField(help_text="UAE mobile, stored as 9715XXXXXXXX", max_length=40)),
        migrations.AlterField(model_name="lead", name="installation",
                              field=models.BooleanField(blank=True, null=True,
                                                        help_text="Yes: supply and install. No: supply only")),
        migrations.AlterField(model_name="lead", name="language",
                              field=models.CharField(blank=True, default="en", max_length=2)),
        migrations.AlterField(model_name="lead", name="forwarded",
                              field=models.BooleanField(default=False, editable=False,
                                                        help_text="Legacy: sent by the old, unsigned forwarder")),
        migrations.AddField(model_name="lead", name="landing_url", field=models.CharField(blank=True, max_length=500)),
        migrations.AddField(model_name="lead", name="referrer", field=models.CharField(blank=True, max_length=500)),
        migrations.AddField(model_name="lead", name="utm_source", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="lead", name="utm_medium", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="lead", name="utm_campaign", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="lead", name="utm_term", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="lead", name="utm_content", field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name="lead", name="gclid", field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name="lead", name="page_product", field=models.CharField(blank=True, max_length=120)),
        migrations.AddField(model_name="lead", name="page_brand", field=models.CharField(blank=True, max_length=80)),
        migrations.AddField(model_name="lead", name="ref_code", field=models.CharField(blank=True, max_length=5)),
        migrations.AddField(model_name="lead", name="session_id", field=models.CharField(blank=True, max_length=36)),
        migrations.AddField(model_name="lead", name="ip", field=models.GenericIPAddressField(blank=True, null=True)),
        migrations.AddField(model_name="lead", name="user_agent", field=models.CharField(blank=True, max_length=300)),
        migrations.AddField(model_name="lead", name="notification_status",
                            field=models.CharField(choices=[("pending", "Pending"), ("sent", "Sent"),
                                                            ("legacy", "Legacy (before notifications)")],
                                                   db_index=True, default="pending", max_length=10)),
        migrations.AddField(model_name="lead", name="notified_at",
                            field=models.DateTimeField(blank=True, null=True, help_text="When the webhook accepted it")),
        # The UUID in three steps, so that existing rows each get their own value before it becomes unique.
        migrations.AddField(model_name="lead", name="uuid", field=models.UUIDField(null=True, editable=False)),
        migrations.RunPython(keep_history, migrations.RunPython.noop),
        migrations.AlterField(model_name="lead", name="uuid",
                              field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True,
                                                     help_text="Sent to the webhook as the Idempotency-Key")),
        migrations.AddIndex(model_name="lead",
                            index=models.Index(fields=["phone", "created_at"], name="lead_phone_recent")),
        migrations.AddIndex(model_name="lead", index=models.Index(fields=["ip", "created_at"], name="lead_ip_recent")),
        migrations.CreateModel(
            name="DuplicateAttempt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("phone", models.CharField(max_length=40)),
                ("page_url", models.CharField(blank=True, max_length=500)),
                ("ip", models.GenericIPAddressField(blank=True, null=True)),
                ("user_agent", models.CharField(blank=True, max_length=300)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("lead", models.ForeignKey(blank=True, help_text="The request this one repeated", null=True,
                                           on_delete=django.db.models.deletion.SET_NULL,
                                           related_name="duplicate_attempts", to="core.lead")),
            ],
            options={
                "ordering": ["-created_at", "-pk"],
                "indexes": [models.Index(fields=["ip", "created_at"], name="dupattempt_ip_recent")],
            },
        ),
    ]
