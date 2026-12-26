"""The album service layer (``sitemcp.albums``), without the MCP transport.

Every test acts as a non-superuser in one of the real gallery groups. Transport, scopes and the
JSON-RPC journeys are in ``test_albums_mcp``; publication in ``test_album_publication``.
"""
from django.test import override_settings
from wagtail.models import PageLogEntry

from core.models import FieldPhoto, GalleryAlbumPage, GalleryCategory
from sitemcp import albums
from sitemcp.albums import AlbumConflict, AlbumDisabled, AlbumError, AlbumNotFound, \
    AlbumPermissionRefused

from .albums_base import AlbumsTestCase, approved, photo, unapproved, new_key


class CreatingTests(AlbumsTestCase):
    def test_english_only_arabic_only_and_both(self):
        for english, arabic in (("Chiller plant", ""), ("", "محطة التبريد"),
                                ("Rooftop units", "وحدات السطح")):
            with self.subTest(english=english, arabic=arabic):
                made = albums.create_album(self.editor, request_key=new_key(), title_en=english, title_ar=arabic)
                album = GalleryAlbumPage.objects.get(pk=made["album_id"])
                self.assertEqual(album.title_en, english)
                self.assertEqual(album.title_ar, arabic)
                self.assertFalse(album.live)
                self.assertEqual(made["status"], "draft")
                self.assertTrue(made["created"])

    def test_no_title_at_all_is_refused(self):
        with self.assertRaises(AlbumError):
            albums.create_album(self.editor, request_key=new_key(), title_en="  ", title_ar="")

    def test_no_description_is_needed_and_nothing_is_published(self):
        made = albums.create_album(self.editor, request_key=new_key(), title_en="Duct work")
        self.assertEqual(made["public_url_en"], "")
        self.assertFalse(made["public"])

    def test_two_albums_with_the_same_title_get_different_slugs(self):
        first = albums.create_album(self.editor, request_key=new_key(), title_en="Site visit")
        second = albums.create_album(self.editor, request_key=new_key(), title_en="Site visit")
        self.assertNotEqual(first["slug"], second["slug"])

    def test_a_retry_with_the_same_request_key_creates_nothing_new(self):
        first = albums.create_album(self.editor, title_en="Retried", request_key="abc-1")
        again = albums.create_album(self.editor, title_en="Retried", request_key="abc-1")
        self.assertEqual(first["album_id"], again["album_id"])
        self.assertFalse(again["created"])
        self.assertTrue(again["already_created"])
        self.assertEqual(GalleryAlbumPage.objects.filter(title_en="Retried").count(), 1)

    def test_a_request_key_is_per_account(self):
        mine = albums.create_album(self.editor, title_en="Mine", request_key="same")
        theirs = albums.create_album(self.publisher, title_en="Theirs", request_key="same")
        self.assertNotEqual(mine["album_id"], theirs["album_id"])

    def test_an_account_without_a_gallery_role_is_refused(self):
        with self.assertRaises(AlbumPermissionRefused):
            albums.create_album(self.outsider, request_key=new_key(), title_en="No")

    def test_an_unknown_category_is_refused(self):
        with self.assertRaises(AlbumError):
            albums.create_album(self.editor, request_key=new_key(), title_en="X", category="no-such-category")

    def test_creation_is_audited_with_the_client(self):
        made = albums.create_album(self.editor, request_key=new_key(), title_en="Audited")
        entry = PageLogEntry.objects.get(page_id=made["album_id"], action="opal.album.create")
        self.assertEqual(entry.user_id, self.editor.pk)
        self.assertEqual(entry.data["channel"], "mcp")

    @override_settings(OPAL_MCP_ALBUMS_ENABLED=False)
    def test_switched_off_refuses(self):
        with self.assertRaises(AlbumDisabled):
            albums.create_album(self.editor, request_key=new_key(), title_en="Off")


class UpdatingTests(AlbumsTestCase):
    def setUp(self):
        self.made = albums.create_album(self.editor, request_key=new_key(), title_en="Plant room", title_ar="غرفة المعدات")

    def test_omitted_fields_are_kept(self):
        result = albums.update_album(self.editor, self.made["album_id"],
                                     album_version=self.made["version"], featured=True)
        album = albums.draft_of(GalleryAlbumPage.objects.get(pk=self.made["album_id"]))
        self.assertTrue(album.featured)
        self.assertEqual(album.title_en, "Plant room")
        self.assertEqual(album.title_ar, "غرفة المعدات")
        self.assertEqual(result["fields_changed"], ["featured"])

    def test_a_stale_version_is_a_conflict_and_saves_nothing(self):
        albums.update_album(self.editor, self.made["album_id"], album_version=self.made["version"],
                            title_en="Plant room 2")
        with self.assertRaises(AlbumConflict) as raised:
            albums.update_album(self.editor, self.made["album_id"],
                                album_version=self.made["version"], title_en="Something else")
        album = albums.draft_of(GalleryAlbumPage.objects.get(pk=self.made["album_id"]))
        self.assertEqual(album.title_en, "Plant room 2")
        self.assertTrue(raised.exception.current_version.startswith("r"))

    def test_a_retry_after_a_lost_answer_reports_success(self):
        albums.update_album(self.editor, self.made["album_id"], album_version=self.made["version"],
                            title_en="Renamed")
        again = albums.update_album(self.editor, self.made["album_id"],
                                    album_version=self.made["version"], title_en="Renamed")
        self.assertFalse(again["changed"])

    def test_removing_the_last_title_is_refused(self):
        version = self.made["version"]
        version = albums.update_album(self.editor, self.made["album_id"], album_version=version,
                                      title_ar="")["version"]
        with self.assertRaises(AlbumError):
            albums.update_album(self.editor, self.made["album_id"], album_version=version,
                                title_en="")

    def test_editing_a_published_album_leaves_the_live_page_alone(self):
        shown = approved()
        album = self.make_album("Live one", photos=[shown])
        detail = albums.album_detail(self.editor, album.pk)
        albums.update_album(self.editor, album.pk, album_version=detail["version"],
                            title_en="Live one renamed")
        album = self.refresh(album)
        self.assertEqual(album.title_en, "Live one")
        self.assertTrue(album.has_unpublished_changes)
        self.assertEqual(albums.draft_of(album).title_en, "Live one renamed")

    def test_a_lock_held_by_someone_else_is_respected(self):
        album = GalleryAlbumPage.objects.get(pk=self.made["album_id"])
        album.locked, album.locked_by = True, self.publisher
        album.save(update_fields=["locked", "locked_by"])
        with self.assertRaises(AlbumError):
            albums.update_album(self.editor, album.pk, album_version=self.made["version"],
                                featured=True)

    def test_someone_without_a_role_cannot_see_it(self):
        with self.assertRaises(AlbumError):
            albums.update_album(self.outsider, self.made["album_id"],
                                album_version=self.made["version"], featured=True)

    def test_slug_is_never_changed_by_a_rename(self):
        slug = GalleryAlbumPage.objects.get(pk=self.made["album_id"]).slug
        albums.update_album(self.editor, self.made["album_id"],
                            album_version=self.made["version"], title_en="Brand new title")
        self.assertEqual(albums.draft_of(GalleryAlbumPage.objects.get(
            pk=self.made["album_id"])).slug, slug)


class MembershipTests(AlbumsTestCase):
    def setUp(self):
        self.made = albums.create_album(self.editor, request_key=new_key(), title_en="Members")
        self.a, self.b, self.c = approved(), approved(), unapproved()

    def add(self, ids, **kwargs):
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        return albums.add_photos(self.editor, self.made["album_id"], album_version=version,
                                 photo_ids=ids, **kwargs)

    def test_order_is_kept_and_duplicates_are_reported(self):
        result = self.add([self.c.pk, self.a.pk, self.b.pk])
        self.assertEqual(result["photo_ids_in_order"], [self.c.pk, self.a.pk, self.b.pk])
        again = self.add([self.a.pk])
        self.assertFalse(again["changed"])
        self.assertEqual(again["details"]["already_in_album"], [self.a.pk])

    def test_adding_changes_nothing_about_the_photograph(self):
        before = FieldPhoto.objects.get(pk=self.c.pk)
        self.add([self.c.pk])
        after = FieldPhoto.objects.get(pk=self.c.pk)
        self.assertEqual((before.approved_for_publication, before.show_in_feed),
                         (after.approved_for_publication, after.show_in_feed))

    def test_insert_at_a_position(self):
        self.add([self.a.pk, self.b.pk])
        result = self.add([self.c.pk], position=1)
        self.assertEqual(result["photo_ids_in_order"], [self.c.pk, self.a.pk, self.b.pk])

    def test_an_unknown_or_archived_photograph_adds_nothing(self):
        from django.utils import timezone
        gone = photo(approved_for_publication=True, archived_at=timezone.now())
        with self.assertRaises(AlbumError):
            self.add([self.a.pk, 999999])
        with self.assertRaises(AlbumError):
            self.add([self.a.pk, gone.pk])
        self.assertEqual(albums.album_detail(self.editor, self.made["album_id"])["members_total"],
                         0)

    def test_remove_touches_only_this_album(self):
        other = self.make_album("Other", photos=[self.a])
        self.add([self.a.pk, self.b.pk])
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        result = albums.remove_photos(self.editor, self.made["album_id"], album_version=version,
                                      photo_ids=[self.a.pk])
        self.assertEqual(result["photo_ids_in_order"], [self.b.pk])
        self.assertTrue(FieldPhoto.objects.get(pk=self.a.pk).approved_for_publication)
        self.assertEqual([m.photo_id for m in albums.live_members(self.refresh(other))],
                         [self.a.pk])

    def test_reorder_by_whole_order_must_name_everything(self):
        self.add([self.a.pk, self.b.pk, self.c.pk])
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        with self.assertRaises(AlbumError):
            albums.reorder_photos(self.editor, self.made["album_id"], album_version=version,
                                  photo_ids=[self.b.pk, self.a.pk])
        result = albums.reorder_photos(self.editor, self.made["album_id"], album_version=version,
                                       photo_ids=[self.c.pk, self.b.pk, self.a.pk])
        self.assertEqual(result["photo_ids_in_order"], [self.c.pk, self.b.pk, self.a.pk])

    def test_move_one(self):
        self.add([self.a.pk, self.b.pk, self.c.pk])
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        result = albums.reorder_photos(self.editor, self.made["album_id"], album_version=version,
                                       move_photo_id=self.c.pk, to_position=1)
        self.assertEqual(result["photo_ids_in_order"], [self.c.pk, self.a.pk, self.b.pk])

    def test_cover_choice_and_fallback(self):
        self.add([self.a.pk, self.b.pk, self.c.pk])
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        chosen = albums.set_cover(self.editor, self.made["album_id"], album_version=version,
                                  photo_id=self.b.pk)
        self.assertEqual(chosen["cover_photo_id"], self.b.pk)
        unshowable = albums.set_cover(self.editor, self.made["album_id"],
                                      album_version=chosen["version"], photo_id=self.c.pk)
        self.assertEqual(unshowable["chosen_cover_photo_id"], self.c.pk)
        self.assertEqual(unshowable["cover_photo_id"], self.a.pk)
        self.assertIn("cover_note", unshowable)

    def test_cover_must_be_in_the_album(self):
        self.add([self.a.pk])
        version = albums.album_detail(self.editor, self.made["album_id"])["version"]
        with self.assertRaises(AlbumError):
            albums.set_cover(self.editor, self.made["album_id"], album_version=version,
                             photo_id=self.b.pk)

    def test_resolve_cover_matches_core(self):
        from core.albums import cover_item
        album = self.make_album("Covered", photos=[self.c, self.a, self.b], cover=self.b)
        members = albums.live_members(album)
        eligible = {self.a.pk, self.b.pk}
        self.assertEqual(albums.resolve_cover(members, eligible), cover_item(album).photo_id)


class ReadingTests(AlbumsTestCase):
    def test_list_searches_both_titles_and_flags_ambiguity(self):
        self.make_album("Chiller one", title_ar="المبرد الأول", publish=False)
        self.make_album("Chiller two", title_ar="المبرد الثاني", publish=False)
        found = albums.list_albums(self.editor, search="المبرد")
        self.assertEqual(found["total"], 2)
        self.assertIn("ambiguity_note", found)
        one = albums.list_albums(self.editor, search="Chiller one")
        self.assertEqual(one["total"], 1)
        self.assertNotIn("ambiguity_note", one)

    def test_states(self):
        shown = approved()
        self.make_album("Published", photos=[shown])
        self.make_album("Drafted", publish=False)
        self.assertEqual({a["title_en"] for a in albums.list_albums(
            self.editor, state="published")["albums"]}, {"Published"})
        self.assertEqual({a["title_en"] for a in albums.list_albums(
            self.editor, state="unfinished")["albums"]}, {"Drafted"})

    def test_public_urls_only_for_public_albums(self):
        shown = approved()
        public = self.make_album("Public", photos=[shown])
        draft = self.make_album("Private", publish=False)
        listed = {a["album_id"]: a for a in albums.list_albums(self.editor)["albums"]}
        self.assertTrue(listed[public.pk]["public_url_en"].endswith(f"/gallery/{public.slug}/"))
        self.assertIn("/ar/", listed[public.pk]["public_url_ar"])
        self.assertEqual(listed[draft.pk]["public_url_en"], "")

    @override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False)
    def test_a_published_album_is_not_public_while_albums_are_off(self):
        shown = approved()
        album = self.make_album("Hidden", photos=[shown])
        detail = albums.album_detail(self.editor, album.pk)
        self.assertTrue(detail["live"])
        self.assertFalse(detail["public"])
        self.assertTrue(any("OPAL_GALLERY_ALBUMS_ENABLED" in w for w in detail["warnings"]))

    def test_detail_warns_about_unapproved_and_pages_members(self):
        many = [approved() for _ in range(5)] + [unapproved()]
        album = self.make_album("Paged", photos=many, publish=False)
        detail = albums.album_detail(self.editor, album.pk, offset=2, limit=2)
        self.assertEqual([m["position"] for m in detail["members"]], [3, 4])
        self.assertTrue(detail["members_has_more"])
        self.assertEqual(detail["unapproved_photo_ids"], [many[-1].pk])
        self.assertTrue(detail["warnings"])

    def test_detail_shows_changes_since_published(self):
        a, b = approved(), approved()
        album = self.make_album("Diffed", photos=[a])
        detail = albums.album_detail(self.editor, album.pk)
        albums.add_photos(self.editor, album.pk, album_version=detail["version"],
                          photo_ids=[b.pk])
        detail = albums.album_detail(self.editor, album.pk)
        self.assertEqual(detail["changes_since_published"]["added_photo_ids"], [b.pk])
        self.assertEqual(detail["status"], "published_with_draft")

    def test_an_outsider_sees_no_album(self):
        album = self.make_album("Secret", publish=False)
        with self.assertRaises(AlbumPermissionRefused):
            albums.album_detail(self.outsider, album.pk)
        with self.assertRaises(AlbumNotFound):
            albums.album_detail(self.editor, 999999)

    def test_search_media_reports_usage(self):
        shared = approved(title_en="Shared rooftop unit")
        first = self.make_album("First", photos=[shared])
        draft = self.make_album("Second", photos=[shared], publish=False)
        found = albums.search_media(self.editor, search="rooftop")
        entry = found["photos"][0]
        self.assertEqual(entry["photo_id"], shared.pk)
        self.assertEqual({a["album_id"] for a in entry["in_albums"]}, {first.pk, draft.pk})
        self.assertEqual([a["album_id"] for a in entry["public_albums"]], [first.pk])
        self.assertTrue(entry["publicly_visible"])

    def test_search_media_states(self):
        loose = unapproved(title_en="Loose one")
        placed = approved(title_en="Placed one")
        self.make_album("Holder", photos=[placed], publish=False)
        unplaced = {p["photo_id"] for p in albums.search_media(self.editor, state="unplaced",
                                                               page_size=50)["photos"]}
        self.assertIn(loose.pk, unplaced)
        self.assertNotIn(placed.pk, unplaced)
        not_approved = {p["photo_id"] for p in albums.search_media(
            self.editor, state="not_approved", page_size=50)["photos"]}
        self.assertIn(loose.pk, not_approved)
        self.assertNotIn(placed.pk, not_approved)

    def test_category_filter(self):
        category = GalleryCategory.objects.create(name_en="Chillers", name_ar="المبردات",
                                                  slug="chillers-test")
        album = self.make_album("Categorised", publish=False, category=category)
        self.make_album("Uncategorised", publish=False)
        found = albums.list_albums(self.editor, category=category.slug)
        self.assertEqual([a["album_id"] for a in found["albums"]], [album.pk])


class WorkingCopyIsWhatIsReadTests(AlbumsTestCase):
    """Wagtail's save_revision leaves the page row as it was: reads must show the draft."""

    def test_a_renamed_draft_reads_with_its_new_title(self):
        made = albums.create_album(self.editor, request_key=new_key(), title_en="Before")
        album = GalleryAlbumPage.objects.get(pk=made["album_id"])
        result = albums.update_album(self.editor, album.pk, album_version=made["version"],
                                     title_en="After", title_ar="بعد التعديل")
        self.assertEqual(result["title_en"], "After")
        self.assertEqual(GalleryAlbumPage.objects.get(pk=album.pk).title_en, "Before")
        detail = albums.album_detail(self.editor, album.pk)
        self.assertEqual((detail["title_en"], detail["title_ar"]), ("After", "بعد التعديل"))
        listed = albums.list_albums(self.editor, search="After")
        self.assertEqual([a["album_id"] for a in listed["albums"]], [album.pk])
        self.assertEqual(listed["albums"][0]["title_en"], "After")
        self.assertEqual(albums.list_albums(self.editor, search="بعد")["total"], 1)

    def test_a_draft_category_and_settings_are_read_and_filtered(self):
        category = GalleryCategory.objects.create(slug="draft-cat", name_en="Draft cat",
                                                  name_ar="فئة")
        album = self.make_album("Live", photos=[approved()])
        albums.update_album(self.editor, album.pk,
                            album_version=albums.version_of(self.refresh(album)),
                            category="draft-cat", featured=True)
        detail = albums.album_detail(self.editor, album.pk)
        self.assertEqual(detail["category"], "draft-cat")
        self.assertTrue(detail["settings"]["featured"])
        self.assertEqual(albums.list_albums(self.editor, category="draft-cat")["total"], 1)
        self.assertFalse(self.refresh(album).featured)
        self.assertIsNotNone(category)


class StaleChangesAreConflictsTests(AlbumsTestCase):
    def test_a_stale_reorder_that_no_longer_fits_is_a_conflict(self):
        a, b, c = approved(), approved(), approved()
        album = self.make_album("Moving", photos=[a, b], publish=False)
        read = albums.version_of(self.refresh(album))
        albums.add_photos(self.editor, album.pk, album_version=read, photo_ids=[c.pk])
        with self.assertRaises(AlbumConflict) as raised:
            albums.reorder_photos(self.editor, album.pk, album_version=read,
                                  photo_ids=[b.pk, a.pk])
        self.assertEqual(raised.exception.current_version,
                         albums.version_of(self.refresh(album)))

    def test_a_reorder_list_is_bounded(self):
        album = self.make_album("Long", photos=[approved()], publish=False)
        with self.assertRaises(AlbumError):
            albums.reorder_photos(self.editor, album.pk,
                                  album_version=albums.version_of(self.refresh(album)),
                                  photo_ids=list(range(1, albums.MAX_REORDER + 2)))


class OtherAlbumsAreOnlyTheVisibleOnesTests(AlbumsTestCase):
    def test_get_album_does_not_reveal_albums_the_account_cannot_see(self):
        from core.models import ContentPage, HomePage
        shared = approved()
        album = self.make_album("Mine", photos=[shared], publish=False)
        # A second gallery page: the editors' group permissions hang off the first one only.
        other = ContentPage(title="Other", slug="other-gallery", kind="gallery",
                            title_en="Other", live=False)
        HomePage.objects.get().add_child(instance=other)
        hidden = GalleryAlbumPage(title="Elsewhere", title_en="Elsewhere", live=False)
        ContentPage.objects.get(pk=other.pk).add_child(instance=hidden)
        hidden.items.add(albums_item(shared))
        hidden.save()
        hidden.save_revision()
        detail = albums.album_detail(self.editor, album.pk)
        self.assertNotIn(hidden.pk, detail["members"][0]["other_album_ids"])


def albums_item(photo):
    from core.models import GalleryAlbumItem
    return GalleryAlbumItem(photo=photo, sort_order=0)
