"""The album editor and the two gallery roles.

Two things are tested here that are easy to get wrong in opposite directions. The chooser must
show the photograph, because an album of nine grey icons cannot be curated; and the roles must
grant only what they say they grant, because a permission handed out by a command nobody reads
is a permission nobody knows about.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from io import StringIO
import pathlib

from wagtail.models import Collection, GroupCollectionPermission, GroupPagePermission, Page

from core import permissions, photo_guard, visibility
from core.choosers import FieldPhotoChooser, FieldPhotoChooserViewSet, thumbnail
from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         GalleryCategory, field_gallery_collection)
from core.test_albums import ON, AlbumTestCase
from core import albums
from django.urls import reverse
from core.test_visibility import photo

User = get_user_model()


# ---------------------------------------------------------------- the chooser
@override_settings(**ON)
class ChooserTests(AlbumTestCase):
    """A photograph is not its title."""

    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_superuser("curator", "c@example.com", "pw-long-enough")
        self.client.force_login(self.staff)

    def test_the_widget_the_album_editor_uses_is_ours(self):
        """Pinned because of how it is installed.

        ``SnippetChooserViewSet`` builds its widget in a ``widget_class`` property of its own
        and never looks at ``base_widget_class``, so the obvious way to set it is silently
        ignored. If a Wagtail upgrade changes that, this is where it shows up.
        """
        widget = FieldPhoto.snippet_viewset.chooser_viewset.widget_class
        self.assertIsInstance(widget, FieldPhotoChooser)
        self.assertEqual(widget.template_name, "core/admin/field_photo_chooser.html")

    def test_the_chosen_photograph_is_rendered_as_a_picture(self):
        album = self.make_album(photos=[self.approved()])
        body = self.client.get(f"/admin/pages/{album.pk}/edit/").content.decode()
        self.assertIn("data-chooser-image", body)
        self.assertIn("fill-80x80", body)

    def modal(self):
        """The modal's markup. The view answers JSON with the HTML inside it, so the Arabic
        arrives as \\u-escapes and a plain substring check on the body would miss it."""
        answer = self.client.get("/admin/snippets/choose/core/fieldphoto/?multiple=1")
        self.assertEqual(answer.status_code, 200)
        return answer.json()["html"]

    def test_the_modal_shows_the_photograph_its_category_and_whether_it_is_approved(self):
        """Approval is what makes a photograph eligible, so it is on the row, not two clicks away."""
        self.approved()
        photo(approved_for_publication=False)
        body = self.modal()
        self.assertIn("field-photo-chooser__thumb", body)
        self.assertIn("Approved, not listed on its own", body)
        self.assertIn("Not approved for publication", body)
        self.assertIn("معتمدة", body)                        # and in Arabic, as everywhere else

    def test_the_cells_carry_no_stray_class_attribute(self):
        """A column with no classname rendered `class="None"`, which is a class called None."""
        self.approved()
        self.assertNotIn('class="None"', self.modal())

    def test_choosing_one_returns_its_thumbnail_so_the_field_can_draw_it(self):
        """Without this the field would show the photograph chosen before it until a reload."""
        from django.urls import reverse
        chosen = self.approved()
        url = reverse(FieldPhoto.snippet_viewset.chooser_viewset.get_url_name("chosen"),
                      args=[chosen.pk])
        body = self.client.get(url).json()
        self.assertIn("preview", body["result"])
        self.assertIn("fill-80x80", body["result"]["preview"]["url"])

    def test_choosing_several_at_once_returns_their_thumbnails_too(self):
        """The path an album is actually filled by.

        The single and multiple chooser are separate classes sharing one method. Overriding
        only the single one left every photograph added through the tick boxes drawing a
        broken image until the page was reloaded -- which a screenshot caught and no
        service-level test would have.
        """
        from django.urls import reverse
        chosen = [self.approved(), self.approved(), self.approved()]
        url = reverse(FieldPhoto.snippet_viewset.chooser_viewset.get_url_name("chosen_multiple"))
        body = self.client.get(url, {"id": [p.pk for p in chosen]}).json()
        self.assertEqual(len(body["result"]), 3)
        for each in body["result"]:
            with self.subTest(each["id"]):
                self.assertIn("fill-80x80", each["preview"]["url"])

    def test_a_photograph_whose_file_has_gone_still_lets_someone_choose(self):
        """Wagtail answers a missing file with its own not-found rendition rather than raising,
        so the row draws a placeholder and the modal opens. The point of the test is that
        nothing throws: one broken file must not shut the chooser."""
        broken = self.approved()
        broken.image.file.name = "images/gone-missing.jpg"
        broken.image.save()
        self.assertIn("url", thumbnail(broken))
        self.assertIn("field-photo-chooser__thumb", self.modal())

    def test_the_modal_does_not_query_once_per_row(self):
        """``select_related`` on the chooser's object list, pinned.

        Every row draws a thumbnail and names a category. Without it that is two queries a
        row, and the modal is the one screen an editor opens over and over.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries_for(count):
            for _ in range(count):
                self.approved()
            url = "/admin/snippets/choose/core/fieldphoto/?multiple=1"
            self.client.get(url)                             # renditions exist before counting
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(captured)

        few = queries_for(3)
        many = queries_for(9)
        self.assertEqual(few, many, "the modal reads once per page, not once per photograph")


# ---------------------------------------------------------------- the roles
class PermissionCommandTests(AlbumTestCase):
    """``gallery_permissions``: dry by default, idempotent, and narrowing as well as widening."""

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)

    def run_command(self, *args):
        out = StringIO()
        call_command("gallery_permissions", *args, stdout=out, stderr=out)
        return out.getvalue()

    def groups(self):
        return set(Group.objects.values_list("name", flat=True))

    # ------------------------------------------------------------ dry by default
    def test_a_plain_run_writes_nothing(self):
        before = self.groups()
        output = self.run_command()
        self.assertIn("Dry run", output)
        self.assertIn("NOT written", output)
        self.assertEqual(self.groups(), before)
        self.assertNotIn(permissions.EDITOR, self.groups())

    def test_apply_is_what_writes(self):
        self.run_command("--apply")
        self.assertIn(permissions.EDITOR, self.groups())
        self.assertIn(permissions.PUBLISHER, self.groups())

    # ------------------------------------------------------------ idempotent
    def test_running_it_twice_changes_nothing_the_second_time(self):
        self.run_command("--apply")
        output = self.run_command()
        self.assertIn("Nothing to change", output)

    def test_a_second_apply_is_also_a_no_op(self):
        self.run_command("--apply")
        before = self.snapshot()
        self.run_command("--apply")
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        return {
            "model": sorted(Group.objects.filter(name__in=[permissions.EDITOR, permissions.PUBLISHER])
                            .values_list("name", "permissions__codename")),
            "page": sorted(GroupPagePermission.objects.values_list("group__name", "permission__codename")),
            "collection": sorted(GroupCollectionPermission.objects
                                 .values_list("group__name", "permission__codename")),
        }

    # ------------------------------------------------------------ narrowing
    def test_a_group_widened_by_hand_is_narrowed_back(self):
        """The list here is the definition, not a floor.

        Somebody ticking an extra box in Wagtail's Groups screen is how a role quietly grows
        into something nobody signed off. Re-running the command puts it back.
        """
        self.run_command("--apply")
        editors = Group.objects.get(name=permissions.EDITOR)
        editors.permissions.add(Permission.objects.get(content_type__app_label="core",
                                                       codename="delete_fieldphoto"))
        GroupPagePermission.objects.create(
            group=editors, page=Page.objects.get(slug="gallery"),
            permission=Permission.objects.get(content_type__app_label="wagtailcore",
                                              codename="publish_page"))

        plan = self.run_command()
        self.assertIn("- permission  core.delete_fieldphoto", plan)
        self.assertIn("- on the gallery page  publish_page", plan)

        self.run_command("--apply")
        self.assertNotIn("delete_fieldphoto",
                         set(editors.permissions.values_list("codename", flat=True)))
        self.assertNotIn("publish_page",
                         set(GroupPagePermission.objects.filter(group=editors)
                             .values_list("permission__codename", flat=True)))

    def test_groups_it_does_not_name_are_left_alone(self):
        others = Group.objects.create(name="Accounts")
        others.permissions.add(Permission.objects.get(content_type__app_label="core",
                                                      codename="view_fieldphoto"))
        self.run_command("--apply")
        self.assertEqual(list(others.permissions.values_list("codename", flat=True)),
                         ["view_fieldphoto"])

    # ------------------------------------------------------------ what each role gets
    def test_an_editor_may_build_albums_but_not_publish_them(self):
        self.run_command("--apply")
        verbs = self.page_verbs(permissions.EDITOR)
        self.assertEqual(verbs, {"add_page", "change_page"})
        self.assertNotIn("publish_page", verbs)

    def test_a_publisher_may_publish(self):
        self.run_command("--apply")
        self.assertIn("publish_page", self.page_verbs(permissions.PUBLISHER))

    def test_nobody_is_given_delete_on_the_gallery_page(self):
        """It is the parent of every album; deleting it takes all of them."""
        self.run_command("--apply")
        for name in (permissions.EDITOR, permissions.PUBLISHER):
            with self.subTest(name):
                for withheld in permissions.WITHHELD_PAGE_PERMISSIONS:
                    self.assertNotIn(f"{withheld}_page", self.page_verbs(name))

    def test_neither_role_may_delete_a_photograph(self):
        """Deleting an asset is not curation: an album elsewhere may be using it."""
        self.run_command("--apply")
        for name in (permissions.EDITOR, permissions.PUBLISHER):
            with self.subTest(name):
                held = set(Group.objects.get(name=name).permissions
                           .values_list("codename", flat=True))
                self.assertNotIn("delete_fieldphoto", held)
                self.assertNotIn("delete_image", held)

    def test_rights_are_on_the_field_gallery_collection_only(self):
        """An image right in Wagtail is a right over a collection. Products and brands are
        in other collections and stay out of reach."""
        self.run_command("--apply")
        other = Collection.get_first_root_node().add_child(name="Product shots")
        for name in (permissions.EDITOR, permissions.PUBLISHER):
            with self.subTest(name):
                reach = set(GroupCollectionPermission.objects
                            .filter(group__name=name).values_list("collection__name", flat=True))
                self.assertEqual(reach, {field_gallery_collection().name})
                self.assertNotIn(other.name, reach)

    def page_verbs(self, group_name):
        return set(GroupPagePermission.objects.filter(group__name=group_name)
                   .values_list("permission__codename", flat=True))

    # ------------------------------------------------------------ refusing to guess
    def test_it_stops_rather_than_guess_when_there_is_no_gallery_page(self):
        with self.assertRaises(CommandError) as caught:
            self.run_command("--gallery-slug", "no-such-page")
        self.assertIn("No page with slug", str(caught.exception))

    def test_it_stops_rather_than_guess_when_the_collection_is_missing(self):
        field_gallery_collection().delete()
        with self.assertRaises(CommandError) as caught:
            self.run_command()
        self.assertIn("Field gallery image collection", str(caught.exception))


class RoleBehaviourTests(AlbumTestCase):
    """What the groups mean in practice, exercised through the admin as the user sees it.

    The tests above check which rows the command writes. These check what those rows buy,
    because a permission list that looks right and behaves differently is the failure worth
    catching.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enabled = override_settings(**ON)
        cls.enabled.enable()

    @classmethod
    def tearDownClass(cls):
        cls.enabled.disable()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.editor = self.member(permissions.EDITOR, "edna")
        self.publisher = self.member(permissions.PUBLISHER, "pedro")
        self.album = self.make_album(photos=[self.approved()])

    def member(self, group_name, username):
        person = User.objects.create_user(username, f"{username}@example.com", "pw-long-enough")
        person.groups.add(Group.objects.get(name=group_name))
        return person

    def as_(self, person):
        self.client.force_login(person)
        return self.client

    # ------------------------------------------------------------ the admin at all
    def test_both_roles_can_get_into_the_admin(self):
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                self.assertEqual(self.as_(person).get("/admin/").status_code, 200)

    def test_both_roles_can_open_an_album_to_edit_it(self):
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                answer = self.as_(person).get(f"/admin/pages/{self.album.pk}/edit/")
                self.assertEqual(answer.status_code, 200)

    def test_both_roles_can_add_an_album_under_the_gallery(self):
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                answer = self.as_(person).get(
                    f"/admin/pages/add/core/galleryalbumpage/{self.gallery.pk}/")
                self.assertEqual(answer.status_code, 200)

    # ------------------------------------------------------------ publishing
    def test_an_editor_is_not_offered_publish(self):
        body = self.as_(self.editor).get(f"/admin/pages/{self.album.pk}/edit/").content.decode()
        self.assertNotIn('value="action-publish"', body)

    def test_a_publisher_is(self):
        body = self.as_(self.publisher).get(f"/admin/pages/{self.album.pk}/edit/").content.decode()
        self.assertIn('value="action-publish"', body)

    def publish_post(self, album):
        """A complete, valid publish of an album that holds one eligible photograph.

        Valid on purpose. An incomplete post would be refused by the empty-album rule and the
        test would pass without the permission having been consulted at all -- which is why
        the publisher control below runs the identical payload and must succeed.
        """
        item = album.items.first()
        return {
            "title_en": album.title_en, "title_ar": album.title_ar,
            "slug": album.slug, "home_order": "0",
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1",
            "items-MIN_NUM_FORMS": "0", "items-MAX_NUM_FORMS": "1000",
            "items-0-id": str(item.pk), "items-0-photo": str(item.photo_id),
            "items-0-ORDER": "1", "items-0-DELETE": "",
            "action-publish": "action-publish",
        }

    def test_an_editor_posting_publish_anyway_does_not_publish(self):
        """The button being absent is a courtesy; the permission is the control."""
        album = self.make_album("Draft album", photos=[self.approved()], publish=False)
        self.assertFalse(album.live)
        self.as_(self.editor).post(f"/admin/pages/{album.pk}/edit/", self.publish_post(album))
        self.assertFalse(GalleryAlbumPage.objects.get(pk=album.pk).live,
                         "an editor published an album by posting the button they cannot see")

    def test_the_same_post_from_a_publisher_does_publish(self):
        """The control for the test above: identical payload, the one difference being the
        group the account is in. Without this, the refusal could be any validation error."""
        album = self.make_album("Draft album", photos=[self.approved()], publish=False)
        self.as_(self.publisher).post(f"/admin/pages/{album.pk}/edit/", self.publish_post(album))
        self.assertTrue(GalleryAlbumPage.objects.get(pk=album.pk).live,
                        "the payload itself is rejected, so the editor test proves nothing")

    def test_an_editor_cannot_unpublish_a_live_album(self):
        answer = self.as_(self.editor).post(f"/admin/pages/{self.album.pk}/unpublish/")
        self.assertIn(answer.status_code, (302, 403))
        self.assertTrue(GalleryAlbumPage.objects.get(pk=self.album.pk).live)

    # ------------------------------------------------------------ what is out of reach
    def test_neither_role_can_delete_the_gallery_page(self):
        """It is the parent of every album."""
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                self.as_(person).post(f"/admin/pages/{self.gallery.pk}/delete/")
                self.assertTrue(Page.objects.filter(pk=self.gallery.pk).exists())

    def test_neither_role_can_edit_a_page_outside_the_gallery(self):
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                answer = self.as_(person).get(f"/admin/pages/{self.home.pk}/edit/")
                self.assertIn(answer.status_code, (302, 403))

    def test_neither_role_can_delete_a_photograph(self):
        """An album somewhere else may be using it, and deleting an asset is not curation."""
        subject = self.approved()
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                self.as_(person).post(f"/admin/snippets/core/fieldphoto/delete/{subject.pk}/")
                self.assertTrue(FieldPhoto.objects.filter(pk=subject.pk).exists())

    def test_an_editor_can_still_change_a_photograph_they_may_not_delete(self):
        subject = self.approved()
        answer = self.as_(self.editor).get(f"/admin/snippets/core/fieldphoto/edit/{subject.pk}/")
        self.assertEqual(answer.status_code, 200)


# ---------------------------------------------------------------- a published photograph
class PublishedPhotographIsFrozenTests(AlbumTestCase):
    """``change_fieldphoto`` must not amount to publishing.

    Only ``approved_for_publication`` and ``show_in_feed`` carry a panel permission. The alt
    text a visitor's screen reader reads, the caption under the photograph, and the four
    fields that decide where on the site it turns up were editable by anyone holding
    ``change_fieldphoto`` -- which is the whole of the editor role. These tests are the
    protection that lets the role keep that permission.
    """

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.editor = self.member(permissions.EDITOR, "edna")
        self.publisher = self.member(permissions.PUBLISHER, "pedro")

    def member(self, group_name, username):
        person = User.objects.create_user(username, f"{username}@example.com", "pw-long-enough")
        person.groups.add(Group.objects.get(name=group_name))
        return person

    def form_post(self, subject, **changes):
        """Everything the edit form sends, with the named fields changed."""
        data = {
            "image": str(subject.image_id),
            "alt_en": subject.alt_en or "A field photograph", "alt_ar": subject.alt_ar or "صورة",
            "title_en": subject.title_en or "", "title_ar": subject.title_ar or "",
            "caption_en": subject.caption_en or "", "caption_ar": subject.caption_ar or "",
            "home_order": str(subject.home_order), "sort_order": "",
        }
        data.update({k: str(v) for k, v in changes.items()})
        return data

    def edit(self, person, subject, **changes):
        self.client.force_login(person)
        return self.client.post(f"/admin/snippets/core/fieldphoto/edit/{subject.pk}/",
                                self.form_post(subject, **changes))

    # ------------------------------------------------------------ the predicate
    def test_a_published_photograph_is_protected_and_a_draft_is_not(self):
        self.assertTrue(photo_guard.is_protected(self.approved()))
        self.assertFalse(photo_guard.is_protected(photo(approved_for_publication=False)))
        self.assertFalse(photo_guard.is_protected(
            photo(approved_for_publication=True, archived_at=timezone.now())))

    def test_the_guard_names_the_same_rule_the_albums_use(self):
        """One predicate. A photograph cannot be protected for one purpose and open for
        another, which is how the two drift apart."""
        subject = self.approved()
        self.assertEqual(photo_guard.is_protected(subject),
                         visibility.is_available_for_placement(subject))

    # ------------------------------------------------------------ the edit form
    def test_an_editor_cannot_move_a_published_photograph_onto_the_home_page(self):
        subject = self.approved(show_on_homepage=False)
        self.edit(self.editor, subject, show_on_homepage="on")
        self.assertFalse(FieldPhoto.objects.get(pk=subject.pk).show_on_homepage)

    def test_an_editor_cannot_rewrite_a_published_photograph_s_alt_text(self):
        subject = self.approved(alt_en="Condenser units on a roof")
        self.edit(self.editor, subject, alt_en="Something else entirely")
        self.assertEqual(FieldPhoto.objects.get(pk=subject.pk).alt_en,
                         "Condenser units on a roof")

    def test_nor_feature_it_nor_reorder_it(self):
        subject = self.approved(featured=False, home_order=5)
        self.edit(self.editor, subject, featured="on", home_order="0")
        again = FieldPhoto.objects.get(pk=subject.pk)
        self.assertFalse(again.featured)
        self.assertEqual(again.home_order, 5)

    def test_every_guarded_field_is_refused_one_at_a_time(self):
        """Field by field, so a gap in the list shows up as a named failure."""
        values = {"alt_en": "x", "alt_ar": "س", "title_en": "x", "title_ar": "س",
                  "caption_en": "x", "caption_ar": "س",
                  "featured": "on", "show_on_homepage": "on", "home_order": "7",
                  "sort_order": "3"}
        for field, value in values.items():
            with self.subTest(field):
                subject = self.approved()
                before = getattr(FieldPhoto.objects.get(pk=subject.pk), field)
                self.edit(self.editor, subject, **{field: value})
                self.assertEqual(getattr(FieldPhoto.objects.get(pk=subject.pk), field), before)

    def test_a_publisher_may_make_the_same_change(self):
        """The control. Without it these tests would pass just as well if the form were
        rejected for some reason that has nothing to do with the permission."""
        subject = self.approved(show_on_homepage=False, alt_en="Before")
        self.edit(self.publisher, subject, show_on_homepage="on", alt_en="After")
        again = FieldPhoto.objects.get(pk=subject.pk)
        self.assertTrue(again.show_on_homepage)
        self.assertEqual(again.alt_en, "After")

    def test_an_editor_may_edit_a_photograph_that_is_not_published(self):
        """Preparing one is the editor's job, and nothing they do reaches a visitor."""
        subject = photo(approved_for_publication=False, alt_en="Before")
        self.edit(self.editor, subject, alt_en="After", show_on_homepage="on")
        again = FieldPhoto.objects.get(pk=subject.pk)
        self.assertEqual(again.alt_en, "After")
        self.assertTrue(again.show_on_homepage)

    def test_an_editor_may_edit_an_archived_photograph(self):
        subject = self.approved(alt_en="Before")
        FieldPhoto.objects.filter(pk=subject.pk).update(archived_at=timezone.now())
        self.edit(self.editor, FieldPhoto.objects.get(pk=subject.pk), alt_en="After")
        self.assertEqual(FieldPhoto.objects.get(pk=subject.pk).alt_en, "After")

    def test_saving_a_published_photograph_unchanged_is_not_refused(self):
        """Pressing Save on an untouched form must not become an error."""
        subject = self.approved(alt_en="Unchanged")
        answer = self.edit(self.editor, subject)
        self.assertIn(answer.status_code, (200, 302))
        self.assertEqual(FieldPhoto.objects.get(pk=subject.pk).alt_en, "Unchanged")

    def test_withdrawing_approval_and_rewriting_in_one_save_is_still_refused(self):
        """The form writes its values onto the instance before clean() runs, so a guard that
        asked the instance would see the new, unapproved state and let the change through.
        It asks the saved row instead."""
        subject = self.approved(alt_en="Before")
        self.edit(self.editor, subject, approved_for_publication="", alt_en="After")
        self.assertEqual(FieldPhoto.objects.get(pk=subject.pk).alt_en, "Before")

    # ------------------------------------------------------------ the bulk actions
    def bulk(self, person, action, subjects, **extra):
        self.client.force_login(person)
        ids = "&".join(f"id={p.pk}" for p in subjects)
        url = (f"/admin/bulk/core/fieldphoto/{action}/?{ids}"
               f"&next=/admin/snippets/core/fieldphoto/")
        return self.client.post(url, extra)

    def test_an_editor_cannot_bulk_the_home_page_change_through_instead(self):
        """The edit form refuses this one photograph at a time; the listing would have let the
        same account do twenty at once."""
        subjects = [self.approved(show_on_homepage=False) for _ in range(3)]
        self.bulk(self.editor, "home_on", subjects)
        for each in subjects:
            with self.subTest(each.pk):
                self.assertFalse(FieldPhoto.objects.get(pk=each.pk).show_on_homepage)

    def test_a_publisher_can(self):
        subjects = [self.approved(show_on_homepage=False) for _ in range(3)]
        self.bulk(self.publisher, "home_on", subjects)
        for each in subjects:
            with self.subTest(each.pk):
                self.assertTrue(FieldPhoto.objects.get(pk=each.pk).show_on_homepage)

    def test_an_editor_can_still_bulk_unpublished_photographs(self):
        subjects = [photo(approved_for_publication=False, show_on_homepage=False)
                    for _ in range(3)]
        self.bulk(self.editor, "home_on", subjects)
        for each in subjects:
            with self.subTest(each.pk):
                self.assertTrue(FieldPhoto.objects.get(pk=each.pk).show_on_homepage)

    def test_an_editor_cannot_bulk_set_the_category_of_published_photographs(self):
        category = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lift")
        subjects = [self.approved() for _ in range(2)]
        self.bulk(self.editor, "set_category", subjects, category=str(category.pk))
        for each in subjects:
            with self.subTest(each.pk):
                self.assertIsNone(FieldPhoto.objects.get(pk=each.pk).category_id)


class MCPCompatibilityTests(AlbumTestCase):
    """The roles against the Site MCP tools, which are permission-based, not group-based.

    ``sitemcp.views.can_approve`` is ``user.has_perm("core.approve_fieldphoto")`` and nothing
    else. A command that writes a publisher group without it produces an account that can sign
    in, upload a batch, and then be refused at ``opal_gallery_publish`` -- and because this
    command narrows as well as widens, granting the permission by hand afterwards would be
    taken away again on the next run.
    """

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())

    def member(self, group_name):
        person = User.objects.create_user(group_name.replace(" ", "-"),
                                          "m@example.com", "pw-long-enough")
        person.groups.add(Group.objects.get(name=group_name))
        return User.objects.get(pk=person.pk)

    def test_a_publisher_can_approve_over_mcp(self):
        from sitemcp.views import can_approve, can_upload
        person = self.member(permissions.PUBLISHER)
        self.assertTrue(can_approve(person), "the MCP publish and unpublish tools would refuse")
        self.assertTrue(can_upload(person))

    def test_an_editor_can_upload_over_mcp_but_not_approve(self):
        from sitemcp.views import can_approve, can_upload
        person = self.member(permissions.EDITOR)
        self.assertTrue(can_upload(person))
        self.assertFalse(can_approve(person))

    def test_both_roles_can_hold_an_mcp_connection_at_all(self):
        """The refresh endpoint refuses a token for an account with no gallery permission."""
        from sitemcp.oauth_views import _has_any_gallery_permission
        for name in (permissions.EDITOR, permissions.PUBLISHER):
            with self.subTest(name):
                self.assertTrue(_has_any_gallery_permission(self.member(name)))

    def test_rerunning_the_command_does_not_strip_approval_from_publishers(self):
        """The narrowing behaviour is the whole risk here: a permission the list forgets is a
        permission the command removes, quietly, on a schedule."""
        from sitemcp.views import can_approve
        person = self.member(permissions.PUBLISHER)
        for run in range(3):
            call_command("gallery_permissions", "--apply", stdout=StringIO())
            with self.subTest(run=run):
                self.assertTrue(can_approve(User.objects.get(pk=person.pk)))

    def test_the_editor_list_holds_nothing_it_must_never_hold(self):
        held = set(Group.objects.get(name=permissions.EDITOR)
                   .permissions.values_list("codename", flat=True))
        for codename in permissions.NEVER_FOR_EDITORS:
            with self.subTest(codename):
                self.assertNotIn(codename, held)


class PageAuthorityTests(AlbumTestCase):
    """Wagtail page rights cover the page they hang off, not only its descendants.

    The gallery roles' rows are attached to the gallery page, because that is how a permission
    reaches albums that do not exist yet. Left alone, the same rows let both roles edit the
    gallery page itself -- ordinary editorial content, nothing to do with albums -- and let a
    publisher publish it.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enabled = override_settings(**ON)
        cls.enabled.enable()

    @classmethod
    def tearDownClass(cls):
        cls.enabled.disable()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.editor = self.member(permissions.EDITOR, "edna")
        self.publisher = self.member(permissions.PUBLISHER, "pedro")
        self.album = self.make_album(photos=[self.approved()])

    def member(self, group_name, username):
        person = User.objects.create_user(username, f"{username}@example.com", "pw-long-enough")
        person.groups.add(Group.objects.get(name=group_name))
        return person

    def as_(self, person):
        self.client.force_login(person)
        return self.client

    def test_neither_role_can_open_the_gallery_page_for_editing(self):
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                answer = self.as_(person).get(f"/admin/pages/{self.gallery.pk}/edit/")
                self.assertIn(answer.status_code, (302, 403))

    def gallery_post(self, title):
        """A complete and valid publish of the gallery page.

        ``action-publish`` matters: without it Wagtail saves a revision and leaves the live
        page alone, so an assertion on the live title would hold even for an account that had
        just written a draft over somebody's work.
        """
        data = {"title": title, "title_en": title, "title_ar": "معرض",
                "slug": self.gallery.slug, "kind": "gallery",
                "lead_en": "", "lead_ar": "", "seo_title": "", "search_description": "",
                "action-publish": "action-publish"}
        # The page has two inline formsets. Their management forms are not optional: without
        # them the post is rejected before any permission is consulted, and a test built on
        # that would be measuring nothing.
        for formset in ("comments", "sections"):
            data.update({f"{formset}-TOTAL_FORMS": "0", f"{formset}-INITIAL_FORMS": "0",
                         f"{formset}-MIN_NUM_FORMS": "0", f"{formset}-MAX_NUM_FORMS": "1000"})
        return data

    def test_neither_role_can_post_a_change_to_the_gallery_page(self):
        """The refusal is on the way in, so it covers the POST and not only the screen, and
        not even a draft revision is written."""
        before = self.gallery.revisions.count()
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                self.as_(person).post(f"/admin/pages/{self.gallery.pk}/edit/",
                                      self.gallery_post("Hijacked"))
                again = ContentPage.objects.get(pk=self.gallery.pk)
                self.assertEqual(again.title_en, "Field gallery")
                self.assertEqual(again.revisions.count(), before,
                                 "a revision of the gallery page was written")

    def test_the_same_post_from_an_administrator_does_change_it(self):
        """The control for the test above. Posting an incomplete form is refused by validation
        whoever sends it, and the test would then prove nothing about the permission."""
        boss = User.objects.create_superuser("boss", "b@example.com", "pw-long-enough")
        self.as_(boss).post(f"/admin/pages/{self.gallery.pk}/edit/",
                            self.gallery_post("Renamed by an administrator"))
        self.assertEqual(ContentPage.objects.get(pk=self.gallery.pk).title_en,
                         "Renamed by an administrator",
                         "the payload itself is rejected, so the refusal test proves nothing")

    def test_a_publisher_cannot_publish_the_gallery_page(self):
        for action in ("unpublish", "delete"):
            with self.subTest(action):
                self.as_(self.publisher).post(f"/admin/pages/{self.gallery.pk}/{action}/")
                again = ContentPage.objects.filter(pk=self.gallery.pk).first()
                self.assertIsNotNone(again, "the gallery page was deleted")
                self.assertTrue(again.live, "the gallery page was unpublished")

    def test_but_both_can_still_work_on_an_album(self):
        """The control: the hook must not have shut the roles out of their own job."""
        for person in (self.editor, self.publisher):
            with self.subTest(person.username):
                self.assertEqual(
                    self.as_(person).get(f"/admin/pages/{self.album.pk}/edit/").status_code, 200)

    def test_an_account_with_authority_from_elsewhere_keeps_it(self):
        """Somebody in Moderators who is also a gallery editor has rights over the page tree
        from somewhere else, and this must not quietly take them away."""
        from wagtail.models import GroupPagePermission
        from django.contrib.auth.models import Permission
        wider = Group.objects.create(name="Site editors")
        GroupPagePermission.objects.create(
            group=wider, page=self.home,
            permission=Permission.objects.get(content_type__app_label="wagtailcore",
                                              codename="change_page"))
        self.editor.groups.add(wider)
        answer = self.as_(self.editor).get(f"/admin/pages/{self.gallery.pk}/edit/")
        self.assertEqual(answer.status_code, 200)


class MobileChooserTests(ChooserTests):
    """The chooser's results carry the wrapper the narrow-screen rules hang off.

    At 390px the five-column table wrapped titles a character or two to a line -- "Tw / in /
    Inv / ert / er" -- and cut the state off past the right edge. The stylesheet re-lays the
    rows out as cards below 50rem. It cannot reach them without this class, and it must not
    reach every other chooser in the admin either.
    """

    def test_the_results_are_wrapped_in_a_class_the_stylesheet_can_reach(self):
        self.approved()
        self.assertIn("field-photo-results", self.modal())

    def test_the_rows_keep_their_tick_boxes_and_their_headers(self):
        """The cards are the same table, re-laid-out. Replacing the markup would have cost
        multi-selection and the header association a screen reader reads."""
        self.approved()
        body = self.modal()
        self.assertIn("data-multiple-choice-select", body)
        self.assertIn("<thead>", body)
        self.assertIn("<th", body)

    #: Every class this feature owns. A narrow-screen rule may be scoped to any of them and
    #: to nothing else, so the stylesheet cannot reach another chooser or another listing.
    OUR_CLASSES = (".field-photo-results", ".field-photo-upload", ".field-photo-chooser",
                   ".field-photo-state", ".album-items")

    def test_the_narrow_rules_are_scoped_to_this_feature(self):
        """Read block by block, not from the first ``@media`` to the end of the file.

        The first version sliced to EOF, so adding a second narrow-screen block -- the bulk
        uploader's -- made it fail on rules that were perfectly well scoped, just to a
        different one of this feature's own classes.
        """
        import re
        css = pathlib.Path("static/core/css/field-gallery-admin.css").read_text()
        blocks = re.findall(r"@media \(max-width:[^)]*\)\s*\{(.*?)\n\}", css, re.S)
        self.assertTrue(blocks, "no narrow-screen rules found at all")
        for block in blocks:
            for line in block.splitlines():
                stripped = line.strip()
                if not stripped.startswith("."):
                    continue
                with self.subTest(stripped[:60]):
                    self.assertTrue(
                        any(name in stripped for name in self.OUR_CLASSES),
                        "a narrow-screen rule that could reach the rest of the admin")


class IndependentAuthorityTests(AlbumTestCase):
    """What counts as authority from somewhere other than the gallery grant.

    The hook must only ever take away what the gallery grant gave. The first version asked
    whether the account held *any* page permission in *any* other group, so a single row on
    an unrelated branch, of an unrelated kind, switched the protection off completely. The
    question is now asked of Wagtail's own policy, about **this page** and **this action**,
    with the gallery groups' rows filtered out.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enabled = override_settings(**ON)
        cls.enabled.enable()

    @classmethod
    def tearDownClass(cls):
        cls.enabled.disable()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.person = User.objects.create_user("mixed", "m@example.com", "pw-long-enough")
        self.person.groups.add(Group.objects.get(name=permissions.EDITOR))
        # Somewhere else entirely in the tree, with nothing to do with the gallery.
        self.elsewhere = ContentPage(title="About", slug="about-us", kind="text",
                                     title_en="About us", live=False)
        self.home.add_child(instance=self.elsewhere)
        self.elsewhere.save_revision().publish()

    def grant(self, page, codename, group_name="Other team"):
        from django.contrib.auth.models import Permission
        from wagtail.models import GroupPagePermission
        group, _ = Group.objects.get_or_create(name=group_name)
        # Without this the account cannot reach the admin at all and every answer is the
        # same, whatever the hook decides.
        group.permissions.add(Permission.objects.get(
            content_type__app_label="wagtailadmin", codename="access_admin"))
        GroupPagePermission.objects.create(
            group=group, page=page,
            permission=Permission.objects.get(content_type__app_label="wagtailcore",
                                              codename=codename))
        self.person.groups.add(group)
        return User.objects.get(pk=self.person.pk)

    def can_open_the_gallery_page(self, person):
        self.client.force_login(person)
        return self.client.get(f"/admin/pages/{self.gallery.pk}/edit/").status_code == 200

    # ------------------------------------------------------------ the wrong page
    def test_a_permission_on_an_unrelated_page_grants_nothing_over_the_gallery(self):
        """The finding. A row on a sibling branch is not authority over this one."""
        person = self.grant(self.elsewhere, "change_page")
        self.assertFalse(self.can_open_the_gallery_page(person))

    def test_a_permission_on_an_unrelated_page_is_still_usable_where_it_was_given(self):
        """The control: the row is real, and the hook has not swallowed it."""
        person = self.grant(self.elsewhere, "change_page")
        self.client.force_login(person)
        self.assertEqual(
            self.client.get(f"/admin/pages/{self.elsewhere.pk}/edit/").status_code, 200)

    def test_a_permission_on_an_ancestor_does_grant_it(self):
        """Home is an ancestor of the gallery page, so a site editor keeps their reach."""
        person = self.grant(self.home, "change_page")
        self.assertTrue(self.can_open_the_gallery_page(person))

    def test_a_permission_on_the_gallery_page_itself_grants_it(self):
        person = self.grant(self.gallery, "change_page")
        self.assertTrue(self.can_open_the_gallery_page(person))

    def test_a_permission_on_a_descendant_does_not(self):
        """Rights run down the tree, not up: an album does not confer the gallery page."""
        album = self.make_album(photos=[self.approved()])
        person = self.grant(album, "change_page")
        self.assertFalse(self.can_open_the_gallery_page(person))

    # ------------------------------------------------------------ the wrong action
    def test_the_wrong_kind_of_permission_does_not_let_them_edit(self):
        """``publish`` on an ancestor is not ``change`` on this page."""
        person = self.grant(self.home, "publish_page")
        self.assertFalse(self.can_open_the_gallery_page(person))

    def test_each_action_is_asked_about_separately(self):
        from django.contrib.auth.models import Permission
        from wagtail.models import GroupPagePermission
        person = self.grant(self.home, "change_page")           # edit, and only edit
        self.assertTrue(self.can_open_the_gallery_page(person))

        self.client.force_login(person)
        self.client.post(f"/admin/pages/{self.gallery.pk}/unpublish/")
        self.assertTrue(ContentPage.objects.get(pk=self.gallery.pk).live,
                        "change on an ancestor let them unpublish")

        # Give them publish as well, and unpublishing becomes theirs to do.
        GroupPagePermission.objects.create(
            group=Group.objects.get(name="Other team"), page=self.home,
            permission=Permission.objects.get(content_type__app_label="wagtailcore",
                                              codename="publish_page"))
        self.client.force_login(User.objects.get(pk=person.pk))
        self.client.post(f"/admin/pages/{self.gallery.pk}/unpublish/")
        self.assertFalse(ContentPage.objects.get(pk=self.gallery.pk).live)

    def test_delete_is_asked_about_separately_from_change_too(self):
        """Not only publish. Being allowed to edit the gallery page is not being allowed to
        delete it, and deleting it would take every album under it."""
        person = self.grant(self.home, "change_page")
        self.client.force_login(person)
        self.client.post(f"/admin/pages/{self.gallery.pk}/delete/")
        self.assertTrue(ContentPage.objects.filter(pk=self.gallery.pk).exists(),
                        "change on an ancestor let them delete the gallery page")

    # ------------------------------------------------------------ not our business
    def test_an_account_in_no_gallery_group_is_never_touched_by_the_hook(self):
        """The hook takes away only what the gallery grant gave."""
        outsider = User.objects.create_user("outsider", "o@example.com", "pw-long-enough")
        self.grant(self.home, "change_page", group_name="Site team")
        outsider.groups.add(Group.objects.get(name="Site team"))
        self.assertTrue(self.can_open_the_gallery_page(User.objects.get(pk=outsider.pk)))

    def test_a_superuser_is_never_touched_either(self):
        boss = User.objects.create_superuser("boss2", "b2@example.com", "pw-long-enough")
        boss.groups.add(Group.objects.get(name=permissions.EDITOR))
        self.assertTrue(self.can_open_the_gallery_page(User.objects.get(pk=boss.pk)))

    # ------------------------------------------------------------ the albums still work
    def test_mixed_membership_does_not_cost_them_their_albums(self):
        album = self.make_album("Theirs", photos=[self.approved()])
        person = self.grant(self.elsewhere, "change_page")
        self.client.force_login(person)
        self.assertEqual(self.client.get(f"/admin/pages/{album.pk}/edit/").status_code, 200)


@override_settings(**ON)
class AlbumUploadTests(AlbumTestCase):
    """Uploading a photograph from inside the album being built.

    The point of the feature is that an editor filling an album does not have to leave the
    page, go to the gallery, upload, come back and search for what they just uploaded. The
    point of these tests is that the short way in does not become a way round anything: a
    photograph uploaded here is as unapproved, and as firmly in the Field gallery collection,
    as one uploaded any other way.
    """

    def setUp(self):
        super().setUp()
        field_gallery_collection(create=True)
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.editor = self.member(permissions.EDITOR, "edna")
        self.url = reverse(
            FieldPhoto.snippet_viewset.chooser_viewset.get_url_name("create"))

    def member(self, group_name, username):
        person = User.objects.create_user(username, f"{username}@example.com", "pw-long-enough")
        person.groups.add(Group.objects.get(name=group_name))
        return person

    def a_photograph(self, name="site.jpg"):
        from core.test_visibility import jpeg
        return jpeg(name)

    def upload(self, person, **extra):
        self.client.force_login(person)
        data = {"field-photo-upload-file": self.a_photograph(),
                "field-photo-upload-alt_en": "Condenser units on a roof",
                "field-photo-upload-alt_ar": "وحدات مكثّفة على سطح"}
        data.update(extra)
        return self.client.post(self.url, data)

    # ------------------------------------------------------------ it works
    def test_an_editor_can_upload_one_without_leaving_the_album(self):
        before = FieldPhoto.objects.count()
        answer = self.upload(self.editor)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(FieldPhoto.objects.count(), before + 1)

    def test_the_answer_carries_the_thumbnail_so_it_draws_at_once(self):
        """Same as choosing an existing one: without this the new row shows a broken image
        until the page is reloaded, which is the bug the screenshots caught in PR3."""
        body = self.upload(self.editor).json()
        self.assertIn("fill-80x80", body["result"]["preview"]["url"])

    def test_the_bilingual_text_is_kept(self):
        """Offered at upload because that is the one moment the person has the photograph in
        front of them and knows what it shows."""
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        self.assertEqual(newest.alt_en, "Condenser units on a roof")
        self.assertEqual(newest.alt_ar, "وحدات مكثّفة على سطح")

    def test_text_may_be_left_for_later(self):
        """The rest of the gallery uploads in a batch and annotates after; this must not be
        the one route that refuses to let someone get the photographs in first."""
        answer = self.upload(self.editor, **{"field-photo-upload-alt_en": "",
                                             "field-photo-upload-alt_ar": ""})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(FieldPhoto.objects.order_by("-pk").first().alt_en, "")

    # ------------------------------------------------------------ it is not a way round
    def test_what_is_uploaded_is_not_approved(self):
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        self.assertFalse(newest.approved_for_publication)
        self.assertFalse(visibility.is_visible_anywhere(newest))

    def test_it_lands_in_the_field_gallery_collection_and_nowhere_else(self):
        """The collection is not offered as a choice, and a posted one is ignored.

        It is what the upload permission is checked against, what the MCP tools read and what
        the signal that creates the photograph watches. An image elsewhere would be an image
        with no photograph attached to it.
        """
        from wagtail.models import Collection
        other = Collection.get_first_root_node().add_child(name="Brand artwork")
        self.upload(self.editor, collection=str(other.pk))
        newest = FieldPhoto.objects.order_by("-pk").first()
        self.assertEqual(newest.image.collection, field_gallery_collection())

    def test_an_album_holding_it_stays_empty_as_far_as_the_public_is_concerned(self):
        """End to end: uploading into an album puts nothing on the site."""
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        album = self.make_album("Fresh", photos=[newest], publish=False)
        self.assertEqual(list(albums.eligible_items(album)), [])

    # ------------------------------------------------------------ who may
    def test_an_account_that_may_not_upload_is_refused(self):
        """The same question the Field gallery's own upload button asks -- which is more than
        ``add_fieldphoto``, because the thing actually created is an image in a collection."""
        outsider = User.objects.create_user("olive", "o@example.com", "pw-long-enough")
        outsider.user_permissions.add(Permission.objects.get(
            content_type__app_label="wagtailadmin", codename="access_admin"))
        before = FieldPhoto.objects.count()
        self.client.force_login(outsider)
        answer = self.client.post(self.url, {
            "field-photo-upload-file": self.a_photograph(),
            "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": ""})
        self.assertIn(answer.status_code, (302, 403))
        self.assertEqual(FieldPhoto.objects.count(), before)

    def test_add_fieldphoto_alone_is_not_enough(self):
        """The distinction PR #54 drew, and the reason this view does not use Wagtail's
        default ``can_create``.

        The thing actually created is an **image in a collection**. An account trusted with
        brand artwork is not thereby trusted with field photographs of a customer's premises,
        so the question is whether they may add to *that* collection -- not whether they hold
        ``add_fieldphoto``, and not whether they may add an image somewhere.
        """
        from wagtail.models import Collection, GroupCollectionPermission
        halfway = User.objects.create_user("hana", "h@example.com", "pw-long-enough")
        group = Group.objects.create(name="Brand team")
        group.permissions.add(
            Permission.objects.get(content_type__app_label="wagtailadmin",
                                   codename="access_admin"),
            Permission.objects.get(content_type__app_label="core",
                                   codename="add_fieldphoto"))
        elsewhere = Collection.get_first_root_node().add_child(name="Brand artwork")
        GroupCollectionPermission.objects.create(
            group=group, collection=elsewhere,
            permission=Permission.objects.get(content_type__app_label="wagtailimages",
                                              codename="add_image"))
        halfway.groups.add(group)
        self.assertTrue(halfway.has_perm("core.add_fieldphoto"))      # the weaker question

        before = FieldPhoto.objects.count()
        self.client.force_login(halfway)
        answer = self.client.post(self.url, {
            "field-photo-upload-file": self.a_photograph(),
            "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": ""})
        self.assertIn(answer.status_code, (302, 403))
        self.assertEqual(FieldPhoto.objects.count(), before,
                         "an account with no rights over the Field gallery collection "
                         "uploaded a field photograph into it")

    def test_the_upload_tab_is_not_shown_to_someone_who_cannot_use_it(self):
        reader = User.objects.create_user("rhea", "r@example.com", "pw-long-enough")
        reader.user_permissions.add(
            Permission.objects.get(content_type__app_label="wagtailadmin",
                                   codename="access_admin"),
            Permission.objects.get(content_type__app_label="core",
                                   codename="view_fieldphoto"))
        self.client.force_login(reader)
        body = self.client.get(
            "/admin/snippets/choose/core/fieldphoto/?multiple=1").json()["html"]
        self.assertNotIn("Upload a photograph", body)

    def test_an_editor_is_shown_it(self):
        self.client.force_login(self.editor)
        body = self.client.get(
            "/admin/snippets/choose/core/fieldphoto/?multiple=1").json()["html"]
        self.assertIn("Upload a photograph", body)

    # ------------------------------------------------------------ one photograph per image
    def test_one_photograph_is_created_not_two(self):
        """The signal makes the photograph; the view then writes the text onto it. A view
        that created its own as well would leave two photographs for one image."""
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        self.assertEqual(FieldPhoto.objects.filter(image=newest.image).count(), 1)


@override_settings(**ON)
class UploadedIntoAnAlbumIsForThatAlbumTests(AlbumUploadTests):
    """What a photograph uploaded from inside an album defaults to.

    Approval is one decision and placement is another. A photograph uploaded into an album is
    for that album; approving it should make the album show it, not also give it a card of
    its own in the gallery. The Field gallery's own bulk upload is the opposite case -- those
    photographs are destined for the feed -- so the difference lives in the album's upload
    form and the signal is left alone.
    """

    def test_it_is_neither_approved_nor_a_card_of_its_own(self):
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        self.assertFalse(newest.approved_for_publication)
        self.assertFalse(newest.show_in_feed)

    def test_approving_it_shows_the_album_and_not_a_standalone_card(self):
        """The whole point, in the order it really happens.

        An editor uploads into a draft album; a publisher approves the photograph; the album
        goes live. What the visitor then gets is the album -- and not, in addition, a
        standalone card for a photograph nobody chose to put in the feed.
        """
        self.upload(self.editor)
        newest = FieldPhoto.objects.order_by("-pk").first()
        album = self.make_album("Crane work", photos=[newest], publish=False)
        self.assertEqual(list(albums.eligible_items(album)), [])   # nothing yet: unapproved

        FieldPhoto.objects.filter(pk=newest.pk).update(approved_for_publication=True)
        newest.refresh_from_db()
        album.save_revision().publish()
        album = GalleryAlbumPage.objects.get(pk=album.pk)

        self.assertEqual([i.photo_id for i in albums.eligible_items(album)], [newest.pk])
        self.assertTrue(visibility.is_album_public(album))
        self.assertTrue(visibility.is_visible_anywhere(newest))        # through the album
        self.assertNotIn(newest.pk, [p.pk for p in visibility.feed_photos()])
        self.assertNotIn(("photo", newest.pk),
                         [(c.kind, c.pk) for c in albums.gallery_cards()])

    # ------------------------------------------------------------ the other routes, unchanged
    def test_the_field_gallery_s_own_upload_still_defaults_to_a_card(self):
        """The signal is untouched: an image dropped into the collection by Wagtail's own
        bulk upload still gets show_in_feed true, so approving it puts it on the gallery
        exactly as it always did."""
        from core.test_visibility import wagtail_image
        image = wagtail_image(collection=field_gallery_collection(create=True))
        made = FieldPhoto.objects.get(image=image)
        self.assertTrue(made.show_in_feed)
        self.assertFalse(made.approved_for_publication)

    def test_the_mcp_upload_path_is_unchanged(self):
        """sitemcp publishes through the same signal and the same field."""
        from sitemcp.models import PhotoBatchItem
        self.assertIn("show_in_feed", [f.name for f in FieldPhoto._meta.get_fields()])
        source = pathlib.Path("sitemcp/models.py").read_text()
        self.assertIn("show_in_feed = True", source,
                      "PhotoBatchItem.publish no longer sets show_in_feed explicitly")

    def test_choosing_an_existing_photograph_changes_nothing_about_it(self):
        """A placement is not an edit. Putting a published, feed-listed photograph into an
        album must leave both of its flags exactly where they were."""
        existing = photo(approved_for_publication=True, show_in_feed=True, featured=True)
        before = (existing.approved_for_publication, existing.show_in_feed, existing.featured)
        self.make_album("Reuse", photos=[existing])
        existing.refresh_from_db()
        self.assertEqual(
            (existing.approved_for_publication, existing.show_in_feed, existing.featured),
            before)


@override_settings(**ON)
class ThirtyPhotographsTests(AlbumUploadTests):
    """The workflow this is for: a site visit's worth of photographs, from a phone.

    The tab posts one file per request and keeps the score; these tests are that
    conversation, written out. The browser half -- progress, the per-file rows, the retry
    button -- was exercised with Playwright against a real page; what is pinned here is the
    contract it speaks to, which is the part that can regress silently.
    """

    def bulk_post(self, name, content=None):
        """One file, as the uploader sends it: no metadata, and the bulk header."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.test_visibility import jpeg
        upload = (SimpleUploadedFile(name, content, content_type="image/jpeg")
                  if content is not None else jpeg(name))
        return self.client.post(
            self.url,
            {"field-photo-upload-file": upload,
             "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": ""},
            HTTP_X_FIELD_PHOTO_UPLOAD="1")

    # ------------------------------------------------------------ thirty of them
    def test_thirty_arrive_as_thirty_photographs(self):
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        results = [self.bulk_post(f"site-{n:02d}.jpg") for n in range(1, 31)]

        self.assertEqual([r.status_code for r in results], [200] * 30)
        self.assertEqual(FieldPhoto.objects.count(), before + 30)
        ids = [r.json()["result"]["id"] for r in results]
        self.assertEqual(len(set(ids)), 30, "two files were answered with the same photograph")

    def test_all_thirty_are_unapproved_and_have_no_card_of_their_own(self):
        self.client.force_login(self.editor)
        ids = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"] for n in range(1, 31)]
        uploaded = FieldPhoto.objects.filter(pk__in=ids)
        self.assertEqual(uploaded.count(), 30)
        self.assertEqual(uploaded.filter(approved_for_publication=True).count(), 0)
        self.assertEqual(uploaded.filter(show_in_feed=True).count(), 0)
        self.assertEqual(
            uploaded.exclude(image__collection=field_gallery_collection()).count(), 0)

    def test_the_whole_batch_goes_into_the_album_in_one_go(self):
        """The ids the uploader collected are handed to Wagtail's own chosen-multiple view,
        the same one the Search tab's tick boxes use. Nothing reaches around the modal."""
        self.client.force_login(self.editor)
        ids = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"] for n in range(1, 31)]
        chosen = reverse(
            FieldPhoto.snippet_viewset.chooser_viewset.get_url_name("chosen_multiple"))
        body = self.client.get(chosen, {"id": ids}).json()
        self.assertEqual(len(body["result"]), 30)
        self.assertEqual({item["id"] for item in body["result"]}, set(ids))

    # ------------------------------------------------------------ partial failure
    def test_a_refused_file_is_reported_on_its_own_and_the_rest_are_kept(self):
        """One bad file out of thirty must cost one photograph, not thirty."""
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        good, bad = [], []
        for n in range(1, 31):
            if n in (3, 6, 9):
                answer = self.bulk_post(f"site-{n:02d}.jpg", content=b"this is not an image")
                bad.append(answer)
            else:
                good.append(self.bulk_post(f"site-{n:02d}.jpg"))

        self.assertEqual([a.status_code for a in bad], [400, 400, 400])
        for answer in bad:
            with self.subTest(answer=answer):
                payload = answer.json()
                self.assertFalse(payload["ok"])
                self.assertTrue(payload["error"], "a refusal with nothing to show the person")
        self.assertEqual([a.status_code for a in good], [200] * 27)
        self.assertEqual(FieldPhoto.objects.count(), before + 27)

    def test_the_refusal_is_the_form_s_own_validation_said_differently(self):
        """Existing validation is preserved, not replaced: the same ImageField, the same
        complaint, in a shape a script can read."""
        self.client.force_login(self.editor)
        answer = self.bulk_post("not-a-photo.jpg", content=b"plain text")
        self.assertEqual(answer.status_code, 400)
        self.assertIn("image", answer.json()["error"].lower())

    def test_retrying_the_failures_does_not_resend_the_successes(self):
        """What the uploader actually does on retry, at the level this can see it.

        It holds the ids of what worked and posts only what did not, so the count afterwards
        is thirty and no image has two photographs. The browser half of this -- that the
        retry button sends three requests and not thirty -- was checked with Playwright.
        """
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        kept = []
        for n in range(1, 31):
            if n in (3, 6, 9):
                self.bulk_post(f"site-{n:02d}.jpg", content=b"not an image")   # fails
            else:
                kept.append(self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"])
        self.assertEqual(len(kept), 27)

        # the retry: only the three, now as real photographs
        retried = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"]
                   for n in (3, 6, 9)]

        everything = kept + retried
        self.assertEqual(len(set(everything)), 30)
        self.assertEqual(FieldPhoto.objects.count(), before + 30)
        images = FieldPhoto.objects.filter(pk__in=everything).values_list("image_id", flat=True)
        self.assertEqual(len(set(images)), 30, "an image ended up with two photographs")

    # ------------------------------------------------------------ the header contract
    def test_without_the_header_the_endpoint_answers_as_wagtail_always_did(self):
        """The single-photograph form in a one-at-a-time chooser still gets its own
        behaviour: a chooser-modal response, not the uploader's JSON."""
        self.client.force_login(self.editor)
        answer = self.client.post(self.url, {
            "field-photo-upload-file": self.a_photograph(),
            "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": ""})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()["step"], "chosen")

    def test_and_a_refusal_without_the_header_redraws_the_form(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.editor)
        answer = self.client.post(self.url, {
            "field-photo-upload-file": SimpleUploadedFile("x.jpg", b"nope",
                                                          content_type="image/jpeg"),
            "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": ""})
        self.assertEqual(answer.json()["step"], "reshow_creation_form")

    def test_the_bulk_endpoint_still_refuses_an_account_that_may_not_upload(self):
        """The header is a shape of answer, not a way past the permission."""
        outsider = User.objects.create_user("olive", "o@example.com", "pw-long-enough")
        outsider.user_permissions.add(Permission.objects.get(
            content_type__app_label="wagtailadmin", codename="access_admin"))
        self.client.force_login(outsider)
        before = FieldPhoto.objects.count()
        answer = self.bulk_post("site-01.jpg")
        self.assertIn(answer.status_code, (302, 403))
        self.assertEqual(FieldPhoto.objects.count(), before)


@override_settings(**ON)
class LostResponseTests(AlbumUploadTests):
    """Sending the same file twice must not make two photographs.

    The case: the server saves the photograph and the answer never arrives -- a phone losing
    signal between the commit and the response. The uploader marks the file failed and the
    person presses Retry. Nothing about that second request looks different from the first,
    so the server has to be told they are the same file, and each file carries an id that
    stays the same across its own retries to say so.
    """

    def attempt(self, name="site-01.jpg", *, session="run-1", upload_id="file-1",
                content=None):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.test_visibility import jpeg
        upload = (SimpleUploadedFile(name, content, content_type="image/jpeg")
                  if content is not None else jpeg(name))
        return self.client.post(
            self.url,
            {"field-photo-upload-file": upload,
             "field-photo-upload-alt_en": "", "field-photo-upload-alt_ar": "",
             "field-photo-upload-upload_session": session,
             "field-photo-upload-upload_id": upload_id},
            HTTP_X_FIELD_PHOTO_UPLOAD="1")

    def test_a_retry_after_a_lost_response_makes_no_second_photograph(self):
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()

        first = self.attempt()                      # committed; imagine the answer is lost
        again = self.attempt()                      # the person presses Retry

        self.assertEqual(first.status_code, 200)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["result"]["id"], first.json()["result"]["id"])
        self.assertEqual(FieldPhoto.objects.count(), before + 1,
                         "the retry made a second photograph out of the same file")

    def test_and_no_second_image_either(self):
        """The asset, not only the photograph: a duplicate image is a duplicate file in
        storage and a second thing to find in the image listing."""
        from wagtail.images import get_image_model
        self.client.force_login(self.editor)
        before = get_image_model().objects.count()
        self.attempt()
        self.attempt()
        self.assertEqual(get_image_model().objects.count(), before + 1)

    def test_ten_retries_of_the_same_file_are_still_one_photograph(self):
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        ids = {self.attempt().json()["result"]["id"] for _ in range(10)}
        self.assertEqual(len(ids), 1)
        self.assertEqual(FieldPhoto.objects.count(), before + 1)

    def test_different_files_in_one_run_are_different_photographs(self):
        """The id is per file, not per run: thirty files in one session are thirty."""
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        ids = {self.attempt(upload_id=f"file-{n}").json()["result"]["id"] for n in range(30)}
        self.assertEqual(len(ids), 30)
        self.assertEqual(FieldPhoto.objects.count(), before + 30)

    def test_the_same_file_in_a_later_run_is_a_new_photograph(self):
        """Reopening the chooser and uploading it again is a new deliberate act. Retrying
        inside one run is not. That is what scoping to the session buys."""
        self.client.force_login(self.editor)
        first = self.attempt(session="run-1").json()["result"]["id"]
        later = self.attempt(session="run-2").json()["result"]["id"]
        self.assertNotEqual(first, later)

    def test_another_account_is_not_handed_someone_else_s_photograph(self):
        """The receipt is scoped to the uploader. Two people whose browsers happen to pick
        the same id must not be able to read each other's uploads."""
        other = self.member(permissions.EDITOR, "ozan")
        self.client.force_login(self.editor)
        mine = self.attempt().json()["result"]["id"]
        self.client.force_login(other)
        theirs = self.attempt().json()["result"]["id"]
        self.assertNotEqual(mine, theirs)

    def test_a_receipt_is_written_for_each_file(self):
        from core.models import PhotoUploadReceipt
        self.client.force_login(self.editor)
        self.attempt(upload_id="a")
        self.attempt(upload_id="b")
        self.attempt(upload_id="a")                 # a retry, not a third file
        self.assertEqual(
            PhotoUploadReceipt.objects.filter(uploaded_by=self.editor,
                                              session="run-1").count(), 2)

    def test_a_file_that_was_refused_leaves_no_receipt_to_trip_over(self):
        """A rejected file never got as far as a photograph, so retrying it must actually
        try again rather than be handed the nothing it made last time."""
        self.client.force_login(self.editor)
        refused = self.attempt(content=b"not an image")
        self.assertEqual(refused.status_code, 400)
        good = self.attempt()                        # same session and id, a real file now
        self.assertEqual(good.status_code, 200)
        self.assertTrue(good.json()["result"]["id"])

    def test_the_one_at_a_time_form_is_unaffected(self):
        """It sends no id, and a person pressing Submit twice is making a second deliberate
        choice with the photograph in front of them."""
        self.client.force_login(self.editor)
        before = FieldPhoto.objects.count()
        self.upload(self.editor)
        self.upload(self.editor)
        self.assertEqual(FieldPhoto.objects.count(), before + 2)


@override_settings(**ON)
class SelectionOrderTests(ThirtyPhotographsTests):
    """An album is a sequence somebody chose, so a retried photograph belongs where it was
    picked and not at the end.

    Two places lost the order and both had to be fixed: the uploader wrote its hidden inputs
    as each file *finished*, and Wagtail's ``chosen_multiple`` answers ``filter(pk__in=...)``,
    which is whatever order the table gives.
    """

    def ids_in_order(self, ids):
        chosen = reverse(
            FieldPhoto.snippet_viewset.chooser_viewset.get_url_name("chosen_multiple"))
        body = self.client.get(chosen, {"id": ids}).json()
        return [item["id"] for item in body["result"]]

    def test_the_batch_comes_back_in_the_order_it_was_asked_for(self):
        self.client.force_login(self.editor)
        made = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"]
                for n in range(1, 11)]
        # as the uploader would send them after files 4 and 8 failed and were retried last:
        # the hidden inputs are rewritten in selection order, so this is what arrives.
        self.assertEqual(self.ids_in_order(made), made)

    def test_even_when_that_is_not_the_order_of_the_primary_keys(self):
        """The real case. The two that failed were uploaded last, so they have the highest
        ids -- and they still belong in positions four and eight."""
        self.client.force_login(self.editor)
        succeeded = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"]
                     for n in (1, 2, 3, 5, 6, 7, 9, 10)]
        retried = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"]
                   for n in (4, 8)]

        selection = (succeeded[:3] + [retried[0]] + succeeded[3:6]
                     + [retried[1]] + succeeded[6:])
        self.assertEqual(len(selection), 10)
        self.assertNotEqual(selection, sorted(selection),
                            "the fixture is wrong: this has to differ from primary-key order")
        self.assertEqual(self.ids_in_order(selection), selection)

    def test_an_id_that_is_not_there_is_dropped_rather_than_breaking_the_rest(self):
        self.client.force_login(self.editor)
        made = [self.bulk_post(f"site-{n:02d}.jpg").json()["result"]["id"] for n in (1, 2)]
        asked = [made[0], 9_999_999, made[1]]
        self.assertEqual(self.ids_in_order(asked), made)

    def test_the_uploader_writes_its_hidden_inputs_in_selection_order(self):
        """The other half, in the script. Read rather than run: the browser half was
        exercised with Playwright, and this is here so a change to the function that does it
        is noticed."""
        source = pathlib.Path("static/core/js/field-photo-upload.js").read_text()
        self.assertIn("function rememberAll", source)
        self.assertIn("holder.textContent = ''", source,
                      "the inputs must be rewritten, not appended to")
        self.assertNotIn("function remember(", source)
