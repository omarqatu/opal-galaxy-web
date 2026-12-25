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
    #: Three, and three whatever the content: Wagtail's view-restriction lookup (from
    #: ``public()``), one for the albums with their counts annotated, one for the photographs.
    FEED_QUERIES = 3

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
        executor.migrate(executor.loader.graph.leaf_nodes("core"))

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
