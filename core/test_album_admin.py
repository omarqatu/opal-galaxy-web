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
from io import StringIO

from wagtail.models import Collection, GroupCollectionPermission, GroupPagePermission, Page

from core import permissions
from core.choosers import FieldPhotoChooser, FieldPhotoChooserViewSet, thumbnail
from core.models import FieldPhoto, GalleryAlbumItem, GalleryAlbumPage, field_gallery_collection
from core.test_albums import ON, AlbumTestCase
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
