"""Album management through the real MCP endpoint: OAuth tokens, scopes, flags, JSON-RPC.

These are simulated client journeys -- the test client posts JSON-RPC to /mcp exactly as a
connector would. They are not, and are not reported as, acceptance testing with a real ChatGPT
or Claude client.
"""
from __future__ import annotations

import json
import re
from unittest import mock

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import FieldPhoto, GalleryAlbumPage
from sitemcp import oauth
from sitemcp.models import AlbumPublicationRequest, PhotoBatch, PhotoBatchItem
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_attachments import FakeResponse, public_dns
from sitemcp.tests.test_batches import photo_bytes, upload_file

from .albums_base import ALL_ON, AlbumsTestCase, approved, unapproved, new_key

BASE = "https://new.opal-galaxy.com"
GALLERY = "gallery:read gallery:write"
ALBUMS = f"{GALLERY} albums:read albums:write"
PUBLISHING = f"{ALBUMS} albums:publish albums:unpublish"

ALBUM_READ_TOOLS = {"opal_gallery_list_albums", "opal_gallery_get_album",
                    "opal_gallery_get_album_preview", "opal_gallery_search_media",
                    "opal_gallery_list_batches"}
ALBUM_WRITE_TOOLS = {"opal_gallery_create_album", "opal_gallery_update_album",
                     "opal_gallery_add_album_photos", "opal_gallery_remove_album_photos",
                     "opal_gallery_reorder_album_photos", "opal_gallery_set_album_cover"}
ALBUM_PUBLISH_TOOLS = {"opal_gallery_prepare_album_publication", "opal_gallery_publish_album"}
ALBUM_UNPUBLISH_TOOLS = {"opal_gallery_prepare_album_unpublication",
                         "opal_gallery_unpublish_album"}
ALL_ALBUM_TOOLS = (ALBUM_READ_TOOLS | ALBUM_WRITE_TOOLS | ALBUM_PUBLISH_TOOLS
                   | ALBUM_UNPUBLISH_TOOLS)


@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"], **ALL_ON)
class AlbumMcpTestCase(AlbumsTestCase):
    def setUp(self):
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])

    def access_for(self, user, scope):
        _token, access, _refresh = AccessToken.issue(client=self.oauth_client, user=user,
                                                     scope=scope, audience=f"{BASE}/mcp")
        return access

    def rpc(self, method, params=None, *, access):
        body = {"jsonrpc": "2.0", "method": method, "id": 1}
        if params is not None:
            body["params"] = params
        return self.client.post("/mcp", data=json.dumps(body), content_type="application/json",
                                HTTP_ACCEPT="application/json, text/event-stream",
                                HTTP_MCP_PROTOCOL_VERSION="2025-06-18",
                                HTTP_AUTHORIZATION=f"Bearer {access}")

    def call(self, name, arguments=None, *, access):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments or {}},
                            access=access)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["result"]

    def ok(self, name, arguments=None, *, access):
        result = self.call(name, arguments, access=access)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def refused(self, name, arguments=None, *, access) -> str:
        result = self.call(name, arguments, access=access)
        self.assertTrue(result.get("isError"), result)
        return result["content"][0]["text"]

    def listed(self, access):
        return {t["name"] for t in self.rpc("tools/list", access=access).json()["result"]["tools"]}


# ---------------------------------------------------------------- scopes and flags
class ScopeAndFlagTests(AlbumMcpTestCase):
    def test_an_existing_grant_sees_no_album_tool(self):
        """Tokens issued before this phase carry gallery scopes only, and gain nothing."""
        self.assertFalse(self.listed(self.access_for(self.publisher, GALLERY)) & ALL_ALBUM_TOOLS)

    def test_each_scope_shows_its_own_tools(self):
        drafting = self.listed(self.access_for(self.editor, ALBUMS))
        self.assertTrue(ALBUM_READ_TOOLS | ALBUM_WRITE_TOOLS <= drafting)
        self.assertFalse(drafting & (ALBUM_PUBLISH_TOOLS | ALBUM_UNPUBLISH_TOOLS))
        everything = self.listed(self.access_for(self.publisher, PUBLISHING))
        self.assertTrue(ALL_ALBUM_TOOLS <= everything)

    @override_settings(OPAL_MCP_ALBUMS_ENABLED=False)
    def test_flag_off_hides_and_refuses(self):
        access = self.access_for(self.publisher, PUBLISHING)
        self.assertFalse(self.listed(access) & ALL_ALBUM_TOOLS)
        self.assertIn("OPAL_MCP_ALBUMS_ENABLED",
                      self.refused("opal_gallery_list_albums", access=access))
        self.assertIn("OPAL_MCP_ALBUMS_ENABLED",
                      self.refused("opal_gallery_create_album", {"request_key": new_key(), "title_en": "X"},
                                   access=access))

    def test_a_missing_scope_is_403(self):
        access = self.access_for(self.publisher, GALLERY)
        response = self.rpc("tools/call", {"name": "opal_gallery_list_albums", "arguments": {}},
                            access=access)
        self.assertEqual(response.status_code, 403)
        drafting = self.access_for(self.publisher, ALBUMS)
        response = self.rpc("tools/call", {"name": "opal_gallery_prepare_album_publication",
                                           "arguments": {"album_id": 1, "album_version": "r1"}},
                            access=drafting)
        self.assertEqual(response.status_code, 403)

    def test_an_editor_holding_the_publish_scope_is_still_refused(self):
        """The scope is necessary, never sufficient: Wagtail's permission decides."""
        album = self.make_album("Editor's", photos=[approved()], publish=False)
        access = self.access_for(self.editor, PUBLISHING)
        version = self.ok("opal_gallery_get_album", {"album_id": album.pk},
                          access=access)["version"]
        text = self.refused("opal_gallery_prepare_album_publication",
                            {"album_id": album.pk, "album_version": version}, access=access)
        self.assertIn("cannot publish", text)
        self.assertFalse(self.refresh(album).live)

    def test_an_unexpected_argument_is_refused(self):
        access = self.access_for(self.editor, ALBUMS)
        self.assertIn("Unexpected", self.refused("opal_gallery_list_albums",
                                                 {"owner": "someone"}, access=access))

    def test_create_batch_into_an_album_needs_albums_write(self):
        album = self.make_album("Target", publish=False)
        text = self.refused("opal_gallery_create_batch", {"album_id": album.pk},
                            access=self.access_for(self.editor, GALLERY))
        self.assertIn("albums:write", text)
        made = self.ok("opal_gallery_create_batch", {"album_id": album.pk},
                       access=self.access_for(self.editor, ALBUMS))
        self.assertEqual(made["album_id"], album.pk)
        self.assertEqual(PhotoBatch.objects.get(uuid=made["batch_id"]).album_id, album.pk)

    @override_settings(OPAL_MCP_ALBUMS_ENABLED=False)
    def test_create_batch_into_an_album_is_refused_when_off(self):
        album = self.make_album("Target", publish=False)
        self.refused("opal_gallery_create_batch", {"album_id": album.pk},
                     access=self.access_for(self.editor, ALBUMS))

    def test_create_batch_without_an_album_is_unchanged(self):
        made = self.ok("opal_gallery_create_batch", {"title": "Plain"},
                       access=self.access_for(self.editor, GALLERY))
        self.assertNotIn("album_id", made)


# ---------------------------------------------------------------- the journeys
class UploadIntoAlbumJourneyTests(AlbumMcpTestCase):
    """Create an album, upload into it in the browser, describe, place, publish."""

    def upload_in_browser(self, batch_id, token, files):
        """The real upload endpoint, as the page's script calls it: one request per file."""
        self.client.force_login(self.editor)
        session = self.client.session
        session[f"batch-token:{batch_id}"] = token
        session.save()
        answers = []
        for name, colour, position in files:
            answers.append(self.client.post(
                reverse("sitemcp_upload_file", args=[batch_id]),
                {"file": upload_file(name, colour=colour), "position": str(position)}))
        return answers

    def describe(self, batch):
        category = self.gallery_category()
        for index, item in enumerate(batch.items.order_by("position", "pk"), start=1):
            PhotoBatchItem.objects.filter(pk=item.pk).update(
                status=PhotoBatchItem.READY, title_en=f"Rooftop unit {index}",
                title_ar="وحدة على السطح", alt_en="A rooftop condensing unit on a roof.",
                alt_ar="وحدة تكثيف على سطح المبنى.", category=category)

    def gallery_category(self):
        from core.models import GalleryCategory
        return GalleryCategory.objects.get_or_create(
            slug="installations", defaults={"name_en": "Installations",
                                            "name_ar": "التركيبات"})[0]

    def test_the_whole_journey(self):
        editor = self.access_for(self.editor, ALBUMS)
        made = self.ok("opal_gallery_create_album", {"title_ar": "مشروع المبرد",
                                                     "request_key": "k1"}, access=editor)
        album_id = made["album_id"]
        batch_made = self.ok("opal_gallery_create_batch", {"album_id": album_id},
                             access=editor)
        batch = PhotoBatch.objects.get(uuid=batch_made["batch_id"])
        token = re.search(r"\?t=(.+)$", batch_made["upload_url"]).group(1)
        batch.confirm_privacy(self.editor)

        # Chosen in the order first, second, third; the second fails and is retried last.
        answers = self.upload_in_browser(batch.uuid, token, [
            ("first.jpg", (200, 10, 10), 0), ("third.jpg", (10, 10, 200), 2),
            ("second.jpg", (10, 200, 10), 1)])
        self.assertTrue(all(a.json()["ok"] for a in answers))
        self.assertEqual(answers[-1].json()["count"], 3)
        # A retry of a photograph whose answer was lost: a success, and no second copy.
        again = self.upload_in_browser(batch.uuid, token, [("third.jpg", (10, 10, 200), 2)])
        self.assertTrue(again[0].json()["ok"])
        self.assertTrue(again[0].json()["duplicate"])
        self.assertEqual(batch.items.count(), 3)
        self.assertEqual([i.original_name for i in batch.items.order_by("position", "pk")],
                         ["first.jpg", "second.jpg", "third.jpg"])

        self.describe(batch)
        version = self.ok("opal_gallery_get_album", {"album_id": album_id},
                          access=editor)["version"]
        placed = self.ok("opal_gallery_add_album_photos",
                         {"album_id": album_id, "album_version": version,
                          "batch_id": str(batch.uuid)}, access=editor)
        self.assertEqual(len(placed["photo_ids_in_order"]), 3)
        photos = [FieldPhoto.objects.get(pk=pk) for pk in placed["photo_ids_in_order"]]
        self.assertEqual([p.title_en for p in photos],
                         ["Rooftop unit 1", "Rooftop unit 2", "Rooftop unit 3"])
        for photo in photos:
            self.assertFalse(photo.approved_for_publication)
            self.assertFalse(photo.show_in_feed)

        # The same call again, with the now-stale version, after a lost answer.
        retried = self.ok("opal_gallery_add_album_photos",
                          {"album_id": album_id, "album_version": version,
                           "batch_id": str(batch.uuid)}, access=editor)
        self.assertFalse(retried["changed"])
        self.assertEqual(FieldPhoto.objects.filter(
            pk__in=placed["photo_ids_in_order"]).count(), 3)
        self.assertEqual(FieldPhoto.objects.filter(title_en__startswith="Rooftop unit").count(),
                         3)
        items = self.ok("opal_gallery_list_items", {"batch_id": str(batch.uuid)},
                        access=editor)["items"]
        self.assertTrue(all(i["status"] == "placed" and not i["published"]
                            and i["in_media_library"] for i in items))

        # An editor cannot publish; a publisher can, approving exactly what they name.
        publisher = self.access_for(self.publisher, PUBLISHING)
        detail = self.ok("opal_gallery_get_album", {"album_id": album_id}, access=publisher)
        self.assertEqual(len(detail["unapproved_photo_ids"]), 3)
        summary = self.ok("opal_gallery_prepare_album_publication",
                          {"album_id": album_id, "album_version": detail["version"],
                           "approve_photo_ids": detail["unapproved_photo_ids"]},
                          access=publisher)
        self.assertFalse(self.refresh(GalleryAlbumPage(pk=album_id)).live)
        result = self.ok("opal_gallery_publish_album",
                         {"album_publication_request_id":
                          summary["album_publication_request_id"],
                          "confirmation_reference": summary["confirmation_reference"]},
                         access=publisher)
        self.assertTrue(result["published"])
        self.assertTrue(result["public"])
        self.assertIn("/ar/", result["public_url_ar"])
        for photo in photos:
            photo.refresh_from_db()
            self.assertTrue(photo.approved_for_publication)
            self.assertFalse(photo.show_in_feed)
        # Replay: the same answer, nothing done twice.
        replay = self.ok("opal_gallery_publish_album",
                         {"album_publication_request_id":
                          summary["album_publication_request_id"],
                          "confirmation_reference": summary["confirmation_reference"]},
                         access=publisher)
        self.assertTrue(replay["idempotent_replay"])
        record = AlbumPublicationRequest.objects.get(uuid=summary["album_publication_request_id"])
        self.assertEqual(record.oauth_client_id, self.oauth_client.pk)

    def test_the_request_is_bound_to_the_oauth_client(self):
        album = self.make_album("Bound", photos=[approved()], publish=False)
        publisher = self.access_for(self.publisher, PUBLISHING)
        version = self.ok("opal_gallery_get_album", {"album_id": album.pk},
                          access=publisher)["version"]
        summary = self.ok("opal_gallery_prepare_album_publication",
                          {"album_id": album.pk, "album_version": version}, access=publisher)
        other, _ = OAuthClient.register(name="Other", redirect_uris=["https://x.example/cb"])
        _t, elsewhere, _r = AccessToken.issue(client=other, user=self.publisher,
                                              scope=PUBLISHING, audience=f"{BASE}/mcp")
        text = self.refused("opal_gallery_publish_album",
                            {"album_publication_request_id":
                             summary["album_publication_request_id"],
                             "confirmation_reference": summary["confirmation_reference"]},
                            access=elsewhere)
        self.assertIn("different connection", text)
        self.assertFalse(self.refresh(album).live)


class AttachmentIntoAlbumTests(AlbumMcpTestCase):
    def setUp(self):
        super().setUp()
        self.album = self.make_album("Attached", publish=False)
        self.access = self.access_for(self.editor, ALBUMS)
        made = self.ok("opal_gallery_create_batch", {"album_id": self.album.pk},
                       access=self.access)
        self.batch = PhotoBatch.objects.get(uuid=made["batch_id"])
        self.batch.confirm_privacy(self.editor)

    def attach(self, body, position=None):
        arguments = {"batch_id": str(self.batch.uuid),
                     "file": {"download_url": "https://files.example.com/a?sig=s",
                              "file_id": "file_1", "mime_type": "image/jpeg",
                              "file_name": "a.jpg"}}
        if position is not None:
            arguments["position"] = position
        with mock.patch("requests.get", return_value=FakeResponse(
                headers={"Content-Type": "image/jpeg"}, body=body)), \
                mock.patch("socket.getaddrinfo", side_effect=public_dns):
            return self.call("opal_gallery_upload_attachment", arguments, access=self.access)

    @override_settings(OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=True,
                       OPAL_MCP_ATTACHMENT_HOSTS="files.example.com")
    def test_order_and_a_retried_attachment(self):
        first, second = photo_bytes(colour=(200, 0, 0)), photo_bytes(colour=(0, 0, 200))
        self.assertFalse(self.attach(second, position=2).get("isError"))
        self.assertFalse(self.attach(first, position=1).get("isError"))
        retried = self.attach(second, position=2)
        self.assertFalse(retried.get("isError"), retried)
        self.assertTrue(retried["structuredContent"]["already_uploaded"])
        self.assertEqual(self.batch.items.count(), 2)
        self.assertEqual([i.position for i in self.batch.items.order_by("position")], [0, 1])

    @override_settings(OPAL_MCP_ATTACHMENT_UPLOAD_ENABLED=True,
                       OPAL_MCP_ATTACHMENT_HOSTS="files.example.com")
    def test_privacy_is_still_required(self):
        fresh = self.ok("opal_gallery_create_batch", {"album_id": self.album.pk},
                        access=self.access)
        self.batch = PhotoBatch.objects.get(uuid=fresh["batch_id"])
        result = self.attach(photo_bytes())
        self.assertTrue(result.get("isError"))
        self.assertIn("privacy", result["content"][0]["text"])


class PreviewTests(AlbumMcpTestCase):
    def test_several_images_at_once_and_bounded(self):
        members = [approved() for _ in range(8)]
        album = self.make_album("Previewed", photos=members, publish=False)
        result = self.call("opal_gallery_get_album_preview", {"album_id": album.pk},
                           access=self.access_for(self.editor, ALBUMS))
        images = [c for c in result["content"] if c["type"] == "image"]
        self.assertEqual(len(images), 6)
        data = result["structuredContent"]
        self.assertEqual([p["photo_id"] for p in data["previews"]],
                         [m.pk for m in members[:6]])
        self.assertEqual(data["next_offset"], 6)
        self.assertNotIn("http", json.dumps(data["previews"]))
        self.assertNotIn("_images", data)

    def test_only_the_albums_own_photographs(self):
        album = self.make_album("Mine", photos=[approved()], publish=False)
        outsider = approved()
        text = self.refused("opal_gallery_get_album_preview",
                            {"album_id": album.pk, "photo_ids": [outsider.pk]},
                            access=self.access_for(self.editor, ALBUMS))
        self.assertIn("not in this album", text)

    @override_settings(OPAL_MCP_IMAGE_PREVIEW_ENABLED=False)
    def test_previews_off_is_refused(self):
        album = self.make_album("Mine", photos=[approved()], publish=False)
        self.assertIn("OPAL_MCP_IMAGE_PREVIEW_ENABLED",
                      self.refused("opal_gallery_get_album_preview", {"album_id": album.pk},
                                   access=self.access_for(self.editor, ALBUMS)))


class FourOperationsTests(AlbumMcpTestCase):
    """Removing from one album, unpublishing a photograph, unpublishing an album and hiding a
    photograph's own card are four different things, and each does only its own."""

    def test_removing_from_one_album_changes_nothing_else(self):
        shared = approved(show_in_feed=True)
        kept = self.make_album("Kept", photos=[shared, approved()])
        album = self.make_album("Edited", photos=[shared, approved()])
        access = self.access_for(self.editor, ALBUMS)
        version = self.ok("opal_gallery_get_album", {"album_id": album.pk},
                          access=access)["version"]
        result = self.ok("opal_gallery_remove_album_photos",
                         {"album_id": album.pk, "album_version": version,
                          "photo_ids": [shared.pk]}, access=access)
        self.assertIn("this album's draft only", result["scope_note"])
        shared.refresh_from_db()
        self.assertTrue(shared.approved_for_publication)
        self.assertTrue(shared.show_in_feed)
        from sitemcp import albums
        self.assertIn(shared.pk, [m.photo_id for m in albums.live_members(self.refresh(kept))])
        # Even this album still shows it until its draft is published.
        self.assertIn(shared.pk, [m.photo_id for m in albums.live_members(self.refresh(album))])

    def test_unpublishing_an_album_leaves_photographs_and_other_albums(self):
        shared = approved()
        other = self.make_album("Other", photos=[shared])
        album = self.make_album("Going", photos=[shared, approved()])
        access = self.access_for(self.publisher, PUBLISHING)
        summary = self.ok("opal_gallery_prepare_album_unpublication", {"album_id": album.pk},
                          access=access)
        self.assertEqual([p["photo_id"] for p in summary["photos_still_visible_elsewhere"]],
                         [shared.pk])
        self.ok("opal_gallery_unpublish_album",
                {"album_unpublication_request_id": summary["album_unpublication_request_id"],
                 "confirmation_reference": summary["confirmation_reference"]}, access=access)
        self.assertFalse(self.refresh(album).live)
        self.assertTrue(self.refresh(other).live)
        self.assertTrue(FieldPhoto.objects.get(pk=shared.pk).approved_for_publication)

    def test_a_photograph_unpublication_request_cannot_run_an_album_one(self):
        album = self.make_album("Album", photos=[approved()])
        access = self.access_for(self.publisher, PUBLISHING + " gallery:unpublish")
        summary = self.ok("opal_gallery_prepare_album_unpublication", {"album_id": album.pk},
                          access=access)
        result = self.call("opal_gallery_unpublish", {
            "unpublication_request_id": summary["album_unpublication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]}, access=access)
        self.assertTrue(result.get("isError"))
        self.assertTrue(self.refresh(album).live)


class ContinuityTests(AlbumMcpTestCase):
    def test_a_new_conversation_finds_unfinished_work(self):
        access = self.access_for(self.editor, ALBUMS)
        made = self.ok("opal_gallery_create_album", {"request_key": new_key(), "title_en": "Half done"}, access=access)
        batch = self.ok("opal_gallery_create_batch", {"album_id": made["album_id"]},
                        access=access)
        # A new conversation: a new token, nothing carried over but the account.
        later = self.access_for(self.editor, ALBUMS)
        unfinished = self.ok("opal_gallery_list_albums", {"state": "unfinished"}, access=later)
        self.assertIn(made["album_id"], [a["album_id"] for a in unfinished["albums"]])
        batches = self.ok("opal_gallery_list_batches", {"album_id": made["album_id"]},
                          access=later)
        self.assertIn(batch["batch_id"], [b["batch_id"] for b in batches["batches"]])
        detail = self.ok("opal_gallery_get_album", {"album_id": made["album_id"]}, access=later)
        self.assertEqual(detail["upload_batches"][0]["batch_id"], batch["batch_id"])
        self.assertTrue(detail["next_actions"])


class QueryCountTests(AlbumMcpTestCase):
    """Measured through real JSON-RPC calls. The count must not grow with the album."""

    def queries(self, name, arguments, access):
        with CaptureQueriesContext(connection) as captured:
            self.ok(name, arguments, access=access)
        return len(captured)

    def build(self, size, shared):
        own = [approved() for _ in range(size - len(shared))]
        return self.make_album(f"Big {size}", photos=shared + own)

    def test_reads_are_flat_in_album_size(self):
        shared = [approved() for _ in range(10)]
        self.make_album("Sharing", photos=shared)          # shared photographs, another album
        small = self.build(60, shared)
        large = self.build(90, shared)
        access = self.access_for(self.editor, ALBUMS)
        # One call first, so a cache warmed by the first request is not counted against one size.
        self.ok("opal_gallery_list_albums", {}, access=access)
        for name, arguments in (
                ("opal_gallery_get_album", lambda a: {"album_id": a.pk, "limit": 100}),
                ("opal_gallery_search_media", lambda a: {"album_id": a.pk, "page_size": 50}),
                ("opal_gallery_list_albums", lambda a: {"page_size": 50})):
            with self.subTest(tool=name):
                at_60 = self.queries(name, arguments(small), access)
                at_90 = self.queries(name, arguments(large), access)
                self.assertEqual(at_60, at_90, f"{name}: {at_60} queries at 60, {at_90} at 90")
                self.assertLess(at_90, 60, f"{name}: {at_90} queries")

    def test_preparing_publication_is_flat_in_album_size(self):
        shared = [approved() for _ in range(10)]
        self.make_album("Sharing", photos=shared)
        access = self.access_for(self.publisher, PUBLISHING)
        self.ok("opal_gallery_list_albums", {}, access=access)
        counts = []
        for size in (60, 90):
            album = self.build(size, shared)
            from sitemcp import albums
            albums.update_album(self.publisher, album.pk,
                                album_version=albums.version_of(album), featured=True)
            album = self.refresh(album)
            counts.append(self.queries("opal_gallery_prepare_album_publication",
                                       {"album_id": album.pk,
                                        "album_version": albums.version_of(album)}, access))
        self.assertEqual(counts[0], counts[1], counts)


# ---------------------------------------------------------------- consent
@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"], **ALL_ON)
class ConsentTests(AlbumsTestCase):
    def setUp(self):
        self.oauth_client, _ = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"])

    def query(self):
        return {"client_id": self.oauth_client.client_id,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "response_type": "code", "code_challenge": "x" * 43,
                "code_challenge_method": "S256", "state": "s",
                "scope": "gallery:read gallery:write albums:read albums:write albums:publish"}

    def page(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("sitemcp_oauth_authorize"), self.query()).content.decode()

    def grant(self, user, **boxes):
        from urllib.parse import urlencode
        from sitemcp.oauth import AuthorizationCode
        self.client.force_login(user)
        self.client.post(f"{reverse('sitemcp_oauth_authorize')}?{urlencode(self.query())}",
                         {"decision": "allow", **boxes})
        return AuthorizationCode.objects.order_by("-pk").first().scope.split()

    def test_asking_for_album_scopes_gets_none_without_a_box(self):
        granted = self.grant(self.publisher)
        self.assertEqual(set(granted), {"gallery:read", "gallery:write"})

    def test_the_album_box_grants_read_and_write(self):
        granted = self.grant(self.editor, grant_albums="yes")
        self.assertEqual(set(granted) & set(oauth.ALBUM_SCOPES),
                         {"albums:read", "albums:write"})

    def test_an_editor_is_not_offered_album_publishing(self):
        page = self.page(self.editor)
        self.assertIn("grant_albums", page)
        self.assertNotIn("grant_album_publish", page)
        granted = self.grant(self.editor, grant_albums="yes", grant_album_publish="yes")
        self.assertNotIn("albums:publish", granted)

    def test_a_publisher_is_offered_both_and_each_is_its_own(self):
        page = self.page(self.publisher)
        self.assertIn("grant_album_publish", page)
        self.assertIn("grant_album_unpublish", page)
        granted = self.grant(self.publisher, grant_albums="yes", grant_album_publish="yes")
        self.assertIn("albums:publish", granted)
        self.assertNotIn("albums:unpublish", granted)

    def test_the_publish_box_needs_the_album_box(self):
        granted = self.grant(self.publisher, grant_album_publish="yes")
        self.assertFalse(set(granted) & set(oauth.ALBUM_SCOPES))

    @override_settings(OPAL_MCP_ALBUMS_ENABLED=False)
    def test_nothing_is_offered_when_off(self):
        self.assertNotIn("grant_albums", self.page(self.publisher))
        self.assertFalse(set(self.grant(self.publisher, grant_albums="yes"))
                         & set(oauth.ALBUM_SCOPES))

    @override_settings(OPAL_GALLERY_ALBUMS_ENABLED=False)
    def test_album_publishing_is_not_offered_while_albums_are_off_for_visitors(self):
        page = self.page(self.publisher)
        self.assertIn("grant_albums", page)
        self.assertNotIn("grant_album_publish", page)


# ---------------------------------------------------------------- the flag matrix
class FlagMatrixTests(AlbumMcpTestCase):
    """Every combination of the five flags album management interacts with, and what each one
    allows. The documented matrix in docs/mcp-albums.md is this test, written out."""

    FLAGS = ("OPAL_MCP_ALBUMS_ENABLED", "OPAL_GALLERY_ALBUMS_ENABLED",
             "OPAL_MCP_PUBLICATION_ENABLED", "OPAL_MCP_UNPUBLICATION_ENABLED",
             "OPAL_MCP_IMAGE_PREVIEW_ENABLED")

    def test_every_combination(self):
        import itertools
        draft = self.make_album("Draft", photos=[approved()], publish=False)
        live = self.make_album("Live", photos=[approved()])
        access = self.access_for(self.publisher, PUBLISHING)
        from sitemcp import albums as service
        version = service.version_of(draft)
        for values in itertools.product([False, True], repeat=len(self.FLAGS)):
            flags = dict(zip(self.FLAGS, values))
            albums_on, visitors, publishing, unpublishing, previews = values
            with self.subTest(**{k.split("_", 2)[-1]: v for k, v in flags.items()}), \
                    self.settings(**flags):
                listed = self.listed(access)
                self.assertEqual(bool(listed & ALL_ALBUM_TOOLS), albums_on)

                read = self.call("opal_gallery_list_albums", access=access)
                self.assertEqual(bool(read.get("isError")), not albums_on)

                look = self.call("opal_gallery_get_album_preview", {"album_id": draft.pk},
                                 access=access)
                self.assertEqual(bool(look.get("isError")), not (albums_on and previews))

                prepare = self.call("opal_gallery_prepare_album_publication",
                                    {"album_id": draft.pk, "album_version": version},
                                    access=access)
                self.assertEqual(bool(prepare.get("isError")),
                                 not (albums_on and publishing and visitors), prepare)

                down = self.call("opal_gallery_prepare_album_unpublication",
                                 {"album_id": live.pk}, access=access)
                self.assertEqual(bool(down.get("isError")), not (albums_on and unpublishing))

                # Nothing was changed by any of it.
                self.assertFalse(self.refresh(draft).live)
                self.assertTrue(self.refresh(live).live)
