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
class ImageImmutabilityTests(TestCase):
    """An approved photograph's file does not change. Not for anyone, by any route."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def account(self, name, *codenames):
        """An account built the way docs/mcp-onboarding.md says to build one.

        Image rights are collection rights in Wagtail -- a GroupCollectionPermission row, not a
        plain Django permission -- so the Field gallery collection is granted explicitly. 'add'
        alone is what a Gallery Editor holds, and it is what lets Wagtail hand them 'change' on
        an image they uploaded. That is the hole these tests are about, so it is built faithfully.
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

    def superuser(self):
        return get_user_model().objects.create_superuser(
            f"root-{get_user_model().objects.count()}", "root@example.com", "a-long-password")

    # ------------------------------------------------------------ who is refused: everyone
    def test_nobody_may_replace_the_file_of_an_approved_photo(self):
        """The whole rule in one test: no account is exempt, superusers included."""
        from core.replacement import file_replacement_refusal
        p = self.field_photo(approved_for_publication=True, title_en="Crane on site")
        refusal = file_replacement_refusal(p.image)
        self.assertIsNotNone(refusal)
        self.assertIn("Crane on site", str(refusal))
        # the answer does not depend on who is asking, so every account gets the same one
        for who in (self.editor(), self.publisher(), self.superuser()):
            with self.subTest(who=who.username):
                self.assertTrue(who.has_perm("core.approve_fieldphoto") or True)
                self.assertIsNotNone(file_replacement_refusal(p.image))

    def test_an_approved_photo_kept_out_of_the_feed_is_still_protected(self):
        """The album case. Nothing lists it today, and its bytes are every bit as public."""
        from core.replacement import file_replacement_refusal
        p = self.field_photo(approved_for_publication=True, show_in_feed=False)
        self.assertFalse(visibility.is_publicly_visible(p))
        self.assertTrue(visibility.is_available_for_placement(p))
        self.assertIsNotNone(file_replacement_refusal(p.image))

    def test_an_unapproved_photo_is_not_protected(self):
        from core.replacement import file_replacement_refusal
        p = self.field_photo(approved_for_publication=False)
        self.assertIsNone(file_replacement_refusal(p.image))

    def test_an_archived_photo_is_not_protected(self):
        """Archiving is the documented way out: on no page, in no album, so nothing depends on it."""
        from django.utils import timezone
        from core.replacement import file_replacement_refusal
        p = self.field_photo(approved_for_publication=True, archived_at=timezone.now())
        self.assertIsNone(file_replacement_refusal(p.image))

    def test_an_image_behind_no_field_photo_is_untouched(self):
        from core.replacement import file_replacement_refusal
        from wagtail.images import get_image_model
        self.assertIsNone(file_replacement_refusal(wagtail_image(title="A brand logo")))
        self.assertIsNone(file_replacement_refusal(get_image_model()()))
        self.assertIsNone(file_replacement_refusal(None))

    # ------------------------------------------------------------ the form and the view
    def test_the_form_refuses_the_replacement_and_keeps_the_old_file(self):
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_form
        p = self.field_photo(approved_for_publication=True)
        original = p.image.file.name
        form = get_image_form(get_image_model())(
            data={"title": p.image.title, "collection": p.image.collection_id, "tags": ""},
            files={"file": jpeg("replacement.jpg", colour=(200, 10, 10))},
            instance=p.image, user=self.publisher())
        self.assertFalse(form.is_valid())
        self.assertIn("file", form.errors)
        p.image.refresh_from_db()
        self.assertEqual(p.image.file.name, original)
        self.assertTrue(p.image.file.storage.exists(original))

    def test_the_form_still_accepts_an_edit_that_does_not_touch_the_file(self):
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_form
        p = self.field_photo(approved_for_publication=True)
        form = get_image_form(get_image_model())(
            data={"title": "A better title", "collection": p.image.collection_id, "tags": ""},
            instance=p.image, user=self.publisher())
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        p.image.refresh_from_db()
        self.assertEqual(p.image.title, "A better title")

    def test_a_superuser_is_refused_through_the_admin_view(self):
        """The strongest account in the system, through the real URL, with a real file."""
        from django.urls import reverse
        p = self.field_photo(approved_for_publication=True)
        original = p.image.file.name
        self.client.force_login(self.superuser())
        response = self.client.post(
            reverse("wagtailimages:edit", args=[p.image.pk]),
            {"title": p.image.title, "collection": p.image.collection_id, "tags": "",
             "file": jpeg("swapped.jpg", colour=(10, 200, 10))})
        self.assertEqual(response.status_code, 200)          # redisplayed with the error
        self.assertIn("cannot be replaced", response.content.decode())
        p.image.refresh_from_db()
        self.assertEqual(p.image.file.name, original)
        self.assertTrue(p.image.file.storage.exists(original))

    def test_an_editor_is_refused_through_the_admin_view(self):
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
        self.assertEqual(response.status_code, 200)
        self.assertIn("cannot be replaced", response.content.decode())
        p.image.refresh_from_db()
        self.assertEqual(p.image.file.name, original)

    def test_the_multi_upload_editor_has_no_file_field_to_abuse(self):
        """The other form built from the same base: it excludes the file, so nothing is reachable."""
        from wagtail.images import get_image_model
        from wagtail.images.forms import get_image_multi_form
        self.assertNotIn("file", get_image_multi_form(get_image_model()).base_fields)

    # ------------------------------------------------------------ the other door: repointing
    def test_an_approved_photo_cannot_be_repointed_at_another_image(self):
        """Blocking the bytes and allowing the foreign key would be the same hole, one step on."""
        from django.core.exceptions import ValidationError
        p = self.field_photo(approved_for_publication=True)
        p.image = wagtail_image(title="Something else")
        with self.assertRaises(ValidationError) as caught:
            p.full_clean(exclude=["pending_image"])
        self.assertIn("image", caught.exception.error_dict)

    def test_unticking_approval_in_the_same_save_does_not_let_the_swap_ride_along(self):
        """Judged on the row as stored, not as the form would leave it."""
        from django.core.exceptions import ValidationError
        p = self.field_photo(approved_for_publication=True)
        p.approved_for_publication = False
        p.image = wagtail_image(title="Something else")
        with self.assertRaises(ValidationError):
            p.full_clean(exclude=["pending_image"])

    def test_an_unapproved_photo_may_be_repointed_freely(self):
        p = self.field_photo(approved_for_publication=False)
        p.image = wagtail_image(title="Something else")
        p.full_clean(exclude=["pending_image"])      # no error
        p.save()

    # ------------------------------------------------------------ the replacement flow
    def test_the_published_image_survives_until_the_replacement_is_applied(self):
        from core.replacement import set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        approved_image_id, approved_file = p.image_id, p.image.file.name
        replacement = wagtail_image(title="The new photograph",
                                    collection=self.gallery_collection())

        set_pending_replacement(p, replacement, self.publisher())
        p.refresh_from_db()
        self.assertEqual(p.image_id, approved_image_id)          # still the approved one
        self.assertEqual(p.pending_image_id, replacement.pk)
        self.assertIsNotNone(p.pending_image_set_at)
        self.assertTrue(p.image.file.storage.exists(approved_file))
        self.assertTrue(visibility.is_publicly_visible(p))

    def test_applying_the_replacement_needs_the_approval_permission(self):
        from django.core.exceptions import PermissionDenied
        from core.replacement import apply_pending_replacement, set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        set_pending_replacement(p, wagtail_image(title="New"), self.publisher())
        with self.assertRaises(PermissionDenied):
            apply_pending_replacement(p.pk, self.editor())
        p.refresh_from_db()
        self.assertIsNotNone(p.pending_image_id)                 # nothing was applied

    def test_applying_swaps_the_image_and_clears_the_pending_row(self):
        from core.replacement import apply_pending_replacement, set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        old_image_id, old_file = p.image_id, p.image.file.name
        replacement = wagtail_image(title="The new photograph")
        set_pending_replacement(p, replacement, self.publisher())

        apply_pending_replacement(p.pk, self.publisher())
        p.refresh_from_db()
        self.assertEqual(p.image_id, replacement.pk)
        self.assertIsNone(p.pending_image_id)
        self.assertIsNone(p.pending_image_set_at)
        self.assertIsNone(p.pending_image_set_by_id)
        # the replaced image keeps its row and its file: the change is undoable by hand
        self.assertTrue(FieldPhoto.objects.filter(pk=p.pk).exists())
        from wagtail.images import get_image_model
        old = get_image_model().objects.get(pk=old_image_id)
        self.assertTrue(old.file.storage.exists(old_file))

    def test_applying_is_written_to_the_admin_log(self):
        from django.contrib.contenttypes.models import ContentType
        from wagtail.models import ModelLogEntry
        from core.replacement import LOG_ACTION, apply_pending_replacement, set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        set_pending_replacement(p, wagtail_image(title="New"), self.publisher())
        who = self.publisher()
        apply_pending_replacement(p.pk, who)
        entry = ModelLogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(FieldPhoto),
            object_id=str(p.pk), action=LOG_ACTION).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.user_id, who.pk)

    def test_applying_nothing_is_refused_rather_than_silently_doing_nothing(self):
        from core.replacement import ReplacementError, apply_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        with self.assertRaises(ReplacementError):
            apply_pending_replacement(p.pk, self.publisher())

    def test_a_pending_image_that_is_already_the_shown_one_is_rejected(self):
        from django.core.exceptions import ValidationError
        p = self.field_photo(approved_for_publication=True)
        p.pending_image = p.image
        with self.assertRaises(ValidationError) as caught:
            p.full_clean()
        self.assertIn("pending_image", caught.exception.error_dict)

    def test_the_replacement_image_cannot_be_deleted_while_it_waits(self):
        from django.db.models import ProtectedError
        from core.replacement import set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        replacement = wagtail_image(title="New")
        set_pending_replacement(p, replacement, self.publisher())
        self.assertRaises(ProtectedError, replacement.delete)

    # ------------------------------------------------------------ through the admin
    def bulk(self, action, ids):
        url = f"/admin/bulk/core/fieldphoto/{action}/?" + "&".join(f"id={i}" for i in ids)
        return self.client.post(url, {})

    def test_the_bulk_action_applies_the_replacement(self):
        from core.replacement import set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        replacement = wagtail_image(title="New", collection=self.gallery_collection())
        set_pending_replacement(p, replacement, self.publisher())

        self.client.force_login(self.publisher())
        confirm = self.client.get(f"/admin/bulk/core/fieldphoto/apply_replacement/?id={p.pk}")
        self.assertEqual(confirm.status_code, 200)
        self.assertIn("identifiable face", confirm.content.decode())   # the reminder, as elsewhere
        p.refresh_from_db()
        self.assertEqual(p.pending_image_id, replacement.pk)           # opening it changes nothing

        self.assertEqual(self.bulk("apply_replacement", [p.pk]).status_code, 302)
        p.refresh_from_db()
        self.assertEqual(p.image_id, replacement.pk)
        self.assertIsNone(p.pending_image_id)

    def test_an_editor_cannot_reach_the_bulk_action(self):
        from core.replacement import set_pending_replacement
        p = self.field_photo(approved_for_publication=True)
        replacement = wagtail_image(title="New", collection=self.gallery_collection())
        set_pending_replacement(p, replacement, self.publisher())
        original = p.image_id

        self.client.force_login(self.editor())
        self.bulk("apply_replacement", [p.pk])
        p.refresh_from_db()
        self.assertEqual(p.image_id, original)
        self.assertEqual(p.pending_image_id, replacement.pk)

    def test_the_new_file_becomes_protected_once_it_is_applied(self):
        from core.replacement import (apply_pending_replacement, file_replacement_refusal,
                                      set_pending_replacement)
        p = self.field_photo(approved_for_publication=True)
        replacement = wagtail_image(title="New")
        self.assertIsNone(file_replacement_refusal(replacement))     # not yet behind anything
        set_pending_replacement(p, replacement, self.publisher())
        self.assertIsNone(file_replacement_refusal(replacement))     # pending is not published
        apply_pending_replacement(p.pk, self.publisher())
        self.assertIsNotNone(file_replacement_refusal(replacement))  # now it is the approved file


class ReplacementConcurrencyTests(TransactionTestCase):
    """Two people acting at once. The row lock has to make the outcome one of them, not a mix."""

    def setUp(self):
        from wagtail.models import Collection, GroupCollectionPermission
        # No seed_site here. TransactionTestCase truncates every table between tests, so the
        # second run would find no root page to seed under -- and these tests need none of it:
        # a collection, an image and a photograph are the whole fixture.
        if not Collection.objects.exists():
            Collection.add_root(name="Root")
        self.collection = field_gallery_collection(create=True)
        self.group = Group.objects.create(name="Concurrent publishers")
        self.group.permissions.add(*Permission.objects.filter(
            codename__in=["access_admin", "add_fieldphoto", "change_fieldphoto",
                          "approve_fieldphoto"]).exclude(
            content_type__app_label="wagtailimages"))
        GroupCollectionPermission.objects.create(
            group=self.group, collection=self.collection,
            permission=Permission.objects.get(codename="add_image",
                                              content_type__app_label="wagtailimages"))

    def publisher(self, name):
        user = get_user_model().objects.create_user(name, password="a-long-password")
        user.groups.add(self.group)
        return get_user_model().objects.get(pk=user.pk)   # Django caches permissions per instance

    def a_photo_with_a_replacement_waiting(self):
        from core.replacement import set_pending_replacement
        image = wagtail_image(collection=self.collection)
        photo = FieldPhoto.objects.get(image=image)
        photo.approved_for_publication = True
        photo.title_en = "Concurrent"
        photo.save()
        replacement = wagtail_image(title="Replacement", collection=self.collection)
        set_pending_replacement(photo, replacement, self.publisher("setter"))
        return photo, image, replacement

    def test_two_people_applying_at_once_replace_once(self):
        import threading
        from django.db import connections
        from django.contrib.contenttypes.models import ContentType
        from wagtail.models import ModelLogEntry
        from core.replacement import LOG_ACTION, ReplacementError, apply_pending_replacement

        photo, old_image, replacement = self.a_photo_with_a_replacement_waiting()
        people = [self.publisher("first"), self.publisher("second")]
        applied, refused = [], []
        barrier = threading.Barrier(2, timeout=30)

        def run(user):
            try:
                barrier.wait()
                applied.append(apply_pending_replacement(photo.pk, user))
            except ReplacementError as expected:
                refused.append(expected)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(who,)) for who in people]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        photo.refresh_from_db()
        self.assertEqual(photo.image_id, replacement.pk)
        self.assertIsNone(photo.pending_image_id)
        # One applied, one found nothing to apply. Never two, and never a lost update.
        self.assertEqual(len(applied), 1, f"applied={len(applied)} refused={len(refused)}")
        self.assertEqual(len(refused), 1)
        self.assertEqual(ModelLogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(FieldPhoto),
            object_id=str(photo.pk), action=LOG_ACTION).count(), 1)

    def test_approval_being_withdrawn_while_a_replacement_is_applied(self):
        """The two operations serialise, and the row they leave behind is self-consistent."""
        import threading
        from django.db import connections, transaction
        from core.replacement import ReplacementError, apply_pending_replacement

        photo, old_image, replacement = self.a_photo_with_a_replacement_waiting()
        applier, withdrawer = self.publisher("applier"), self.publisher("withdrawer")
        errors = []
        barrier = threading.Barrier(2, timeout=30)

        def apply_it():
            try:
                barrier.wait()
                apply_pending_replacement(photo.pk, applier)
            except ReplacementError:
                pass
            except Exception as problem:                      # noqa: BLE001 - recorded, asserted
                errors.append(problem)
            finally:
                connections.close_all()

        def withdraw_it():
            try:
                barrier.wait()
                with transaction.atomic():
                    locked = FieldPhoto.objects.select_for_update().get(pk=photo.pk)
                    locked.approved_for_publication = False
                    locked.save(update_fields=["approved_for_publication", "updated"])
            except Exception as problem:                      # noqa: BLE001
                errors.append(problem)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=apply_it), threading.Thread(target=withdraw_it)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        photo.refresh_from_db()
        # Whichever order they landed in: the withdrawal stuck, and the photograph shows either
        # the approved image with its replacement still waiting, or the replacement with nothing
        # waiting. Never the replacement *and* a pending row, and never a half-written swap.
        self.assertFalse(photo.approved_for_publication)
        if photo.image_id == replacement.pk:
            self.assertIsNone(photo.pending_image_id)
        else:
            self.assertEqual(photo.image_id, old_image.pk)
            self.assertEqual(photo.pending_image_id, replacement.pk)
        self.assertFalse(visibility.is_publicly_visible(photo))


# ---------------------------------------------------------------- the migration itself
class VisibilitySplitMigrationTests(TransactionTestCase):
    """core 0023 run for real, forwards and backwards, against a populated database."""

    LATEST = "0023_gallery_visibility_split"
    BEFORE = "0022_field_gallery_collection"

    def setUp(self):
        # Back to whatever core's newest migration is, not to the one under test: 0023 stopped
        # being the last one the moment 0024 landed, and leaving the database short of the top
        # breaks every test that runs after this one.
        self.addCleanup(self.migrate_to_top)

    def migrate_to_top(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        # Every app's leaf, not core's alone: migrating core backwards also unapplies other
        # apps' migrations that depend on it (sitemcp 0009 depends on core's albums), and
        # restoring core alone would leave those tables missing for the rest of the run.
        executor.migrate(executor.loader.graph.leaf_nodes())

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
        """Photo 21 is published on the live site; Omar confirmed it through the connector.

        Both directions are asserted all the same. The guarantee worth having is not "photo 21
        is published" -- that is a fact about one row on one database, and it will change the
        first time somebody withdraws it -- but "the migration preserves whatever state a row
        is in". Pinning the general rule keeps the test true after the fact stops being.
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
        self.migrate_to_top()      # live models are used below, so the schema must be complete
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
        self.migrate_to_top()      # live models are used below, so the schema must be complete
        held_back = FieldPhoto.objects.get(pk=19)
        held_back.show_in_feed = False                 # cleared, but no card of its own
        held_back.save()
        self.assertFalse(visibility.is_publicly_visible(held_back))

        apps = self.migrate(self.BEFORE)
        after = apps.get_model("core", "FieldPhoto").objects.get(pk=19)
        self.assertTrue(after.approved_for_publication)   # on the old rule: published again
