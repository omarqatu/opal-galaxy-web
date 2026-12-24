"""The visibility split: the rule itself, the behaviour it must not change, and what guards it.

Three things are being asserted here, and they are different kinds of claim.

**The rule is one rule.** ``core.visibility`` offers a predicate and a queryset for the same
question, and the only way they stay in step is a test that walks every combination of the three
stored values and demands the same answer from both. That is ``VisibilityRuleTests``.

**Nothing visible moved.** The whole migration is justified by the claim that the public site is
byte-for-byte what it was. ``BehaviourPreservedTests`` and ``VisibilitySplitMigrationTests``
exist to make that claim falsifiable, photo 21 included.

**The new capabilities do what they say.** Archiving, "Where used", and the refusal to swap the
file under a published photograph.

No superuser appears anywhere a permission is the thing under test: a superuser passes every
``has_perm`` unconditionally, so a test using one proves the code runs rather than that the
permission holds.
"""
import io
import itertools

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from core import usage, visibility
from core.models import ContentPage, FieldPhoto, GalleryCategory, HomePage, field_gallery_collection


def jpeg(name="photo.jpg", size=(400, 300), colour=(40, 90, 140)):
    from PIL import Image as PILImage
    data = io.BytesIO()
    PILImage.new("RGB", size, colour).save(data, "JPEG")
    return SimpleUploadedFile(name, data.getvalue(), content_type="image/jpeg")


def wagtail_image(title="test", collection=None, **kwargs):
    """A Wagtail image. ``collection`` is left to the model default unless one is asked for:
    passing None explicitly overrides the default and trips the not-null constraint."""
    from wagtail.images import get_image_model
    if collection is not None:
        kwargs["collection"] = collection
    return get_image_model().objects.create(title=title, file=jpeg(), **kwargs)


def photo(**kwargs):
    """A field photograph on its own fresh image, with whatever flags the test cares about."""
    defaults = {"alt_en": "A field photograph", "title_en": "A field photograph"}
    return FieldPhoto.objects.create(image=wagtail_image(), **{**defaults, **kwargs})


# ---------------------------------------------------------------- the rule
class VisibilityRuleTests(TestCase):
    """The predicates and the querysets answer the same question, for every possible row."""

    #: approved · in feed · archived -> is it an entry of its own? can it go in an album?
    TRUTH = {
        (True, True, False): (True, True),
        (True, False, False): (False, True),     # the album case: cleared, no card of its own
        (False, True, False): (False, False),    # the only gate that was ever there
        (False, False, False): (False, False),
        (True, True, True): (False, False),      # archiving beats everything
        (True, False, True): (False, False),
        (False, True, True): (False, False),
        (False, False, True): (False, False),
    }

    def test_every_combination_has_one_answer(self):
        from django.utils import timezone
        for approved, in_feed, archived in itertools.product([True, False], repeat=3):
            with self.subTest(approved=approved, in_feed=in_feed, archived=archived):
                FieldPhoto.objects.all().delete()
                p = photo(approved_for_publication=approved, show_in_feed=in_feed,
                          archived_at=timezone.now() if archived else None)
                visible, placeable = self.TRUTH[(approved, in_feed, archived)]

                # the predicate
                self.assertIs(visibility.is_publicly_visible(p), visible)
                self.assertIs(visibility.is_available_for_placement(p), placeable)
                # and its queryset twin, on the same row
                self.assertEqual(visibility.feed_photos().filter(pk=p.pk).exists(), visible)
                self.assertEqual(visibility.placeable_photos().filter(pk=p.pk).exists(), placeable)

    def test_state_vocabulary_is_the_same_everywhere(self):
        from django.utils import timezone
        cases = {
            "published": photo(approved_for_publication=True, show_in_feed=True),
            "approved_not_listed": photo(approved_for_publication=True, show_in_feed=False),
            "not_approved": photo(approved_for_publication=False),
            "archived": photo(approved_for_publication=True, archived_at=timezone.now()),
        }
        for expected, p in cases.items():
            with self.subTest(expected):
                self.assertEqual(visibility.state_of(p), expected)
                self.assertIn(expected, visibility.STATE_LABELS)
                # the admin column, the usage summary and the MCP field all read the same word
                self.assertEqual(usage.summary(p)["state"], expected)
                self.assertIn(visibility.STATE_LABELS[expected][0], p.visibility_state())

    def test_approval_alone_is_not_visibility(self):
        """The distinction the split exists for, stated as one assertion."""
        p = photo(approved_for_publication=True, show_in_feed=False)
        self.assertTrue(visibility.is_approved(p))             # cleared by a person
        self.assertFalse(visibility.is_publicly_visible(p))    # but no card of its own
        self.assertTrue(visibility.is_available_for_placement(p))   # and usable in an album


# ---------------------------------------------------------------- nothing moved
class BehaviourPreservedTests(TestCase):
    """The public site behaves exactly as it did before the split."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def gallery_page(self):
        page = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                           title_en="Field gallery", title_ar="معرض", live=False)
        HomePage.objects.get().add_child(instance=page)
        page.save_revision().publish()
        return page

    def test_a_new_photo_is_invisible_although_the_feed_flag_defaults_on(self):
        p = photo()
        self.assertTrue(p.show_in_feed)                        # the default is permissive
        self.assertFalse(p.approved_for_publication)           # and the gate is not
        self.assertFalse(visibility.is_publicly_visible(p))    # so nothing is public

    def test_the_upload_signal_still_publishes_nothing(self):
        collection = field_gallery_collection(create=True)
        image = wagtail_image(title="Straight from the uploader", collection=collection)
        created = FieldPhoto.objects.get(image=image)
        self.assertFalse(created.approved_for_publication)
        self.assertTrue(created.show_in_feed)
        self.assertFalse(visibility.is_publicly_visible(created))

    def test_ticking_approval_still_puts_a_photo_on_the_gallery(self):
        """The round trip an editor relies on, which copying the flag at backfill would break."""
        self.gallery_page()
        p = photo(alt_en="Condenser lifted into place")
        self.assertNotIn("Condenser lifted into place", self.client.get("/gallery/").content.decode())

        p.approved_for_publication = True
        p.save()
        self.assertIn("Condenser lifted into place", self.client.get("/gallery/").content.decode())

        p.approved_for_publication = False     # withdraw
        p.save()
        self.assertNotIn("Condenser lifted into place", self.client.get("/gallery/").content.decode())

        p.approved_for_publication = True      # and back again
        p.save()
        self.assertIn("Condenser lifted into place", self.client.get("/gallery/").content.decode())

    def test_a_photo_kept_out_of_the_feed_is_on_no_page(self):
        self.gallery_page()
        photo(alt_en="Album only photograph", approved_for_publication=True, show_in_feed=False,
              show_on_homepage=True)
        self.assertNotIn("Album only photograph", self.client.get("/gallery/").content.decode())
        self.assertNotIn("Album only photograph", self.client.get("/").content.decode())

    def test_the_category_filter_follows_the_same_rule(self):
        self.gallery_page()
        category = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        hidden = photo(category=category, approved_for_publication=True, show_in_feed=False)
        self.assertNotIn(category, list(GalleryCategory.with_approved_photos()))

        hidden.show_in_feed = True
        hidden.save()
        self.assertIn(category, list(GalleryCategory.with_approved_photos()))

    def test_the_home_page_counts_cards_the_gallery_would_show(self):
        home = HomePage.objects.get()
        listed = photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True)
        unlisted = photo(approved_for_publication=True, show_in_feed=False, show_on_homepage=True)
        chosen = {p.pk for p in home.home_gallery()}
        self.assertIn(listed.pk, chosen)
        self.assertNotIn(unlisted.pk, chosen)

    def test_archiving_removes_a_published_photo_from_everywhere(self):
        from django.utils import timezone
        self.gallery_page()
        p = photo(alt_en="Withdrawn for privacy", approved_for_publication=True,
                  show_on_homepage=True)
        self.assertIn("Withdrawn for privacy", self.client.get("/gallery/").content.decode())

        p.archived_at = timezone.now()
        p.save()
        self.assertNotIn("Withdrawn for privacy", self.client.get("/gallery/").content.decode())
        self.assertNotIn("Withdrawn for privacy", self.client.get("/").content.decode())
        self.assertTrue(FieldPhoto.objects.filter(pk=p.pk).exists())   # nothing was deleted
        self.assertTrue(p.image.file.storage.exists(p.image.file.name))

    def test_the_fingerprint_moves_when_either_new_field_moves(self):
        from django.utils import timezone
        p = photo(approved_for_publication=True)
        start = p.fingerprint()

        p.show_in_feed = False
        self.assertNotEqual(p.fingerprint(), start)

        p.show_in_feed = True
        self.assertEqual(p.fingerprint(), start)

        p.archived_at = timezone.now()
        self.assertNotEqual(p.fingerprint(), start)

    def test_publication_settings_carry_the_feed_flag(self):
        p = photo(approved_for_publication=True, show_in_feed=False)
        self.assertIn("show_in_feed", p.publication_settings())
        self.assertFalse(p.publication_settings()["show_in_feed"])
        # the four that were always there are still there, for the audit rows that store them
        for field in ("featured", "show_on_homepage", "home_order", "sort_order"):
            self.assertIn(field, p.publication_settings())


# ---------------------------------------------------------------- where used
class WhereUsedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def gallery_page(self):
        page = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                           title_en="Field gallery", title_ar="معرض", live=False)
        HomePage.objects.get().add_child(instance=page)
        page.save_revision().publish()
        return page

    def test_an_unused_photo_says_so(self):
        summary = usage.summary(photo())
        self.assertEqual(summary["placements"], [])
        self.assertFalse(summary["is_referenced"])
        self.assertEqual(summary["state"], "not_approved")

    def test_a_published_photo_lists_the_gallery(self):
        self.gallery_page()
        summary = usage.summary(photo(approved_for_publication=True))
        self.assertEqual([p["kind"] for p in summary["placements"]], ["gallery_feed"])
        self.assertTrue(summary["is_referenced"])
        self.assertTrue(summary["placements"][0]["url"].endswith("#gallery"))

    def test_a_homepage_photo_lists_both_places(self):
        self.gallery_page()
        summary = usage.summary(photo(approved_for_publication=True, show_on_homepage=True))
        self.assertEqual({p["kind"] for p in summary["placements"]}, {"gallery_feed", "homepage"})

    def test_the_ninth_homepage_photo_is_not_claimed_to_be_on_it(self):
        """show_on_homepage is a request; the home page takes eight. The panel says which."""
        self.gallery_page()
        made = [photo(approved_for_publication=True, show_on_homepage=True, home_order=i)
                for i in range(HomePage.HOME_GALLERY_LIMIT + 1)]
        kinds = [{p["kind"] for p in usage.summary(m)["placements"]} for m in made]
        on_home = [k for k in kinds if "homepage" in k]
        self.assertEqual(len(on_home), HomePage.HOME_GALLERY_LIMIT)
        self.assertNotIn("homepage", kinds[-1])

    def test_an_archived_photo_is_used_nowhere(self):
        from django.utils import timezone
        self.gallery_page()
        summary = usage.summary(photo(approved_for_publication=True, archived_at=timezone.now()))
        self.assertEqual(summary["placements"], [])
        self.assertFalse(summary["is_referenced"])

    def test_the_image_question_is_asked_of_the_image(self):
        image = wagtail_image()
        a = FieldPhoto.objects.create(image=image, approved_for_publication=True)
        FieldPhoto.objects.create(image=image, approved_for_publication=False)
        summary = usage.image_summary(image)
        self.assertEqual(len(summary["photos"]), 2)
        self.assertEqual([p.pk for p in summary["visible_photos"]], [a.pk])
        self.assertTrue(summary["is_public"])

    def test_a_referenced_image_cannot_be_deleted(self):
        """PROTECT is the enforcement; the panel only reports it. Both are asserted."""
        from django.db.models import ProtectedError
        p = photo()
        self.assertRaises(ProtectedError, p.image.delete)

    def test_the_panel_renders_on_the_edit_page(self):
        from django.urls import reverse
        self.gallery_page()
        p = photo(approved_for_publication=True)
        user = get_user_model().objects.create_user("panel-reader", password="a-long-password")
        group = Group.objects.create(name="Gallery Publisher (test)")
        group.permissions.add(*Permission.objects.filter(
            codename__in=["access_admin", "add_fieldphoto", "change_fieldphoto", "approve_fieldphoto"]))
        user.groups.add(group)
        self.client.force_login(user)
        html = self.client.get(
            reverse("wagtailsnippets_core_fieldphoto:edit", args=[p.pk])).content.decode()
        self.assertIn("Where used", html)
        self.assertIn("Published in the gallery", html)


# ---------------------------------------------------------------- image replacement
class ImageReplacementProtectionTests(TestCase):
    """Swapping the file under a published photograph must not be a way round approval."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def account(self, name, *codenames):
        """An account built the way docs/mcp-onboarding.md says to build one.

        Image rights are collection rights in Wagtail -- a GroupCollectionPermission row, not a
        plain Django permission -- so the Field gallery collection is granted explicitly. 'add'
        alone is what a Gallery Editor holds, and it is what lets Wagtail hand them 'change' on
        an image they uploaded. That is the hole under test, so it has to be built faithfully.
        """
        from wagtail.models import GroupCollectionPermission
        name = f"{name}-{get_user_model().objects.count()}"
        user = get_user_model().objects.create_user(name, password="a-long-password")
        group = Group.objects.create(name=f"group-{name}")
        group.permissions.add(*Permission.objects.filter(
            codename__in=codenames).exclude(content_type__app_label="wagtailimages"))
        for codename in codenames:
            if codename.endswith("_image"):
                GroupCollectionPermission.objects.create(
                    group=group, collection=self.gallery_collection(),
                    permission=Permission.objects.get(codename=codename,
                                                      content_type__app_label="wagtailimages"))
        user.groups.add(group)
        return user

    def gallery_collection(self):
        return field_gallery_collection(create=True)

    def field_photo(self, **kwargs):
        """A photograph whose image sits in the Field gallery collection, as a real one does.

        The image goes into that collection, so the post_save signal makes the FieldPhoto; this
        settles its flags afterwards rather than creating a second record for the same file.
        """
        image = wagtail_image(collection=self.gallery_collection())
        created = FieldPhoto.objects.get(image=image)
        for field, value in kwargs.items():
            setattr(created, field, value)
        created.save()
        return created

    def editor(self):
        """A Gallery Editor: may upload, may not approve. No change_fieldphoto, as PR #54 left it."""
        return self.account("editor", "access_admin", "add_fieldphoto", "add_image")

    def publisher(self):
        return self.account("publisher", "access_admin", "add_fieldphoto", "change_fieldphoto",
                            "approve_fieldphoto", "add_image")

    def test_an_editor_may_not_replace_the_file_of_a_published_photo(self):
        from core.image_protection import replacement_refusal
        p = self.field_photo(approved_for_publication=True, title_en="Crane on site")
        refusal = replacement_refusal(p.image, self.editor())
        self.assertIsNotNone(refusal)
        self.assertIn("Crane on site", str(refusal))

    def test_an_editor_may_replace_the_file_of_an_unpublished_photo(self):
        from core.image_protection import replacement_refusal
        p = self.field_photo(approved_for_publication=False)
        self.assertIsNone(replacement_refusal(p.image, self.editor()))

    def test_a_photo_kept_out_of_the_feed_is_not_protected_by_this_rule(self):
        """The rule guards what a visitor can see. Nothing public depends on these bytes yet."""
        from core.image_protection import replacement_refusal
        p = self.field_photo(approved_for_publication=True, show_in_feed=False)
        self.assertIsNone(replacement_refusal(p.image, self.editor()))

    def test_an_archived_photo_is_not_protected(self):
        from django.utils import timezone
        from core.image_protection import replacement_refusal
        p = self.field_photo(approved_for_publication=True, archived_at=timezone.now())
        self.assertIsNone(replacement_refusal(p.image, self.editor()))

    def test_someone_who_may_approve_is_not_blocked(self):
        from core.image_protection import replacement_refusal
        p = self.field_photo(approved_for_publication=True)
        self.assertIsNone(replacement_refusal(p.image, self.publisher()))

    def test_a_new_image_is_never_blocked(self):
        from core.image_protection import replacement_refusal
        from wagtail.images import get_image_model
        self.assertIsNone(replacement_refusal(get_image_model()(), self.editor()))
        self.assertIsNone(replacement_refusal(None, self.editor()))

    def test_the_form_refuses_the_replacement_and_keeps_the_old_file(self):
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_form
        p = self.field_photo(approved_for_publication=True)
        original = p.image.file.name
        form_class = get_image_form(get_image_model())
        form = form_class(
            data={"title": p.image.title, "collection": p.image.collection_id, "tags": ""},
            files={"file": jpeg("replacement.jpg", colour=(200, 10, 10))},
            instance=p.image, user=self.editor())
        self.assertFalse(form.is_valid())
        self.assertIn("file", form.errors)
        p.image.refresh_from_db()
        self.assertEqual(p.image.file.name, original)

    def test_the_form_still_accepts_an_edit_that_does_not_touch_the_file(self):
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_form
        p = self.field_photo(approved_for_publication=True)
        form_class = get_image_form(get_image_model())
        form = form_class(data={"title": "A better title", "collection": p.image.collection_id,
                                "tags": ""},
                          instance=p.image, user=self.editor())
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        p.image.refresh_from_db()
        self.assertEqual(p.image.title, "A better title")

    def test_the_replacement_is_refused_through_the_admin_view(self):
        from django.urls import reverse
        p = self.field_photo(approved_for_publication=True)
        original = p.image.file.name
        user = self.editor()
        # Wagtail grants change on an image to whoever uploaded it, even with 'add' alone.
        p.image.uploaded_by_user = user
        p.image.save()
        self.client.force_login(user)
        response = self.client.post(
            reverse("wagtailimages:edit", args=[p.image.pk]),
            {"title": p.image.title, "collection": p.image.collection_id, "tags": "",
             "file": jpeg("swapped.jpg", colour=(10, 200, 10))})
        self.assertEqual(response.status_code, 200)          # redisplayed with the error
        self.assertIn("cannot be replaced", response.content.decode())
        p.image.refresh_from_db()
        self.assertEqual(p.image.file.name, original)

    def test_the_multi_upload_editor_has_no_file_field_to_abuse(self):
        """The other form built from the same base: it excludes the file, so nothing is reachable."""
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_multi_form
        self.assertNotIn("file", get_image_multi_form(get_image_model()).base_fields)


# ---------------------------------------------------------------- the migration itself
class VisibilitySplitMigrationTests(TransactionTestCase):
    """core 0023 run for real, forwards and backwards, against a populated database."""

    LATEST = "0023_gallery_visibility_split"
    BEFORE = "0022_field_gallery_collection"

    def setUp(self):
        self.addCleanup(self.migrate, self.LATEST)   # leave the database at the top, whatever happens

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([("core", target)])
        executor.loader.build_graph()
        return executor.loader.project_state([("core", target)]).apps

    def populate_before(self):
        """A gallery as it is on the live site: some approved, some never looked at."""
        apps = self.migrate(self.BEFORE)
        FieldPhoto = apps.get_model("core", "FieldPhoto")
        Image = apps.get_model("wagtailimages", "Image")
        Collection = apps.get_model("wagtailcore", "Collection")
        FieldPhoto.objects.all().delete()
        Image.objects.all().delete()
        # TransactionTestCase truncates every table, the collection tree included, and the
        # historical model has no treebeard helpers to rebuild it. One root node, written out.
        root = Collection.objects.order_by("path").first()
        if root is None:
            root = Collection.objects.create(name="Root", path="0001", depth=1, numchild=0)
        made = {}
        for pk, approved in [(19, True), (20, True), (21, False), (22, False), (23, True)]:
            # A path string, not an upload: the historical model has no get_upload_to, and
            # this test is about two boolean columns, not about bytes.
            image = Image.objects.create(title=f"image-{pk}", file=f"original_images/p{pk}.jpg",
                                         width=400, height=300, collection=root)
            made[pk] = FieldPhoto.objects.create(
                pk=pk, image=image, approved_for_publication=approved,
                title_en=f"Photo {pk}", alt_en=f"Photo {pk}")
        return made

    def test_the_backfill_changes_no_photograph_s_visibility(self):
        before = self.populate_before()
        expected = {pk: p.approved_for_publication for pk, p in before.items()}

        apps = self.migrate(self.LATEST)
        FieldPhoto = apps.get_model("core", "FieldPhoto")
        for pk, was_published in expected.items():
            with self.subTest(photo=pk):
                after = FieldPhoto.objects.get(pk=pk)
                self.assertEqual(after.approved_for_publication, was_published)
                self.assertTrue(after.show_in_feed)          # the permissive default, for everyone
                self.assertIsNone(after.archived_at)
                # visibility is the product of the two, so it is exactly what it was
                self.assertEqual(after.approved_for_publication and after.show_in_feed,
                                 was_published)

    def test_photo_21_keeps_whichever_state_it_is_actually_in(self):
        """Photo 21 is named in the task as one that must stay unpublished.

        ``opal-roadmap.md`` says the opposite -- that it was left published on purpose, as the
        subject of the unpublication acceptance run -- so which it is on the live database is
        not something this repository can settle, and it is raised in the PR for Omar.

        It does not have to be settled here. The migration preserves whatever state a row is
        in, so both readings are asserted: started off the site, stays off; started on the
        site, stays on. Whichever photo 21 turns out to be, this is the guarantee.
        """
        for started_published in (False, True):
            with self.subTest(started_published=started_published):
                apps = self.migrate(self.BEFORE)
                FieldPhoto = apps.get_model("core", "FieldPhoto")
                Image = apps.get_model("wagtailimages", "Image")
                Collection = apps.get_model("wagtailcore", "Collection")
                FieldPhoto.objects.all().delete()
                Image.objects.all().delete()
                root = Collection.objects.order_by("path").first() or Collection.objects.create(
                    name="Root", path="0001", depth=1, numchild=0)
                image = Image.objects.create(title="21", file="original_images/p21.jpg",
                                             width=400, height=300, collection=root)
                FieldPhoto.objects.create(pk=21, image=image, title_en="Photo 21",
                                          approved_for_publication=started_published)

                after = self.migrate(self.LATEST).get_model("core", "FieldPhoto").objects.get(pk=21)
                self.assertEqual(after.approved_for_publication, started_published)
                self.assertEqual(after.approved_for_publication and after.show_in_feed,
                                 started_published)

    def test_an_unapproved_photo_can_still_be_published_afterwards(self):
        """What ``show_in_feed = approved_for_publication`` would have broken, asserted directly."""
        self.populate_before()
        self.migrate(self.LATEST)
        twenty_one = FieldPhoto.objects.get(pk=21)
        twenty_one.approved_for_publication = True
        twenty_one.save()
        self.assertTrue(visibility.is_publicly_visible(twenty_one))

    def test_the_migration_reverses(self):
        self.populate_before()
        self.migrate(self.LATEST)
        apps = self.migrate(self.BEFORE)
        FieldPhoto = apps.get_model("core", "FieldPhoto")
        self.assertNotIn("show_in_feed", [f.name for f in FieldPhoto._meta.get_fields()])
        self.assertNotIn("archived_at", [f.name for f in FieldPhoto._meta.get_fields()])
        self.assertTrue(FieldPhoto.objects.get(pk=19).approved_for_publication)
        self.assertFalse(FieldPhoto.objects.get(pk=21).approved_for_publication)

    def test_reversing_loses_the_distinction_and_republishes(self):
        """The documented cost of a rollback, asserted so the documentation cannot drift from it.

        A photograph deliberately kept out of the feed is, on the old rule, simply published.
        Reversing therefore puts it on the gallery. This is the reason a rollback after real use
        needs a backup and a list of the affected rows.
        """
        self.populate_before()
        self.migrate(self.LATEST)
        held_back = FieldPhoto.objects.get(pk=19)
        held_back.show_in_feed = False                 # cleared, but no card of its own
        held_back.save()
        self.assertFalse(visibility.is_publicly_visible(held_back))

        apps = self.migrate(self.BEFORE)
        after = apps.get_model("core", "FieldPhoto").objects.get(pk=19)
        self.assertTrue(after.approved_for_publication)   # on the old rule: published again
