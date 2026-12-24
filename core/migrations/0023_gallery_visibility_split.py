"""Split "may the public see this at all" from "does it get a card of its own".

``approved_for_publication`` carried both decisions. It keeps the first -- the privacy check, and
the gate on every public appearance -- and ``show_in_feed`` carries the second. ``archived_at``
is added beside them: a way to hide a photograph everywhere without deleting a byte.

Why every existing row gets ``show_in_feed = True``
---------------------------------------------------

Visibility is ``approved_for_publication AND show_in_feed``. Setting the new column to ``True``
everywhere makes that product equal ``approved_for_publication``, which is exactly the rule that
was in force the moment before this migration ran. **No photograph appears that was not already
appearing, and none disappears.** An unapproved photograph -- photo 21 among them -- stays
unapproved and stays off the site, because the gate it fails is the one that did not move.

The obvious alternative, ``show_in_feed = approved_for_publication``, produces the same gallery
today and a wrong one tomorrow: every currently unapproved photograph would be left with the
feed flag off, so approving it later would put it nowhere. The round trip an editor relies on --
untick approval, tick it again, the photograph comes back -- would be broken for exactly the
photographs nobody has looked at yet. Copying the flag was the plan in the Phase 0 report; it is
wrong, and this is the correction.

The ``AddField`` default already writes ``True`` into every existing row. The data step below is
written out all the same, because "every existing photograph keeps the behaviour it had" is the
whole point of this migration and should be something a reviewer can read rather than infer from
a field default. It is idempotent and safe to re-run.

Reversing this migration
------------------------

``migrate core 0022`` drops both columns. Nothing is lost for data that predates the migration,
because both values are then derivable again. **For data created after it, two things are lost
and cannot be recovered by re-applying:**

* a photograph deliberately kept out of the feed (``approved_for_publication`` ticked,
  ``show_in_feed`` unticked) loses the distinction, and on the old rule it is **published** --
  so reversing makes it appear on the public gallery;
* an archived photograph loses ``archived_at``, and if it is approved it **reappears**.

Re-applying afterwards sets every row back to ``show_in_feed=True`` and ``archived_at=NULL``,
so the editorial choices are gone for good, not merely hidden. A reversal after real use
therefore needs a database backup taken first, and a list of the affected rows -- which
``core.visibility.state_of`` can produce before the reversal is run.
"""

from django.db import migrations, models


def keep_current_visibility(apps, schema_editor):
    """Every photograph that already existed keeps appearing exactly where it appeared.

    Explicit, idempotent, and independent of the field default, so that re-running it or running
    it against a database where the column arrived some other way gives the same answer.
    """
    FieldPhoto = apps.get_model("core", "FieldPhoto")
    FieldPhoto.objects.update(show_in_feed=True, archived_at=None)


def reverse_keep_current_visibility(apps, schema_editor):
    """Nothing to undo: the columns are about to be dropped, which undoes it.

    Deliberately not an error. Refusing to reverse would make the whole migration irreversible
    and leave a half-applied state as the only way out, which is worse than a documented loss.
    """


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0022_field_gallery_collection"),
    ]

    operations = [
        migrations.AddField(
            model_name="fieldphoto",
            name="archived_at",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                help_text="When set, the photo is hidden everywhere and no file is deleted.",
                null=True,
                verbose_name="Archived",
            ),
        ),
        migrations.AddField(
            model_name="fieldphoto",
            name="show_in_feed",
            field=models.BooleanField(
                default=True,
                help_text="Give this photo a card of its own in the gallery and on the home page. Untick it to keep the photo approved and reusable without it appearing on its own. It is only ever shown when 'Approved for publication' is ticked as well.",
                verbose_name="Show as its own gallery entry",
            ),
        ),
        migrations.AlterField(
            model_name="fieldphoto",
            name="approved_for_publication",
            field=models.BooleanField(
                default=False,
                help_text="The privacy check, and the gate on every public appearance: nothing is shown to a visitor without it. Tick it after checking that the photo shows no identifiable face or vehicle number plate, or that permission was given or the photo was redacted.",
                verbose_name="Approved for publication",
            ),
        ),
        migrations.RunPython(keep_current_visibility, reverse_keep_current_visibility),
    ]
