"""Albums, PR1: the models, the rules and the services. Nothing public, nothing in the admin.

What is being established here is that an album is a *placement* and never an asset. Adding a
photograph to one changes nothing about the photograph; removing it deletes nothing; and whether
a visitor can see it is decided by the two things P1 separated -- approval and the feed flag --
plus whether the album itself is public.

The feature flag is off by default, so almost every test here turns it on explicitly. The ones
that leave it off are the ones asserting that with it off, nothing about this phase exists.
"""
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core import albums, usage, visibility
from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         GalleryCategory, HomePage)
from core.test_visibility import photo, wagtail_image

ON = {"OPAL_GALLERY_ALBUMS_ENABLED": True}


class AlbumTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def setUp(self):
        self.home = HomePage.objects.get()
        self.gallery = self.make_gallery()

    def make_gallery(self):
        page = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                           title_en="Field gallery", title_ar="معرض الصور", live=False)
        self.home.add_child(instance=page)
        page.save_revision().publish()
        return ContentPage.objects.get(pk=page.pk)

    def make_album(self, title="Crane operations", *, photos=(), publish=True, parent=None,
                   cover=None, **fields):
        """An album under the gallery page, optionally published, with its photographs."""
        album = GalleryAlbumPage(title=title, title_en=title, title_ar=f"{title} (ع)",
                                 live=False, **fields)
        (parent or self.gallery).add_child(instance=album)
        for index, item_photo in enumerate(photos):
            album.items.add(GalleryAlbumItem(photo=item_photo, sort_order=index,
                                             is_cover=item_photo is cover))
        album.save()
        if publish:
            album.save_revision().publish()
        return GalleryAlbumPage.objects.get(pk=album.pk)

    def approved(self, **kwargs):
        """A photograph cleared for publication and destined for an album, so out of the feed.

        This is the state an album asset is in: approved, and with no card of its own. Tests
        that want a standalone photograph ask for one explicitly with ``show_in_feed=True``.
        """
        kwargs.setdefault("show_in_feed", False)
        return photo(approved_for_publication=True, **kwargs)


# ---------------------------------------------------------------- where albums may live
@override_settings(**ON)
class PlacementInTheTreeTests(AlbumTestCase):
    def test_an_album_may_be_created_under_the_gallery_page(self):
        self.assertTrue(GalleryAlbumPage.can_create_at(self.gallery))

    def test_an_album_may_not_be_created_under_any_other_content_page(self):
        for slug in ("about", "faq", "contact", "privacy"):
            with self.subTest(slug):
                other = ContentPage.objects.get(slug=slug)
                self.assertFalse(GalleryAlbumPage.can_create_at(other))

    def test_an_album_may_not_be_created_under_the_home_page(self):
        self.assertFalse(GalleryAlbumPage.can_create_at(self.home))

    def test_an_album_may_not_be_moved_out_of_the_gallery(self):
        """Creation and moving are two doors. Guarding one would leave the other open."""
        album = self.make_album(photos=[self.approved()])
        self.assertTrue(album.can_move_to(self.gallery))
        self.assertFalse(album.can_move_to(ContentPage.objects.get(slug="about")))
        self.assertFalse(album.can_move_to(self.home))

    def test_an_album_takes_no_children(self):
        self.assertEqual(GalleryAlbumPage.subpage_types, [])

    def test_the_album_url_is_bilingual_and_shares_one_slug(self):
        """One page, one slug, two addresses -- and ``url`` gives the one for the active language.

        That is i18n_patterns doing its job, not an accident: an Arabic request wants the Arabic
        address. Pinned here because every later test that builds a URL has to know it.
        """
        from django.utils import translation
        album = self.make_album(photos=[self.approved()])
        with translation.override("en"):
            self.assertEqual(album.url, "/gallery/crane-operations/")
        with translation.override("ar"):
            self.assertEqual(album.url, "/ar/gallery/crane-operations/")

    def test_a_clashing_slug_is_suffixed_rather_than_colliding(self):
        first = self.make_album("Lifting", photos=[self.approved()])
        second = self.make_album("Lifting", photos=[self.approved()])
        self.assertNotEqual(first.slug, second.slug)
        self.assertEqual(first.slug, "lifting")
        self.assertTrue(second.slug.startswith("lifting"))


# ---------------------------------------------------------------- the cover
@override_settings(**ON)
class CoverTests(AlbumTestCase):
    def test_the_ticked_photograph_fronts_the_album(self):
        a, b, c = self.approved(), self.approved(), self.approved()
        album = self.make_album(photos=[a, b, c], cover=b)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)

    def test_with_nothing_ticked_the_first_in_order_fronts_it(self):
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b])
        self.assertEqual(albums.cover_photo(album).pk, a.pk)

    def test_reordering_moves_the_fallback_but_not_a_chosen_cover(self):
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b])
        items = list(album.items.all())
        items[0].sort_order, items[1].sort_order = 1, 0
        for item in items:
            item.save()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)      # fallback follows the order

    def test_withdrawing_the_cover_falls_back_to_the_next_eligible(self):
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b], cover=a)
        self.assertEqual(albums.cover_photo(album).pk, a.pk)

        a.approved_for_publication = False
        a.save()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)

    def test_archiving_the_cover_falls_back_too(self):
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b], cover=a)
        a.archived_at = timezone.now()
        a.save()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)

    def test_removing_the_cover_item_takes_its_flag_with_it(self):
        """Why the flag lives on the item and not as a key on the album: nothing to clean up."""
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b], cover=a)
        album.items.filter(photo=a).delete()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)

    def test_two_ticked_covers_resolve_the_same_way_every_time(self):
        """Validation stops this in the admin; the resolver is deterministic regardless, so a
        listing and a detail page can never disagree about which photograph fronts an album."""
        a, b = self.approved(), self.approved()
        album = self.make_album(photos=[a, b])
        GalleryAlbumItem.objects.filter(album=album).update(is_cover=True)
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(albums.cover_photo(album).pk, a.pk)
        self.assertEqual(albums.cover_photo(album).pk, a.pk)

    def test_an_album_with_no_eligible_photograph_has_no_cover(self):
        held_back = photo(approved_for_publication=False)
        album = self.make_album(photos=[held_back], publish=False)
        self.assertIsNone(albums.cover_photo(album))

    def test_the_cover_of_an_unsaved_draft_is_resolved_from_memory(self):
        """The state every album is in while it is being built: items with no primary key yet."""
        a, b = self.approved(), self.approved()
        album = GalleryAlbumPage(title="Unsaved", title_en="Unsaved", live=False)
        album.items.add(GalleryAlbumItem(photo=a, sort_order=0))
        album.items.add(GalleryAlbumItem(photo=b, sort_order=1, is_cover=True))
        self.assertIsNone(album.pk)
        self.assertEqual(albums.cover_photo(album).pk, b.pk)


# ---------------------------------------------------------------- what the public sees
@override_settings(**ON)
class PublicAlbumTests(AlbumTestCase):
    def test_a_published_album_with_an_eligible_photograph_is_public(self):
        album = self.make_album(photos=[self.approved()])
        self.assertTrue(visibility.is_album_public(album))
        self.assertIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_a_draft_album_is_not_public(self):
        album = self.make_album(photos=[self.approved()], publish=False)
        self.assertFalse(visibility.is_album_public(album))
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_an_unpublished_album_is_not_public(self):
        album = self.make_album(photos=[self.approved()])
        album.unpublish()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertFalse(visibility.is_album_public(album))

    def test_an_album_behind_a_view_restriction_is_not_public(self):
        """A password or login on the album, or on the gallery above it, is not "public"."""
        from wagtail.models import PageViewRestriction
        album = self.make_album(photos=[self.approved()])
        restriction = PageViewRestriction.objects.create(
            page=album, restriction_type=PageViewRestriction.PASSWORD, password="secret")
        self.assertFalse(visibility.is_album_public(
            GalleryAlbumPage.objects.get(pk=album.pk)))
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

        restriction.delete()
        self.assertIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_an_album_inherits_a_restriction_on_the_gallery_above_it(self):
        from wagtail.models import PageViewRestriction
        album = self.make_album(photos=[self.approved()])
        PageViewRestriction.objects.create(
            page=self.gallery, restriction_type=PageViewRestriction.LOGIN)
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_an_album_holding_only_unapproved_photographs_is_not_public(self):
        album = self.make_album(photos=[photo(approved_for_publication=False)], publish=False)
        album.live = True
        GalleryAlbumPage.objects.filter(pk=album.pk).update(live=True)
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_an_album_holding_only_archived_photographs_is_not_public(self):
        archived = self.approved()
        album = self.make_album(photos=[archived])
        archived.archived_at = timezone.now()
        archived.save()
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

    def test_with_the_flag_off_there_are_no_public_albums_at_all(self):
        album = self.make_album(photos=[self.approved()])
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            self.assertEqual(list(visibility.public_albums()), [])
            self.assertFalse(visibility.is_album_public(
                GalleryAlbumPage.objects.get(pk=album.pk)))


# ---------------------------------------------------------------- the photograph's side
@override_settings(**ON)
class PhotographVisibilityTests(AlbumTestCase):
    def test_a_photograph_in_a_published_album_is_visible_although_it_has_no_card(self):
        """The whole point of the P1 split, now that there is somewhere else to appear."""
        held_back = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[held_back])
        self.assertFalse(visibility.is_in_feed(held_back))
        self.assertTrue(visibility.is_visible_anywhere(held_back))

    def test_a_photograph_in_a_draft_album_is_not_visible(self):
        held_back = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[held_back], publish=False)
        self.assertFalse(visibility.is_visible_anywhere(held_back))

    def test_a_photograph_in_two_albums_is_returned_once(self):
        shared = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album("First", photos=[shared])
        self.make_album("Second", photos=[shared])
        visible = list(visibility.publicly_visible_photos())
        self.assertEqual([p.pk for p in visible].count(shared.pk), 1)
        # and both placements are named
        self.assertEqual(visibility.albums_showing(shared).count(), 2)

    def test_the_visible_set_is_the_feed_plus_the_albums(self):
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        album_only = photo(approved_for_publication=True, show_in_feed=False)
        unapproved = photo(approved_for_publication=False)
        invisible = photo(approved_for_publication=True, show_in_feed=False)   # in no album
        self.make_album(photos=[album_only, unapproved])

        visible = set(visibility.publicly_visible_photos().values_list("pk", flat=True))
        self.assertIn(standalone.pk, visible)
        self.assertIn(album_only.pk, visible)
        self.assertNotIn(unapproved.pk, visible)
        self.assertNotIn(invisible.pk, visible)

    def test_withdrawing_approval_removes_it_from_every_album_and_the_feed(self):
        shared = photo(approved_for_publication=True, show_in_feed=True)
        self.make_album("First", photos=[shared, self.approved()])
        self.make_album("Second", photos=[shared, self.approved()])
        self.assertTrue(visibility.is_visible_anywhere(shared))

        shared.approved_for_publication = False
        shared.save()
        self.assertFalse(visibility.is_visible_anywhere(shared))
        self.assertEqual(visibility.albums_showing(shared).count(), 0)
        # the albums survive, because each still has an eligible photograph
        self.assertEqual(visibility.public_albums().count(), 2)

    def test_with_the_flag_off_only_the_feed_counts(self):
        album_only = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[album_only])
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            self.assertFalse(visibility.is_visible_anywhere(album_only))
            self.assertEqual(set(visibility.publicly_visible_photos().values_list("pk", flat=True)),
                             set(visibility.feed_photos().values_list("pk", flat=True)))


# ---------------------------------------------------------------- placements never leak sideways
@override_settings(**ON)
class PlacementIsNotOwnershipTests(AlbumTestCase):
    def test_adding_an_existing_photograph_changes_nothing_about_it(self):
        """Selecting an asset for an album must never touch its global visibility."""
        standalone = photo(approved_for_publication=True, show_in_feed=True, featured=True,
                           show_on_homepage=True, home_order=3)
        before = {f: getattr(standalone, f) for f in
                  ("approved_for_publication", "show_in_feed", "featured", "show_on_homepage",
                   "home_order", "sort_order", "archived_at", "image_id", "category_id")}
        self.make_album(photos=[standalone])
        standalone.refresh_from_db()
        self.assertEqual({f: getattr(standalone, f) for f in before}, before)
        self.assertTrue(visibility.is_in_feed(standalone))

    def test_removing_a_photograph_from_an_album_deletes_nothing(self):
        kept = self.approved()
        removed = self.approved()
        album = self.make_album(photos=[kept, removed])
        album.items.filter(photo=removed).delete()
        removed.refresh_from_db()
        self.assertTrue(FieldPhoto.objects.filter(pk=removed.pk).exists())
        self.assertTrue(removed.image.file.storage.exists(removed.image.file.name))
        self.assertTrue(visibility.is_available_for_placement(removed))

    def test_a_photograph_in_an_album_cannot_be_deleted(self):
        from django.db.models import ProtectedError
        used = self.approved()
        self.make_album(photos=[used])
        self.assertRaises(ProtectedError, used.delete)

    def test_the_same_photograph_cannot_be_added_to_one_album_twice(self):
        from django.db.utils import IntegrityError
        twice = self.approved()
        album = self.make_album(photos=[twice])
        with self.assertRaises(IntegrityError):
            GalleryAlbumItem.objects.create(album=album, photo=twice, sort_order=9)

    def test_an_album_asset_is_still_protected_from_file_replacement(self):
        """P1's immutability follows approval, so an album-only asset was already covered."""
        from core.replacement import file_replacement_refusal
        album_only = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[album_only])
        self.assertIsNotNone(file_replacement_refusal(album_only.image))


# ---------------------------------------------------------------- drafts
@override_settings(**ON)
class DraftIsolationTests(AlbumTestCase):
    def test_editing_a_live_album_does_not_change_what_is_published(self):
        first, second = self.approved(), self.approved()
        album = self.make_album(photos=[first])
        self.assertEqual([i.photo_id for i in albums.eligible_items(album)], [first.pk])

        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.add(GalleryAlbumItem(photo=second, sort_order=1))
        draft.title_en = "A different title"
        draft.save_revision()                      # saved, not published

        live = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual([i.photo_id for i in albums.eligible_items(live)], [first.pk])
        self.assertNotEqual(live.title_en, "A different title")
        self.assertTrue(live.has_unpublished_changes)

    def test_publishing_the_revision_is_what_changes_the_live_album(self):
        first, second = self.approved(), self.approved()
        album = self.make_album(photos=[first])
        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.add(GalleryAlbumItem(photo=second, sort_order=1))
        revision = draft.save_revision()
        revision.publish()

        live = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual({i.photo_id for i in albums.eligible_items(live)},
                         {first.pk, second.pk})

    def test_a_revision_resolves_its_own_items_and_cover(self):
        """Preview reads the draft, so the services must work on a restored revision."""
        first, second = self.approved(), self.approved()
        album = self.make_album(photos=[first])
        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.add(GalleryAlbumItem(photo=second, sort_order=1, is_cover=True))
        restored = draft.save_revision().as_object()

        self.assertEqual({i.photo_id for i in albums.eligible_items(restored)},
                         {first.pk, second.pk})
        self.assertEqual(albums.cover_photo(restored).pk, second.pk)
        self.assertEqual(albums.photo_count(restored), 2)
        # and the live page is untouched
        self.assertEqual(albums.photo_count(GalleryAlbumPage.objects.get(pk=album.pk)), 1)

    def test_a_draft_album_may_be_as_empty_as_the_editor_likes(self):
        album = GalleryAlbumPage(title="Nothing yet", title_en="Nothing yet", live=False)
        self.gallery.add_child(instance=album)
        album.full_clean()                       # no error
        album.save()
        self.assertEqual(albums.photo_count(album), 0)


# ---------------------------------------------------------------- empty albums
@override_settings(**ON)
class EmptyAlbumTests(AlbumTestCase):
    def test_an_album_with_no_eligible_photograph_cannot_be_published(self):
        held_back = photo(approved_for_publication=False)
        album = GalleryAlbumPage(title="Empty", title_en="Empty", live=False)
        self.gallery.add_child(instance=album)
        album.items.add(GalleryAlbumItem(photo=held_back, sort_order=0))
        album.save()

        album.live = True
        with self.assertRaises(ValidationError) as caught:
            album.full_clean()
        self.assertIn("items", caught.exception.error_dict)

    def test_publishing_a_revision_of_an_empty_album_is_refused_too(self):
        """Every publication path goes through save(), which calls full_clean()."""
        album = GalleryAlbumPage(title="Empty", title_en="Empty", live=False)
        self.gallery.add_child(instance=album)
        album.save()
        with self.assertRaises(ValidationError):
            album.save_revision().publish()
        self.assertFalse(GalleryAlbumPage.objects.get(pk=album.pk).live)

    def test_a_live_album_that_empties_stays_live_and_leaves_every_listing(self):
        only = self.approved()
        album = self.make_album(photos=[only])
        self.assertIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))

        only.approved_for_publication = False
        only.save()

        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertTrue(album.live)                      # the page is not unpublished
        self.assertFalse(visibility.is_album_public(album))
        self.assertNotIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))
        self.assertEqual([c for c in albums.gallery_cards() if c.is_album], [])

    def test_an_emptied_album_can_still_be_saved_and_edited(self):
        """Refusing every later save would leave the one page nobody could repair."""
        only = self.approved()
        album = self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()

        album = GalleryAlbumPage.objects.get(pk=album.pk)
        album.title_en = "Renamed while empty"
        album.full_clean()                               # no error: it was already live
        album.save()

    def test_it_comes_back_by_itself_when_a_photograph_becomes_eligible_again(self):
        only = self.approved()
        album = self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()
        self.assertFalse(visibility.is_album_public(GalleryAlbumPage.objects.get(pk=album.pk)))

        only.approved_for_publication = True
        only.save()
        album = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertTrue(visibility.is_album_public(album))
        self.assertIn(album.pk, set(visibility.public_albums().values_list("pk", flat=True)))
        self.assertEqual(albums.cover_photo(album).pk, only.pk)


# ---------------------------------------------------------------- the page itself
class AlbumPageServingTests(AlbumTestCase):
    """The flag gates the page, not only the listings."""

    @staticmethod
    def paths(album):
        """Both addresses of one album, independent of whichever language is active."""
        from django.utils import translation
        with translation.override("en"):
            english = album.url
        return [english, f"/ar{english}"]

    def test_with_the_flag_off_the_album_page_is_not_reachable(self):
        with override_settings(**ON):
            album = self.make_album(photos=[self.approved()])
        for path in self.paths(album):
            with self.subTest(path):
                self.assertEqual(self.client.get(path).status_code, 404)

    @override_settings(**ON)
    def test_with_the_flag_on_it_serves_in_both_languages(self):
        album = self.make_album(photos=[self.approved(alt_en="A crane lifting a unit")])
        self.assertEqual(self.paths(album),
                         ["/gallery/crane-operations/", "/ar/gallery/crane-operations/"])
        for path in self.paths(album):
            with self.subTest(path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("A crane lifting a unit", response.content.decode())

    @override_settings(**ON)
    def test_a_draft_album_is_not_reachable(self):
        album = self.make_album(photos=[self.approved()], publish=False)
        self.assertEqual(self.client.get(self.paths(album)[0]).status_code, 404)

    @override_settings(**ON)
    def test_a_withdrawn_photograph_is_gone_from_the_page_at_once(self):
        shown, withdrawn = self.approved(alt_en="Stays"), self.approved(alt_en="Goes")
        album = self.make_album(photos=[shown, withdrawn])
        url = self.paths(album)[0]
        self.assertIn("Goes", self.client.get(url).content.decode())

        withdrawn.approved_for_publication = False
        withdrawn.save()
        body = self.client.get(url).content.decode()
        self.assertNotIn("Goes", body)
        self.assertIn("Stays", body)

    @override_settings(**ON)
    def test_an_emptied_album_keeps_its_address_and_says_so(self):
        only = self.approved()
        album = self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()

        response = self.client.get(self.paths(album)[0])
        self.assertEqual(response.status_code, 200)        # the shared link still works
        body = response.content.decode()
        self.assertIn("No photographs in this album are available", body)
        self.assertIn("noindex", body)                     # but it is not worth a search result
        self.assertNotIn("0 photographs", body)            # an empty count helps nobody
        # Django's {# #} is single-line, and a multi-line one renders as text on the page. A
        # screenshot caught that; this keeps it caught.
        self.assertNotIn("{#", body)
        self.assertNotIn("{%", body)

    @override_settings(**ON)
    def test_the_page_is_always_revalidated(self):
        album = self.make_album(photos=[self.approved()])
        self.assertEqual(self.client.get(self.paths(album)[0])["Cache-Control"], "no-cache")


# ---------------------------------------------------------------- cards
@override_settings(**ON)
class CardTests(AlbumTestCase):
    def test_an_album_of_forty_photographs_is_one_card(self):
        many = [self.approved() for _ in range(40)]
        self.make_album(photos=many)
        cards = albums.gallery_cards()
        self.assertEqual(len(cards), 1)
        self.assertTrue(cards[0].is_album)
        self.assertEqual(cards[0].photo_count, 40)

    def test_the_count_is_of_eligible_photographs_only(self):
        good, withdrawn = self.approved(), self.approved()
        self.make_album(photos=[good, withdrawn])
        withdrawn.approved_for_publication = False
        withdrawn.save()
        self.assertEqual(albums.gallery_cards()[0].photo_count, 1)

    def test_album_and_photograph_cards_are_told_apart_by_kind(self):
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        album = self.make_album(photos=[self.approved()])
        kinds = {(card.kind, card.pk) for card in albums.gallery_cards()}
        self.assertIn(("album", album.pk), kinds)
        self.assertIn(("photo", standalone.pk), kinds)

    def test_an_album_id_is_never_mistaken_for_a_photograph_id(self):
        """Two tables, two numbering sequences. Only ``kind`` says which table a pk belongs to."""
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        album = self.make_album(photos=[self.approved()])
        for card in albums.gallery_cards():
            with self.subTest(kind=card.kind, pk=card.pk):
                model = GalleryAlbumPage if card.is_album else FieldPhoto
                self.assertTrue(model.objects.filter(pk=card.pk).exists())
                self.assertEqual(card.obj.pk, card.pk)

    def test_the_kinds_filter_narrows_the_feed(self):
        photo(approved_for_publication=True, show_in_feed=True)
        self.make_album(photos=[self.approved()])
        self.assertTrue(all(c.is_album for c in albums.gallery_cards(kinds=("album",))))
        self.assertTrue(all(not c.is_album for c in albums.gallery_cards(kinds=("photo",))))
        self.assertEqual(len(albums.gallery_cards()), 2)

    def test_the_category_filter_covers_both_kinds(self):
        lifting = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        other = GalleryCategory.objects.create(name_en="Other", name_ar="أخرى", slug="other")
        photo(approved_for_publication=True, show_in_feed=True, category=lifting)
        photo(approved_for_publication=True, show_in_feed=True, category=other)
        self.make_album("In lifting", photos=[self.approved()], category=lifting)
        self.make_album("In other", photos=[self.approved()], category=other)

        cards = albums.gallery_cards(category=lifting)
        self.assertEqual(len(cards), 2)
        self.assertEqual({c.kind for c in cards}, {"album", "photo"})

    def test_with_the_flag_off_the_feed_is_photographs_only(self):
        photo(approved_for_publication=True, show_in_feed=True)
        self.make_album(photos=[self.approved()])
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            cards = albums.gallery_cards()
            self.assertTrue(all(not c.is_album for c in cards))
            self.assertEqual(len(cards), 1)


# ---------------------------------------------------------------- the home page
@override_settings(**ON)
class HomepageSelectionTests(AlbumTestCase):
    def test_albums_and_photographs_share_the_eight_slots(self):
        for i in range(5):
            photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                  home_order=i)
        for i in range(5):
            self.make_album(f"Album {i}", photos=[self.approved()], show_on_homepage=True,
                            home_order=10 + i)
        cards = albums.homepage_cards()
        self.assertEqual(len(cards), HomePage.HOME_GALLERY_LIMIT)
        self.assertEqual(len(cards), 8)

    def test_the_order_is_the_homepage_order_across_both_kinds(self):
        late_photo = photo(approved_for_publication=True, show_in_feed=True,
                           show_on_homepage=True, home_order=5)
        early_album = self.make_album("First", photos=[self.approved()],
                                      show_on_homepage=True, home_order=1)
        cards = albums.homepage_cards()
        self.assertEqual((cards[0].kind, cards[0].pk), ("album", early_album.pk))
        self.assertEqual((cards[1].kind, cards[1].pk), ("photo", late_photo.pk))

    def test_an_album_with_no_eligible_photograph_takes_no_slot(self):
        only = self.approved()
        album = self.make_album(photos=[only], show_on_homepage=True)
        self.assertEqual(len(albums.homepage_cards()), 1)
        only.approved_for_publication = False
        only.save()
        self.assertEqual(albums.homepage_cards(), [])

    def test_is_on_homepage_answers_about_the_real_selection(self):
        chosen = photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                       home_order=0)
        # nine ahead of it, so the request cannot be met
        for i in range(9):
            self.make_album(f"Album {i}", photos=[self.approved()], show_on_homepage=True,
                            home_order=0, sort_order=i)
        self.assertTrue(chosen.show_on_homepage)
        self.assertFalse(visibility.is_on_homepage(chosen))

    def test_with_the_flag_off_the_homepage_is_photographs_only(self):
        photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True)
        self.make_album(photos=[self.approved()], show_on_homepage=True)
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            self.assertTrue(all(not c.is_album for c in albums.homepage_cards()))


# ---------------------------------------------------------------- placements and usage
@override_settings(**ON)
class PlacementReportingTests(AlbumTestCase):
    def test_placements_name_the_feed_and_each_album(self):
        shared = photo(approved_for_publication=True, show_in_feed=True)
        first = self.make_album("First", photos=[shared])
        second = self.make_album("Second", photos=[shared])
        found = albums.placements_for_photo(shared)
        self.assertEqual([p["kind"] for p in found], ["gallery_feed", "album", "album"])
        self.assertEqual({p["id"] for p in found if p["kind"] == "album"},
                         {first.pk, second.pk})
        self.assertTrue(all(p["title_ar"] for p in found))

    def test_a_draft_album_is_not_reported_as_a_placement(self):
        held_back = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[held_back], publish=False)
        self.assertEqual(albums.placements_for_photo(held_back), [])

    def test_the_where_used_panel_lists_albums(self):
        album_only = photo(approved_for_publication=True, show_in_feed=False)
        album = self.make_album("Crane work", photos=[album_only])
        summary = usage.summary(album_only)
        self.assertTrue(summary["is_referenced"])
        self.assertTrue(summary["publicly_visible"])       # visible, through the album
        self.assertFalse(summary["in_feed"])               # but with no card of its own
        labels = [p["label_en"] for p in summary["placements"]]
        self.assertIn("Album: Crane work", labels)

    def test_the_panel_does_not_claim_a_draft_album_shows_a_photograph(self):
        album_only = photo(approved_for_publication=True, show_in_feed=False)
        self.make_album(photos=[album_only], publish=False)
        summary = usage.summary(album_only)
        self.assertEqual(summary["placements"], [])
        self.assertFalse(summary["publicly_visible"])


# ---------------------------------------------------------------- queries
@override_settings(**ON)
class QueryCountTests(AlbumTestCase):
    #: Six, and six whatever the content: the union index that decides which cards are on the
    #: page, Wagtail's view-restriction lookup (from ``public()``), the albums with their counts
    #: annotated, their items prefetched with each cover photograph and image, those images'
    #: renditions, and the standalone photographs. Two of them are the prefetches that stopped
    #: the rendered pages fanning out -- see RenderedQueryCountTests, which is the measurement
    #: that matters.
    FEED_QUERIES = 6

    def test_the_feed_does_not_grow_a_query_per_album(self):
        for i in range(3):
            self.make_album(f"Album {i}", photos=[self.approved(), self.approved()])
        with self.assertNumQueries(self.FEED_QUERIES):
            cards = albums.gallery_cards()
            self.assertEqual(len(cards), 3)
            self.assertEqual([c.photo_count for c in cards], [2, 2, 2])

        for i in range(3, 9):
            self.make_album(f"Album {i}", photos=[self.approved(), self.approved()])
        with self.assertNumQueries(self.FEED_QUERIES):      # three times as many albums
            self.assertEqual(len(albums.gallery_cards()), 9)

    def test_a_large_album_is_counted_without_loading_its_photographs(self):
        """Sixty photographs, counted by the database. None of them is fetched."""
        self.make_album(photos=[self.approved() for _ in range(60)])
        with self.assertNumQueries(self.FEED_QUERIES):
            self.assertEqual(albums.gallery_cards()[0].photo_count, 60)


# ---------------------------------------------------------------- the migration
class AlbumMigrationTests(TransactionTestCase):
    """core 0025 run for real. It adds two tables and must read and write nothing else."""

    BEFORE = "0024_gallery_pending_image"

    def setUp(self):
        # TransactionTestCase truncates every table between tests, including the Wagtail root
        # page, the default site and the root collection -- rows that came from migrations and
        # that seed_site needs but cannot create. serialized_rollback would restore them and
        # also every content type, which then collides with the ones already there, so the few
        # rows that are actually needed are rebuilt by hand.
        self.restore_wagtail_roots()
        self.addCleanup(self.migrate_to_top)

    @staticmethod
    def restore_wagtail_roots():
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
            Site.objects.create(hostname="localhost", port=80, root_page=root,
                                is_default_site=True)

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

    def test_it_reverses_and_reapplies_without_touching_photographs(self):
        call_command("seed_site", verbosity=0)
        before = sorted(FieldPhoto.objects.values_list(
            "pk", "approved_for_publication", "show_in_feed", "image_id"))
        self.assertTrue(before)

        apps = self.migrate(self.BEFORE)
        self.assertNotIn("GalleryAlbumPage", [m.__name__ for m in apps.get_models()])
        # the photographs are exactly as they were
        Historical = apps.get_model("core", "FieldPhoto")
        self.assertEqual(sorted(Historical.objects.values_list(
            "pk", "approved_for_publication", "show_in_feed", "image_id")), before)

        self.migrate_to_top()
        self.assertEqual(sorted(FieldPhoto.objects.values_list(
            "pk", "approved_for_publication", "show_in_feed", "image_id")), before)

    def test_reversing_drops_albums_and_keeps_every_photograph(self):
        call_command("seed_site", verbosity=0)
        home = HomePage.objects.get()
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Field gallery", live=True)
        home.add_child(instance=gallery)
        kept = photo(approved_for_publication=True)
        album = GalleryAlbumPage(title="Doomed", title_en="Doomed", live=False)
        gallery.add_child(instance=album)
        album.items.add(GalleryAlbumItem(photo=kept, sort_order=0))
        album.save()

        self.migrate(self.BEFORE)
        self.migrate_to_top()
        self.assertFalse(GalleryAlbumPage.objects.filter(pk=album.pk).exists())
        self.assertTrue(FieldPhoto.objects.filter(pk=kept.pk).exists())
        self.assertTrue(kept.image.file.storage.exists(kept.image.file.name))


# ---------------------------------------------------------------- PR2: titles in either language
@override_settings(**ON)
class BilingualTitleTests(AlbumTestCase):
    """One title, in whichever language the client wrote it, is enough to create an album."""

    def album_with(self, **titles):
        album = GalleryAlbumPage(live=False, **titles)
        self.gallery.add_child(instance=album)
        album.items.add(GalleryAlbumItem(photo=self.approved(), sort_order=0))
        album.save()
        album.save_revision().publish()
        return GalleryAlbumPage.objects.get(pk=album.pk)

    def test_an_english_title_alone_is_enough(self):
        album = self.album_with(title_en="Delivery of air handling units")
        self.assertEqual(album.title, "Delivery of air handling units")
        self.assertEqual(album.slug, "delivery-of-air-handling-units")

    def test_an_arabic_title_alone_is_enough(self):
        """Wagtail needs a title and a slug; both are filled from the one title that exists."""
        album = self.album_with(title_ar="تسليم وحدات مناولة الهواء")
        self.assertEqual(album.title, "تسليم وحدات مناولة الهواء")
        self.assertTrue(album.slug)                     # a usable address, not an empty one
        self.assertTrue(album.url_path.endswith(f"{album.slug}/"))

    def test_an_arabic_only_album_shows_its_title_on_the_english_page(self):
        """core.i18n.tr falls back Arabic->English only, so the album needs its own fallback."""
        from django.utils import translation
        album = self.album_with(title_ar="عمليات الرافعة")
        with translation.override("en"):
            self.assertEqual(album.display_title(), "عمليات الرافعة")
        with translation.override("ar"):
            self.assertEqual(album.display_title(), "عمليات الرافعة")
        body = self.client.get(self.serving_path(album)).content.decode()
        self.assertIn("عمليات الرافعة", body)

    def test_an_english_only_album_shows_its_title_on_the_arabic_page(self):
        from django.utils import translation
        album = self.album_with(title_en="Crane operations")
        with translation.override("ar"):
            self.assertEqual(album.display_title(), "Crane operations")

    def test_each_language_gets_its_own_title_when_both_are_written(self):
        from django.utils import translation
        album = self.album_with(title_en="Crane operations", title_ar="عمليات الرافعة")
        with translation.override("en"):
            self.assertEqual(album.display_title(), "Crane operations")
        with translation.override("ar"):
            self.assertEqual(album.display_title(), "عمليات الرافعة")

    def test_the_slug_prefers_english_even_when_the_title_came_from_arabic(self):
        """One slug serves both addresses, so an ASCII one travels better where links get pasted."""
        album = self.album_with(title_ar="عمليات الرافعة", title_en="Crane operations")
        self.assertEqual(album.slug, "crane-operations")

    def test_no_title_at_all_is_refused(self):
        """And the complaint names a box the editor can actually see."""
        album = GalleryAlbumPage(live=False)
        with self.assertRaises(ValidationError) as caught:
            self.gallery.add_child(instance=album)
        self.assertIn("title_en", caught.exception.error_dict)
        self.assertNotIn("title", caught.exception.error_dict)

    def test_wagtails_own_title_field_is_not_on_the_form(self):
        """Three title boxes for one title is how an English placeholder ends up on the Arabic site."""
        fields = GalleryAlbumPage.get_edit_handler().get_form_class().base_fields
        self.assertNotIn("title", fields)
        self.assertIn("title_en", fields)
        self.assertIn("title_ar", fields)

    @staticmethod
    def serving_path(album):
        from django.utils import translation
        with translation.override("en"):
            return album.url


# ---------------------------------------------------------------- PR2: the empty-album policy
@override_settings(**ON)
class EmptyRevisionTests(AlbumTestCase):
    """A live album cannot be emptied by publishing a revision that drops its photographs."""

    def test_publishing_a_revision_that_removes_the_last_photograph_is_refused(self):
        only = self.approved()
        album = self.make_album(photos=[only])

        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.clear()                       # in memory, exactly as the admin formset does

        # Refused at save_revision, which is where Wagtail validates a page -- so the editor is
        # stopped when they save, not left to discover it at publish time. Either way nothing
        # reaches the live album.
        with self.assertRaises(ValidationError):
            draft.save_revision()

        self.assertTrue(GalleryAlbumItem.objects.filter(album=album).exists())
        live = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertTrue(live.live)
        self.assertTrue(visibility.is_album_public(live))      # still showing what it showed

    def test_swapping_every_photograph_in_one_edit_is_allowed(self):
        """What the refusal must not catch: removing them all and putting others in their place."""
        old_photo = self.approved()
        album = self.make_album(photos=[old_photo])
        replacement = self.approved()

        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.clear()
        draft.items.add(GalleryAlbumItem(photo=replacement, sort_order=0))
        draft.save_revision().publish()

        live = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual([i.photo_id for i in albums.eligible_items(live)], [replacement.pk])

    def test_publishing_a_revision_whose_photographs_are_all_unapproved_is_refused(self):
        album = self.make_album(photos=[self.approved()])
        held_back = photo(approved_for_publication=False)
        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.clear()
        draft.items.add(GalleryAlbumItem(photo=held_back, sort_order=0))
        with self.assertRaises(ValidationError):
            draft.save_revision()

    def test_an_album_emptied_by_a_withdrawal_may_still_be_republished(self):
        """The difference that matters: the withdrawal emptied it, not this publication."""
        only = self.approved()
        album = self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()

        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.title_en = "Renamed while empty"
        draft.save_revision().publish()                        # no error: repairs are allowed

        live = GalleryAlbumPage.objects.get(pk=album.pk)
        self.assertEqual(live.title_en, "Renamed while empty")
        self.assertTrue(live.live)
        self.assertFalse(visibility.is_album_public(live))

    def test_adding_a_photograph_back_publishes_normally(self):
        only = self.approved()
        album = self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()

        draft = GalleryAlbumPage.objects.get(pk=album.pk)
        draft.items.add(GalleryAlbumItem(photo=self.approved(), sort_order=1))
        draft.save_revision().publish()
        self.assertTrue(visibility.is_album_public(GalleryAlbumPage.objects.get(pk=album.pk)))


# ---------------------------------------------------------------- PR2: the public gallery
@override_settings(**ON)
class GalleryFeedTests(AlbumTestCase):
    def feed(self, query=""):
        return self.client.get(f"/gallery/{query}").content.decode()

    def test_an_album_is_one_card_with_its_cover_title_and_count(self):
        self.make_album("Crane operations", photos=[self.approved() for _ in range(12)])
        body = self.feed()
        self.assertIn("Crane operations", body)
        self.assertIn("12 photographs", body)
        self.assertIn("frame--album", body)
        self.assertIn("album-badge", body)

    def test_album_contents_do_not_appear_as_standalone_entries(self):
        """One card, and it is the album's. The photograph has none of its own.

        Its alt text does appear -- it is the album's cover -- so what is counted is cards:
        ``data-lightbox`` marks a photograph that opens in the viewer, and an album card is a
        link to a page instead.
        """
        cover = self.approved(alt_en="The album cover")
        hidden = self.approved(alt_en="Not the cover")
        self.make_album(photos=[cover, hidden], cover=cover)
        body = self.feed()
        self.assertEqual(body.count("frame--album"), 1)       # one card, and it is the album's
        self.assertEqual(body.count("data-lightbox"), 0)      # no standalone photograph card
        self.assertIn("The album cover", body)                # shown, as the cover's alt text
        self.assertNotIn("Not the cover", body)               # the rest are inside the album

    def test_standalone_photographs_still_appear(self):
        photo(approved_for_publication=True, show_in_feed=True, alt_en="A standalone photograph")
        self.assertIn("A standalone photograph", self.feed())

    def test_the_type_filter_narrows_the_feed(self):
        photo(approved_for_publication=True, show_in_feed=True, alt_en="A standalone photograph")
        self.make_album("Crane operations", photos=[self.approved()])

        both = self.feed()
        self.assertIn("A standalone photograph", both)
        self.assertIn("Crane operations", both)

        only_albums = self.feed("?type=albums")
        self.assertIn("Crane operations", only_albums)
        self.assertNotIn("A standalone photograph", only_albums)

        only_photos = self.feed("?type=photos")
        self.assertNotIn("Crane operations", only_photos)
        self.assertIn("A standalone photograph", only_photos)

    def test_no_template_syntax_reaches_the_page(self):
        """Belt to the scan's braces: the feed renders the filters, and they have form a
        comment in them that must not be read by anybody but a developer."""
        self.make_album("Crane operations", photos=[self.approved()])
        photo(approved_for_publication=True, show_in_feed=True)
        for query in ("", "?type=albums", "?type=photos", "?category=lifting"):
            with self.subTest(query):
                body = self.feed(query)
                self.assertNotIn("{#", body)
                self.assertNotIn("{%", body)

    def test_the_category_filter_is_about_categories_once_albums_can_be_in_it(self):
        # The row renders only when some visible entry uses a category. An album and a
        # photograph are both put in one, so the row is there with albums on and with them off.
        lifting = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        self.make_album(photos=[self.approved()], category=lifting)
        photo(approved_for_publication=True, show_in_feed=True, category=lifting)

        # A request to /ar/ leaves Arabic active for whatever runs next, so each language is
        # asked for by name rather than inherited from the request before it.
        from django.utils import translation
        with translation.override("en"):
            filters = self.category_filter(self.feed())
            self.assertIn("All categories", filters)
            self.assertNotIn("All photos", filters)
        with translation.override("ar"):
            arabic = self.category_filter(self.client.get("/ar/gallery/").content.decode())
            self.assertIn("جميع التصنيفات", arabic)
            self.assertNotIn("جميع الفئات", arabic)      # that is the products menu's wording

        # with albums off it is a photograph gallery again, and says so
        with translation.override("en"), override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            filters = self.category_filter(self.feed())
            self.assertIn("All photos", filters)
            self.assertNotIn("All categories", filters)

    @staticmethod
    def category_filter(body):
        """Just the category row. "All categories" is also the products menu in the header, so
        an assertion against the whole page would be answered by the wrong nav."""
        marker = '<nav class="gallery-filter" aria-label='
        start = body.index(marker)
        return body[start:body.index("</nav>", start)]

    def test_an_unknown_type_falls_back_to_everything(self):
        photo(approved_for_publication=True, show_in_feed=True, alt_en="A standalone photograph")
        self.make_album("Crane operations", photos=[self.approved()])
        body = self.feed("?type=nonsense")
        self.assertIn("Crane operations", body)
        self.assertIn("A standalone photograph", body)

    def test_the_category_filter_still_works_and_combines_with_the_type(self):
        lifting = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        self.make_album("In lifting", photos=[self.approved()], category=lifting)
        self.make_album("Elsewhere", photos=[self.approved()])
        photo(approved_for_publication=True, show_in_feed=True, alt_en="A lifting photograph",
              category=lifting)

        body = self.feed("?category=lifting")
        self.assertIn("In lifting", body)
        self.assertNotIn("Elsewhere", body)
        self.assertIn("A lifting photograph", body)

        body = self.feed("?category=lifting&type=albums")
        self.assertIn("In lifting", body)
        self.assertNotIn("A lifting photograph", body)

    def test_a_category_used_only_by_albums_is_offered(self):
        lifting = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        self.make_album(photos=[self.approved()], category=lifting)
        self.assertIn(lifting, list(GalleryCategory.with_approved_photos()))
        self.assertIn("Lifting", self.feed())

    def test_pagination_counts_cards_not_photographs(self):
        """Twenty-five albums of three photographs each: two pages, not nine."""
        for i in range(25):
            self.make_album(f"Album {i}", photos=[self.approved() for _ in range(3)])
        first = self.feed()
        self.assertEqual(first.count("frame--album"), ContentPage.GALLERY_PAGE_SIZE)
        self.assertIn("Page 1 of 2", first)
        self.assertIn("page=2", first)
        self.assertEqual(self.feed("?page=2").count("frame--album"), 1)

    def test_the_album_link_carries_the_filters_and_the_breadcrumb_brings_them_back(self):
        lifting = GalleryCategory.objects.create(name_en="Lifting", name_ar="رفع", slug="lifting")
        album = self.make_album("In lifting", photos=[self.approved()], category=lifting)
        body = self.feed("?category=lifting&type=albums")
        self.assertIn("from=category%3Dlifting%26type%3Dalbums", body)

        page = self.client.get(f"{album.url}?from=category%3Dlifting%26type%3Dalbums")
        self.assertIn("/gallery/?category=lifting&amp;type=albums#photos",
                      page.content.decode())

    def test_a_made_up_return_parameter_is_ignored(self):
        album = self.make_album(photos=[self.approved()])
        body = self.client.get(f"{album.url}?from=https://example.com/").content.decode()
        self.assertNotIn("example.com", body)

    def test_with_the_flag_off_the_feed_is_exactly_what_it_was(self):
        photo(approved_for_publication=True, show_in_feed=True, alt_en="A standalone photograph")
        self.make_album("Crane operations", photos=[self.approved()])
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            body = self.feed()
            self.assertIn("A standalone photograph", body)
            self.assertNotIn("Crane operations", body)
            self.assertNotIn("frame--album", body)
            self.assertNotIn('gallery-filter--type', body)      # no type filter either


# ---------------------------------------------------------------- PR2: the album page
@override_settings(**ON)
class AlbumPageTests(AlbumTestCase):
    """English-language assertions, so the active language is pinned rather than inherited.

    ``Page.url`` and every rendered string depend on it, and a test that ran after an Arabic
    one would otherwise be asserting English text against an Arabic page.
    """

    def setUp(self):
        from django.utils import translation
        super().setUp()
        translation.activate("en")
        self.addCleanup(translation.deactivate)

    def test_it_shows_the_breadcrumb_title_count_and_grid(self):
        album = self.make_album("Crane operations",
                                photos=[self.approved(alt_en=f"Photo {i}") for i in range(3)])
        body = self.client.get(album.url).content.decode()
        self.assertIn("crumbs", body)
        self.assertIn("Crane operations", body)
        self.assertIn("3 photographs", body)
        for i in range(3):
            self.assertIn(f"Photo {i}", body)

    def test_it_uses_the_shared_viewer(self):
        album = self.make_album(photos=[self.approved(), self.approved()])
        body = self.client.get(album.url).content.decode()
        self.assertIn('id="lightbox"', body)                 # swipe, arrow keys and Escape
        self.assertEqual(body.count("data-lightbox"), 2)

    def test_withdrawn_photographs_are_not_on_the_page(self):
        shown, gone = self.approved(alt_en="Stays"), self.approved(alt_en="Goes")
        album = self.make_album(photos=[shown, gone])
        gone.approved_for_publication = False
        gone.save()
        body = self.client.get(album.url).content.decode()
        self.assertIn("Stays", body)
        self.assertNotIn("Goes", body)
        self.assertIn("1 photograph", body)


# ---------------------------------------------------------------- PR2: sitemap
@override_settings(**ON)
class SitemapTests(AlbumTestCase):
    def sitemap(self):
        return self.client.get("/sitemap.xml").content.decode()

    def test_a_published_album_is_listed_in_both_languages(self):
        album = self.make_album(photos=[self.approved()])
        body = self.sitemap()
        self.assertIn("/gallery/crane-operations/</loc>", body)
        self.assertIn("/ar/gallery/crane-operations/</loc>", body)
        self.assertIn('hreflang="ar"', body)

    def test_a_draft_album_is_not_listed(self):
        self.make_album(photos=[self.approved()], publish=False)
        self.assertNotIn("crane-operations", self.sitemap())

    def test_an_album_with_no_eligible_photograph_is_not_listed(self):
        only = self.approved()
        self.make_album(photos=[only])
        only.approved_for_publication = False
        only.save()
        self.assertNotIn("crane-operations", self.sitemap())

    def test_a_restricted_album_is_not_listed(self):
        from wagtail.models import PageViewRestriction
        album = self.make_album(photos=[self.approved()])
        PageViewRestriction.objects.create(page=album,
                                           restriction_type=PageViewRestriction.LOGIN)
        self.assertNotIn("crane-operations", self.sitemap())

    def test_with_the_flag_off_no_album_is_listed(self):
        self.make_album(photos=[self.approved()])
        with override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False):
            self.assertNotIn("crane-operations", self.sitemap())


# ---------------------------------------------------------------- PR2: rendered page queries
@override_settings(**ON)
class RenderedQueryCountTests(AlbumTestCase):
    """What the browser actually costs: covers, renditions and pagination included.

    The service-level counts prove the feed does not fan out; these prove the page does not
    either once every cover has been rendered into a srcset. The numbers are recorded rather
    than guessed, and what they assert is that **they do not grow with the content**.
    """

    def render_queries(self, path):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(path).status_code, 200)
        return len(captured)

    def warm_renditions(self, path):
        """Rendition rows are created on first render; measuring that would measure the cache
        being filled rather than a page being served."""
        self.client.get(path)

    def test_the_gallery_page_does_not_grow_with_the_number_of_albums(self):
        for i in range(3):
            self.make_album(f"Album {i}", photos=[self.approved() for _ in range(4)])
        self.warm_renditions("/gallery/")
        with_three = self.render_queries("/gallery/")

        for i in range(3, 12):
            self.make_album(f"Album {i}", photos=[self.approved() for _ in range(4)])
        self.warm_renditions("/gallery/")
        with_twelve = self.render_queries("/gallery/")

        self.assertEqual(with_three, with_twelve,
                         f"three albums: {with_three} queries, twelve: {with_twelve}")

    def test_a_mixed_page_does_not_grow_with_the_number_of_photographs(self):
        for i in range(4):
            photo(approved_for_publication=True, show_in_feed=True, alt_en=f"Photo {i}")
        self.make_album(photos=[self.approved()])
        self.warm_renditions("/gallery/")
        with_four = self.render_queries("/gallery/")

        for i in range(4, 16):
            photo(approved_for_publication=True, show_in_feed=True, alt_en=f"Photo {i}")
        self.warm_renditions("/gallery/")
        with_sixteen = self.render_queries("/gallery/")

        self.assertEqual(with_four, with_sixteen,
                         f"four photographs: {with_four} queries, sixteen: {with_sixteen}")

    def test_an_album_page_does_not_grow_with_the_number_of_photographs(self):
        small = self.make_album("Small", photos=[self.approved() for _ in range(3)])
        self.warm_renditions(small.url)
        with_three = self.render_queries(small.url)

        large = self.make_album("Large", photos=[self.approved() for _ in range(30)])
        self.warm_renditions(large.url)
        with_thirty = self.render_queries(large.url)

        self.assertLessEqual(with_thirty, with_three + 1,
                             f"three: {with_three} queries, thirty: {with_thirty}")

    def test_the_second_page_costs_what_the_first_does(self):
        for i in range(30):
            self.make_album(f"Album {i}", photos=[self.approved()])
        self.warm_renditions("/gallery/")
        self.warm_renditions("/gallery/?page=2")
        self.assertLessEqual(self.render_queries("/gallery/?page=2"),
                             self.render_queries("/gallery/"))

    def test_the_home_page_does_not_grow_with_the_number_of_cards(self):
        for i in range(2):
            self.make_album(f"Album {i}", photos=[self.approved()], show_on_homepage=True,
                            home_order=i)
        self.warm_renditions("/")
        with_two = self.render_queries("/")

        for i in range(2, 8):
            self.make_album(f"Album {i}", photos=[self.approved()], show_on_homepage=True,
                            home_order=i)
        self.warm_renditions("/")
        with_eight = self.render_queries("/")

        self.assertEqual(with_two, with_eight,
                         f"two cards: {with_two} queries, eight: {with_eight}")


# ---------------------------------------------------------------- PR2 review: bounded reads
@override_settings(**ON)
class BoundedReadTests(AlbumTestCase):
    """A constant query count is not the same as a bounded one.

    Eight queries that each read the whole table cost the same number of round trips and all
    of the memory. These tests look at what the queries *ask for*: every statement must either
    carry a ``LIMIT`` or name its rows by id, and the id lists must be no longer than the page.
    """

    #: Statements that may read without a bound, because they answer a question about the whole
    #: table rather than fetching rows to hydrate.
    UNBOUNDED_IS_FINE = ("COUNT(", "EXISTS(")

    def statements(self, path):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.client.get(path)                       # renditions exist before anything is counted
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(path).status_code, 200)
        return [q["sql"] for q in captured]

    def gallery_reads(self, statements):
        """Statements that fetch album or photograph rows, ignoring Wagtail's own plumbing."""
        return [s for s in statements
                if ('FROM "core_fieldphoto"' in s or 'FROM "core_galleryalbumpage"' in s)
                and not any(ok in s for ok in self.UNBOUNDED_IS_FINE)]

    def assert_bounded(self, statements, limit):
        import re
        for sql in self.gallery_reads(statements):
            with self.subTest(sql=sql[:90]):
                in_lists = re.findall(r" IN \(([^)]*)\)", sql)
                if in_lists:
                    for ids in in_lists:
                        self.assertLessEqual(len(ids.split(",")), limit,
                                             "an id list longer than the page")
                    continue
                found = re.search(r"LIMIT (\d+)", sql)
                self.assertIsNotNone(found, "a read with neither a LIMIT nor an id list")
                self.assertLessEqual(int(found.group(1)), limit)

    # ------------------------------------------------------------ the home page
    def crowd_the_homepage(self, albums_wanted, photos_wanted):
        for i in range(albums_wanted):
            self.make_album(f"Album {i}", photos=[self.approved()],
                            show_on_homepage=True, home_order=i)
        for i in range(photos_wanted):
            photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                  home_order=100 + i)

    def test_the_home_page_reads_eight_rows_however_many_ask_for_a_slot(self):
        self.crowd_the_homepage(40, 40)
        self.assertEqual(len(albums.homepage_cards()), HomePage.HOME_GALLERY_LIMIT)
        self.assert_bounded(self.statements("/"), HomePage.HOME_GALLERY_LIMIT)

    def test_the_home_page_selection_is_limited_in_the_database(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.crowd_the_homepage(40, 40)
        with CaptureQueriesContext(connection) as captured:
            albums.homepage_cards()
        self.assertTrue(any("LIMIT 8" in q["sql"] for q in captured),
                        "the eight are chosen by the database, not in Python")

    def test_the_home_page_hydrates_only_the_cards_it_shows(self):
        """The count that matters for memory: how many model instances come back."""
        self.crowd_the_homepage(40, 40)
        cards = albums.homepage_cards()
        self.assertEqual(len(cards), 8)
        # every card carries exactly one object, and there are eight of them
        self.assertEqual(len({(c.kind, c.pk) for c in cards}), 8)
        self.assertTrue(all(c.obj is not None for c in cards))

    # ------------------------------------------------------------ the gallery feed
    def test_the_feed_reads_one_page_of_rows_however_large_the_gallery(self):
        for i in range(40):
            self.make_album(f"Album {i}", photos=[self.approved()])
        for i in range(40):
            photo(approved_for_publication=True, show_in_feed=True)
        self.assert_bounded(self.statements("/gallery/"), ContentPage.GALLERY_PAGE_SIZE)
        self.assert_bounded(self.statements("/gallery/?page=2"), ContentPage.GALLERY_PAGE_SIZE)

    def test_an_album_page_reads_only_its_own_photographs(self):
        """Bounded by the album, not by the gallery: the other thousand are never touched."""
        import re
        for i in range(30):
            self.make_album(f"Other {i}", photos=[self.approved()])
        mine = self.make_album("Mine", photos=[self.approved() for _ in range(5)])
        for sql in self.gallery_reads(self.statements(mine.url)):
            ids = re.findall(r" IN \(([^)]*)\)", sql)
            for found in ids:
                self.assertLessEqual(len(found.split(",")), 5)

    # ------------------------------------------------------------ deterministic order
    def test_an_album_and_a_photograph_sharing_a_primary_key_have_a_settled_order(self):
        """Different tables, so the same id can be in both. Without a last tie-breaker the
        database is free to order them differently on one page than on the next."""
        from django.utils import timezone
        when = timezone.now()
        album = self.make_album(photos=[self.approved()])
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        # the same everything the ordering looks at, before the tie-breaker
        FieldPhoto.objects.filter(pk=standalone.pk).update(sort_order=None, created=when)
        GalleryAlbumPage.objects.filter(pk=album.pk).update(sort_order=None,
                                                            first_published_at=when)

        orders = [[(c.kind, c.pk) for c in albums.gallery_cards()] for _ in range(5)]
        self.assertEqual(len(set(map(tuple, orders))), 1, f"unstable order: {orders}")
        self.assertEqual(len(orders[0]), 2)

    def test_the_tie_breaker_is_last_in_the_ordering(self):
        """Asserted on the ORDER BY, not on the query text -- ``card_kind`` is also a selected
        column, so merely appearing somewhere would prove nothing.

        A union orders by column position rather than by name, and ``card_kind`` is the first
        column of the index, so the clause must end in ``1``.
        """
        for label, index in (("feed", albums.card_index()),
                             ("home page", albums.card_index(on_homepage=True))):
            with self.subTest(label):
                sql = str(index.query)
                clause = sql[sql.rindex("ORDER BY"):]
                self.assertTrue(clause.rstrip().endswith("1 ASC"), clause)
        # and home_order leads the home page's ordering, which is the whole point of it
        home = str(albums.card_index(on_homepage=True).query)
        self.assertTrue(home[home.rindex("ORDER BY"):].startswith("ORDER BY 6 ASC"))


class TemplateCommentTests(TestCase):
    """Django's ``{# … #}`` is single-line. Spread one over two and it renders as text.

    This has now happened twice -- once on the album page, once on the gallery filters -- and
    both times the only thing that caught it was looking at a screenshot. A scan is cheaper
    than a pair of eyes, and it covers the templates nobody is looking at today.
    """

    def test_no_template_spreads_a_hash_comment_over_two_lines(self):
        import pathlib
        offenders = []
        for path in sorted(pathlib.Path("templates").rglob("*.html")):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if "{#" in line and "#}" not in line[line.index("{#"):]:
                    offenders.append(f"{path}:{number}: {line.strip()[:70]}")
        self.assertEqual(offenders, [], "use {% comment %} for a comment over several lines")
