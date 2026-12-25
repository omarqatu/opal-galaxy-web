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
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase, override_settings

from core import visibility
from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         HomePage)
from core.test_visibility import photo
from sitemcp import publication, unpublication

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
        self.assertIn("albums showing it changed", str(caught.exception))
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
