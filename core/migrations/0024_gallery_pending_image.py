"""A replacement image waits beside the approved one instead of overwriting it.

Three nullable columns, no data touched, nothing visible changes. Together with the guards in
``core.replacement`` they make the file behind an approved photograph immutable: the only way to
change what it shows is to upload a new image, attach it here, and have somebody who may approve
photographs apply it -- and until they do, the approved file is what the site serves.

Reversing is clean for anything that predates it. For data created after it, a replacement that
was attached but not yet applied is lost: the column goes, and with it which image was proposed,
when and by whom. Nothing public moves, because a pending replacement was never public, and no
image file is deleted -- the proposed image stays in Wagtail Images and can be attached again.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_gallery_visibility_split"),
        ("wagtailimages", "0027_image_description"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="fieldphoto",
            name="pending_image",
            field=models.ForeignKey(
                blank=True,
                help_text="Upload the new photograph as a new image and choose it here. The photo keeps showing its approved image until somebody who can approve photographs applies the replacement from the Photos list.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="wagtailimages.image",
                verbose_name="Replacement image awaiting approval",
            ),
        ),
        migrations.AddField(
            model_name="fieldphoto",
            name="pending_image_set_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="fieldphoto",
            name="pending_image_set_by",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
