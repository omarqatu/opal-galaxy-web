"""Albums: a group of field photographs under one title, with an address of its own.

Two new tables and nothing else. No existing row is read or written -- not a FieldPhoto, not a
Wagtail image, not a publication or unpublication record -- so applying it changes nothing a
visitor or an editor can see. The feature is off behind OPAL_GALLERY_ALBUMS_ENABLED as well.

Reversing drops both tables. For a database where albums have been created that loses them:
the pages, their titles, their membership and their order. **No photograph and no image file is
touched** -- an album only ever pointed at assets, and GalleryAlbumItem.photo is PROTECT, so the
assets outlive it. Wagtail page revisions for deleted album pages go with the pages.

Take a database backup before reversing once albums exist. There is nothing to export that would
bring them back afterwards.
"""

import django.db.models.deletion
import modelcluster.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0024_gallery_pending_image"),
        ("wagtailcore", "0094_alter_page_locale"),
    ]

    operations = [
        migrations.CreateModel(
            name="GalleryAlbumPage",
            fields=[
                (
                    "page_ptr",
                    models.OneToOneField(
                        auto_created=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        parent_link=True,
                        primary_key=True,
                        serialize=False,
                        to="wagtailcore.page",
                    ),
                ),
                (
                    "title_en",
                    models.CharField(max_length=160, verbose_name="Title (EN)"),
                ),
                (
                    "title_ar",
                    models.CharField(
                        blank=True, max_length=160, verbose_name="Title (AR)"
                    ),
                ),
                (
                    "featured",
                    models.BooleanField(
                        default=False,
                        help_text="Shown larger in the gallery.",
                        verbose_name="Featured album",
                    ),
                ),
                (
                    "show_on_homepage",
                    models.BooleanField(
                        default=False,
                        help_text="The home page shows up to eight cards in all, albums and photos together.",
                        verbose_name="Show on homepage",
                    ),
                ),
                (
                    "home_order",
                    models.PositiveIntegerField(
                        default=0,
                        help_text="Lower numbers come first on the home page",
                        verbose_name="Homepage order",
                    ),
                ),
                (
                    "sort_order",
                    models.IntegerField(
                        blank=True,
                        help_text="Optional. Albums and photos with a number come first, lowest first; the rest follow, newest first.",
                        null=True,
                        verbose_name="Manual order",
                    ),
                ),
                (
                    "category",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="albums",
                        to="core.gallerycategory",
                    ),
                ),
            ],
            options={
                "verbose_name": "Gallery album",
                "verbose_name_plural": "Gallery albums",
            },
            bases=("wagtailcore.page",),
        ),
        migrations.CreateModel(
            name="GalleryAlbumItem",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "sort_order",
                    models.IntegerField(blank=True, editable=False, null=True),
                ),
                (
                    "is_cover",
                    models.BooleanField(
                        default=False,
                        help_text="Tick one photo to front the album. With none ticked the first one is used.",
                        verbose_name="Cover",
                    ),
                ),
                (
                    "photo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="album_items",
                        to="core.fieldphoto",
                    ),
                ),
                (
                    "album",
                    modelcluster.fields.ParentalKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="items",
                        to="core.galleryalbumpage",
                    ),
                ),
            ],
            options={
                "verbose_name": "Album photograph",
                "verbose_name_plural": "Album photographs",
                "ordering": ["sort_order"],
                "abstract": False,
                "constraints": [
                    models.UniqueConstraint(
                        fields=("album", "photo"), name="unique_photo_per_album"
                    )
                ],
            },
        ),
    ]
