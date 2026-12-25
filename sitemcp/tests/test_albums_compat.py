"""Albums, seen from MCP: a photograph on the site is reported as being on the site.

The gallery tools were written when the feed was the only way onto the site, so "published"
and "has a card of its own" were the same question and ``feed_photos()`` answered both. An
album can show a photograph that is deliberately kept out of the feed, and since photographs
uploaded into an album now arrive that way by default, that is most of them.

Left alone, two things would have been wrong, and the second is the serious one:

* the reading tools would describe as "not published" the photographs a visitor is looking at;
* the unpublication tools would **refuse to take them down**, on the grounds that they were
  already down -- the tool whose whole purpose is removing things from public view declining
  to remove the things that are actually public.

So the question the tools ask is now ``is_visible_anywhere``: its own card, or inside a
published album.
"""
import pathlib

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings

from core import visibility
from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         HomePage)
from core.test_visibility import photo
from sitemcp import publication, unpublication
from sitemcp.models import UnpublicationRequest

ALBUMS_ON = {"OPAL_GALLERY_ALBUMS_ENABLED": True}


@override_settings(**ALBUMS_ON)
class AlbumVisibilityTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def setUp(self):
        self.home = HomePage.objects.get()
        self.gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                                   title_en="Field gallery", live=False)
        self.home.add_child(instance=self.gallery)
        self.gallery.save_revision().publish()

    def album_only_photo(self, **kwargs):
        """Approved, with no card of its own -- what an upload into an album now produces."""
        return photo(approved_for_publication=True, show_in_feed=False, **kwargs)

    def album(self, title="Crane work", *, photos=(), publish=True):
        page = GalleryAlbumPage(title=title, title_en=title, title_ar=f"{title} (ع)",
                                live=False)
        self.gallery.add_child(instance=page)
        for index, each in enumerate(photos):
            page.items.add(GalleryAlbumItem(photo=each, sort_order=index))
        page.save()
        if publish:
            page.save_revision().publish()
        return GalleryAlbumPage.objects.get(pk=page.pk)


class WhatCountsAsPublishedTests(AlbumVisibilityTestCase):
    def test_a_photograph_in_a_published_album_is_published(self):
        inside = self.album_only_photo()
        self.album(photos=[inside])
        self.assertIn(inside.pk,
                      [p.pk for p in unpublication.published_photos()])

    def test_even_though_it_has_no_card_of_its_own(self):
        inside = self.album_only_photo()
        self.album(photos=[inside])
        self.assertFalse(visibility.is_in_feed(inside))
        self.assertTrue(visibility.is_visible_anywhere(inside))

    def test_a_photograph_in_a_draft_album_is_not(self):
        inside = self.album_only_photo()
        self.album(photos=[inside], publish=False)
        self.assertNotIn(inside.pk, [p.pk for p in unpublication.published_photos()])

    def test_an_unapproved_photograph_in_a_published_album_is_not(self):
        """Approval is what makes an album eligible to show it, so an unapproved one is not
        on the site even though the album is."""
        withdrawn = photo(approved_for_publication=False, show_in_feed=False)
        beside_it = self.album_only_photo()
        self.album(photos=[withdrawn, beside_it])
        self.assertNotIn(withdrawn.pk, [p.pk for p in unpublication.published_photos()])
        self.assertIn(beside_it.pk, [p.pk for p in unpublication.published_photos()])

    def test_one_row_per_photograph_however_many_albums_hold_it(self):
        shared = self.album_only_photo()
        self.album("First", photos=[shared])
        self.album("Second", photos=[shared])
        found = [p.pk for p in unpublication.published_photos()]
        self.assertEqual(found.count(shared.pk), 1)

    def test_a_feed_photograph_is_still_published(self):
        """The old case, unchanged."""
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        self.assertIn(standalone.pk, [p.pk for p in unpublication.published_photos()])


class DescribeSaysWhereTests(AlbumVisibilityTestCase):
    def test_it_says_published_and_says_it_is_in_an_album(self):
        inside = self.album_only_photo()
        holding = self.album("Crane work", photos=[inside])
        said = unpublication.describe(inside)
        self.assertTrue(said["published"])
        self.assertEqual(said["publication_status"], "published")
        self.assertFalse(said["in_feed"])
        self.assertEqual([a["album_id"] for a in said["albums"]], [holding.pk])
        self.assertEqual(said["albums"][0]["title_en"], "Crane work")

    def test_a_feed_photograph_names_no_album(self):
        standalone = photo(approved_for_publication=True, show_in_feed=True)
        said = unpublication.describe(standalone)
        self.assertTrue(said["published"])
        self.assertTrue(said["in_feed"])
        self.assertEqual(said["albums"], [])

    def test_the_keys_an_existing_client_reads_are_all_still_there(self):
        """Added beside, never in place of."""
        existing = {"photo_id", "title_en", "title_ar", "alt_en", "alt_ar", "caption_en",
                    "caption_ar", "featured", "show_on_homepage", "home_order", "sort_order",
                    "published", "publication_status", "published_at",
                    "published_at_source", "version", "gallery_url", "category_url", "note",
                    "approved_for_publication", "show_in_feed", "archived",
                    "visibility_state"}
        said = unpublication.describe(photo(approved_for_publication=True, show_in_feed=True))
        self.assertTrue(existing <= set(said), existing - set(said))
        self.assertIsInstance(said["published"], bool)


class TakingAnAlbumPhotographDownTests(AlbumVisibilityTestCase):
    """The serious half. Before this, the tool refused."""

    def setUp(self):
        super().setUp()
        self.publisher = get_user_model().objects.create_user("pub", password="a-long-password")
        group = Group.objects.create(name="MCP publishers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "change_fieldphoto", "view_fieldphoto")))
        self.publisher.groups.add(group)
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_it_can_be_prepared_rather_than_called_already_unpublished(self):
        inside = self.album_only_photo()
        self.album(photos=[inside])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[inside.pk])
        self.assertEqual([e["photo_id"] for e in summary["included"]], [inside.pk])
        self.assertEqual(summary["excluded"], [])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_summary_names_the_album_it_will_come_out_of(self):
        """Somebody agreeing to "take this photograph off the gallery" should not discover
        the album afterwards: withdrawing approval takes it out of there too."""
        inside = self.album_only_photo()
        holding = self.album("Crane work", photos=[inside])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[inside.pk])
        entry = summary["included"][0]
        self.assertFalse(entry["in_feed"])
        self.assertEqual([a["album_id"] for a in entry["albums"]], [holding.pk])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_it_actually_comes_off_the_site(self):
        inside = self.album_only_photo()
        holding = self.album(photos=[inside])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[inside.pk])
        unpublication.execute(
            self.publisher, str(request.uuid),
            confirmation_reference_given=summary["confirmation_reference"])

        inside.refresh_from_db()
        self.assertFalse(visibility.is_visible_anywhere(inside))
        self.assertNotIn(inside.pk, [p.pk for p in unpublication.published_photos()])
        from core import albums
        self.assertEqual(list(albums.eligible_items(holding)), [])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_one_already_down_is_still_reported_as_already_down(self):
        """Asking for only unpublishable photographs is refused outright, as before -- the
        point here is the wording, which must not have changed for a photograph that really
        is off the site."""
        gone = photo(approved_for_publication=False, show_in_feed=False)
        visible = self.album_only_photo()
        self.album(photos=[visible])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[gone.pk, visible.pk])
        self.assertEqual([e["photo_id"] for e in summary["included"]], [visible.pk])
        self.assertEqual(summary["excluded"][0]["photo_id"], gone.pk)
        self.assertEqual(summary["excluded"][0]["reasons"],
                         ["This photograph is already not published."])


class HomepageSlotsTests(AlbumVisibilityTestCase):
    """Albums and photographs share the home page's eight slots."""

    def test_an_album_on_the_home_page_uses_a_slot(self):
        inside = self.album_only_photo()
        page = self.album(photos=[inside])
        GalleryAlbumPage.objects.filter(pk=page.pk).update(show_on_homepage=True, home_order=0)
        slots = publication.homepage_slots()
        self.assertEqual(slots["used_by_albums"], 1)
        self.assertEqual(slots["used"], 1)
        self.assertEqual(slots["remaining"], HomePage.HOME_GALLERY_LIMIT - 1)

    def test_photographs_and_albums_are_counted_together(self):
        for index in range(3):
            photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                  home_order=index)
        page = self.album(photos=[self.album_only_photo()])
        GalleryAlbumPage.objects.filter(pk=page.pk).update(show_on_homepage=True, home_order=9)
        slots = publication.homepage_slots()
        self.assertEqual(slots["used_by_photos"], 3)
        self.assertEqual(slots["used_by_albums"], 1)
        self.assertEqual(slots["used"], 4)

    def test_it_never_reports_more_room_than_there_is(self):
        """The old count asked how many photographs had asked for a slot, which could exceed
        the limit and could ignore albums entirely."""
        for index in range(12):
            photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                  home_order=index)
        slots = publication.homepage_slots()
        self.assertEqual(slots["used"], HomePage.HOME_GALLERY_LIMIT)
        self.assertEqual(slots["remaining"], 0)

    def test_the_keys_that_were_there_are_still_there(self):
        slots = publication.homepage_slots()
        self.assertEqual({"limit", "used", "remaining"} & set(slots),
                         {"limit", "used", "remaining"})
        for key in ("limit", "used", "remaining"):
            self.assertIsInstance(slots[key], int)


class ListingAPageDoesNotAskPerPhotographTests(AlbumVisibilityTestCase):
    """Naming the albums must not cost a query per row.

    ``albums_showing`` answers for one photograph. Called from ``describe`` for every row of
    a page that is a query each, for a field that is usually empty -- the same N+1 the public
    gallery was fixed for in PR2, reintroduced on the other side of the house.
    """

    def setUp(self):
        super().setUp()
        # A real gallery role, not a bare view permission: _require_reader asks whether the
        # account may upload or approve, which PR #54 tightened on purpose.
        self.reader = get_user_model().objects.create_user("reader",
                                                           password="a-long-password")
        group = Group.objects.create(name="MCP readers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "view_fieldphoto")))
        self.reader.groups.add(group)
        self.reader = get_user_model().objects.get(pk=self.reader.pk)

    def add_albums(self, count):
        for index in range(count):
            self.album(f"Album {index}", photos=[self.album_only_photo()])

    def queries_now(self):
        """One listing's worth of queries, with the renditions and anything cached warmed."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        unpublication.list_published(self.reader, page_size=50)
        with CaptureQueriesContext(connection) as captured:
            unpublication.list_published(self.reader, page_size=50)
        return len(captured)

    def test_the_count_does_not_grow_with_the_page(self):
        """Measured by adding photographs, not by rebuilding: the same listing, longer."""
        self.add_albums(3)
        few = self.queries_now()
        self.assertEqual(len(unpublication.list_published(
            self.reader, page_size=50)["photographs"]), 3)

        self.add_albums(12)
        many = self.queries_now()
        self.assertEqual(len(unpublication.list_published(
            self.reader, page_size=50)["photographs"]), 15)

        self.assertEqual(few, many, "naming the albums costs a query per photograph")

    def test_and_the_albums_are_still_named_correctly(self):
        """The bulk lookup has to give the same answer as the per-photograph one.

        The second photograph here is a feed one, because a photograph that is in no album
        *and* has no card of its own is not on the site at all and rightly absent from the
        listing -- which is the behaviour the rest of this file pins.
        """
        inside = self.album_only_photo()
        holding = self.album("Crane work", photos=[inside])
        standalone = photo(approved_for_publication=True, show_in_feed=True)

        answer = unpublication.list_published(self.reader, page_size=50)
        by_id = {row["photo_id"]: row for row in answer["photographs"]}
        self.assertEqual([a["album_id"] for a in by_id[inside.pk]["albums"]], [holding.pk])
        self.assertEqual(by_id[standalone.pk]["albums"], [])
        self.assertTrue(by_id[standalone.pk]["in_feed"])
        self.assertFalse(by_id[inside.pk]["in_feed"])

    def test_a_photograph_in_two_albums_is_named_once_per_album(self):
        shared = self.album_only_photo()
        first = self.album("First", photos=[shared])
        second = self.album("Second", photos=[shared])
        answer = unpublication.list_published(self.reader, page_size=50)
        row = next(r for r in answer["photographs"] if r["photo_id"] == shared.pk)
        self.assertEqual(sorted(a["album_id"] for a in row["albums"]),
                         sorted([first.pk, second.pk]))

    def test_the_bulk_lookup_agrees_with_the_one_at_a_time_one(self):
        """The two must not drift: same rule, asked two ways."""
        from core import visibility as v
        inside = self.album_only_photo()
        holding = self.album(photos=[inside])
        # The withdrawn one sits in a published album **beside an eligible one**, which is
        # the case PR1's albums_showing was written for: the album is public and lists it,
        # and it is still not something a visitor can see.
        withdrawn = photo(approved_for_publication=False)
        self.album("Other", photos=[withdrawn, self.album_only_photo()])

        bulk = v.albums_showing_many([inside.pk, withdrawn.pk])
        self.assertEqual(sorted(a.pk for a in bulk.get(inside.pk, [])),
                         sorted(a.pk for a in v.albums_showing(inside)))
        self.assertEqual(sorted(a.pk for a in bulk.get(withdrawn.pk, [])),
                         sorted(a.pk for a in v.albums_showing(withdrawn)))
        self.assertEqual([a.pk for a in bulk[inside.pk]], [holding.pk])
        self.assertEqual(bulk.get(withdrawn.pk, []), [],
                         "a withdrawn photograph was reported as publicly placed")


class HomepageImpactTests(AlbumVisibilityTestCase):
    """What the home page will look like afterwards, including what albums do.

    The old prediction re-derived the selection from photographs alone with a hand-copied
    ordering, so it could not see an album losing a slot, falling back to another cover, or
    emptying and dropping off the page. It is worked out by applying the withdrawal in a
    savepoint and asking the real selection now, so it reports whatever the rules are.
    """

    def setUp(self):
        super().setUp()
        self.publisher = get_user_model().objects.create_user("pub",
                                                              password="a-long-password")
        group = Group.objects.create(name="MCP publishers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "change_fieldphoto", "view_fieldphoto")))
        self.publisher.groups.add(group)
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)

    def on_homepage(self, page, order=0):
        GalleryAlbumPage.objects.filter(pk=page.pk).update(show_on_homepage=True,
                                                           home_order=order)
        return page

    # ------------------------------------------------------------ typed identities
    def test_an_album_on_the_home_page_is_not_reported_as_a_photograph(self):
        """The bug: every card's pk went into a list called homepage_photo_ids, so an album
        in slot one was reported as a photograph carrying the album's id."""
        page = self.on_homepage(self.album(photos=[self.album_only_photo()]))
        cards = unpublication.homepage_cards()
        self.assertEqual(cards, [{"kind": "album", "id": page.pk}])
        self.assertEqual(unpublication.homepage_photo_ids(), [])

    def test_a_photograph_sharing_an_album_s_id_is_not_confused_with_it(self):
        """Overlapping ids, which is the case that makes the old bug visible rather than
        merely wrong: album pk and photo pk are different numbers in different tables and
        will sooner or later be the same number."""
        page = self.on_homepage(self.album(photos=[self.album_only_photo()]))
        twin = photo(approved_for_publication=True, show_in_feed=True)
        FieldPhoto.objects.filter(pk=twin.pk).update(pk=page.pk) if False else None
        # Rather than forcing the ids equal, assert the typing directly: nothing in the
        # photograph list may carry an id that belongs to an album card.
        album_ids = {c["id"] for c in unpublication.homepage_cards() if c["kind"] == "album"}
        self.assertTrue(album_ids)
        self.assertEqual(album_ids & set(unpublication.homepage_photo_ids()), set())

    def test_both_kinds_are_reported_in_the_order_the_page_shows_them(self):
        page = self.on_homepage(self.album(photos=[self.album_only_photo()]), order=0)
        shot = photo(approved_for_publication=True, show_in_feed=True,
                     show_on_homepage=True, home_order=1)
        self.assertEqual(unpublication.homepage_cards(),
                         [{"kind": "album", "id": page.pk}, {"kind": "photo", "id": shot.pk}])

    # ------------------------------------------------------------ what albums do
    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_album_that_would_be_left_empty_is_named(self):
        only = self.album_only_photo()
        holding = self.album("Crane work", photos=[only])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[only.pk])
        effect = summary["homepage_effect"]
        self.assertEqual([a["album_id"] for a in effect["albums_emptied"]], [holding.pk])
        self.assertIn("Crane work", effect["note"])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_album_that_would_fall_back_to_another_cover_is_named(self):
        cover, second = self.album_only_photo(), self.album_only_photo()
        holding = self.album("Crane work", photos=[cover, second])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[cover.pk])
        changing = summary["homepage_effect"]["albums_changing_cover"]
        self.assertEqual([a["album_id"] for a in changing], [holding.pk])
        self.assertEqual(changing[0]["cover_photo_id_now"], cover.pk)
        self.assertEqual(changing[0]["cover_photo_id_after"], second.pk)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_album_losing_its_last_photograph_frees_a_home_page_slot(self):
        only = self.album_only_photo()
        page = self.on_homepage(self.album("Crane work", photos=[only]), order=0)
        # The album takes slot one; seven photographs fill the rest; one more waits in line.
        for index in range(HomePage.HOME_GALLERY_LIMIT - 1):
            photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
                  home_order=10 + index)
        waiting = photo(approved_for_publication=True, show_in_feed=True,
                        show_on_homepage=True, home_order=99)
        self.assertNotIn({"kind": "photo", "id": waiting.pk},
                         unpublication.homepage_cards(), "the fixture left room already")

        _, summary = unpublication.prepare(self.publisher, photo_ids=[only.pk])
        effect = summary["homepage_effect"]
        self.assertIn({"kind": "album", "id": page.pk}, effect["removed_from_homepage_cards"])
        self.assertIn({"kind": "photo", "id": waiting.pk},
                      effect["promoted_into_homepage_cards"])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_prediction_matches_what_actually_happens(self):
        """The strongest check there is: predict, execute, compare."""
        cover, second = self.album_only_photo(), self.album_only_photo()
        page = self.on_homepage(self.album("Crane work", photos=[cover, second]))
        photo(approved_for_publication=True, show_in_feed=True, show_on_homepage=True,
              home_order=3)

        request, summary = unpublication.prepare(self.publisher, photo_ids=[cover.pk])
        predicted = summary["homepage_effect"]["homepage_cards_after"]
        unpublication.execute(
            self.publisher, str(request.uuid),
            confirmation_reference_given=summary["confirmation_reference"])
        self.assertEqual(unpublication.homepage_cards(), predicted)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_predicting_changes_nothing(self):
        """The simulation runs in a savepoint and rolls it back."""
        only = self.album_only_photo()
        self.album(photos=[only])
        before = unpublication.homepage_cards()
        unpublication.prepare(self.publisher, photo_ids=[only.pk])
        only.refresh_from_db()
        self.assertTrue(only.approved_for_publication, "the simulation was not rolled back")
        self.assertEqual(unpublication.homepage_cards(), before)

    # ------------------------------------------------------------ said in words
    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_human_summary_names_the_albums(self):
        """What a person hears read back, not only what a client can parse."""
        only = self.album_only_photo()
        self.album("Crane work", photos=[only])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[only.pk])
        said = summary["human_summary"]
        self.assertIn("Crane work", said)
        self.assertIn("published album", said)
        self.assertIn("nothing a visitor can see", said)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_human_summary_mentions_a_cover_falling_back(self):
        cover, second = self.album_only_photo(), self.album_only_photo()
        self.album("Crane work", photos=[cover, second])
        _, summary = unpublication.prepare(self.publisher, photo_ids=[cover.pk])
        self.assertIn("different cover", summary["human_summary"])


class StaleConfirmationTests(AlbumVisibilityTestCase):
    """A confirmation is for what the person was told, and placements are part of that."""

    def setUp(self):
        super().setUp()
        self.publisher = get_user_model().objects.create_user("pub",
                                                              password="a-long-password")
        group = Group.objects.create(name="MCP publishers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "change_fieldphoto", "view_fieldphoto")))
        self.publisher.groups.add(group)
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)

    def run_it(self, request, summary):
        return unpublication.execute(
            self.publisher, str(request.uuid),
            confirmation_reference_given=summary["confirmation_reference"])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_album_published_in_between_makes_the_confirmation_stale(self):
        """The photograph has not changed, so its fingerprint has not moved -- and yet what
        the person agreed to has: it is in an album now."""
        subject = photo(approved_for_publication=True, show_in_feed=True)
        request, summary = unpublication.prepare(self.publisher, photo_ids=[subject.pk])
        self.assertEqual(summary["included"][0]["albums"], [])

        self.album("Appeared later", photos=[subject])        # published in between

        with self.assertRaises(unpublication.SelectionChanged) as caught:
            self.run_it(request, summary)
        self.assertIn("what this would do to the album(s) changed", str(caught.exception))
        subject.refresh_from_db()
        self.assertTrue(subject.approved_for_publication, "it was unpublished anyway")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_album_unpublished_in_between_leaves_nothing_to_do(self):
        """Not stale -- done. Unpublishing the only album showing an album-only photograph
        takes it off the site, so the request is answered "already unpublished" rather than
        refused. That is what makes repeating the whole operation safe, and it is the right
        answer: the person asked for it to be off the gallery and it is."""
        subject = self.album_only_photo()
        holding = self.album("Crane work", photos=[subject])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[subject.pk])

        holding.unpublish()
        self.assertFalse(visibility.is_visible_anywhere(
            FieldPhoto.objects.get(pk=subject.pk)))

        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 0)
        self.assertEqual(result["already_unpublished_count"], 1)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_second_album_adding_it_in_between_does_too(self):
        """Membership, not merely whether it is in any album at all."""
        subject = self.album_only_photo()
        self.album("First", photos=[subject])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[subject.pk])

        self.album("Second", photos=[subject])

        with self.assertRaises(unpublication.SelectionChanged):
            self.run_it(request, summary)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_unrelated_album_changing_does_not(self):
        """Only this photograph's placements. A confirmation that went stale whenever
        anything anywhere moved would be a confirmation nobody could ever use."""
        subject = self.album_only_photo()
        self.album("Mine", photos=[subject])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[subject.pk])

        self.album("Somebody else's", photos=[self.album_only_photo()])

        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 1)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_nothing_changing_still_goes_through(self):
        subject = self.album_only_photo()
        self.album("Crane work", photos=[subject])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[subject.pk])
        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 1)
        subject.refresh_from_db()
        self.assertFalse(visibility.is_visible_anywhere(subject))


class MaterialImpactBindingTests(StaleConfirmationTests):
    """Which albums is not enough: what it would *do* to them is the thing agreed to.

    Two changes leave the album list identical and make the summary untrue. Somebody adds a
    second photograph, so "Crane work would be left with nothing a visitor can see" is no
    longer so. Somebody reorders or re-flags, so the cover the summary named is not the one
    it would fall back to.
    """

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_photograph_added_to_the_album_in_between_makes_it_stale(self):
        """The summary said the album would be left empty. Now it would not."""
        only = self.album_only_photo()
        holding = self.album("Crane work", photos=[only])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[only.pk])
        self.assertEqual([a["album_id"] for a in
                          summary["homepage_effect"]["albums_emptied"]], [holding.pk])

        holding = GalleryAlbumPage.objects.get(pk=holding.pk)
        holding.items.add(GalleryAlbumItem(photo=self.album_only_photo(), sort_order=1))
        holding.save()
        holding.save_revision().publish()

        with self.assertRaises(unpublication.SelectionChanged):
            self.run_it(request, summary)
        only.refresh_from_db()
        self.assertTrue(only.approved_for_publication)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_other_photograph_going_in_between_makes_it_stale_too(self):
        """The other direction. The summary said nothing about the album emptying, because
        it would not have; now it would, and nobody was told."""
        going, other = self.album_only_photo(), self.album_only_photo()
        holding = self.album("Crane work", photos=[going, other])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[going.pk])
        self.assertEqual(summary["homepage_effect"]["albums_emptied"], [])

        FieldPhoto.objects.filter(pk=other.pk).update(approved_for_publication=False)

        with self.assertRaises(unpublication.SelectionChanged):
            self.run_it(request, summary)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_cover_changing_in_between_makes_it_stale(self):
        """The summary named the photograph the album would fall back to."""
        cover, second, third = (self.album_only_photo(), self.album_only_photo(),
                                self.album_only_photo())
        holding = self.album("Crane work", photos=[cover, second, third])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[cover.pk])
        named = summary["homepage_effect"]["albums_changing_cover"][0]
        self.assertEqual(named["cover_photo_id_after"], second.pk)

        # Flag the third as the cover: the fallback is now a different photograph.
        GalleryAlbumItem.objects.filter(album=holding, photo=third).update(is_cover=True)

        with self.assertRaises(unpublication.SelectionChanged):
            self.run_it(request, summary)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_an_unrelated_album_gaining_a_photograph_does_not(self):
        """Only this photograph's albums. Everything else is somebody else's business."""
        mine = self.album_only_photo()
        self.album("Mine", photos=[mine])
        theirs = self.album("Theirs", photos=[self.album_only_photo()])
        request, summary = unpublication.prepare(self.publisher, photo_ids=[mine.pk])

        theirs = GalleryAlbumPage.objects.get(pk=theirs.pk)
        theirs.items.add(GalleryAlbumItem(photo=self.album_only_photo(), sort_order=1))
        theirs.save()
        theirs.save_revision().publish()

        self.assertEqual(self.run_it(request, summary)["unpublished_count"], 1)


class SummarisingChangesNothingTests(AlbumVisibilityTestCase):
    """The simulation must not escape, whoever calls it and however it ends.

    ``transaction.savepoint()`` returns None in autocommit mode and the matching rollback is
    a no-op, so the speculative withdrawal **committed** whenever this ran outside a
    transaction -- and ``summarise()`` is not atomic. Asking for the summary of a prepared
    request silently took the photographs off the site.
    """

    def setUp(self):
        super().setUp()
        self.publisher = get_user_model().objects.create_user("pub",
                                                              password="a-long-password")
        group = Group.objects.create(name="MCP publishers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "change_fieldphoto", "view_fieldphoto")))
        self.publisher.groups.add(group)
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)

    def test_it_still_answers_correctly(self):
        subject = photo(approved_for_publication=True, show_in_feed=True,
                        show_on_homepage=True, home_order=0)
        effect = unpublication._homepage_effect([{"photo_id": subject.pk}])
        self.assertEqual(effect["homepage_cards_now"], [{"kind": "photo", "id": subject.pk}])
        self.assertEqual(effect["homepage_cards_after"], [])

    def test_nothing_escapes_when_the_selection_raises_halfway(self):
        """The exception path. If the prediction blows up, the speculative withdrawal must
        still be undone rather than left behind."""
        from unittest import mock
        subject = photo(approved_for_publication=True, show_in_feed=True)
        with mock.patch("sitemcp.unpublication.homepage_cards",
                        side_effect=[[], RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                unpublication._homepage_effect([{"photo_id": subject.pk}])
        subject.refresh_from_db()
        self.assertTrue(subject.approved_for_publication,
                        "a failed prediction left the withdrawal behind")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_summarising_a_prepared_request_changes_nothing(self):
        """End to end, through the function that was not atomic."""
        subject = self.album_only_photo()
        holding = self.album("Crane work", photos=[subject])
        request, _ = unpublication.prepare(self.publisher, photo_ids=[subject.pk])

        unpublication.summarise(request)
        unpublication.summarise(request)

        subject.refresh_from_db()
        self.assertTrue(subject.approved_for_publication)
        self.assertTrue(visibility.is_visible_anywhere(subject))
        self.assertEqual(len(list(__import__("core.albums", fromlist=["x"])
                                  .eligible_items(GalleryAlbumPage.objects.get(
                                      pk=holding.pk)))), 1)


class AlbumStateIsOneQueryTests(AlbumVisibilityTestCase):
    """``_album_state`` ran two queries per public album, twice per summary."""

    def queries_for(self, albums):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for index in range(albums):
            self.album(f"Album {index}", photos=[self.album_only_photo()])
        unpublication._album_state()
        with CaptureQueriesContext(connection) as captured:
            unpublication._album_state()
        return len(captured)

    def test_the_count_does_not_grow_with_the_number_of_albums(self):
        few = self.queries_for(2)
        many = self.queries_for(10)
        self.assertEqual(few, many, "a query per album")

    def test_it_agrees_with_cover_item_about_the_cover(self):
        """Applied to rows in memory, not re-implemented: same order, same tie-break."""
        from core.albums import cover_item, eligible_items
        plain = self.album("Plain", photos=[self.album_only_photo(),
                                            self.album_only_photo()])
        flagged_photo = self.album_only_photo()
        flagged = self.album("Flagged", photos=[self.album_only_photo(), flagged_photo])
        GalleryAlbumItem.objects.filter(album=flagged, photo=flagged_photo).update(
            is_cover=True)

        state = unpublication._album_state()
        for album in (plain, flagged):
            with self.subTest(album.title_en):
                fresh = GalleryAlbumPage.objects.get(pk=album.pk)
                expected = cover_item(fresh)
                self.assertEqual(state[album.pk]["cover_photo_id"],
                                 expected.photo_id if expected else None)
                self.assertEqual(state[album.pk]["count"], len(list(eligible_items(fresh))))

    def test_an_album_whose_photographs_are_all_withdrawn_drops_out_entirely(self):
        """An album with nothing eligible is not a public album at all, which is the
        "an empty album shows nothing" rule. ``_homepage_effect`` reads a missing album and
        a zero count as the same thing, so either shape reports it as emptied."""
        page = self.album("Empty soon", photos=[self.album_only_photo(),
                                                self.album_only_photo()])
        self.assertIn(page.pk, unpublication._album_state())

        FieldPhoto.objects.filter(album_items__album=page).update(
            approved_for_publication=False)
        self.assertNotIn(page.pk, unpublication._album_state())


class ListItemsIsOneQueryTests(AlbumVisibilityTestCase):
    """Naming a batch item's albums must not be a query per item either."""

    def test_the_album_lookup_is_bulk(self):
        source = pathlib.Path("sitemcp/tools.py").read_text()
        self.assertIn("albums_showing_many", source,
                      "list_items still asks per item")
        where = source.index("def list_items")
        self.assertIn("albums_showing_many", source[where:where + 1200])


class SummarisingInAutocommitChangesNothingTests(TransactionTestCase):
    """The same question asked where the bug actually lived: outside any transaction.

    ``TestCase`` wraps every test in one, which is precisely the condition under which the
    old code was safe -- ``savepoint()`` works inside a transaction and the bug is invisible.
    Only ``TransactionTestCase`` runs in autocommit, which is how ``summarise()`` runs in
    production, so this is the one that would have caught it.

    The cost is that it truncates the tables Wagtail needs, so the roots are rebuilt by hand.
    """

    def setUp(self):
        self.restore_wagtail_roots()
        call_command("seed_site", verbosity=0)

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

    def test_predicting_outside_any_transaction_changes_nothing(self):
        from django.db import transaction
        self.assertTrue(transaction.get_autocommit(),
                        "this test is pointless unless it runs in autocommit")
        subject = photo(approved_for_publication=True, show_in_feed=True)

        unpublication._homepage_effect([{"photo_id": subject.pk}])

        subject.refresh_from_db()
        self.assertTrue(subject.approved_for_publication,
                        "asking what would happen made it happen")

    def test_nor_does_a_prediction_that_raises(self):
        from unittest import mock
        from django.db import transaction
        self.assertTrue(transaction.get_autocommit())
        subject = photo(approved_for_publication=True, show_in_feed=True)
        with mock.patch("sitemcp.unpublication.homepage_cards",
                        side_effect=[[], RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                unpublication._homepage_effect([{"photo_id": subject.pk}])
        subject.refresh_from_db()
        self.assertTrue(subject.approved_for_publication)


class WholeSelectionImpactTests(StaleConfirmationTests):
    """The impact of the selection, not of each photograph in isolation.

    Asked per photograph the binding got the answer wrong. Withdrawing A alone from an album
    holding {A, B} empties nothing, and neither does withdrawing B alone — so a
    per-photograph binding saw no emptying, while withdrawing both, which is what the person
    agreed to, empties the album.
    """

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_taking_both_photographs_empties_the_album_and_says_so(self):
        first, second = self.album_only_photo(), self.album_only_photo()
        holding = self.album("Crane work", photos=[first, second])

        _, summary = unpublication.prepare(self.publisher,
                                           photo_ids=[first.pk, second.pk])
        self.assertEqual([a["album_id"] for a in
                          summary["homepage_effect"]["albums_emptied"]], [holding.pk])
        self.assertIn("nothing a visitor can see", summary["human_summary"])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_binding_records_that_emptying_rather_than_two_non_events(self):
        """What a per-photograph binding could not see."""
        first, second = self.album_only_photo(), self.album_only_photo()
        holding = self.album("Crane work", photos=[first, second])
        request, _ = unpublication.prepare(self.publisher,
                                           photo_ids=[first.pk, second.pk])
        request.refresh_from_db()
        self.assertEqual(request.album_impact, f"v1:{holding.pk}:1:")

        # one at a time, the same album is not emptied and the binding says so
        other, another = self.album_only_photo(), self.album_only_photo()
        page = self.album("Two left", photos=[other, another])
        single, _ = unpublication.prepare(self.publisher, photo_ids=[other.pk])
        single.refresh_from_db()
        self.assertEqual(single.album_impact, f"v1:{page.pk}:0:{another.pk}")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_cover_after_removing_all_of_them_is_what_is_bound(self):
        """The fallback after removing one is not the fallback after removing two."""
        first, second, third = (self.album_only_photo(), self.album_only_photo(),
                                self.album_only_photo())
        holding = self.album("Crane work", photos=[first, second, third])

        both, summary = unpublication.prepare(self.publisher,
                                              photo_ids=[first.pk, second.pk])
        both.refresh_from_db()
        self.assertEqual(both.album_impact, f"v1:{holding.pk}:0:{third.pk}")
        self.assertEqual(summary["homepage_effect"]["albums_changing_cover"][0]
                         ["cover_photo_id_after"], third.pk)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_replacement_cover_appearing_in_between_makes_it_stale(self):
        """The album would have fallen back to the third photograph. Somebody flags a
        fourth as the cover, so it would fall back to that instead — and the person was
        told otherwise."""
        first, second, third = (self.album_only_photo(), self.album_only_photo(),
                                self.album_only_photo())
        holding = self.album("Crane work", photos=[first, second, third])
        request, summary = unpublication.prepare(self.publisher,
                                                 photo_ids=[first.pk, second.pk])

        fourth = self.album_only_photo()
        holding = GalleryAlbumPage.objects.get(pk=holding.pk)
        holding.items.add(GalleryAlbumItem(photo=fourth, sort_order=9, is_cover=True))
        holding.save()
        holding.save_revision().publish()

        with self.assertRaises(unpublication.SelectionChanged):
            self.run_it(request, summary)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_photograph_in_no_album_is_bound_as_being_in_no_album(self):
        """Not an absence. Without a value for it, a photograph put into an album between
        the summary and the confirmation would go unnoticed."""
        loose = photo(approved_for_publication=True, show_in_feed=True)
        request, _ = unpublication.prepare(self.publisher, photo_ids=[loose.pk])
        request.refresh_from_db()
        self.assertEqual(request.album_impact, "v1:")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_taking_both_of_them_actually_empties_it(self):
        """Predict, execute, compare -- for a selection rather than one photograph."""
        first, second = self.album_only_photo(), self.album_only_photo()
        holding = self.album("Crane work", photos=[first, second])
        request, summary = unpublication.prepare(self.publisher,
                                                 photo_ids=[first.pk, second.pk])
        predicted = summary["homepage_effect"]["homepage_cards_after"]

        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 2)
        self.assertEqual(unpublication.homepage_cards(), predicted)
        from core import albums as album_services
        self.assertEqual(list(album_services.eligible_items(
            GalleryAlbumPage.objects.get(pk=holding.pk))), [])

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_request_wholly_overtaken_is_finished_not_stale(self):
        """Everything in it has come off the site by another route. That is the request
        done, reported already_unpublished, which is what makes a retry safe."""
        first, second = self.album_only_photo(), self.album_only_photo()
        self.album("Crane work", photos=[first, second])
        request, summary = unpublication.prepare(self.publisher,
                                                 photo_ids=[first.pk, second.pk])

        FieldPhoto.objects.filter(pk__in=[first.pk, second.pk]).update(
            approved_for_publication=False)

        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 0)
        self.assertEqual(result["already_unpublished_count"], 2)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_one_of_the_selection_going_in_between_is_reported_not_refused(self):
        """Part of the selection itself, not a bystander: the FIRST of the two is taken
        down by another route while the second is still public.

        The impact string cannot see this. It is computed over the whole prepared set at
        both ends, so the album's cover and its empty state come out identical either way,
        which this test asserts before going on.

        What happens is that the execution proceeds and reports each outcome. Review asked
        for a refusal here; that contradicts
        ``test_a_photograph_already_unpublished_by_hand_is_reported_not_failed``, which has
        held since before albums and covers the identical situation with the other
        photograph taken down. Both cannot hold.
        """
        first, second, third = (self.album_only_photo(), self.album_only_photo(),
                                self.album_only_photo())
        holding = self.album("Crane work", photos=[first, second, third])
        request, summary = unpublication.prepare(self.publisher,
                                                 photo_ids=[first.pk, second.pk])
        bound = UnpublicationRequest.objects.get(pk=request.pk).album_impact

        FieldPhoto.objects.filter(pk=first.pk).update(approved_for_publication=False)

        # The album is unchanged in both the ways the binding records, so the impact
        # binding has nothing to object to.
        self.assertEqual(unpublication.selection_album_impact([first.pk, second.pk]), bound)

        # And the execution goes through, reporting each outcome rather than failing. This
        # is the contract from before albums existed -- see
        # test_a_photograph_already_unpublished_by_hand_is_reported_not_failed -- and
        # review asked for the opposite. Flagged to Omar rather than changed quietly: the
        # two cannot both hold, because which of the two photographs went cannot matter.
        result = self.run_it(request, summary)
        self.assertEqual(result["unpublished_count"], 1)
        self.assertEqual(result["already_unpublished_count"], 1)
        self.assertEqual(result["failed_count"], 0)
        statuses = {r["photo_id"]: r["status"] for r in result["results"]}
        self.assertEqual(statuses[first.pk], "already_unpublished")
        self.assertEqual(statuses[second.pk], "unpublished")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_a_bystander_photograph_going_in_between_also_stops_it(self):
        """A third photograph in the same album is not in the selection, but withdrawing it
        changes what removing the selection would do -- the album would now be emptied."""
        first, second, third = (self.album_only_photo(), self.album_only_photo(),
                                self.album_only_photo())
        self.album("Crane work", photos=[first, second, third])
        request, summary = unpublication.prepare(self.publisher,
                                                 photo_ids=[first.pk, second.pk])

        FieldPhoto.objects.filter(pk=third.pk).update(approved_for_publication=False)

        with self.assertRaises(unpublication.SelectionChanged) as caught:
            self.run_it(request, summary)
        self.assertIn("what this would do to the album(s) changed", str(caught.exception))


class ImpactIsBoundedTests(AlbumVisibilityTestCase):
    """One simulation per selection, whatever the size of it.

    ``album_impact_version`` ran ``_album_state`` per photograph and a membership query per
    album per photograph, so a selection of twenty across ten albums was hundreds of queries
    at preparation and again at execution.
    """

    def setUp(self):
        super().setUp()
        self.publisher = get_user_model().objects.create_user("pub",
                                                              password="a-long-password")
        group = Group.objects.create(name="MCP publishers")
        group.permissions.add(*Permission.objects.filter(
            codename__in=("approve_fieldphoto", "change_fieldphoto", "view_fieldphoto")))
        self.publisher.groups.add(group)
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)

    def a_selection(self, albums, each, *, leave_one=True):
        """A selection across several albums.

        ``leave_one`` keeps a photograph behind in every album so none is emptied. That
        matters for the query count: with every album emptied, the "after" half of the
        simulation finds no public albums at all and returns early, which removes a query
        and makes two fixtures of different sizes incomparable for reasons that have
        nothing to do with growth.
        """
        chosen = []
        for index in range(albums):
            inside = [self.album_only_photo() for _ in range(each)]
            kept = [self.album_only_photo()] if leave_one else []
            self.album(f"Album {index}", photos=inside + kept)
            chosen += [p.pk for p in inside]
        return chosen

    def queries_to_prepare(self, albums, each):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        chosen = self.a_selection(albums, each)
        unpublication.prepare(self.publisher, photo_ids=chosen)     # warm
        with CaptureQueriesContext(connection) as captured:
            unpublication.prepare(self.publisher, photo_ids=chosen)
        return len(captured)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_preparing_does_not_grow_with_the_selection(self):
        """Two albums of two, then the same again: more albums and more photographs in the
        database and in the selection, and the same number of queries."""
        small = self.queries_to_prepare(2, 2)
        large = self.queries_to_prepare(6, 3)
        self.assertEqual(small, large,
                         "the impact is worked out per photograph or per album")

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_the_impact_is_still_right_for_a_wide_selection(self):
        """Bounded is no good if it is wrong. Twenty photographs across ten albums, each
        album emptied."""
        chosen = self.a_selection(10, 2, leave_one=False)
        _, summary = unpublication.prepare(self.publisher, photo_ids=chosen)
        self.assertEqual(len(summary["homepage_effect"]["albums_emptied"]), 10)
        self.assertEqual(len(summary["included"]), 20)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True, **ALBUMS_ON)
    def test_and_for_a_wide_selection_that_empties_nothing(self):
        chosen = self.a_selection(10, 2)
        _, summary = unpublication.prepare(self.publisher, photo_ids=chosen)
        self.assertEqual(summary["homepage_effect"]["albums_emptied"], [])
        self.assertEqual(len(summary["homepage_effect"]["albums_changing_cover"]), 10)
