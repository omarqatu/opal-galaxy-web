"""Regression tests for the final independent review of P3 (PR #65).

Each class names the finding it covers. They drive the real endpoints -- ``/mcp`` and the
browser review page -- as the journeys a person or a client would take.
"""
from __future__ import annotations

from django.db import connection
from django.db.models import Q
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import FieldPhoto, GalleryAlbumItem, GalleryAlbumPage
from sitemcp import albums
from sitemcp.models import PhotoBatch, PhotoBatchItem

from .albums_base import ALL_ON, AlbumsTestCase, approved, unapproved
from .test_albums_acceptance import Scenario
from .test_albums_mcp import BASE, GALLERY

PHOTO_PUBLISHING = f"{GALLERY} gallery:publish"


class Finding1AlbumUploadsAreNotPublishedStandalone(Scenario):
    """An upload made for an album must not reach the feed through the old publication paths.

    Standalone publication approves the photograph AND gives it its own gallery card
    (show_in_feed=True). An upload the person sent to an album was never meant to have one.
    """

    def album_batch(self, count=2):
        album_id = self.ok("opal_gallery_create_album",
                           {"title_en": "For the album", "request_key": "f1-album"},
                           access=self.ed)["album_id"]
        batch, token = self.start_upload(album_id)
        self.browser_upload(self.editor, batch.uuid, token,
                            [(f"{i}.jpg", (40 * i, 90, 160), i) for i in range(count)])
        self.describe(batch)
        return album_id, batch

    def assert_nothing_in_the_feed(self):
        self.assertFalse(FieldPhoto.objects.filter(show_in_feed=True,
                                                   title_en__startswith="Unit ").exists())
        self.assertFalse(FieldPhoto.objects.filter(approved_for_publication=True,
                                                   title_en__startswith="Unit ").exists())

    def test_mcp_publication_of_a_ready_album_upload_is_refused(self):
        _album_id, batch = self.album_batch()
        old = self.access_for(self.publisher, PHOTO_PUBLISHING)
        for arguments in ({"batch_id": str(batch.uuid), "all_eligible": True},
                          {"batch_id": str(batch.uuid),
                           "item_ids": [str(i.uuid) for i in batch.items.all()]}):
            with self.subTest(arguments=sorted(arguments)):
                self.refused("opal_gallery_prepare_publication", arguments, access=old)
        self.assert_nothing_in_the_feed()

    def test_listed_items_say_why_they_are_not_publishable(self):
        _album_id, batch = self.album_batch(count=1)
        listed = self.ok("opal_gallery_list_items", {"batch_id": str(batch.uuid)},
                         access=self.ed)
        blockers = " ".join(listed["items"][0]["publication_blockers"])
        self.assertIn("album", blockers)

    def test_browser_publication_of_a_ready_album_upload_is_refused(self):
        _album_id, batch = self.album_batch()
        self.client.force_login(self.publisher)
        page = self.client.get(reverse("sitemcp_review", args=[batch.uuid]))
        self.assertNotContains(page, 'value="approve"')
        self.assertNotContains(page, 'value="approve_all"')
        self.assertContains(page, "uploaded for an album")
        confirmed = [f"{i.uuid}:{i.fingerprint()}" for i in batch.items.all()]
        self.client.post(reverse("sitemcp_review", args=[batch.uuid]),
                         {"action": "approve_confirm", "confirmed": confirmed})
        self.assert_nothing_in_the_feed()
        self.assertFalse(batch.items.filter(status=PhotoBatchItem.APPROVED).exists())
        # And the model refuses whoever calls it.
        item = batch.items.first()
        with self.assertRaises(ValueError):
            item.publish(self.publisher)
        self.assert_nothing_in_the_feed()

    def test_the_album_route_still_works_end_to_end(self):
        album_id, batch = self.album_batch()
        placed = self.ok("opal_gallery_add_album_photos",
                         {"album_id": album_id, "album_version": self.version(album_id),
                          "batch_id": str(batch.uuid)}, access=self.ed)
        self.assertEqual(len(placed["photo_ids_in_order"]), 2)
        self.publish(album_id)
        for photo in FieldPhoto.objects.filter(pk__in=placed["photo_ids_in_order"]):
            self.assertTrue(photo.approved_for_publication)
            self.assertFalse(photo.show_in_feed)

    def test_the_destination_survives_the_album_being_deleted(self):
        album_id, batch = self.album_batch(count=1)
        GalleryAlbumPage.objects.get(pk=album_id).delete()
        batch = PhotoBatch.objects.get(pk=batch.pk)
        self.assertIsNone(batch.album_id)
        item = batch.items.first()
        with self.assertRaises(ValueError):
            item.publish(self.publisher)
        self.assert_nothing_in_the_feed()
        # Its uploads can still go into another album.
        other = self.ok("opal_gallery_create_album",
                        {"title_en": "Another", "request_key": "f1-other"},
                        access=self.ed)["album_id"]
        placed = self.ok("opal_gallery_add_album_photos",
                         {"album_id": other, "album_version": self.version(other),
                          "batch_id": str(batch.uuid)}, access=self.ed)
        self.assertEqual(len(placed["photo_ids_in_order"]), 1)

    def test_a_standalone_batch_still_publishes_with_its_own_card(self):
        old = self.access_for(self.editor, GALLERY)
        made = self.ok("opal_gallery_create_batch", {"title": "Standalone"}, access=old)
        batch = PhotoBatch.objects.get(uuid=made["batch_id"])
        batch.confirm_privacy(batch.owner)
        token = made["upload_url"].split("?t=")[1]
        self.browser_upload(self.editor, batch.uuid, token, [("s.jpg", (5, 5, 5), 0)])
        self.describe(batch)
        self.assertFalse(batch.items.first().publication_blockers())
        self.client.force_login(self.publisher)
        item = batch.items.first()
        self.client.post(reverse("sitemcp_review", args=[batch.uuid]),
                         {"action": "approve_confirm",
                          "confirmed": [f"{item.uuid}:{item.fingerprint()}"]})
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.APPROVED)
        self.assertTrue(item.published_photo.show_in_feed)
        self.assertTrue(item.published_photo.approved_for_publication)


class Finding2AlbumCreationIsRetrySafe(Scenario):
    """request_key is required and durable; reuse with different parameters is a conflict."""

    def create(self, key, **fields):
        return self.call("opal_gallery_create_album", {"request_key": key, **fields},
                         access=self.ed)

    def albums_titled(self, title):
        return GalleryAlbumPage.objects.filter(title_en=title).count()

    def test_a_key_is_required(self):
        from sitemcp import albums
        self.assertTrue(self.call("opal_gallery_create_album", {"title_en": "No key"},
                                  access=self.ed).get("isError"))
        with self.assertRaises(albums.AlbumError):
            albums.create_album(self.editor, title_en="No key")
        with self.assertRaises(albums.AlbumError):
            albums.create_album(self.editor, title_en="Bad key", request_key="مفتاح")
        self.assertEqual(self.albums_titled("No key"), 0)
        self.assertEqual(self.albums_titled("Bad key"), 0)

    def test_a_lost_response_is_retried_into_the_same_album(self):
        from sitemcp.models import AlbumCreationRequest
        first = self.create("lost-1", title_en="Lost answer", title_ar="جواب ضائع")
        for _ in range(3):
            again = self.create("lost-1", title_en="Lost answer", title_ar="جواب ضائع")
            self.assertFalse(again.get("isError"), again)
            self.assertEqual(again["structuredContent"]["album_id"],
                             first["structuredContent"]["album_id"])
            self.assertTrue(again["structuredContent"]["already_created"])
        self.assertEqual(self.albums_titled("Lost answer"), 1)
        self.assertEqual(AlbumCreationRequest.objects.filter(request_key="lost-1").count(), 1)

    def test_reusing_a_key_for_a_different_album_is_a_conflict(self):
        from core.models import GalleryCategory
        GalleryCategory.objects.get_or_create(slug="other-cat",
                                              defaults={"name_en": "Other", "name_ar": "أخرى"})
        self.create("reused", title_en="Original")
        for different in ({"title_en": "Something else"},
                          {"title_en": "Original", "title_ar": "إضافة"},
                          {"title_en": "Original", "category": "other-cat"}):
            with self.subTest(different=different):
                answer = self.create("reused", **different)
                self.assertTrue(answer.get("isError"))
                self.assertIn("request_key conflict", answer["content"][0]["text"])
        self.assertEqual(self.albums_titled("Original"), 1)
        self.assertEqual(self.albums_titled("Something else"), 0)

    def test_identical_titles_with_different_keys_are_separate_albums(self):
        first = self.ok("opal_gallery_create_album",
                        {"request_key": "twin-1", "title_en": "Site visit"}, access=self.ed)
        second = self.ok("opal_gallery_create_album",
                         {"request_key": "twin-2", "title_en": "Site visit"}, access=self.ed)
        self.assertNotEqual(first["album_id"], second["album_id"])
        self.assertNotEqual(first["slug"], second["slug"])
        self.assertEqual(self.albums_titled("Site visit"), 2)

    def test_a_key_is_per_account(self):
        pub = self.access_for(self.publisher, "gallery:read gallery:write albums:read "
                                              "albums:write")
        mine = self.ok("opal_gallery_create_album", {"request_key": "shared",
                                                     "title_en": "Same"}, access=self.ed)
        theirs = self.ok("opal_gallery_create_album", {"request_key": "shared",
                                                       "title_en": "Same"}, access=pub)
        self.assertNotEqual(mine["album_id"], theirs["album_id"])

    def test_a_key_whose_album_was_deleted_creates_nothing(self):
        made = self.ok("opal_gallery_create_album", {"request_key": "gone",
                                                     "title_en": "Deleted later"},
                       access=self.ed)
        GalleryAlbumPage.objects.get(pk=made["album_id"]).delete()
        answer = self.create("gone", title_en="Deleted later")
        self.assertTrue(answer.get("isError"))
        self.assertIn("no longer exists", answer["content"][0]["text"])
        self.assertEqual(self.albums_titled("Deleted later"), 0)


@override_settings(**ALL_ON)
class Finding2SimultaneousRetries(TransactionTestCase):
    """Two retries of one creation arriving at the same moment, on separate connections."""

    def setUp(self):
        from io import StringIO

        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from django.core.management import call_command

        from core.models import ContentPage, HomePage, field_gallery_collection
        from core.permissions import EDITOR

        from .albums_base import restore_wagtail_roots
        restore_wagtail_roots()
        call_command("seed_site", verbosity=0)
        field_gallery_collection(create=True)
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Field gallery", live=False)
        HomePage.objects.get().add_child(instance=gallery)
        gallery.save_revision().publish()
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.editor = get_user_model().objects.create_user("ed-race", password="x")
        self.editor.groups.add(Group.objects.get(name=EDITOR))

    def race(self, calls):
        import threading

        from django.db import connection

        from sitemcp import albums
        barrier = threading.Barrier(len(calls))
        results = [None] * len(calls)

        def run(index, fields):
            try:
                barrier.wait()
                results[index] = albums.create_album(self.editor, **fields)
            except Exception as problem:          # noqa: BLE001 -- reported to the test
                results[index] = problem
            finally:
                connection.close()

        threads = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(calls)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        return results

    def test_simultaneous_retries_make_one_album(self):
        results = self.race([{"request_key": "race-1", "title_en": "Race"}] * 4)
        self.assertTrue(all(isinstance(r, dict) for r in results), results)
        self.assertEqual(len({r["album_id"] for r in results}), 1)
        self.assertEqual(sum(1 for r in results if r["created"]), 1)
        self.assertEqual(GalleryAlbumPage.objects.filter(title_en="Race").count(), 1)

    def test_simultaneous_conflicting_uses_of_a_key_make_one_album(self):
        from sitemcp import albums
        results = self.race([{"request_key": "race-2", "title_en": "First"},
                             {"request_key": "race-2", "title_en": "Second"}])
        made = [r for r in results if isinstance(r, dict)]
        refused = [r for r in results if isinstance(r, albums.AlbumKeyConflict)]
        self.assertEqual((len(made), len(refused)), (1, 1), results)
        self.assertEqual(GalleryAlbumPage.objects.filter(
            title_en__in=["First", "Second"]).count(), 1)


class Finding3MembershipIsAnsweredInSql(AlbumsTestCase):
    """The read paths must not load every pending album's revision, or every membership row,
    to answer a question about one page of photographs."""

    def python_reference(self, photo_ids):
        """The previous, materialising computation, kept here as the definition of 'right'."""
        from sitemcp.albums import working_members_map
        wanted = set(photo_ids)
        found = {pk: set() for pk in wanted}
        for item in GalleryAlbumItem.objects.filter(photo_id__in=wanted, album__live=True):
            found[item.photo_id].add(item.album_id)
        pending = GalleryAlbumPage.objects.filter(Q(live=False) | Q(has_unpublished_changes=True))
        for album_id, members in working_members_map(pending).items():
            for member in members:
                if member.photo_id in wanted:
                    found[member.photo_id].add(album_id)
        return found

    def setUp(self):
        self.a, self.b, self.c, self.d, self.loose = (approved() for _ in range(5))
        self.live = self.make_album("Live", photos=[self.a, self.b])
        self.draft = self.make_album("Draft", photos=[self.b, self.c], publish=False)
        # Published, then a draft that drops ``a`` and adds ``d``: both copies count.
        self.changed = self.make_album("Changed", photos=[self.a])
        working = self.refresh(self.changed).get_latest_revision_as_object()
        working.items.clear()
        working.items.add(GalleryAlbumItem(photo=self.d, sort_order=0))
        working.save_revision(user=self.editor)
        # A revision with malformed entries is skipped, not fatal.
        broken = self.make_album("Broken", photos=[], publish=False)
        revision = self.refresh(broken).latest_revision
        revision.content["items"] = [{"photo": "x"}, "junk", {"nophoto": 1}, {"photo": self.c.pk}]
        revision.save(update_fields=["content"])
        self.broken = broken

    def test_the_sql_answer_equals_the_python_reference(self):
        ids = [self.a.pk, self.b.pk, self.c.pk, self.d.pk, self.loose.pk]
        got = albums.membership_index(ids)
        self.assertEqual(got, self.python_reference(ids))
        self.assertEqual(got[self.d.pk], {self.changed.pk})
        self.assertEqual(got[self.c.pk], {self.draft.pk, self.broken.pk})
        self.assertEqual(got[self.loose.pk], set())

    def test_unplaced_is_an_sql_anti_join(self):
        from unittest import mock
        with mock.patch.object(albums, "working_members_map",
                               side_effect=AssertionError("loaded revisions")), \
                mock.patch.object(albums, "membership_index_all",
                                  side_effect=AssertionError("loaded everything")):
            found = albums.search_media(self.publisher, state="unplaced", page_size=50)
            albums.search_media(self.publisher, page_size=50)
            albums.album_detail(self.publisher, self.live.pk)
        ids = {p["photo_id"] for p in found["photos"]}
        self.assertIn(self.loose.pk, ids)
        for placed in (self.a, self.b, self.c, self.d):
            self.assertNotIn(placed.pk, ids)

    def test_permissions_are_asked_only_about_the_albums_in_view(self):
        from unittest import mock
        with mock.patch.object(albums, "editable_album_ids",
                               side_effect=AssertionError("materialised every album id")):
            albums.search_media(self.editor, page_size=50)
            albums.album_detail(self.editor, self.live.pk)
            albums.list_albums(self.editor)
            albums.get_album(self.editor, self.live.pk)

    def test_listing_albums_is_flat_in_the_number_of_albums(self):
        def count():
            with CaptureQueriesContext(connection) as captured:
                albums.list_albums(self.publisher, page_size=50)
            return len(captured)
        albums.list_albums(self.publisher, page_size=50)
        before = count()
        for index in range(8):
            album = self.make_album(f"More {index}", photos=[approved()],
                                    publish=index % 2 == 0)
            if index % 3 == 0:
                working = self.refresh(album).get_latest_revision_as_object()
                working.title_en = "edited"
                working.save_revision(user=self.editor)
        self.assertEqual(count(), before)

    def test_the_listing_lock_and_public_state_match_the_one_album_rules(self):
        from datetime import timedelta

        from django.utils import timezone

        from core import visibility
        scheduled = self.make_album("Scheduled", photos=[approved()])
        working = self.refresh(scheduled).get_latest_revision_as_object()
        working.go_live_at = timezone.now() + timedelta(days=7)
        working.save_revision(user=self.publisher).publish(user=self.publisher)
        listed = {e["album_id"]: e for e in
                  albums.list_albums(self.publisher, page_size=50)["albums"]}
        for album in GalleryAlbumPage.objects.all():
            with self.subTest(album=album.title):
                self.assertEqual(listed[album.pk]["locked"], album.get_lock() is not None)
                self.assertEqual(listed[album.pk]["public"],
                                 bool(album.live and visibility.is_album_public(album)))
        self.assertTrue(listed[scheduled.pk]["locked"])


FEED = "gallery:read gallery:write albums:read gallery:feed"


class Finding4FeedVisibility(Scenario):
    """show_in_feed, managed over MCP in two steps, under its own consent-only scope."""

    def setUp(self):
        super().setUp()
        self.feed = self.access_for(self.publisher, FEED)
        self.in_album = approved(title_en="Unit in album")
        self.album = self.make_album("Public album", photos=[self.in_album])

    def prepare(self, ids, show, access=None):
        return self.ok("opal_gallery_prepare_feed_visibility",
                       {"photo_ids": ids, "show_in_feed": show}, access=access or self.feed)

    def execute(self, prepared, access=None, reference=None):
        return self.call("opal_gallery_set_feed_visibility", {
            "feed_visibility_request_id": prepared["feed_visibility_request_id"],
            "confirmation_reference": reference or prepared["confirmation_reference"]},
            access=access or self.feed)

    def settings_of(self, photo):
        photo = FieldPhoto.objects.get(pk=photo.pk)
        return (photo.approved_for_publication, photo.featured, photo.show_on_homepage,
                photo.home_order, photo.sort_order, photo.title_en, photo.title_ar,
                photo.alt_en, photo.alt_ar, photo.category_id, photo.image_id,
                photo.archived_at)

    def test_showing_changes_only_the_feed_card(self):
        from wagtail.models import ModelLogEntry
        before = self.settings_of(self.in_album)
        members_before = list(GalleryAlbumItem.objects.values_list("album_id", "photo_id",
                                                                   "is_cover", "sort_order"))
        prepared = self.prepare([self.in_album.pk], True)
        self.assertEqual(prepared["changing_count"], 1)
        entry = prepared["photos"][0]
        self.assertEqual((entry["in_feed_before"], entry["in_feed_after"]), (False, True))
        self.assertEqual(entry["public_album_ids"], [self.album.pk])
        self.assertEqual(prepared["albums_changed"], [])
        self.assertTrue(prepared["nothing_changed_yet"])
        self.assertFalse(FieldPhoto.objects.get(pk=self.in_album.pk).show_in_feed)

        done = self.execute(prepared)["structuredContent"]
        self.assertEqual(done["changed_photo_ids"], [self.in_album.pk])
        self.assertFalse(done["independently_verified_human_approval"])
        self.assertTrue(FieldPhoto.objects.get(pk=self.in_album.pk).show_in_feed)
        self.assertEqual(self.settings_of(self.in_album), before)
        self.assertEqual(list(GalleryAlbumItem.objects.values_list(
            "album_id", "photo_id", "is_cover", "sort_order")), members_before)
        self.assertTrue(ModelLogEntry.objects.filter(action="opal.photo.feed_show",
                                                     object_id=str(self.in_album.pk)).exists())
        # Single use: a retry replays, and changes nothing more.
        again = self.execute(prepared)["structuredContent"]
        self.assertTrue(again["idempotent_replay"])

    def test_hiding_reports_photographs_that_become_invisible_and_the_home_page(self):
        lone = approved(title_en="Only in feed", show_in_feed=True, show_on_homepage=True)
        both = approved(title_en="Also in album", show_in_feed=True)
        album = self.make_album("Holds both", photos=[both])
        prepared = self.prepare([lone.pk, both.pk], False)
        self.assertEqual(prepared["become_invisible_everywhere"], [lone.pk])
        removed = prepared["homepage"]["cards_removed"]
        self.assertIn({"kind": "photo", "id": lone.pk}, removed)
        self.assertIn("no longer be visible anywhere", prepared["human_summary"])
        self.assertFalse(self.execute(prepared).get("isError"))
        lone.refresh_from_db()
        both.refresh_from_db()
        self.assertFalse(lone.show_in_feed or both.show_in_feed)
        # Hiding unapproves nothing and leaves the album as it was.
        self.assertTrue(lone.approved_for_publication and both.approved_for_publication)
        self.assertTrue(GalleryAlbumItem.objects.filter(album=album, photo=both).exists())

    def test_showing_needs_an_approved_unarchived_photograph(self):
        from django.utils import timezone

        from sitemcp.models import FeedVisibilityRequest
        waiting = unapproved(title_en="Not approved")
        archived = approved(title_en="Archived", archived_at=timezone.now())
        for photo in (waiting, archived):
            with self.subTest(photo=photo.title_en):
                text = self.refused("opal_gallery_prepare_feed_visibility",
                                    {"photo_ids": [photo.pk], "show_in_feed": True},
                                    access=self.feed)
                self.assertIn("approved", text)
                self.assertFalse(FieldPhoto.objects.get(pk=photo.pk).show_in_feed)
        self.assertFalse(FeedVisibilityRequest.objects.exists())

    def test_nothing_to_change_is_refused(self):
        self.refused("opal_gallery_prepare_feed_visibility",
                     {"photo_ids": [self.in_album.pk], "show_in_feed": False}, access=self.feed)

    def test_a_change_after_the_summary_refuses_and_changes_nothing(self):
        from sitemcp.models import FeedVisibilityRequest
        prepared = self.prepare([self.in_album.pk], True)
        FieldPhoto.objects.filter(pk=self.in_album.pk).update(title_en="Renamed meanwhile")
        text = self.execute(prepared)["content"][0]["text"]
        self.assertIn("Nothing was changed", text)
        self.assertFalse(FieldPhoto.objects.get(pk=self.in_album.pk).show_in_feed)
        self.assertEqual(FeedVisibilityRequest.objects.get().state,
                         FeedVisibilityRequest.CANCELLED)

    def test_a_home_page_change_after_the_summary_refuses(self):
        lone = approved(show_in_feed=True, show_on_homepage=True, home_order=5)
        prepared = self.prepare([lone.pk], False)
        approved(show_in_feed=True, show_on_homepage=True, home_order=0)    # goes ahead of it
        self.assertTrue(self.execute(prepared).get("isError"))
        self.assertTrue(FieldPhoto.objects.get(pk=lone.pk).show_in_feed)

    def test_the_reference_and_the_connection_are_bound(self):
        from sitemcp.models import OAuthClient
        prepared = self.prepare([self.in_album.pk], True)
        self.assertTrue(self.execute(prepared, reference="000000000000").get("isError"))
        other, _ = OAuthClient.register(name="Other",
                                        redirect_uris=["https://example.com/callback"])
        from sitemcp.models import AccessToken
        _t, elsewhere, _r = AccessToken.issue(client=other, user=self.publisher, scope=FEED,
                                              audience=f"{BASE}/mcp")
        self.assertTrue(self.execute(prepared, access=elsewhere).get("isError"))
        # Another account with the scope cannot use it either.
        self.assertTrue(self.execute(
            prepared, access=self.access_for(self.superuser_like(), FEED)).get("isError"))
        self.assertFalse(FieldPhoto.objects.get(pk=self.in_album.pk).show_in_feed)

    def superuser_like(self):
        from django.contrib.auth import get_user_model
        return get_user_model().objects.create_superuser("root-feed", password="x")

    def test_the_scope_is_required_and_never_implied(self):
        every_other = ("gallery:read gallery:write gallery:publish gallery:unpublish "
                       "albums:read albums:write albums:publish albums:unpublish")
        access = self.access_for(self.publisher, every_other)
        self.assertNotIn("opal_gallery_prepare_feed_visibility", self.listed(access))
        response = self.rpc("tools/call", {"name": "opal_gallery_prepare_feed_visibility",
                                           "arguments": {"photo_ids": [self.in_album.pk],
                                                         "show_in_feed": True}}, access=access)
        self.assertEqual(response.status_code, 403)
        self.assertIn("gallery:feed", response.content.decode())

    def test_the_approval_permission_is_required(self):
        text = self.refused("opal_gallery_prepare_feed_visibility",
                            {"photo_ids": [self.in_album.pk], "show_in_feed": True},
                            access=self.access_for(self.editor, FEED))
        self.assertIn("approve field photos", text)

    def test_the_permission_is_checked_again_at_execution(self):
        from django.contrib.auth.models import Permission
        prepared = self.prepare([self.in_album.pk], True)
        self.publisher.groups.clear()
        self.publisher.user_permissions.remove(
            *Permission.objects.filter(codename="approve_fieldphoto"))
        from django.contrib.auth import get_user_model
        self.publisher = get_user_model().objects.get(pk=self.publisher.pk)
        self.assertTrue(self.execute(prepared).get("isError"))
        self.assertFalse(FieldPhoto.objects.get(pk=self.in_album.pk).show_in_feed)

    def test_each_direction_has_its_own_flag(self):
        lone = approved(show_in_feed=True)
        with override_settings(OPAL_MCP_PUBLICATION_ENABLED=False):
            self.refused("opal_gallery_prepare_feed_visibility",
                         {"photo_ids": [self.in_album.pk], "show_in_feed": True},
                         access=self.feed)
            self.prepare([lone.pk], False)
        with override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=False):
            self.refused("opal_gallery_prepare_feed_visibility",
                         {"photo_ids": [lone.pk], "show_in_feed": False}, access=self.feed)
            prepared = self.prepare([self.in_album.pk], True)
        # The flag is asked again at execution.
        with override_settings(OPAL_MCP_PUBLICATION_ENABLED=False):
            self.assertTrue(self.execute(prepared).get("isError"))
        with override_settings(OPAL_MCP_ALBUMS_ENABLED=False):
            self.assertNotIn("opal_gallery_prepare_feed_visibility", self.listed(self.feed))
        with override_settings(OPAL_MCP_PUBLICATION_ENABLED=False,
                               OPAL_MCP_UNPUBLICATION_ENABLED=False):
            self.assertNotIn("opal_gallery_set_feed_visibility", self.listed(self.feed))


@override_settings(SITE_BASE_URL="https://new.opal-galaxy.com", ALLOWED_HOSTS=["*"], **ALL_ON)
class Finding4FeedConsent(AlbumsTestCase):
    def setUp(self):
        from sitemcp.models import OAuthClient
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])

    def query(self):
        return {"client_id": self.oauth_client.client_id,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "response_type": "code", "code_challenge": "x" * 43,
                "code_challenge_method": "S256", "state": "s",
                "scope": "gallery:read gallery:write gallery:feed"}

    def grant(self, user, **boxes):
        from urllib.parse import urlencode

        from sitemcp.oauth import AuthorizationCode
        self.client.force_login(user)
        self.client.post(f"{reverse('sitemcp_oauth_authorize')}?{urlencode(self.query())}",
                         {"decision": "allow", **boxes})
        return set(AuthorizationCode.objects.order_by("-pk").first().scope.split())

    def page(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("sitemcp_oauth_authorize"), self.query()).content.decode()

    def test_only_a_ticked_box_grants_it(self):
        self.assertIn("grant_feed", self.page(self.publisher))
        self.assertNotIn("gallery:feed", self.grant(self.publisher))
        self.assertNotIn("gallery:feed", self.grant(
            self.publisher, grant_publish="yes", grant_unpublish="yes", grant_albums="yes",
            grant_album_publish="yes", grant_album_unpublish="yes"))
        self.assertIn("gallery:feed", self.grant(self.publisher, grant_feed="yes"))

    def test_an_editor_is_not_offered_it(self):
        self.assertNotIn("grant_feed", self.page(self.editor))
        self.assertNotIn("gallery:feed", self.grant(self.editor, grant_feed="yes"))

    def test_not_offered_when_the_tools_are_off(self):
        with override_settings(OPAL_MCP_ALBUMS_ENABLED=False):
            self.assertNotIn("grant_feed", self.page(self.publisher))
            self.assertNotIn("gallery:feed", self.grant(self.publisher, grant_feed="yes"))
