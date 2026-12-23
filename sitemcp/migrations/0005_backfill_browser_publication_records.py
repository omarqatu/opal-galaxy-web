"""Say, of the records that already exist, what they actually were.

Every publication record written before this migration came from the browser review page: it was
the only path there was. The new columns default to the browser channel but to an empty mechanism
and to ``independently_verified_approval=False``, and leaving old rows that way would understate
them -- a signed-in person clicking Publish on a confirmation screen is the strongest evidence
this system ever collects, and it is exactly what the new flag is for.

Reversible: going back clears only the two fields this sets, and only on rows it would have set.
"""
from django.db import migrations

MECHANISM = "browser_confirmation_page_signed_in"


def describe_existing(apps, schema_editor):
    PublicationRecord = apps.get_model("sitemcp", "PublicationRecord")
    PublicationRecord.objects.filter(approval_mechanism="").update(
        channel="browser", approval_mechanism=MECHANISM,
        independently_verified_approval=True)


def undescribe(apps, schema_editor):
    PublicationRecord = apps.get_model("sitemcp", "PublicationRecord")
    PublicationRecord.objects.filter(approval_mechanism=MECHANISM, channel="browser").update(
        approval_mechanism="", independently_verified_approval=False)


class Migration(migrations.Migration):

    dependencies = [("sitemcp", "0004_publication_settings_and_requests")]

    operations = [migrations.RunPython(describe_existing, undescribe)]
