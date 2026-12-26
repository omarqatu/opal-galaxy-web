"""The fifteen business acceptance scenarios for album management over MCP, numbered as in the
P3 assignment, against disposable synthetic data.

Every scenario drives the real ``/mcp`` endpoint with real OAuth tokens (and the real upload
endpoint, where a browser would). That makes them **simulated** client journeys: they prove what
the server does with the calls a client would make. They are not acceptance testing with ChatGPT
or Claude, and docs/mcp-albums-acceptance.md reports them as what they are.
"""
from __future__ import annotations

import json
import re
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from wagtail.images import get_image_model

from core.models import (ContentPage, FieldPhoto, GalleryAlbumItem, GalleryAlbumPage,
                         GalleryCategory, HomePage)
from core.permissions import EDITOR, PUBLISHER
from sitemcp import albums as service
from sitemcp.models import AlbumPublicationRequest, PhotoBatch, PhotoBatchItem
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_attachments import FakeResponse, public_dns
from sitemcp.tests.test_batches import photo_bytes, upload_file

from .albums_base import ALL_ON, approved, restore_wagtail_roots, unapproved, new_key
from .test_albums_mcp import ALBUMS, BASE, GALLERY, PUBLISHING, AlbumMcpTestCase

ARABIC_TITLE = "مشروع تكييف برج الواحة"


class Scenario(AlbumMcpTestCase):
    """Helpers every scenario shares: a browser upload, describing, publishing."""

    def setUp(self):
        super().setUp()
        self.category = GalleryCategory.objects.get_or_create(
            slug="installations", defaults={"name_en": "Installations",
                                            "name_ar": "التركيبات"})[0]
        self.ed = self.access_for(self.editor, ALBUMS)
        self.pub = self.access_for(self.publisher, PUBLISHING)

    def browser_upload(self, user, batch_id, token, files):
        self.client.force_login(user)
        session = self.client.session
        session[f"batch-token:{batch_id}"] = token
        session.save()
        return [self.client.post(reverse("sitemcp_upload_file", args=[batch_id]),
                                 {"file": upload_file(name, colour=colour),
                                  "position": str(position)})
                for name, colour, position in files]

    def start_upload(self, album_id, access=None):
        made = self.ok("opal_gallery_create_batch", {"album_id": album_id},
                       access=access or self.ed)
        batch = PhotoBatch.objects.get(uuid=made["batch_id"])
        batch.confirm_privacy(batch.owner)       # the person ticks the box, in their browser
        return batch, re.search(r"\?t=(.+)$", made["upload_url"]).group(1)

    def describe(self, batch, only=None):
        """What opal_gallery_bulk_update_metadata does, done directly for brevity."""
        for item in batch.items.order_by("position", "pk"):
            if only is not None and item.pk not in only:
                continue
            PhotoBatchItem.objects.filter(pk=item.pk).update(
                status=PhotoBatchItem.READY, title_en=f"Unit {item.position + 1}",
                title_ar=f"وحدة رقم {item.position + 1}",
                alt_en="An air conditioning unit installed on a roof.",
                alt_ar="وحدة تكييف مركّبة على سطح مبنى.", category=self.category)

    def version(self, album_id, access=None):
        return self.ok("opal_gallery_get_album", {"album_id": album_id},
                       access=access or self.ed)["version"]

    def publish(self, album_id, *, approve_all=True):
        summary = self.ok("opal_gallery_prepare_album_publication",
                          {"album_id": album_id, "album_version": self.version(album_id, self.pub),
                           "approve_all_unapproved": approve_all}, access=self.pub)
        return self.ok("opal_gallery_publish_album",
                       {"album_publication_request_id": summary["album_publication_request_id"],
                        "confirmation_reference": summary["confirmation_reference"]},
                       access=self.pub)

    def unpublish(self, album_id):
        summary = self.ok("opal_gallery_prepare_album_unpublication", {"album_id": album_id},
                          access=self.pub)
        return self.ok("opal_gallery_unpublish_album",
                       {"album_unpublication_request_id":
                        summary["album_unpublication_request_id"],
                        "confirmation_reference": summary["confirmation_reference"]},
                       access=self.pub)

    def live_ids(self, album_id):
        return [m.photo_id for m in service.live_members(GalleryAlbumPage.objects.get(pk=album_id))]

    def public_page(self, album):
        album = self.refresh(album)
        return self.client.get(f"/gallery/{album.slug}/")

    def new_album_with_uploads(self, count, title_ar=ARABIC_TITLE):
        made = self.ok("opal_gallery_create_album", {"title_ar": title_ar,
                                                     "request_key": new_key()},
                       access=self.ed)
        batch, token = self.start_upload(made["album_id"])
        answers = self.browser_upload(self.editor, batch.uuid, token, [
            (f"p{i:02}.jpg", (i * 11 % 255, i * 37 % 255, i * 53 % 255), i)
            for i in range(count)])
        self.assertTrue(all(a.json()["ok"] for a in answers),
                        [a.json() for a in answers if not a.json()["ok"]])
        self.describe(batch)
        placed = self.ok("opal_gallery_add_album_photos",
                         {"album_id": made["album_id"],
                          "album_version": self.version(made["album_id"]),
                          "batch_id": str(batch.uuid)}, access=self.ed)
        return made["album_id"], placed["photo_ids_in_order"], batch


class Scenario01CompleteNewAlbum(Scenario):
    def test_scenario_1(self):
        album_id, photo_ids, _batch = self.new_album_with_uploads(20)
        self.assertEqual(len(photo_ids), 20)
        album = GalleryAlbumPage.objects.get(pk=album_id)
        self.assertEqual(album.title_ar, ARABIC_TITLE)
        self.assertEqual(album.title_en, "")
        # Arrived unapproved, without a card of their own, in the order chosen.
        photos = FieldPhoto.objects.in_bulk(photo_ids)
        self.assertEqual([photos[pk].title_en for pk in photo_ids],
                         [f"Unit {i + 1}" for i in range(20)])
        self.assertFalse(any(p.approved_for_publication or p.show_in_feed
                             for p in photos.values()))
        # Look at a few, then choose a cover.
        previews = self.call("opal_gallery_get_album_preview",
                             {"album_id": album_id, "offset": 6}, access=self.ed)
        self.assertEqual(len([c for c in previews["content"] if c["type"] == "image"]), 6)
        cover = photo_ids[7]
        self.ok("opal_gallery_set_album_cover", {"album_id": album_id,
                                                 "album_version": self.version(album_id),
                                                 "photo_id": cover}, access=self.ed)
        self.assertEqual(self.public_page(album).status_code, 404)

        result = self.publish(album_id)
        self.assertTrue(result["public"])
        self.assertEqual(sorted(result["approved_photo_ids"]), sorted(photo_ids))
        self.assertEqual(result["cover_photo_id"], cover)
        page = self.public_page(album)
        self.assertEqual(page.status_code, 200)
        # Independent feed behaviour: approved for the album, still no card of their own.
        for photo in FieldPhoto.objects.filter(pk__in=photo_ids):
            self.assertTrue(photo.approved_for_publication)
            self.assertFalse(photo.show_in_feed)
        from core import visibility
        self.assertFalse(visibility.feed_photos().filter(pk__in=photo_ids).exists())


class Scenario02SharedMediaLibrary(Scenario):
    def test_scenario_2(self):
        first, photo_ids, _ = self.new_album_with_uploads(8, "الألبوم الأول")
        self.publish(first)
        images, photos = get_image_model().objects.count(), FieldPhoto.objects.count()
        reused = photo_ids[:5]
        found = self.ok("opal_gallery_search_media", {"album_id": first, "page_size": 50},
                        access=self.ed)
        self.assertTrue(set(reused) <= {p["photo_id"] for p in found["photos"]})
        second = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Second album"},
                         access=self.ed)["album_id"]
        self.ok("opal_gallery_add_album_photos", {"album_id": second,
                                                  "album_version": self.version(second),
                                                  "photo_ids": reused}, access=self.ed)
        self.assertEqual(get_image_model().objects.count(), images)
        self.assertEqual(FieldPhoto.objects.count(), photos)
        detail = self.ok("opal_gallery_get_album", {"album_id": second}, access=self.ed)
        self.assertEqual([m["photo_id"] for m in detail["members"]], reused)
        self.assertTrue(all(first in m["other_album_ids"] for m in detail["members"]))


class SharedTwoAlbums(Scenario):
    def two_albums(self):
        first, ids, _ = self.new_album_with_uploads(6, "الأول")
        standalone = approved(show_in_feed=True, title_en="Standalone card")
        self.ok("opal_gallery_add_album_photos", {"album_id": first,
                                                  "album_version": self.version(first),
                                                  "photo_ids": [standalone.pk]}, access=self.ed)
        self.publish(first)
        second = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Second"},
                         access=self.ed)["album_id"]
        self.ok("opal_gallery_add_album_photos", {"album_id": second,
                                                  "album_version": self.version(second),
                                                  "photo_ids": ids[:3] + [standalone.pk]},
                access=self.ed)
        self.publish(second)
        return first, second, ids, standalone


class Scenario03IndependentMembership(SharedTwoAlbums):
    def test_scenario_3(self):
        first, second, ids, _ = self.two_albums()
        before = self.live_ids(second)
        self.ok("opal_gallery_remove_album_photos", {"album_id": first,
                                                     "album_version": self.version(first),
                                                     "photo_ids": [ids[0]]}, access=self.ed)
        self.publish(first)
        self.assertNotIn(ids[0], self.live_ids(first))
        self.assertEqual(self.live_ids(second), before)
        self.assertTrue(FieldPhoto.objects.get(pk=ids[0]).approved_for_publication)


class Scenario04AlbumUnpublication(SharedTwoAlbums):
    def test_scenario_4(self):
        first, second, ids, standalone = self.two_albums()
        before = self.live_ids(second)
        result = self.unpublish(first)
        self.assertTrue(result["unpublished"])
        self.assertIn(standalone.pk, result["photos_still_visible_elsewhere"])
        self.assertFalse(GalleryAlbumPage.objects.get(pk=first).live)
        self.assertEqual(self.live_ids(second), before)
        from core import visibility
        self.assertTrue(visibility.feed_photos().filter(pk=standalone.pk).exists())
        self.assertTrue(all(p.approved_for_publication
                            for p in FieldPhoto.objects.filter(pk__in=ids)))


class Scenario05PublishedAlbumEditing(Scenario):
    def test_scenario_5(self):
        album_id, ids, _ = self.new_album_with_uploads(4, "قبل التعديل")
        self.publish(album_id)
        extra = approved()
        self.ok("opal_gallery_update_album", {"album_id": album_id,
                                              "album_version": self.version(album_id),
                                              "title_ar": "بعد التعديل"}, access=self.ed)
        self.ok("opal_gallery_reorder_album_photos",
                {"album_id": album_id, "album_version": self.version(album_id),
                 "photo_ids": list(reversed(ids))}, access=self.ed)
        self.ok("opal_gallery_add_album_photos", {"album_id": album_id,
                                                  "album_version": self.version(album_id),
                                                  "photo_ids": [extra.pk]}, access=self.ed)
        live = GalleryAlbumPage.objects.get(pk=album_id)
        self.assertEqual(live.title_ar, "قبل التعديل")
        self.assertEqual(self.live_ids(album_id), ids)
        detail = self.ok("opal_gallery_get_album", {"album_id": album_id}, access=self.ed)
        self.assertEqual(detail["status"], "published_with_draft")
        self.assertTrue(detail["changes_since_published"]["reordered"])
        self.publish(album_id)
        self.assertEqual(GalleryAlbumPage.objects.get(pk=album_id).title_ar, "بعد التعديل")
        self.assertEqual(self.live_ids(album_id), list(reversed(ids)) + [extra.pk])


class Scenario06CrossSessionContinuity(Scenario):
    def test_scenario_6(self):
        made = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Started yesterday"},
                       access=self.ed)
        batch, token = self.start_upload(made["album_id"])
        self.browser_upload(self.editor, batch.uuid, token,
                            [("a.jpg", (1, 2, 3), 0), ("b.jpg", (90, 2, 3), 1),
                             ("c.jpg", (1, 90, 3), 2)])
        first_item = batch.items.order_by("position").first()
        self.describe(batch, only={first_item.pk})
        self.ok("opal_gallery_add_album_photos", {"album_id": made["album_id"],
                                                  "album_version": self.version(made["album_id"]),
                                                  "batch_id": str(batch.uuid)}, access=self.ed)
        # Another session: a different client, a new token, nothing carried over.
        other, _ = OAuthClient.register(name="ChatGPT", redirect_uris=["https://x.example/cb"])
        _t, later, _r = AccessToken.issue(client=other, user=self.editor, scope=ALBUMS,
                                          audience=f"{BASE}/mcp")
        found = self.ok("opal_gallery_list_albums", {"state": "unfinished",
                                                     "search": "yesterday"}, access=later)
        self.assertEqual([a["album_id"] for a in found["albums"]], [made["album_id"]])
        detail = self.ok("opal_gallery_get_album", {"album_id": made["album_id"]}, access=later)
        self.assertEqual(detail["version"], found["albums"][0]["version"])
        self.assertEqual(detail["members_total"], 1)
        waiting = detail["upload_batches"][0]
        self.assertEqual(waiting["batch_id"], str(batch.uuid))
        self.assertEqual(waiting["still_being_described"], 2)
        self.assertTrue(any("English and Arabic text" in a for a in detail["next_actions"]))
        batches = self.ok("opal_gallery_list_batches", {}, access=later)
        self.assertIn(str(batch.uuid), [b["batch_id"] for b in batches["batches"]])


class Scenario07InterruptedUploads(Scenario):
    def test_scenario_7(self):
        made = self.ok("opal_gallery_create_album", {"title_en": "Interrupted",
                                                     "request_key": "once"}, access=self.ed)
        # A lost answer to create: the retry returns the same album.
        again = self.ok("opal_gallery_create_album", {"title_en": "Interrupted",
                                                      "request_key": "once"}, access=self.ed)
        self.assertEqual(again["album_id"], made["album_id"])
        album_id = made["album_id"]
        batch, token = self.start_upload(album_id)
        # Five chosen in order; 2 and 4 fail in transit and are retried last; 1 is sent twice
        # because its answer was lost.
        colours = {i: (i * 40 % 255, 255 - i * 30, i * 17 % 255) for i in range(5)}
        sent = [(f"{i}.jpg", colours[i], i) for i in (0, 1, 3)]
        sent += [("1.jpg", colours[1], 1)]                      # lost answer, retried
        sent += [(f"{i}.jpg", colours[i], i) for i in (2, 4)]   # the failures, retried
        answers = self.browser_upload(self.editor, batch.uuid, token, sent)
        self.assertTrue(all(a.json()["ok"] for a in answers))
        self.assertTrue(answers[3].json()["duplicate"])
        self.assertEqual(batch.items.count(), 5)
        names = [i.original_name for i in batch.items.order_by("position", "pk")]
        self.assertEqual(names, [f"{i}.jpg" for i in range(5)])

        # A partial placement: three described now, two later.
        items = list(batch.items.order_by("position"))
        self.describe(batch, only={items[0].pk, items[2].pk, items[4].pk})
        version = self.version(album_id)
        first = self.ok("opal_gallery_add_album_photos", {"album_id": album_id,
                                                          "album_version": version,
                                                          "batch_id": str(batch.uuid)},
                        access=self.ed)
        self.assertEqual(len(first["photo_ids_in_order"]), 3)
        self.assertEqual(sum(1 for r in first["placed"] if r["status"] == "not_placed"), 2)
        # The same call again after a lost answer: nothing new.
        repeat = self.ok("opal_gallery_add_album_photos", {"album_id": album_id,
                                                           "album_version": version,
                                                           "batch_id": str(batch.uuid)},
                         access=self.ed)
        self.assertFalse(repeat["changed"])
        self.describe(batch)
        final = self.ok("opal_gallery_add_album_photos", {"album_id": album_id,
                                                          "album_version": self.version(album_id),
                                                          "batch_id": str(batch.uuid)},
                        access=self.ed)
        photos = FieldPhoto.objects.in_bulk(final["photo_ids_in_order"])
        self.assertEqual([photos[pk].title_en for pk in final["photo_ids_in_order"]],
                         [f"Unit {i + 1}" for i in range(5)])
        self.assertEqual(FieldPhoto.objects.filter(title_en__startswith="Unit ").count(), 5)

    @override_settings(OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=True,
                       OPAL_MCP_ATTACHMENT_HOSTS="files.example.com")
    def test_scenario_7_attachments(self):
        album_id = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Attached"},
                           access=self.ed)["album_id"]
        batch, _token = self.start_upload(album_id)

        def attach(body, position):
            with mock.patch("requests.get", return_value=FakeResponse(
                    headers={"Content-Type": "image/jpeg"}, body=body)), \
                    mock.patch("socket.getaddrinfo", side_effect=public_dns):
                return self.call("opal_gallery_upload_attachment", {
                    "batch_id": str(batch.uuid), "position": position,
                    "file": {"download_url": "https://files.example.com/f?s=1",
                             "file_id": f"f{position}", "file_name": f"{position}.jpg",
                             "mime_type": "image/jpeg"}}, access=self.ed)

        bodies = {p: photo_bytes(colour=(p * 60, 20, 200 - p * 40)) for p in (1, 2, 3)}
        for position in (3, 1, 3, 2, 1):
            self.assertFalse(attach(bodies[position], position).get("isError"))
        self.assertEqual(batch.items.count(), 3)
        self.assertEqual([i.position for i in batch.items.order_by("position")], [0, 1, 2])


class Scenario08RestrictedEditor(Scenario):
    def test_scenario_8(self):
        album = self.make_album("Editor album", photos=[approved(), unapproved()],
                                publish=False)
        live = self.make_album("Live album", photos=[approved()])
        everything = self.access_for(self.editor, PUBLISHING + " gallery:publish "
                                                   "gallery:unpublish")
        version = self.version(album.pk, everything)
        for name, arguments in (
                ("opal_gallery_prepare_album_publication",
                 {"album_id": album.pk, "album_version": version,
                  "approve_all_unapproved": True}),
                ("opal_gallery_prepare_album_unpublication", {"album_id": live.pk}),
                ("opal_gallery_publish_album", {"album_publication_request_id":
                                                "00000000-0000-0000-0000-000000000000",
                                                "confirmation_reference": "x"}),
                ("opal_gallery_unpublish_album", {"album_unpublication_request_id":
                                                  "00000000-0000-0000-0000-000000000000",
                                                  "confirmation_reference": "x"})):
            with self.subTest(tool=name):
                self.refused(name, arguments, access=everything)
        self.assertFalse(self.refresh(album).live)
        self.assertTrue(self.refresh(live).live)
        # The unapproved photograph is still unapproved.
        self.assertTrue(FieldPhoto.objects.filter(
            pk__in=[m.photo_id for m in service.draft_members(album)],
            approved_for_publication=False).exists())
        self.assertFalse(AlbumPublicationRequest.objects.exists())
        # What an editor can do, still works.
        self.ok("opal_gallery_update_album", {"album_id": album.pk, "album_version": version,
                                              "title_en": "Renamed"}, access=everything)


class Scenario09PermissionRevocation(Scenario):
    def test_scenario_9(self):
        album = self.make_album("Mid-workflow", photos=[approved()], publish=False)
        version = self.version(album.pk)
        self.editor.groups.clear()
        text = self.refused("opal_gallery_update_album", {"album_id": album.pk,
                                                          "album_version": version,
                                                          "title_en": "Too late"},
                            access=self.ed)
        self.assertIn("gallery permissions", text)
        # A publisher who loses the right between prepare and publish.
        summary = self.ok("opal_gallery_prepare_album_publication",
                          {"album_id": album.pk, "album_version": version}, access=self.pub)
        self.publisher.groups.remove(Group.objects.get(name=PUBLISHER))
        self.publisher.groups.add(Group.objects.get(name=EDITOR))
        self.refused("opal_gallery_publish_album",
                     {"album_publication_request_id": summary["album_publication_request_id"],
                      "confirmation_reference": summary["confirmation_reference"]},
                     access=self.pub)
        self.assertFalse(self.refresh(album).live)


class Scenario10FeatureFlagRollback(Scenario):
    def test_scenario_10(self):
        album_id, ids, _ = self.new_album_with_uploads(3, "قبل الإيقاف")
        self.publish(album_id)
        with self.settings(OPAL_MCP_ALBUMS_ENABLED=False):
            # Album tools: hidden and refused.
            self.assertFalse({"opal_gallery_list_albums", "opal_gallery_create_album"}
                             & self.listed(self.pub))
            self.refused("opal_gallery_list_albums", access=self.pub)
            # Photograph management: as it always was.
            batch = self.ok("opal_gallery_create_batch", {"title": "After rollback"},
                            access=self.ed)
            self.ok("opal_gallery_list_items", {"batch_id": batch["batch_id"]}, access=self.ed)
            self.ok("opal_gallery_categories", access=self.ed)
            published = self.ok("opal_gallery_list_published", {"page_size": 50},
                                access=self.pub)
            self.assertTrue(set(ids) <= {p["photo_id"] for p in published["photographs"]})
            # And what was published stays published.
            self.assertEqual(self.live_ids(album_id), ids)
            self.assertEqual(self.public_page(GalleryAlbumPage(pk=album_id)).status_code, 200)


class Scenario11SimultaneousEditing(Scenario):
    def test_scenario_11(self):
        album = self.make_album("Shared editing", photos=[approved(), approved()],
                                publish=False)
        version = self.version(album.pk)
        # Somebody saves the album in the Wagtail admin in between.
        in_admin = self.refresh(album).get_latest_revision_as_object()
        in_admin.title_en = "Renamed in the admin"
        in_admin.save_revision(user=self.publisher)
        text = self.refused("opal_gallery_update_album", {"album_id": album.pk,
                                                          "album_version": version,
                                                          "title_en": "Renamed over MCP"},
                            access=self.ed)
        self.assertIn("changed after you read it", text)
        self.assertEqual(service.draft_view(self.refresh(album))[0].title_en,
                         "Renamed in the admin")
        # Read again, change again: now it goes through, on top of the admin's change.
        self.ok("opal_gallery_set_album_cover",
                {"album_id": album.pk, "album_version": self.version(album.pk),
                 "photo_id": service.draft_members(self.refresh(album))[1].photo_id},
                access=self.ed)
        self.assertEqual(service.draft_view(self.refresh(album))[0].title_en,
                         "Renamed in the admin")


class Scenario12VisibilityDistinction(SharedTwoAlbums):
    def test_scenario_12(self):
        first, second, ids, standalone = self.two_albums()
        shared = ids[0]
        from core import visibility
        # 1. Membership: out of one album's draft, nothing else moves.
        self.ok("opal_gallery_remove_album_photos", {"album_id": second,
                                                     "album_version": self.version(second),
                                                     "photo_ids": [shared]}, access=self.ed)
        self.assertIn(shared, self.live_ids(second))
        self.assertIn(shared, self.live_ids(first))
        # 2. Its own gallery card: hidden in the admin, the albums still show it.
        FieldPhoto.objects.filter(pk=standalone.pk).update(show_in_feed=False)
        self.assertFalse(visibility.feed_photos().filter(pk=standalone.pk).exists())
        self.assertTrue(visibility.is_visible_anywhere(FieldPhoto.objects.get(pk=standalone.pk)))
        # 3. Global photograph unpublication: gone from every album, albums stay published.
        everything = self.access_for(self.publisher, PUBLISHING + " gallery:unpublish")
        with self.settings(OPAL_MCP_UNPUBLICATION_ENABLED=True):
            summary = self.ok("opal_gallery_prepare_unpublication", {"photo_ids": [shared]},
                              access=everything)
            self.ok("opal_gallery_unpublish", {
                "unpublication_request_id": summary["unpublication_request_id"],
                "confirmation_reference": summary["confirmation_reference"]},
                access=everything)
        self.assertFalse(visibility.is_visible_anywhere(FieldPhoto.objects.get(pk=shared)))
        self.assertTrue(GalleryAlbumPage.objects.get(pk=first).live)
        self.assertTrue(GalleryAlbumPage.objects.get(pk=second).live)
        # 4. Album unpublication: the album goes, its photographs keep their approval.
        self.unpublish(first)
        self.assertFalse(GalleryAlbumPage.objects.get(pk=first).live)
        self.assertTrue(all(FieldPhoto.objects.get(pk=pk).approved_for_publication
                            for pk in ids[1:]))
        self.assertTrue(GalleryAlbumPage.objects.get(pk=second).live)


class Scenario13MaterialImpactChange(SharedTwoAlbums):
    def test_scenario_13_publication(self):
        album_id = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Pending"},
                           access=self.ed)["album_id"]
        waiting, other = unapproved(), approved()
        self.ok("opal_gallery_add_album_photos", {"album_id": album_id,
                                                  "album_version": self.version(album_id),
                                                  "photo_ids": [waiting.pk, other.pk]},
                access=self.ed)
        cases = {
            "revision": lambda: self.ok("opal_gallery_set_album_cover", {
                "album_id": album_id, "album_version": self.version(album_id),
                "photo_id": other.pk}, access=self.ed),
            "photograph": lambda: FieldPhoto.objects.filter(pk=waiting.pk).update(
                alt_en="Something else entirely, written later."),
            "shared placement": lambda: self.make_album("Now shares it",
                                                        photos=[approved(), waiting]),
        }
        for label, change in cases.items():
            with self.subTest(change=label):
                summary = self.ok("opal_gallery_prepare_album_publication",
                                  {"album_id": album_id,
                                   "album_version": self.version(album_id, self.pub),
                                   "approve_photo_ids": [waiting.pk]}, access=self.pub)
                change()
                text = self.refused("opal_gallery_publish_album", {
                    "album_publication_request_id": summary["album_publication_request_id"],
                    "confirmation_reference": summary["confirmation_reference"]},
                    access=self.pub)
                self.assertIn("Nothing was changed", text)
                self.assertFalse(GalleryAlbumPage.objects.get(pk=album_id).live)
                self.assertFalse(FieldPhoto.objects.get(pk=waiting.pk).approved_for_publication)

    def test_scenario_13_unpublication(self):
        first, second, ids, _ = self.two_albums()
        summary = self.ok("opal_gallery_prepare_album_unpublication", {"album_id": first},
                          access=self.pub)
        # The other album stops showing a shared photograph: what "leaves the site" changes.
        self.unpublish(second)
        text = self.refused("opal_gallery_unpublish_album", {
            "album_unpublication_request_id": summary["album_unpublication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]}, access=self.pub)
        self.assertIn("Nothing was changed", text)
        self.assertTrue(GalleryAlbumPage.objects.get(pk=first).live)


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"], **ALL_ON)
class Scenario14SafePreparation(TransactionTestCase):
    """Autocommit: no transaction around the request, as in production without ATOMIC_REQUESTS."""

    def setUp(self):
        from core.models import field_gallery_collection
        restore_wagtail_roots()
        call_command("seed_site", verbosity=0)
        field_gallery_collection(create=True)
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Field gallery", live=False)
        HomePage.objects.get().add_child(instance=gallery)
        gallery.save_revision().publish()
        call_command("gallery_permissions", "--apply", stdout=StringIO())
        self.publisher = get_user_model().objects.create_user("pub-s14", password="x")
        self.publisher.groups.add(Group.objects.get(name=PUBLISHER))
        client, _ = OAuthClient.register(name="Claude", redirect_uris=["https://c.example/cb"])
        _t, self.access, _r = AccessToken.issue(client=client, user=self.publisher,
                                                scope=PUBLISHING, audience=f"{BASE}/mcp")
        self.waiting, self.shown = unapproved(), approved(show_in_feed=True)
        self.draft = self.album(gallery, "Draft", [self.waiting], publish=False)
        self.live = self.album(gallery, "Live", [self.shown], publish=True)

    def album(self, gallery, title, photos, publish):
        page = GalleryAlbumPage(title=title, title_en=title, live=False, show_on_homepage=True)
        ContentPage.objects.get(pk=gallery.pk).add_child(instance=page)
        for index, each in enumerate(photos):
            page.items.add(GalleryAlbumItem(photo=each, sort_order=index))
        page.save()
        revision = page.save_revision()
        if publish:
            revision.publish()
        return GalleryAlbumPage.objects.get(pk=page.pk)

    def call(self, name, arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}
        response = self.client.post("/mcp", data=json.dumps(body),
                                    content_type="application/json",
                                    HTTP_ACCEPT="application/json, text/event-stream",
                                    HTTP_MCP_PROTOCOL_VERSION="2025-06-18",
                                    HTTP_AUTHORIZATION=f"Bearer {self.access}")
        result = response.json()["result"]
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def test_scenario_14(self):
        from core.albums import homepage_cards
        cards = [(c.kind, c.pk) for c in homepage_cards()]
        self.call("opal_gallery_prepare_album_publication", {
            "album_id": self.draft.pk, "album_version": service.version_of(self.draft),
            "approve_photo_ids": [self.waiting.pk]})
        self.call("opal_gallery_prepare_album_unpublication", {"album_id": self.live.pk})
        self.assertFalse(GalleryAlbumPage.objects.get(pk=self.draft.pk).live)
        self.assertTrue(GalleryAlbumPage.objects.get(pk=self.live.pk).live)
        self.assertFalse(FieldPhoto.objects.get(pk=self.waiting.pk).approved_for_publication)
        self.assertEqual(GalleryAlbumItem.objects.filter(album_id=self.draft.pk).count(), 1)
        self.assertEqual([(c.kind, c.pk) for c in homepage_cards()], cards)


class Scenario15ExistingConnectorCompatibility(Scenario):
    def test_scenario_15(self):
        old = self.access_for(self.publisher, GALLERY)
        album = self.make_album("Existing", photos=[approved()], publish=False)
        # Existing capabilities.
        batch = self.ok("opal_gallery_create_batch", {"title": "Old connector"}, access=old)
        self.ok("opal_gallery_batch_status", {"batch_id": batch["batch_id"]}, access=old)
        self.ok("opal_gallery_categories", access=old)
        self.ok("opal_gallery_list_published", {}, access=old)
        # New album mutations: not listed, and 403 if called anyway.
        listed = self.listed(old)
        for name, arguments in (
                ("opal_gallery_create_album", {"request_key": new_key(), "title_en": "No"}),
                ("opal_gallery_update_album", {"album_id": album.pk, "album_version": "r1",
                                               "title_en": "No"}),
                ("opal_gallery_add_album_photos", {"album_id": album.pk,
                                                   "album_version": "r1",
                                                   "photo_ids": [1]}),
                ("opal_gallery_prepare_album_publication", {"album_id": album.pk,
                                                            "album_version": "r1"})):
            with self.subTest(tool=name):
                self.assertNotIn(name, listed)
                response = self.rpc("tools/call", {"name": name, "arguments": arguments},
                                    access=old)
                self.assertEqual(response.status_code, 403)
        self.assertIn("albums:write", self.refused("opal_gallery_create_batch",
                                                   {"album_id": album.pk}, access=old))
        self.assertEqual(self.refresh(album).title_en, "Existing")


class PlacementRegressionTests(Scenario):
    """Placing a batch over several calls (found in review)."""

    def batch_of_three(self):
        album_id = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Three"},
                           access=self.ed)["album_id"]
        batch, token = self.start_upload(album_id)
        self.browser_upload(self.editor, batch.uuid, token,
                            [("a.jpg", (200, 10, 10), 0), ("b.jpg", (10, 200, 10), 1),
                             ("c.jpg", (10, 10, 200), 2)])
        return album_id, batch, list(batch.items.order_by("position"))

    def place(self, album_id, batch, **extra):
        return self.ok("opal_gallery_add_album_photos",
                       {"album_id": album_id, "album_version": self.version(album_id),
                        "batch_id": str(batch.uuid), **extra}, access=self.ed)

    def test_a_photograph_removed_by_an_editor_is_not_put_back(self):
        album_id, batch, (a, b, c) = self.batch_of_three()
        self.describe(batch, only={a.pk, c.pk})
        placed = self.place(album_id, batch)["photo_ids_in_order"]
        self.ok("opal_gallery_remove_album_photos",
                {"album_id": album_id, "album_version": self.version(album_id),
                 "photo_ids": [placed[1]]}, access=self.ed)
        self.describe(batch, only={b.pk})
        final = self.place(album_id, batch)
        self.assertNotIn(placed[1], final["photo_ids_in_order"])
        self.assertEqual(len(final["photo_ids_in_order"]), 2)
        self.assertTrue(any(r["status"] == "already_added_before" for r in final["placed"]))
        # Named explicitly, it does go back.
        again = self.place(album_id, batch, item_ids=[str(c.uuid)])
        self.assertIn(placed[1], again["photo_ids_in_order"])

    def test_named_items_go_between_their_batch_neighbours(self):
        album_id, batch, (a, b, c) = self.batch_of_three()
        self.describe(batch, only={a.pk, c.pk})
        self.place(album_id, batch)
        self.describe(batch, only={b.pk})
        final = self.place(album_id, batch, item_ids=[str(b.uuid)])
        photos = FieldPhoto.objects.in_bulk(final["photo_ids_in_order"])
        self.assertEqual([photos[pk].title_en for pk in final["photo_ids_in_order"]],
                         ["Unit 1", "Unit 2", "Unit 3"])

    def test_a_conflicting_album_change_does_not_lose_the_placed_photographs(self):
        album_id, batch, items = self.batch_of_three()
        self.describe(batch)
        stale = self.version(album_id)
        self.ok("opal_gallery_update_album", {"album_id": album_id, "album_version": stale,
                                              "title_en": "Renamed"}, access=self.ed)
        self.refused("opal_gallery_add_album_photos",
                     {"album_id": album_id, "album_version": stale,
                      "batch_id": str(batch.uuid)}, access=self.ed)
        self.assertEqual(batch.items.filter(added_to_album=True).count(), 0)
        final = self.place(album_id, batch)
        self.assertEqual(len(final["photo_ids_in_order"]), 3)

    def test_a_placed_item_cannot_be_published_or_rejected_from_the_batch(self):
        album_id, batch, (a, _b, _c) = self.batch_of_three()
        self.describe(batch, only={a.pk})
        self.place(album_id, batch)
        a.refresh_from_db()
        self.assertEqual(a.status, PhotoBatchItem.PLACED)
        with self.assertRaises(ValueError):
            a.publish(self.publisher)
        with self.assertRaises(ValueError):
            a.reject(self.publisher)
        self.assertFalse(FieldPhoto.objects.get(pk=a.published_photo_id)
                         .approved_for_publication)
