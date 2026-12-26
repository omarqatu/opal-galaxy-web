"""Two-step album publication and unpublication (``sitemcp.album_publication``).

The properties under test are the ones a person relies on when they say "yes":

* preparing changes nothing, in a transaction and in autocommit alike;
* executing does exactly what the summary said, or nothing;
* a confirmation is bound to its user, client, operation, revision, photographs and effects,
  is single-use, and a repeat returns the first answer instead of acting twice;
* an editor can do none of it; a publisher can;
* unpublishing an album deletes nothing and unapproves nothing.
"""
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from wagtail.models import PageLogEntry

from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         HomePage)
from core.permissions import PUBLISHER
from sitemcp import album_publication as ap
from sitemcp import albums
from sitemcp.albums import AlbumDisabled, AlbumError, AlbumPermissionRefused
from sitemcp.models import AlbumPublicationRequest

from .albums_base import ALL_ON, AlbumsTestCase, approved, restore_wagtail_roots, unapproved


def version(user, album):
    return albums.album_detail(user, album.pk)["version"]


class PreparingTests(AlbumsTestCase):
    def test_prepare_changes_nothing(self):
        waiting = unapproved()
        album = self.make_album("To publish", photos=[waiting], publish=False)
        record, summary = ap.prepare_publication(self.publisher, album.pk,
                                                 album_version=version(self.publisher, album),
                                                 approve_photo_ids=[waiting.pk])
        self.assertFalse(self.refresh(album).live)
        self.assertFalse(FieldPhoto.objects.get(pk=waiting.pk).approved_for_publication)
        self.assertTrue(summary["nothing_changed_yet"])
        self.assertEqual([p["photo_id"] for p in summary["to_approve"]], [waiting.pk])
        self.assertEqual(record.state, AlbumPublicationRequest.PENDING)
        self.assertIn("APPROVED", summary["human_summary"])

    def test_an_editor_cannot_prepare(self):
        album = self.make_album("Editor's", photos=[approved()], publish=False)
        with self.assertRaises(AlbumPermissionRefused):
            ap.prepare_publication(self.editor, album.pk,
                                   album_version=version(self.editor, album))

    def test_stale_version_is_refused(self):
        album = self.make_album("Stale", photos=[approved()], publish=False)
        read = version(self.publisher, album)
        albums.update_album(self.editor, album.pk, album_version=read, title_en="Renamed")
        with self.assertRaises(albums.AlbumConflict):
            ap.prepare_publication(self.publisher, album.pk, album_version=read)
        self.assertFalse(AlbumPublicationRequest.objects.exists())

    def test_nothing_shown_is_refused(self):
        album = self.make_album("Unshowable", photos=[unapproved()], publish=False)
        with self.assertRaises(AlbumError):
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album))

    def test_only_unapproved_members_can_be_named(self):
        outside = unapproved()
        album = self.make_album("Named", photos=[approved()], publish=False)
        with self.assertRaises(AlbumError):
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album),
                                   approve_photo_ids=[outside.pk])

    def test_a_photograph_without_arabic_alt_cannot_be_approved(self):
        bare = unapproved(alt_ar="")
        album = self.make_album("Bare", photos=[bare], publish=False)
        with self.assertRaises(AlbumError) as raised:
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album),
                                   approve_photo_ids=[bare.pk])
        self.assertIn("Arabic", str(raised.exception))

    def test_unapproved_left_out_are_listed(self):
        shown, waiting = approved(), unapproved()
        album = self.make_album("Mixed", photos=[shown, waiting], publish=False)
        _, summary = ap.prepare_publication(self.publisher, album.pk,
                                            album_version=version(self.publisher, album))
        self.assertEqual([p["photo_id"] for p in summary["unapproved_left_out"]], [waiting.pk])
        self.assertEqual(summary["shown_count_after"], 1)

    def test_shared_photograph_exposure_is_spelled_out(self):
        shared = unapproved(show_in_feed=True)
        elsewhere = self.make_album("Elsewhere", photos=[approved(), shared])
        album = self.make_album("Here", photos=[shared], publish=False)
        _, summary = ap.prepare_publication(self.publisher, album.pk,
                                            album_version=version(self.publisher, album),
                                            approve_all_unapproved=True)
        entry = summary["to_approve"][0]
        self.assertTrue(entry["also_gets_its_own_gallery_card"])
        self.assertEqual(entry["also_shown_in_published_albums"], [elsewhere.pk])
        self.assertTrue(any(o["album_id"] == elsewhere.pk
                            for o in summary["other_albums_affected"]))

    @override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False)
    def test_refused_while_albums_are_off_for_visitors(self):
        album = self.make_album("Off", photos=[approved()], publish=False)
        with self.assertRaises(AlbumDisabled):
            ap.prepare_publication(self.publisher, album.pk, album_version="r0")

    @override_settings(OPAL_MCP_PUBLICATION_ENABLED=False)
    def test_refused_while_publication_is_off(self):
        album = self.make_album("Off", photos=[approved()], publish=False)
        with self.assertRaises(AlbumDisabled):
            ap.prepare_publication(self.publisher, album.pk, album_version="r0")

    def test_a_go_live_time_saved_in_the_draft_is_refused(self):
        """Wagtail writes a draft's go-live time into the revision only, not the page row."""
        album = self.make_album("Draft schedule", photos=[approved()], publish=False)
        draft = self.refresh(album).get_latest_revision_as_object()
        draft.go_live_at = timezone.now() + timedelta(days=3)
        draft.save_revision(user=self.publisher)
        self.assertIsNone(self.refresh(album).go_live_at)
        with self.assertRaises(AlbumError) as raised:
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album))
        self.assertIn("scheduled", str(raised.exception))

    def test_a_scheduled_revision_of_a_live_album_is_refused(self):
        waiting = unapproved()
        album = self.make_album("Live, scheduled", photos=[approved(), waiting])
        draft = self.refresh(album).get_latest_revision_as_object()
        draft.title_en = "Next week"
        draft.go_live_at = timezone.now() + timedelta(days=7)
        draft.save_revision(user=self.publisher).publish(user=self.publisher)
        self.assertTrue(self.refresh(album).revisions.filter(
            approved_go_live_at__isnull=False).exists())
        with self.assertRaises(AlbumError):
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album),
                                   approve_photo_ids=[waiting.pk])
        self.assertFalse(FieldPhoto.objects.get(pk=waiting.pk).approved_for_publication)

    def test_a_scheduled_go_live_is_refused(self):
        album = self.make_album("Later", photos=[approved()], publish=False)
        GalleryAlbumPage.objects.filter(pk=album.pk).update(
            go_live_at=timezone.now() + timedelta(days=1))
        with self.assertRaises(AlbumError):
            ap.prepare_publication(self.publisher, album.pk,
                                   album_version=version(self.publisher, album))


class ExecutingTests(AlbumsTestCase):
    def prepared(self, album, **kwargs):
        record, summary = ap.prepare_publication(
            self.publisher, album.pk, album_version=version(self.publisher, album), **kwargs)
        return record, summary

    def test_publish_approves_and_publishes(self):
        waiting, shown = unapproved(), approved()
        album = self.make_album("Go", photos=[waiting, shown], publish=False)
        record, summary = self.prepared(album, approve_photo_ids=[waiting.pk])
        result = ap.execute_publication(self.publisher, record.uuid,
                                        confirmation_reference_given=summary[
                                            "confirmation_reference"])
        album = self.refresh(album)
        self.assertTrue(album.live)
        self.assertTrue(result["public"])
        self.assertEqual(result["approved_photo_ids"], [waiting.pk])
        waiting.refresh_from_db()
        self.assertTrue(waiting.approved_for_publication)
        self.assertFalse(waiting.show_in_feed)
        self.assertEqual(len(albums.live_members(album)), 2)
        self.assertFalse(result["independently_verified_human_approval"])
        self.assertTrue(PageLogEntry.objects.filter(page_id=album.pk,
                                                    action="opal.album.publish").exists())

    def test_replay_returns_the_first_answer(self):
        album = self.make_album("Twice", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        first = ap.execute_publication(self.publisher, record.uuid,
                                       confirmation_reference_given=summary[
                                           "confirmation_reference"])
        revisions = album.revisions.count()
        again = ap.execute_publication(self.publisher, record.uuid,
                                       confirmation_reference_given=summary[
                                           "confirmation_reference"])
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(again["revision_id"], first["revision_id"])
        self.assertEqual(album.revisions.count(), revisions)

    def test_wrong_reference_other_user_and_other_operation_are_refused(self):
        album = self.make_album("Bound", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        with self.assertRaises(AlbumError):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given="000000000000")
        with self.assertRaises(AlbumError):
            ap.execute_publication(self.other_publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        with self.assertRaises(AlbumError):
            ap.execute_unpublication(self.publisher, record.uuid,
                                     confirmation_reference_given=summary[
                                         "confirmation_reference"])
        self.assertFalse(self.refresh(album).live)
        record.refresh_from_db()
        self.assertEqual(record.state, AlbumPublicationRequest.PENDING)

    def test_an_edit_after_preparing_cancels_it(self):
        extra = approved()
        album = self.make_album("Moved", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        albums.add_photos(self.editor, album.pk, album_version=version(self.editor, album),
                          photo_ids=[extra.pk])
        with self.assertRaises(ap.SelectionChanged):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        self.assertFalse(self.refresh(album).live)
        record.refresh_from_db()
        self.assertEqual(record.state, AlbumPublicationRequest.CANCELLED)

    def test_a_photograph_changing_cancels_it(self):
        waiting = unapproved()
        album = self.make_album("Text moved", photos=[waiting], publish=False)
        record, summary = self.prepared(album, approve_photo_ids=[waiting.pk])
        FieldPhoto.objects.filter(pk=waiting.pk).update(alt_en="A different description entirely")
        with self.assertRaises(ap.SelectionChanged):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        self.assertFalse(FieldPhoto.objects.get(pk=waiting.pk).approved_for_publication)

    def test_another_album_changing_cancels_it(self):
        shared = unapproved()
        other = self.make_album("Other", photos=[approved(), shared])
        album = self.make_album("Mine", photos=[shared], publish=False)
        record, summary = self.prepared(album, approve_photo_ids=[shared.pk])
        other.unpublish()
        with self.assertRaises(ap.SelectionChanged):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])

    def test_expired_is_refused(self):
        album = self.make_album("Old", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        AlbumPublicationRequest.objects.filter(pk=record.pk).update(
            expires=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(AlbumError):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        self.assertFalse(self.refresh(album).live)

    def test_losing_the_publish_right_after_preparing_is_refused(self):
        album = self.make_album("Demoted", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        self.publisher.groups.clear()
        user = get_user_model().objects.get(pk=self.publisher.pk)
        with self.assertRaises(AlbumError):
            ap.execute_publication(user, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        self.assertFalse(self.refresh(album).live)

    def test_publishing_changes_on_a_live_album(self):
        first, second = approved(), approved()
        album = self.make_album("Live", photos=[first])
        albums.add_photos(self.editor, album.pk, album_version=version(self.editor, album),
                          photo_ids=[second.pk])
        record, summary = self.prepared(album)
        self.assertFalse(summary["first_publication"])
        self.assertEqual(summary["changes_compared_with_live"]["added_photo_ids"], [second.pk])
        ap.execute_publication(self.publisher, record.uuid,
                               confirmation_reference_given=summary["confirmation_reference"])
        self.assertEqual([m.photo_id for m in albums.live_members(self.refresh(album))],
                         [first.pk, second.pk])


class ExecutionFailureTests(AlbumsTestCase):
    def prepared(self, album, **kwargs):
        return ap.prepare_publication(self.publisher, album.pk,
                                      album_version=version(self.publisher, album), **kwargs)

    def test_an_unexpected_failure_does_not_use_up_the_request(self):
        """Claim, work and result commit together: a crash leaves the request usable."""
        from unittest import mock
        album = self.make_album("Crash", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        with mock.patch("sitemcp.album_publication._apply_publication",
                        side_effect=RuntimeError("database went away")):
            with self.assertRaises(RuntimeError):
                ap.execute_publication(self.publisher, record.uuid,
                                       confirmation_reference_given=summary[
                                           "confirmation_reference"])
        record.refresh_from_db()
        self.assertEqual(record.state, AlbumPublicationRequest.PENDING)
        self.assertFalse(self.refresh(album).live)
        result = ap.execute_publication(self.publisher, record.uuid,
                                        confirmation_reference_given=summary[
                                            "confirmation_reference"])
        self.assertTrue(result["published"])
        self.assertNotIn("idempotent_replay", result)

    def test_a_refusal_cancels_the_request(self):
        album = self.make_album("Refused", photos=[approved()], publish=False)
        record, summary = self.prepared(album)
        albums.update_album(self.editor, album.pk, album_version=version(self.editor, album),
                            title_en="Edited meanwhile")
        with self.assertRaises(ap.SelectionChanged):
            ap.execute_publication(self.publisher, record.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"])
        record.refresh_from_db()
        self.assertEqual(record.state, AlbumPublicationRequest.CANCELLED)

    def test_the_connection_binding_is_strict_both_ways(self):
        from sitemcp.oauth import OAuthClient
        client, _ = OAuthClient.register(name="Claude", redirect_uris=["https://c.example/cb"])
        other, _ = OAuthClient.register(name="Other", redirect_uris=["https://o.example/cb"])
        album = self.make_album("Bound", photos=[approved()], publish=False)
        with_client, summary = self.prepared(album, oauth_client=client)
        reference = summary["confirmation_reference"]
        for wrong in (None, other):
            with self.subTest(executing_from=wrong):
                with self.assertRaises(AlbumError):
                    ap.execute_publication(self.publisher, with_client.uuid,
                                           confirmation_reference_given=reference,
                                           oauth_client=wrong)
        without, summary = self.prepared(album)
        with self.assertRaises(AlbumError):
            ap.execute_publication(self.publisher, without.uuid,
                                   confirmation_reference_given=summary[
                                       "confirmation_reference"], oauth_client=client)
        self.assertFalse(self.refresh(album).live)


class UnpublishingTests(AlbumsTestCase):
    def test_a_pending_schedule_is_not_silently_cancelled(self):
        album = self.make_album("Scheduled change", photos=[approved()])
        draft = self.refresh(album).get_latest_revision_as_object()
        draft.title_en = "Later"
        draft.go_live_at = timezone.now() + timedelta(days=7)
        draft.save_revision(user=self.publisher).publish(user=self.publisher)
        with self.assertRaises(AlbumError) as raised:
            ap.prepare_unpublication(self.publisher, album.pk)
        self.assertIn("cancel", str(raised.exception))
        self.assertTrue(self.refresh(album).live)
        self.assertTrue(self.refresh(album).revisions.filter(
            approved_go_live_at__isnull=False).exists())

    def test_prepare_then_unpublish(self):
        only_here, also_feed = approved(), approved(show_in_feed=True)
        album = self.make_album("Down", photos=[only_here, also_feed])
        record, summary = ap.prepare_unpublication(self.publisher, album.pk)
        self.assertTrue(self.refresh(album).live)
        self.assertEqual([p["photo_id"] for p in summary["photos_leaving_the_site"]],
                         [only_here.pk])
        self.assertEqual([p["photo_id"] for p in summary["photos_still_visible_elsewhere"]],
                         [also_feed.pk])
        self.assertFalse(summary["is_deletion"])
        result = ap.execute_unpublication(self.publisher, record.uuid,
                                          confirmation_reference_given=summary[
                                              "confirmation_reference"])
        album = self.refresh(album)
        self.assertFalse(album.live)
        self.assertTrue(result["unpublished"])
        # Nothing about the photographs or the album's contents changed.
        self.assertTrue(FieldPhoto.objects.get(pk=only_here.pk).approved_for_publication)
        self.assertEqual(GalleryAlbumItem.objects.filter(album=album).count(), 2)

    def test_an_editor_cannot_unpublish(self):
        album = self.make_album("Kept", photos=[approved()])
        with self.assertRaises(AlbumPermissionRefused):
            ap.prepare_unpublication(self.editor, album.pk)

    def test_already_unpublished_is_reported(self):
        album = self.make_album("Gone", photos=[approved()])
        record, summary = ap.prepare_unpublication(self.publisher, album.pk)
        self.refresh(album).unpublish()
        result = ap.execute_unpublication(self.publisher, record.uuid,
                                          confirmation_reference_given=summary[
                                              "confirmation_reference"])
        self.assertTrue(result["already_unpublished"])

    def test_a_draft_cannot_be_unpublished(self):
        album = self.make_album("Never", photos=[approved()], publish=False)
        with self.assertRaises(AlbumError):
            ap.prepare_unpublication(self.publisher, album.pk)

    @override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=False)
    def test_refused_while_unpublication_is_off(self):
        album = self.make_album("On", photos=[approved()])
        with self.assertRaises(AlbumDisabled):
            ap.prepare_unpublication(self.publisher, album.pk)

    def test_homepage_effect_is_measured(self):
        album = self.make_album("Home", photos=[approved()], show_on_homepage=True)
        _, summary = ap.prepare_unpublication(self.publisher, album.pk)
        self.assertTrue(summary["homepage_effect"]["album_on_homepage_now"])
        self.assertFalse(summary["homepage_effect"]["album_on_homepage_after"])


@override_settings(**ALL_ON)
class PreparingInAutocommitTests(TransactionTestCase):
    """No surrounding transaction, as in production (no ATOMIC_REQUESTS).

    The prepare functions open their own transaction, so the end-to-end tests below would also
    pass with a savepoint-based simulation; ``test_the_simulation_itself_*`` calls the
    simulation with nothing around it, which is the case that tells the two apart."""

    def setUp(self):
        from core.models import field_gallery_collection
        restore_wagtail_roots()
        call_command("seed_site", verbosity=0)
        field_gallery_collection(create=True)
        home = HomePage.objects.get()
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Field gallery", live=False)
        home.add_child(instance=gallery)
        gallery.save_revision().publish()
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.publisher = get_user_model().objects.create_user("pub-ac", password="x")
        self.publisher.groups.add(Group.objects.get(name=PUBLISHER))
        self.waiting = unapproved()
        self.live_photo = approved()
        self.draft = GalleryAlbumPage(title="Draft", title_en="Draft", live=False)
        ContentPage.objects.get(pk=gallery.pk).add_child(instance=self.draft)
        self.draft.items.add(GalleryAlbumItem(photo=self.waiting, sort_order=0))
        self.draft.save()
        self.draft.save_revision()
        self.live = GalleryAlbumPage(title="Live", title_en="Live", live=False)
        ContentPage.objects.get(pk=gallery.pk).add_child(instance=self.live)
        self.live.items.add(GalleryAlbumItem(photo=self.live_photo, sort_order=0))
        self.live.save()
        self.live.save_revision().publish()

    def test_the_simulation_itself_leaves_nothing_in_autocommit(self):
        from django.db import connection
        self.assertFalse(connection.in_atomic_block)

        def apply():
            FieldPhoto.objects.filter(pk=self.waiting.pk).update(approved_for_publication=True)
            GalleryAlbumPage.objects.filter(pk=self.draft.pk).update(live=True)

        ap._simulate(apply, [self.waiting.pk])
        self.assertFalse(FieldPhoto.objects.get(pk=self.waiting.pk).approved_for_publication)
        self.assertFalse(GalleryAlbumPage.objects.get(pk=self.draft.pk).live)

    def test_preparing_a_publication_commits_nothing(self):
        album = GalleryAlbumPage.objects.get(pk=self.draft.pk)
        ap.prepare_publication(self.publisher, album.pk, album_version=albums.version_of(album),
                               approve_photo_ids=[self.waiting.pk])
        self.assertFalse(GalleryAlbumPage.objects.get(pk=album.pk).live)
        self.assertFalse(FieldPhoto.objects.get(pk=self.waiting.pk).approved_for_publication)
        self.assertEqual(GalleryAlbumItem.objects.filter(album_id=album.pk).count(), 1)

    def test_preparing_an_unpublication_commits_nothing(self):
        ap.prepare_unpublication(self.publisher, self.live.pk)
        self.assertTrue(GalleryAlbumPage.objects.get(pk=self.live.pk).live)
