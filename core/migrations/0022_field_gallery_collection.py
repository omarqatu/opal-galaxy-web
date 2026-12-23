"""Make sure the Field gallery collection exists.

``can_upload`` now asks whether an account may add images **to this collection**, rather than to
any collection at all. That question needs the collection to exist to have an answer: without it
a new deployment would refuse every upload, nobody could publish, and the collection -- which is
created on first publication -- would never come into being.

So it is created here instead of being waited for. On any deployment that has published a field
photograph it already exists and this does nothing.

The real Collection model is imported rather than taken from the migration state: it is a
treebeard MP_Node, and a historical model keeps the fields but loses the tree methods that
placing a node requires. Wagtail's own migrations do the same for the same reason.

Reversing leaves the collection alone. It may hold published images by then, and deleting a
collection that holds images is not an undo.
"""
from django.db import migrations

NAME = "Field gallery"


def create_collection(apps, schema_editor):
    from wagtail.models import Collection
    if Collection.objects.filter(name=NAME).exists():
        return
    root = Collection.get_first_root_node()
    if root is not None:
        root.add_child(name=NAME)


class Migration(migrations.Migration):

    dependencies = [("core", "0021_homepage_brand_video")]

    operations = [migrations.RunPython(create_collection, migrations.RunPython.noop)]
