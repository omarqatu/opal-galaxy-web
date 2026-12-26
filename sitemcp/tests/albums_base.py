"""Shared set-up for the album-management tests: a seeded site, a gallery page, the two gallery
roles applied by the real ``gallery_permissions`` command, and non-superuser accounts in them.

Every test in the album suites acts as one of these accounts. A superuser passes every check,
so a suite that used one would prove nothing about permissions.
"""
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings

from core.models import ContentPage, GalleryAlbumItem, GalleryAlbumPage, HomePage
from core.permissions import EDITOR, PUBLISHER
from core.test_visibility import photo as bare_photo

#: Everything on: what a site that has switched album management on looks like.
ALL_ON = {
    "OPAL_GALLERY_ALBUMS_ENABLED": True,
    "OPAL_MCP_ALBUMS_ENABLED": True,
    "OPAL_MCP_PUBLICATION_ENABLED": True,
    "OPAL_MCP_UNPUBLICATION_ENABLED": True,
    "OPAL_MCP_IMAGE_PREVIEW_ENABLED": True,
}

ARABIC_ALT = "صورة ميدانية لأعمال التكييف"


def photo(**kwargs):
    """A photograph with bilingual alt text good enough to be approved."""
    defaults = {"alt_ar": ARABIC_ALT, "alt_en": "A field photograph of air conditioning work"}
    return bare_photo(**{**defaults, **kwargs})


def approved(**kwargs):
    kwargs.setdefault("show_in_feed", False)
    return photo(approved_for_publication=True, **kwargs)


def unapproved(**kwargs):
    kwargs.setdefault("show_in_feed", False)
    return photo(approved_for_publication=False, **kwargs)


def restore_wagtail_roots():
    """Put back the rows migrations create and a TransactionTestCase flush removes: the locale,
    the root collection, the root page and the default site. As ``core.test_albums`` does."""
    from django.conf import settings as django_settings
    from django.contrib.contenttypes.models import ContentType
    from wagtail.models import Collection, Locale, Page, Site
    Locale.objects.get_or_create(language_code=django_settings.LANGUAGE_CODE)
    if not Collection.objects.exists():
        Collection.add_root(name="Root")
    if not Page.objects.exists():
        root = Page.objects.create(
            title="Root", slug="root", depth=1, path="0001", numchild=0, url_path="/",
            content_type=ContentType.objects.get_for_model(Page))
        Site.objects.all().delete()
        Site.objects.create(hostname="localhost", port=80, root_page=root, is_default_site=True)


@override_settings(**ALL_ON)
class AlbumsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)
        home = HomePage.objects.get()
        cls.gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                                  title_en="Field gallery", title_ar="معرض الأعمال", live=False)
        home.add_child(instance=cls.gallery)
        cls.gallery.save_revision().publish()
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        users = get_user_model().objects
        cls.editor = users.create_user("editor", password="x")
        cls.editor.groups.add(Group.objects.get(name=EDITOR))
        cls.publisher = users.create_user("publisher", password="x")
        cls.publisher.groups.add(Group.objects.get(name=PUBLISHER))
        cls.outsider = users.create_user("outsider", password="x")
        cls.other_publisher = users.create_user("publisher2", password="x")
        cls.other_publisher.groups.add(Group.objects.get(name=PUBLISHER))

    def refresh(self, album):
        return GalleryAlbumPage.objects.get(pk=album.pk)

    def make_album(self, title="Crane work", *, photos=(), publish=True, title_ar=None,
                   cover=None, **fields):
        page = GalleryAlbumPage(title=title, title_en=title,
                                title_ar=title_ar if title_ar is not None else f"{title} عربي",
                                live=False, **fields)
        # Fresh, not the class-level copy: its numchild goes stale once anything else (such as
        # create_album) adds a child, and treebeard would then reuse a path.
        ContentPage.objects.get(pk=self.gallery.pk).add_child(instance=page)
        for index, each in enumerate(photos):
            page.items.add(GalleryAlbumItem(photo=each, sort_order=index,
                                            is_cover=cover is not None and each.pk == cover.pk))
        page.save()
        revision = page.save_revision()
        if publish:
            revision.publish()
        return self.refresh(page)


def new_key() -> str:
    """A fresh album-creation request_key, as a client would generate one."""
    import uuid
    return uuid.uuid4().hex
