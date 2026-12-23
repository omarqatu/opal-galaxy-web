"""Phase 2: looking at a private photograph, and publishing one, through MCP.

Phase 1 had a single sentence standing in for all of this -- "no tool publishes" -- and one test
asserting it. Replacing a sentence with a capability means replacing that test with the list of
things that now have to hold instead, each asserted on its own:

* two switches, both off by default, each refusing on its own;
* an OAuth scope that no existing token carries and no client is given by default;
* a Wagtail permission, re-checked at the moment of publication and not only when the request was
  prepared;
* a prepared request that binds the exact photographs, their bytes, their text, their settings and
  the privacy notice version -- and refuses each one whose binding has moved;
* single use, atomic under concurrency, and a retry that replays rather than republishes;
* an audit row that says what the server actually verified, and outlives the batch.

The browser flow is exercised here too, because none of it is allowed to change.
"""
from __future__ import annotations

import io

from django.contrib.auth.models import Permission
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.models import FieldPhoto, GalleryCategory, HomePage
from sitemcp import preview, publication, storage
from sitemcp.models import (PhotoBatch, PhotoBatchItem, PublicationRecord, PublicationRequest)
from sitemcp.oauth import AccessToken
from sitemcp.tests.test_batches import upload_file
from sitemcp.tests.test_mcp import BASE, McpTestCase

ON = dict(OPAL_MCP_PUBLICATION_ENABLED=True, OPAL_MCP_IMAGE_PREVIEW_ENABLED=True)


class PublicationTestCase(McpTestCase):
    """An approver whose token actually carries gallery:publish, and a confirmed batch."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.publisher_token, self.publisher_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.approver,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")
        # An uploader who somehow holds the scope but not the Wagtail permission.
        self.uploader_publish_token, self.uploader_publish_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.uploader,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")

    def prepare(self, *, item_ids=None, all_eligible=False, access=None):
        arguments = {"batch_id": str(self.batch.uuid)}
        if item_ids is not None:
            arguments["item_ids"] = [str(i) for i in item_ids]
        if all_eligible:
            arguments["all_eligible"] = True
        return self.structured("opal_gallery_prepare_publication", arguments,
                               access=access or self.publisher_access)

    def publish(self, summary, *, access=None, reference=None):
        return self.call("opal_gallery_publish", {
            "publication_request_id": summary["publication_request_id"],
            "confirmation_reference": (reference if reference is not None
                                       else summary["confirmation_reference"])},
            access=access or self.publisher_access)


# ---------------------------------------------------------------- preview
@override_settings(**ON)
class PreviewTests(PublicationTestCase):
    def test_a_preview_comes_back_as_mcp_image_content(self):
        item = self.add_item()
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        image = [block for block in result["content"] if block["type"] == "image"]
        self.assertEqual(len(image), 1)
        self.assertEqual(image[0]["mimeType"], "image/jpeg")
        self.assertTrue(image[0]["data"])
        # The bytes are carried once. Putting them in structuredContent as well would double the
        # size of every preview response for nothing.
        self.assertNotIn("_image", result["structuredContent"])
        self.assertNotIn(image[0]["data"], result["content"][-1]["text"])

    def test_the_preview_carries_the_item_its_state_and_its_version(self):
        item = self.add_item()
        data = self.structured("opal_gallery_get_preview",
                               {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        self.assertEqual(data["item_id"], str(item.uuid))
        self.assertEqual(data["status"], PhotoBatchItem.READY)
        self.assertEqual(data["version"], item.fingerprint())
        self.assertEqual(data["category"], "installations")
        self.assertEqual(data["metadata"]["title_ar"], "وحدة على السطح")
        self.assertEqual(data["publication_settings"],
                         {"featured": False, "show_on_homepage": False,
                          "home_order": 0, "sort_order": None})

    def test_no_filesystem_path_and_no_url_are_exposed(self):
        item = self.add_item()
        text = self.call("opal_gallery_get_preview",
                         {"batch_id": str(self.batch.uuid),
                          "item_id": str(item.uuid)})["content"][-1]["text"]
        self.assertNotIn(str(storage.private_root()), text)
        self.assertNotIn(item.stored_name, text)
        self.assertNotIn("http", text.replace("https://", "").replace("http://", ""))

    def test_the_longest_edge_is_bounded_and_the_original_is_never_returned(self):
        item = self.add_item()
        big = Image.new("RGB", (4000, 3000), (40, 50, 60))
        big.save(item.path, format="JPEG", quality=95)
        for size, edge in (("small", 512), ("medium", 896), ("large", 1280)):
            data = self.structured("opal_gallery_get_preview",
                                   {"batch_id": str(self.batch.uuid),
                                    "item_id": str(item.uuid), "size": size})
            self.assertLessEqual(max(data["preview_dimensions"]["width"],
                                     data["preview_dimensions"]["height"]), edge, size)
            self.assertLess(data["preview_bytes"], item.path.stat().st_size, size)

    def test_a_size_that_is_not_offered_is_refused(self):
        item = self.add_item()
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
                            "size": "original"})
        self.assertTrue(result["isError"])
        self.assertIn("Unknown preview size", result["content"][0]["text"])

    def test_the_preview_never_exceeds_the_response_limit(self):
        item = self.add_item()
        # Noise does not compress, so this is the worst case a real photograph can approach.
        import os
        noisy = Image.frombytes("RGB", (1600, 1600), os.urandom(1600 * 1600 * 3))
        noisy.save(item.path, format="JPEG", quality=100)
        data = self.structured("opal_gallery_get_preview",
                               {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        self.assertLessEqual(data["preview_bytes"], preview.MAX_PREVIEW_BYTES)

    def test_exif_and_gps_never_reach_the_preview(self):
        """Stored files are already clean. This proves the preview does not depend on that."""
        import base64

        item = self.add_item()
        exif = Image.Exif()
        exif[271] = "ACME"                                        # Make
        exif[272] = "Model X"                                     # Model
        exif[305] = "Camera firmware"                             # Software
        gps = exif.get_ifd(0x8825)
        gps[1] = "N"
        gps[2] = (25.0, 12.0, 0.0)                                # 25 12' 0" N, Dubai
        tagged = Image.new("RGB", (900, 700), (70, 80, 90))
        tagged.save(item.path, format="JPEG", exif=exif.tobytes())
        with Image.open(item.path) as check:
            self.assertTrue(dict(check.getexif()), "the fixture itself must carry EXIF")

        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        encoded = next(b["data"] for b in result["content"] if b["type"] == "image")
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as rendered:
            self.assertFalse(dict(rendered.getexif()))
            self.assertNotIn("exif", rendered.info)
            self.assertNotIn("GPSInfo", rendered.info)

    def test_a_missing_file_is_reported_without_naming_where_it_was(self):
        item = self.add_item()
        item.path.unlink()
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        self.assertTrue(result["isError"])
        message = result["content"][0]["text"]
        self.assertIn("no longer in private storage", message)
        self.assertNotIn(str(storage.private_root()), message)


class PreviewGateTests(PublicationTestCase):
    def test_previews_are_off_unless_the_site_turns_them_on(self):
        """The default. Sending an unpublished photograph to an AI client is external
        processing, and a default may not grant that."""
        item = self.add_item()
        self.assertFalse(preview.enabled())
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        self.assertTrue(result["isError"])
        self.assertIn("OPAL_MCP_IMAGE_PREVIEW_ENABLED", result["content"][0]["text"])

    @override_settings(OPAL_MCP_IMAGE_PREVIEW_ENABLED=False)
    def test_the_gate_is_checked_before_the_batch_is_looked_up(self):
        """A site with previews off answers the same whether or not the batch exists, so the
        tool cannot be used to find out which batch ids are real."""
        missing = self.call("opal_gallery_get_preview",
                            {"batch_id": "11111111-1111-1111-1111-111111111111",
                             "item_id": "22222222-2222-2222-2222-222222222222"})
        item = self.add_item()
        present = self.call("opal_gallery_get_preview",
                            {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)})
        self.assertEqual(missing["content"][0]["text"], present["content"][0]["text"])

    @override_settings(**ON)
    def test_an_account_with_no_gallery_permission_sees_nothing(self):
        item = self.add_item()
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.stranger,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)},
                           access=access)
        self.assertTrue(result["isError"])
        self.assertIn("cannot see gallery photographs", result["content"][0]["text"])

    @override_settings(**ON)
    def test_one_persons_batch_is_not_visible_to_another(self):
        """Cross-user isolation: a second uploader holds every permission and still cannot read
        a batch that is not theirs, and is told it does not exist rather than that it is theirs."""
        item = self.add_item()
        other = type(self.uploader).objects.create_user("other-uploader", password="x" * 14)
        other.groups.set(self.uploader.groups.all())
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=other,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        result = self.call("opal_gallery_get_preview",
                           {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid)},
                           access=access)
        self.assertTrue(result["isError"])
        self.assertIn(f"No batch {self.batch.uuid}", result["content"][0]["text"])


# ---------------------------------------------------------------- the gates on publishing
class PublicationGateTests(PublicationTestCase):
    def test_publication_is_off_unless_the_site_turns_it_on(self):
        item = self.add_item()
        for name, arguments in (
                ("opal_gallery_prepare_publication",
                 {"batch_id": str(self.batch.uuid), "item_ids": [str(item.uuid)]}),
                ("opal_gallery_publish",
                 {"publication_request_id": "x", "confirmation_reference": "y"})):
            result = self.call(name, arguments, access=self.publisher_access)
            self.assertTrue(result["isError"], name)
            self.assertIn("OPAL_MCP_PUBLICATION_ENABLED", result["content"][0]["text"], name)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    @override_settings(**ON)
    def test_a_token_without_the_publication_scope_is_refused_by_the_transport(self):
        item = self.add_item()
        response = self.rpc("tools/call", {
            "name": "opal_gallery_prepare_publication",
            "arguments": {"batch_id": str(self.batch.uuid), "item_ids": [str(item.uuid)]}},
            access=self.approver_access)
        self.assertEqual(response.status_code, 403)
        self.assertIn("gallery:publish", response.json()["error_description"])
        self.assertIn('scope="gallery:publish"', response["WWW-Authenticate"])

    @override_settings(**ON)
    def test_a_token_issued_before_this_phase_cannot_publish(self):
        """The guarantee stated in the spec: no existing token silently gains the capability.
        A token carries the scope string it was granted, and nothing adds to it later."""
        self.assertNotIn("gallery:publish", self.approver_token.scope)
        for name in ("opal_gallery_prepare_publication", "opal_gallery_publish"):
            self.assertEqual(
                self.rpc("tools/call", {"name": name, "arguments": {}},
                         access=self.approver_access).status_code, 403, name)

    @override_settings(**ON)
    def test_the_scope_without_the_wagtail_permission_publishes_nothing(self):
        """Both are required. The uploader's token carries gallery:publish here and the account
        still does not hold core.approve_fieldphoto."""
        item = self.add_item()
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(self.batch.uuid), "item_ids": [str(item.uuid)]},
                           access=self.uploader_publish_access)
        self.assertTrue(result["isError"])
        self.assertIn("approve field photos", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    @override_settings(**ON)
    def test_a_permission_withdrawn_after_preparation_stops_the_publication(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        self.approver.user_permissions.remove(Permission.objects.get(
            codename="approve_fieldphoto", content_type__app_label="core"))
        self.approver = type(self.approver).objects.get(pk=self.approver.pk)   # clear the cache
        result = self.publish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("approve field photos", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    @override_settings(**ON)
    def test_a_batch_with_no_privacy_confirmation_cannot_be_prepared(self):
        unconfirmed, _token = PhotoBatch.start(self.approver, "Unconfirmed")
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(unconfirmed.uuid), "all_eligible": True},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        message = result["content"][0]["text"]
        self.assertIn("privacy confirmation", message)
        self.assertIn("no tool and no assistant may give it on their behalf", message)

    @override_settings(**ON)
    def test_the_publish_tool_takes_nothing_that_could_name_a_photograph(self):
        """A standalone approved=true is not enough to publish anything, because there is no
        argument on this tool that could say what to publish."""
        from sitemcp import tools
        schema = tools.BY_NAME["opal_gallery_publish"]["inputSchema"]["properties"]
        self.assertEqual(set(schema), {"publication_request_id", "confirmation_reference"})
        result = self.call("opal_gallery_publish",
                           {"publication_request_id": "x", "confirmation_reference": "y",
                            "approved": True}, access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("Unexpected argument", result["content"][0]["text"])

    @override_settings(**ON)
    def test_annotations_say_what_the_tool_actually_does(self):
        from sitemcp import tools
        annotations = tools.BY_NAME["opal_gallery_publish"]["annotations"]
        self.assertIs(annotations["readOnlyHint"], False)
        self.assertIs(annotations["openWorldHint"], True)
        self.assertIs(annotations["idempotentHint"], True)


# ---------------------------------------------------------------- preparing
@override_settings(**ON)
class PrepareTests(PublicationTestCase):
    def test_preparation_publishes_nothing_and_says_so(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        self.assertTrue(summary["nothing_published_yet"])
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(summary["included_item_ids"], [str(item.uuid)])
        self.assertEqual(FieldPhoto.objects.count(), 0)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)

    def test_the_summary_names_every_exclusion_and_its_reason(self):
        good = self.add_item(colour=(10, 20, 30))
        empty = self.add_item(colour=(40, 50, 60), alt_ar="", title_ar="")
        rejected = self.add_item(colour=(70, 80, 90), status=PhotoBatchItem.REJECTED)
        pending = self.add_item(colour=(100, 110, 120), status=PhotoBatchItem.PENDING)
        failed = self.add_item(colour=(130, 140, 150), status=PhotoBatchItem.FAILED)

        summary = self.prepare(item_ids=[good.uuid, empty.uuid, rejected.uuid, pending.uuid,
                                         failed.uuid])
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(summary["excluded_count"], 4)
        reasons = {e["item_id"]: " ".join(e["reasons"]) for e in summary["excluded"]}
        self.assertIn("Arabic title is empty", reasons[str(empty.uuid)])
        self.assertIn("Rejected", reasons[str(rejected.uuid)])
        self.assertIn("Still being described", reasons[str(pending.uuid)])
        self.assertIn("Description failed", reasons[str(failed.uuid)])

    def test_placeholder_text_is_never_prepared_for_publication(self):
        item = self.add_item(
            title_en="Field photograph", placeholder_values={"title_en": "Field photograph"})
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(self.batch.uuid), "item_ids": [str(item.uuid)]},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("still the generated placeholder", result["content"][0]["text"])

    def test_all_eligible_takes_the_ready_ones_and_reports_the_rest(self):
        ready = self.add_item(colour=(10, 20, 30))
        self.add_item(colour=(40, 50, 60), alt_en="", status=PhotoBatchItem.FAILED)
        self.add_item(colour=(70, 80, 90), status=PhotoBatchItem.PENDING)
        summary = self.prepare(all_eligible=True)
        self.assertEqual(summary["included_item_ids"], [str(ready.uuid)])
        # The failed one is reported; the one still being described is not noise worth printing.
        self.assertEqual(summary["excluded_count"], 1)

    def test_a_photograph_from_another_batch_cannot_be_named(self):
        mine = self.add_item()
        theirs_batch, _token = PhotoBatch.start(self.approver, "Theirs")
        theirs_batch.confirm_privacy(self.approver)
        prepared = storage.prepare(upload_file(colour=(200, 10, 10)), theirs_batch.uuid)
        theirs = PhotoBatchItem.objects.create(
            batch=theirs_batch, original_name="other.jpg", status=PhotoBatchItem.READY,
            title_en="T", title_ar="ت", alt_en="x" * 12, alt_ar="وصف عربي طويل", **prepared)
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(self.batch.uuid),
                            "item_ids": [str(mine.uuid), str(theirs.uuid)]},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn(str(theirs.uuid), result["content"][0]["text"])

    def test_more_than_fifty_photographs_are_refused(self):
        item = self.add_item()
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(self.batch.uuid),
                            "item_ids": [str(item.uuid)] * 51}, access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("At most 50", result["content"][0]["text"])

    def test_the_request_records_the_oauth_client_that_prepared_it(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        record = PublicationRequest.objects.get(uuid=summary["publication_request_id"])
        self.assertEqual(record.oauth_client, self.oauth_client)
        self.assertEqual(record.user, self.approver)

    def test_the_human_summary_can_be_read_aloud(self):
        good = self.add_item(colour=(10, 20, 30))
        self.add_item(colour=(40, 50, 60), alt_ar="")
        summary = self.prepare(item_ids=[good.uuid] + [
            str(i.uuid) for i in self.batch.items.exclude(pk=good.pk)])
        text = summary["human_summary"]
        self.assertIn("1 photograph(s) prepared", text)
        self.assertIn("1 left out", text)
        self.assertIn("Nothing has been published", text)


# ---------------------------------------------------------------- publishing
@override_settings(**ON)
class PublishTests(PublicationTestCase):
    def test_one_photograph_is_published_with_its_text_and_an_audit_row(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        result = self.publish(summary)["structuredContent"]

        self.assertEqual(result["published_count"], 1)
        self.assertEqual(result["failed_count"], 0)
        photo = FieldPhoto.objects.get()
        self.assertTrue(photo.approved_for_publication)
        self.assertEqual(photo.title_ar, "وحدة على السطح")
        self.assertEqual(photo.alt_en, "A rooftop condensing unit.")
        self.assertEqual(photo.category, self.category)
        self.assertFalse(photo.featured)
        self.assertFalse(photo.show_on_homepage)

        record = PublicationRecord.objects.get()
        self.assertEqual(record.channel, PublicationRecord.MCP)
        self.assertEqual(record.oauth_client_id, self.oauth_client.client_id)
        self.assertEqual(str(record.publication_request_uuid),
                         summary["publication_request_id"])
        self.assertEqual(record.approval_mechanism, publication.APPROVAL_MECHANISM)
        self.assertFalse(record.independently_verified_approval)
        self.assertEqual(record.sha256, item.sha256)
        self.assertEqual(record.metadata_fingerprint, summary["included"][0]["version"])
        self.assertEqual(record.photo_pk, photo.pk)
        self.assertEqual(record.approved_by_username, "approver")

    def test_the_response_never_invents_a_photograph_url(self):
        item = self.add_item()
        result = self.publish(self.prepare(item_ids=[item.uuid]))["structuredContent"]
        entry = result["results"][0]
        # No gallery page exists in this test database, so there is no honest URL to give.
        self.assertEqual(entry["gallery_url"], "")
        self.assertIn("no public URL", entry["note"])

    def test_a_real_gallery_page_gives_a_real_url_and_anchor(self):
        """With a gallery page in the tree, the URL returned is one a visitor can actually open.

        The seed does not create the gallery page -- Opal made it in the admin -- so this builds
        one the same way, which is also why gallery_url() has to cope with its absence.
        """
        from urllib.parse import urlparse

        from django.core.management import call_command

        from core.models import ContentPage
        call_command("seed_site", verbosity=0)
        home = HomePage.objects.get()
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Our work", title_ar="أعمالنا", show_quote_form=False)
        home.add_child(instance=gallery)
        gallery.save_revision().publish()

        item = self.add_item()
        result = self.publish(self.prepare(item_ids=[item.uuid]))["structuredContent"]
        entry = result["results"][0]
        self.assertTrue(entry["gallery_url"].endswith("/gallery/#gallery"), entry["gallery_url"])
        self.assertIn("category=installations", entry["category_url"])
        page = self.client.get(urlparse(entry["gallery_url"]).path)
        self.assertEqual(page.status_code, 200)
        self.assertIn("A rooftop condensing unit.", page.content.decode())

    def test_the_server_never_claims_a_verified_human_approval(self):
        item = self.add_item()
        result = self.publish(self.prepare(item_ids=[item.uuid]))["structuredContent"]
        self.assertFalse(result["independently_verified_human_approval"])
        self.assertEqual(result["approval_mechanism"], "mcp_client_mediated_confirmation")
        self.assertIn("did not and cannot verify that a person approved this",
                      result["approval_note"])

    def test_a_wrong_confirmation_reference_is_refused(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        result = self.publish(summary, reference="not-the-reference")
        self.assertTrue(result["isError"])
        self.assertIn("confirmation reference does not match", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)
        # Refused before the request was claimed, so the real reference still works.
        self.assertEqual(
            self.publish(summary)["structuredContent"]["published_count"], 1)

    def test_a_request_belonging_to_someone_else_is_not_found(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        second = type(self.approver).objects.create_user("approver-two", password="x" * 14)
        second.groups.set(self.approver.groups.all())
        second.user_permissions.add(Permission.objects.get(
            codename="approve_fieldphoto", content_type__app_label="core"))
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=second,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")
        result = self.publish(summary, access=access)
        self.assertTrue(result["isError"])
        self.assertIn("No publication request", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_an_expired_request_is_refused(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        PublicationRequest.objects.filter(uuid=summary["publication_request_id"]).update(
            expires=timezone.now() - timezone.timedelta(seconds=1))
        result = self.publish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("expired", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_the_lifetime_is_the_configured_one(self):
        item = self.add_item()
        with override_settings(OPAL_MCP_PUBLICATION_REQUEST_MINUTES=10, **ON):
            summary = self.prepare(item_ids=[item.uuid])
        self.assertGreater(summary["expires_in_seconds"], 9 * 60)
        self.assertLessEqual(summary["expires_in_seconds"], 10 * 60)

    def test_a_second_call_replays_the_first_instead_of_publishing_again(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        first = self.publish(summary)["structuredContent"]
        second = self.publish(summary)["structuredContent"]
        self.assertEqual(first["published_count"], 1)
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["published_count"], 1)
        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertEqual(PublicationRecord.objects.count(), 1)

    def test_a_request_cannot_be_used_to_publish_photographs_added_afterwards(self):
        first = self.add_item(colour=(10, 20, 30))
        summary = self.prepare(item_ids=[first.uuid])
        later = self.add_item(colour=(200, 30, 40))
        self.publish(summary)
        self.assertEqual(FieldPhoto.objects.count(), 1)
        later.refresh_from_db()
        self.assertEqual(later.status, PhotoBatchItem.READY)

    def test_all_eligible_does_not_sweep_in_what_became_ready_later(self):
        ready = self.add_item(colour=(10, 20, 30))
        pending = self.add_item(colour=(60, 70, 80), status=PhotoBatchItem.PENDING)
        summary = self.prepare(all_eligible=True)
        PhotoBatchItem.objects.filter(pk=pending.pk).update(status=PhotoBatchItem.READY)
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["published_count"], 1)
        self.assertEqual([r["item_id"] for r in result["results"]], [str(ready.uuid)])

    def test_edited_text_after_preparation_refuses_that_photograph(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        PhotoBatchItem.apply_edit(item.pk, None, {"title_en": "Changed afterwards"})
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["published_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("changed after it was reviewed", result["results"][0]["reason"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_changed_category_after_preparation_refuses_that_photograph(self):
        other = GalleryCategory.objects.create(name_en="Maintenance", slug="maintenance")
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        PhotoBatchItem.apply_edit(item.pk, None, {}, category=other)
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_changed_homepage_setting_after_preparation_refuses_that_photograph(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        PhotoBatchItem.apply_edit(item.pk, None, {"show_on_homepage": True})
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("changed after it was reviewed", result["results"][0]["reason"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_swapping_the_file_behind_identical_text_refuses_that_photograph(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        # Same row, same text, different bytes: only the content binding catches this.
        PhotoBatchItem.objects.filter(pk=item.pk).update(sha256="0" * 64)
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("image file behind this photograph changed",
                      result["results"][0]["reason"])

    def test_a_photograph_rejected_after_preparation_is_refused(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        item.reject(self.approver)
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_partial_failure_publishes_the_rest_and_reports_both(self):
        good = self.add_item(colour=(10, 20, 30))
        doomed = self.add_item(colour=(90, 100, 110))
        summary = self.prepare(item_ids=[good.uuid, doomed.uuid])
        PhotoBatchItem.apply_edit(doomed.pk, None, {"title_en": "Changed"})
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["published_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertIn("single use", result["retry_note"])

        # The safe retry: prepare the failed one again, and the published one is untouched.
        doomed.refresh_from_db()
        retry = self.prepare(item_ids=[doomed.uuid])
        again = self.publish(retry)["structuredContent"]
        self.assertEqual(again["published_count"], 1)
        self.assertEqual(FieldPhoto.objects.count(), 2)
        self.assertEqual(PublicationRecord.objects.count(), 2)

    def test_an_already_published_photograph_is_reported_not_republished(self):
        item = self.add_item()
        photo = item.publish(self.approver)
        summary_request = PublicationRequest.objects.create(
            user=self.approver, batch=self.batch,
            expires=timezone.now() + timezone.timedelta(minutes=10),
            included=[{"item_id": str(item.uuid), "file_name": item.original_name,
                       "sha256": item.sha256, "version": item.fingerprint(),
                       "metadata": item.metadata(), "category": "installations",
                       "settings": item.publication_settings()}],
            excluded=[], privacy_notice_version=self.batch.privacy_notice_version)
        result = publication.execute(
            self.approver, str(summary_request.uuid),
            confirmation_reference_given=publication.confirmation_reference(summary_request))
        self.assertEqual(result["previously_published_count"], 1)
        self.assertEqual(result["published_count"], 0)
        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertEqual(result["results"][0]["photo_id"], photo.pk)

    def test_an_identical_photograph_already_published_is_excluded(self):
        """Duplicate prevention across batches: the same bytes are not published twice."""
        first = self.add_item(colour=(10, 20, 30))
        self.publish(self.prepare(item_ids=[first.uuid]))

        second_batch, _token = PhotoBatch.start(self.approver, "Again")
        second_batch.confirm_privacy(self.approver)
        prepared = storage.prepare(upload_file(colour=(10, 20, 30)), second_batch.uuid)
        twin = PhotoBatchItem.objects.create(
            batch=second_batch, original_name="photo.jpg", status=PhotoBatchItem.READY,
            title_en="Rooftop unit", title_ar="وحدة على السطح",
            alt_en="A rooftop condensing unit.", alt_ar="وحدة تكثيف على السطح.",
            category=self.category, **prepared)
        self.assertEqual(twin.sha256, first.sha256)

        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(second_batch.uuid), "item_ids": [str(twin.uuid)]},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("already been published", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 1)

    def test_publication_settings_are_carried_across(self):
        item = self.add_item()
        self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "featured": True, "show_on_homepage": True,
            "home_order": 3, "sort_order": 7}, access=self.publisher_access)
        item.refresh_from_db()
        summary = self.prepare(item_ids=[item.uuid])
        self.assertEqual(summary["to_be_featured"], 1)
        self.assertEqual(summary["to_be_shown_on_homepage"], 1)

        result = self.publish(summary)["structuredContent"]
        photo = FieldPhoto.objects.get()
        self.assertTrue(photo.featured)
        self.assertTrue(photo.show_on_homepage)
        self.assertEqual(photo.home_order, 3)
        self.assertEqual(photo.sort_order, 7)
        self.assertTrue(result["results"][0]["featured"])
        self.assertTrue(result["results"][0]["show_on_homepage"])
        record = PublicationRecord.objects.get()
        self.assertEqual(record.publication_settings["home_order"], 3)

    def test_the_home_page_limit_is_warned_about_and_still_enforced(self):
        image_model_photos = []
        for index in range(HomePage.HOME_GALLERY_LIMIT):
            extra = self.add_item(colour=(index * 7 + 5, index * 11 + 9, index * 3 + 2),
                                  show_on_homepage=True)
            image_model_photos.append(extra.publish(self.approver))
        self.assertEqual(publication.homepage_slots()["remaining"], 0)

        item = self.add_item(colour=(250, 240, 230), show_on_homepage=True)
        summary = self.prepare(item_ids=[item.uuid])
        self.assertIn("homepage_warning", summary)
        self.assertIn("at most 8", summary["homepage_warning"])
        self.publish(summary)

        # Nine are marked; the home page still shows eight. The limit lives where it always did.
        self.assertEqual(FieldPhoto.objects.filter(show_on_homepage=True,
                                                   approved_for_publication=True).count(), 9)
        self.assertEqual(len(HomePage().home_gallery()), HomePage.HOME_GALLERY_LIMIT)

    def test_fifty_photographs_publish_in_one_prepared_request(self):
        items = []
        for index in range(50):
            prepared = storage.prepare(
                upload_file(colour=(index * 5 % 250, index * 3 % 250, index * 7 % 250),
                            size=(200 + index, 150)), self.batch.uuid)
            items.append(PhotoBatchItem.objects.create(
                batch=self.batch, original_name=f"photo-{index}.jpg",
                status=PhotoBatchItem.READY, position=index,
                title_en=f"Rooftop unit {index}", title_ar=f"وحدة على السطح {index}",
                alt_en="A rooftop condensing unit on a flat roof.",
                alt_ar="وحدة تكثيف على سطح مستوٍ.", category=self.category, **prepared))

        summary = self.prepare(all_eligible=True)
        self.assertEqual(summary["included_count"], 50)
        result = self.publish(summary)["structuredContent"]
        self.assertEqual(result["published_count"], 50)
        self.assertEqual(result["failed_count"], 0)
        self.assertEqual(FieldPhoto.objects.count(), 50)
        self.assertEqual(PublicationRecord.objects.filter(
            channel=PublicationRecord.MCP).count(), 50)

    def test_two_claims_of_one_request_cannot_both_win(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        record = PublicationRequest.objects.get(uuid=summary["publication_request_id"])
        publication._claim(record.uuid, self.approver)
        with self.assertRaises(publication.PublicationError):
            publication._claim(record.uuid, self.approver)

    def test_the_audit_record_outlives_the_batch(self):
        item = self.add_item()
        summary = self.prepare(item_ids=[item.uuid])
        self.publish(summary)
        photo_pk = FieldPhoto.objects.get().pk
        self.batch.delete()
        self.assertEqual(PhotoBatchItem.objects.count(), 0)
        record = PublicationRecord.objects.get()
        self.assertEqual(record.photo_pk, photo_pk)
        self.assertEqual(record.channel, PublicationRecord.MCP)
        self.assertEqual(record.approval_mechanism, publication.APPROVAL_MECHANISM)
        # The request went with the batch; the record still names it.
        self.assertEqual(PublicationRequest.objects.count(), 0)
        self.assertEqual(str(record.publication_request_uuid),
                         summary["publication_request_id"])

    def test_the_bilingual_text_survives_the_whole_round_trip(self):
        item = self.add_item()
        self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(),
            "title_en": "Rooftop chiller replacement",
            "title_ar": "استبدال مبرّد على السطح",
            "alt_en": "A technician beside a rooftop air-cooled chiller.",
            "alt_ar": "فنّي بجانب مبرّد مبرّد بالهواء على السطح.",
        }, access=self.publisher_access)
        item.refresh_from_db()
        self.publish(self.prepare(item_ids=[item.uuid]))
        photo = FieldPhoto.objects.get()
        self.assertEqual(photo.title_en, "Rooftop chiller replacement")
        self.assertEqual(photo.title_ar, "استبدال مبرّد على السطح")
        self.assertEqual(photo.alt_ar, "فنّي بجانب مبرّد مبرّد بالهواء على السطح.")
        self.assertEqual(PublicationRecord.objects.get().published_metadata["title_ar"],
                         "استبدال مبرّد على السطح")


# ---------------------------------------------------------------- metadata editing
@override_settings(**ON)
class MetadataEditingTests(PublicationTestCase):
    def test_the_publication_settings_can_be_edited_and_default_to_off(self):
        item = self.add_item()
        self.assertEqual(item.publication_settings(),
                         {"featured": False, "show_on_homepage": False,
                          "home_order": 0, "sort_order": None})
        result = self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "featured": True, "home_order": 2})
        self.assertEqual(result["changed"], ["featured", "home_order"])
        item.refresh_from_db()
        self.assertTrue(item.featured)
        self.assertEqual(item.home_order, 2)
        self.assertFalse(item.show_on_homepage)

    def test_changing_a_setting_changes_the_version(self):
        item = self.add_item()
        before = item.fingerprint()
        self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": before, "show_on_homepage": True})
        item.refresh_from_db()
        self.assertNotEqual(item.fingerprint(), before)

    def test_a_stale_version_is_still_refused(self):
        item = self.add_item()
        stale = item.fingerprint()
        PhotoBatchItem.apply_edit(item.pk, None, {"title_en": "Someone else"})
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": stale, "featured": True})
        self.assertTrue(result["isError"])
        self.assertIn("changed by someone else", result["content"][0]["text"])

    def test_setting_a_flag_does_not_block_a_retry_of_a_failed_description(self):
        """Ticking a box is a publication decision, not a sentence someone wrote."""
        item = self.add_item(status=PhotoBatchItem.FAILED, error="provider down")
        self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "featured": True})
        item.refresh_from_db()
        self.assertIsNone(item.human_edited_at)

    def test_a_category_that_does_not_exist_is_refused(self):
        item = self.add_item()
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "category": "invented"})
        self.assertTrue(result["isError"])
        self.assertIn("No gallery category", result["content"][0]["text"])

    def test_a_setting_that_is_not_a_boolean_is_refused(self):
        item = self.add_item()
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "featured": "maybe"})
        self.assertTrue(result["isError"])
        self.assertIn("must be true or false", result["content"][0]["text"])

    def test_character_limits_still_hold(self):
        item = self.add_item()
        result = self.structured("opal_gallery_update_metadata", {
            "batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "alt_en": "x" * 400})
        self.assertEqual(len(result["item"]["suggested"]["alt_en"]), 200)

    def test_a_bulk_edit_saves_each_entry_on_its_own(self):
        first = self.add_item(colour=(10, 20, 30))
        second = self.add_item(colour=(90, 100, 110))
        third = self.add_item(colour=(200, 30, 40))
        result = self.structured("opal_gallery_bulk_update_metadata", {
            "batch_id": str(self.batch.uuid),
            "updates": [
                {"item_id": str(first.uuid), "version": first.fingerprint(),
                 "title_en": "First", "featured": True},
                {"item_id": str(second.uuid), "version": "stale-version",
                 "title_en": "Second"},
                {"item_id": str(third.uuid), "version": third.fingerprint(),
                 "category": "installations"},
            ]})
        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["failed"], 1)
        statuses = {r["item_id"]: r["status"] for r in result["results"]}
        self.assertEqual(statuses[str(second.uuid)], "stale")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.title_en, "First")
        self.assertTrue(first.featured)
        self.assertEqual(second.title_en, "Rooftop unit")     # untouched by its neighbour

    def test_a_bulk_edit_rejects_an_unknown_field(self):
        item = self.add_item()
        result = self.structured("opal_gallery_bulk_update_metadata", {
            "batch_id": str(self.batch.uuid),
            "updates": [{"item_id": str(item.uuid), "version": item.fingerprint(),
                         "approved_for_publication": True}]})
        self.assertEqual(result["saved"], 0)
        self.assertIn("Unexpected field", result["results"][0]["reason"])

    def test_a_bulk_edit_of_fifty_is_one_call(self):
        items = []
        for index in range(50):
            prepared = storage.prepare(
                upload_file(colour=(index * 5 % 250, index * 3 % 250, index * 7 % 250),
                            size=(120 + index, 90)), self.batch.uuid)
            items.append(PhotoBatchItem.objects.create(
                batch=self.batch, original_name=f"p{index}.jpg",
                status=PhotoBatchItem.PENDING, position=index, **prepared))
        result = self.structured("opal_gallery_bulk_update_metadata", {
            "batch_id": str(self.batch.uuid),
            "updates": [{"item_id": str(i.uuid), "version": i.fingerprint(),
                         "title_en": f"Unit {n}", "title_ar": f"وحدة {n}",
                         "alt_en": "A rooftop condensing unit on a flat roof.",
                         "alt_ar": "وحدة تكثيف على سطح مستوٍ.", "category": "installations"}
                        for n, i in enumerate(items)]})
        self.assertEqual(result["saved"], 50)
        self.assertEqual(result["failed"], 0)


# ---------------------------------------------------------------- the browser path
class BrowserWorkflowStillWorksTests(PublicationTestCase):
    """None of phase 2 is allowed to change what the review page does, with the flags off or on."""

    def _publish_in_the_browser(self):
        item = self.add_item()
        self.client.force_login(self.approver)
        response = self.publish_through_page(selected=[item.uuid])
        self.assertEqual(response.status_code, 302, getattr(response, "content", b""))
        return item

    def test_the_review_page_publishes_with_the_mcp_flag_off(self):
        self.assertFalse(publication.publication_enabled())
        self._publish_in_the_browser()
        self.assertEqual(FieldPhoto.objects.count(), 1)
        record = PublicationRecord.objects.get()
        self.assertEqual(record.channel, PublicationRecord.BROWSER)
        self.assertTrue(record.independently_verified_approval)
        self.assertEqual(record.approval_mechanism, "browser_confirmation_page_signed_in")
        self.assertEqual(record.oauth_client_id, "")
        self.assertIsNone(record.publication_request_uuid)

    @override_settings(**ON)
    def test_the_review_page_publishes_with_the_mcp_flag_on(self):
        self._publish_in_the_browser()
        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertEqual(PublicationRecord.objects.get().channel, PublicationRecord.BROWSER)

    def test_a_browser_publication_still_defaults_to_not_featured(self):
        self._publish_in_the_browser()
        photo = FieldPhoto.objects.get()
        self.assertFalse(photo.featured)
        self.assertFalse(photo.show_on_homepage)
        self.assertEqual(photo.home_order, 0)

    def test_the_upload_page_is_untouched(self):
        fresh, upload_token = PhotoBatch.start(self.uploader, "Upload page")
        self.client.force_login(self.uploader)
        session = self.client.session
        session[f"batch-token:{fresh.uuid}"] = upload_token
        session.save()
        page = self.client.get(reverse("sitemcp_upload", args=[fresh.uuid]))
        self.assertEqual(page.status_code, 200)
        self.assertIn("Please ensure that all photographs are ready for publication",
                      page.content.decode())


# ---------------------------------------------------------------- concurrency
@override_settings(SITE_BASE_URL=BASE, ALLOWED_HOSTS=["*"], **ON)
class ConcurrentPublicationTests(TransactionTestCase):
    """Two publish calls arriving together must not both publish.

    This needs real transactions, so it does not inherit the shared set-up: the whole point is
    that the two threads commit against the same database rather than sharing one open
    transaction.
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from wagtail.models import Collection, GroupCollectionPermission

        User = get_user_model()
        self.approver = User.objects.create_user("racer", password="x" * 14)
        group = Group.objects.create(name="gallery-race")
        for codename, app in (("add_fieldphoto", "core"), ("change_fieldphoto", "core"),
                              ("approve_fieldphoto", "core")):
            group.permissions.add(Permission.objects.get(codename=codename,
                                                         content_type__app_label=app))
        # TransactionTestCase flushes the tables between tests, which takes Wagtail's root
        # collection with it, so it is made again here rather than assumed.
        root = Collection.get_first_root_node() or Collection.add_root(name="Root")
        GroupCollectionPermission.objects.create(
            group=group, collection=root,
            permission=Permission.objects.get(codename="add_image",
                                              content_type__app_label="wagtailimages"))
        self.approver.groups.add(group)
        self.category = GalleryCategory.objects.create(name_en="Installations",
                                                       slug="installations")
        self.batch, _token = PhotoBatch.start(self.approver, "Race")
        self.batch.confirm_privacy(self.approver)
        prepared = storage.prepare(upload_file(colour=(11, 22, 33)), self.batch.uuid)
        self.item = PhotoBatchItem.objects.create(
            batch=self.batch, original_name="photo.jpg", status=PhotoBatchItem.READY,
            title_en="Rooftop unit", title_ar="وحدة على السطح",
            alt_en="A rooftop condensing unit.", alt_ar="وحدة تكثيف على السطح.",
            category=self.category, **prepared)

    def test_only_one_of_two_simultaneous_calls_publishes(self):
        import threading

        record, _summary = publication.prepare(
            self.approver, self.batch, item_ids=[str(self.item.uuid)])
        reference = publication.confirmation_reference(record)
        outcomes, errors = [], []
        barrier = threading.Barrier(2, timeout=30)

        def attempt():
            try:
                barrier.wait()
                outcomes.append(publication.execute(
                    self.approver, str(record.uuid),
                    confirmation_reference_given=reference))
            except publication.PublicationError as refusal:
                errors.append(str(refusal))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertEqual(PublicationRecord.objects.count(), 1)
        # Either the second call was refused as already used, or it replayed the first outcome.
        # Both are correct; publishing twice is not, and that is what the counts above rule out.
        published = sum(o.get("published_count", 0) for o in outcomes
                        if not o.get("idempotent_replay"))
        self.assertEqual(published, 1, (outcomes, errors))

    def tearDown(self):
        storage.discard_batch(self.batch.uuid)


class PublicationRecordAdminTests(PublicationTestCase):
    """The audit trail has to be readable, and must not be editable by anyone."""

    def setUp(self):
        super().setUp()
        self.admin = type(self.approver).objects.create_superuser(
            "owner", "owner@example.com", "x" * 14)
        item = self.add_item()
        item.publish(self.approver)
        self.record = PublicationRecord.objects.get()

    def test_the_listing_shows_a_record_and_how_it_was_published(self):
        self.client.force_login(self.admin)
        page = self.client.get("/admin/publication_records/")
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("photo.jpg", body)
        self.assertIn("approver", body)

    def test_a_superuser_cannot_add_edit_or_delete_a_record(self):
        self.client.force_login(self.admin)
        for path in (f"/admin/publication_records/edit/{self.record.pk}/",
                     f"/admin/publication_records/delete/{self.record.pk}/",
                     "/admin/publication_records/new/"):
            response = self.client.get(path)
            self.assertIn(response.status_code, (302, 403, 404), path)
        self.assertEqual(PublicationRecord.objects.count(), 1)

    def test_the_inspect_view_shows_what_the_server_verified(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/admin/publication_records/inspect/{self.record.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("browser", response.content.decode())


@override_settings(**ON)
class DescribingAPendingPhotographTests(PublicationTestCase):
    """A photograph whose text is complete is described, whoever wrote it and whenever.

    Found on the live site: a photograph uploaded from a conversation, with complete bilingual
    text written through opal_gallery_update_metadata, stayed `pending` and could not be prepared
    for publication -- "Still being described." -- because the only thing that moved a queued
    item to ready was the scheduled job, and it had not run yet.

    process_photo_batches already held the right rule: a queued item somebody has written is
    marked ready rather than overwritten. The rule was simply in the wrong place.
    """

    def pending_item(self, **overrides):
        """An item as an upload leaves it: queued, with nothing written."""
        fields = {"status": PhotoBatchItem.PENDING, "title_en": "", "title_ar": "",
                  "alt_en": "", "alt_ar": "", "caption_en": "", "caption_ar": "",
                  "category": None, "metadata_source": ""}
        fields.update(overrides)
        return self.add_item(**fields)

    def describe(self, item, **fields):
        arguments = {"batch_id": str(self.batch.uuid), "item_id": str(item.uuid),
                     "version": item.fingerprint()}
        arguments.update(fields)
        return self.structured("opal_gallery_update_metadata", arguments,
                               access=self.publisher_access)

    COMPLETE = {"title_en": "Air handling units in transit",
                "title_ar": "وحدات مناولة هواء أثناء النقل",
                "alt_en": "Boxed air conditioning units loaded in a transport vehicle.",
                "alt_ar": "وحدات تكييف معبأة داخل مركبة نقل.",
                "category": "installations"}

    def test_complete_text_makes_a_pending_photograph_ready_at_once(self):
        item = self.pending_item(colour=(31, 41, 59))
        result = self.describe(item, **self.COMPLETE)
        self.assertEqual(result["item"]["status"], PhotoBatchItem.READY)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertEqual(item.metadata_source, "manual")
        self.assertEqual(item.publication_blockers(), [])

    def test_it_can_then_be_prepared_for_publication_without_waiting_for_anything(self):
        item = self.pending_item(colour=(61, 71, 89))
        self.describe(item, **self.COMPLETE)
        summary = self.prepare(item_ids=[item.uuid])
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(summary["excluded_count"], 0)

    def test_incomplete_text_leaves_it_pending(self):
        item = self.pending_item(colour=(91, 101, 119))
        result = self.describe(item, title_en="Only an English title")
        self.assertEqual(result["item"]["status"], PhotoBatchItem.PENDING)
        self.assertIn("Arabic title is empty", " ".join(result["remaining_problems"]))

    def test_filling_the_last_missing_field_is_what_moves_it(self):
        item = self.pending_item(colour=(121, 131, 149))
        self.describe(item, title_en=self.COMPLETE["title_en"],
                      title_ar=self.COMPLETE["title_ar"], alt_en=self.COMPLETE["alt_en"])
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.PENDING)
        result = self.describe(item, alt_ar=self.COMPLETE["alt_ar"])
        self.assertEqual(result["item"]["status"], PhotoBatchItem.READY)

    def test_a_setting_alone_never_describes_a_photograph(self):
        """Metadata that arrived with the item is not someone having described it. Ticking a box
        must not turn a queued photograph into a publishable one."""
        item = self.add_item(status=PhotoBatchItem.PENDING)      # arrives complete, unedited
        self.assertIsNone(item.human_edited_at)
        result = self.describe(item, featured=True)
        self.assertEqual(result["item"]["status"], PhotoBatchItem.PENDING)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.PENDING)

    def test_placeholder_text_never_counts_as_described(self):
        item = self.pending_item(
            colour=(151, 161, 179),
            placeholder_values={"title_en": "Field photograph", "title_ar": "صورة ميدانية",
                                "alt_en": "A field photograph awaiting description.",
                                "alt_ar": "صورة ميدانية بانتظار الوصف."})
        result = self.describe(
            item, title_en="Field photograph", title_ar="صورة ميدانية",
            alt_en="A field photograph awaiting description.",
            alt_ar="صورة ميدانية بانتظار الوصف.")
        self.assertEqual(result["item"]["status"], PhotoBatchItem.PENDING)
        self.assertIn("placeholder", " ".join(result["remaining_problems"]))

    def test_a_bulk_edit_describes_them_too(self):
        items = [self.pending_item(colour=(10 + n * 29, 60, 90)) for n in range(3)]
        result = self.structured("opal_gallery_bulk_update_metadata", {
            "batch_id": str(self.batch.uuid),
            "updates": [{"item_id": str(i.uuid), "version": i.fingerprint(), **self.COMPLETE}
                        for i in items]}, access=self.publisher_access)
        self.assertEqual(result["saved"], 3)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.status, PhotoBatchItem.READY)

    def test_the_batch_stops_saying_it_is_still_processing(self):
        item = self.pending_item(colour=(181, 191, 209))
        self.batch.refresh_status()
        self.assertEqual(self.batch.status, PhotoBatch.PROCESSING)
        self.describe(item, **self.COMPLETE)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, PhotoBatch.REVIEW)

    def test_the_scheduled_job_still_agrees_and_changes_nothing(self):
        """The rule moved; it did not change. The job that used to be the only place it lived
        must still reach the same answer, and must not undo the text."""
        from django.core.management import call_command
        item = self.pending_item(colour=(211, 221, 239))
        self.describe(item, **self.COMPLETE)
        call_command("process_photo_batches", verbosity=0)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertEqual(item.title_ar, self.COMPLETE["title_ar"])


@override_settings(**ON)
class GalleryUrlHostTests(PublicationTestCase):
    """A published photograph must come back with an address that works.

    Found on the live site: publishing returned http://localhost/gallery/#gallery. The path was
    right and the host was Wagtail's Site record, which says "localhost" on that deployment. It
    reads like an address, it is not one, and the project rule is that a URL this server hands
    out is either real or absent.
    """

    def a_gallery_page(self):
        from django.core.management import call_command

        from core.models import ContentPage
        call_command("seed_site", verbosity=0)
        home = HomePage.objects.get()
        gallery = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                              title_en="Our work", show_quote_form=False)
        home.add_child(instance=gallery)
        gallery.save_revision().publish()
        return gallery

    def test_the_host_comes_from_site_base_url_not_from_the_wagtail_site(self):
        from wagtail.models import Site
        self.a_gallery_page()
        site = Site.objects.get(is_default_site=True)
        self.assertEqual(site.hostname, "localhost", "the fixture must reproduce the live setup")

        url = publication.gallery_url()
        self.assertTrue(url.startswith(BASE), url)
        self.assertNotIn("localhost", url)
        self.assertTrue(url.endswith("/gallery/"), url)

    def test_a_published_photograph_reports_that_address(self):
        self.a_gallery_page()
        item = self.add_item()
        result = self.publish(self.prepare(item_ids=[item.uuid]))["structuredContent"]
        entry = result["results"][0]
        self.assertEqual(entry["gallery_url"], f"{BASE}/gallery/#gallery")
        self.assertEqual(entry["category_url"],
                         f"{BASE}/gallery/?category=installations#gallery")
        for value in (entry["gallery_url"], entry["category_url"]):
            self.assertNotIn("localhost", value)

    @override_settings(SITE_BASE_URL="")
    def test_without_site_base_url_it_falls_back_rather_than_inventing_a_host(self):
        """No issuer configured is a deployment mistake, not a licence to guess. The Wagtail
        value is at least the one the site itself would render."""
        self.a_gallery_page()
        self.assertEqual(publication.gallery_url(), "http://localhost/gallery/")

    def test_no_gallery_page_still_returns_nothing_rather_than_a_guess(self):
        self.assertEqual(publication.gallery_url(), "")
        item = self.add_item()
        result = self.publish(self.prepare(item_ids=[item.uuid]))["structuredContent"]
        self.assertEqual(result["results"][0]["gallery_url"], "")
        self.assertIn("no public URL", result["results"][0]["note"])
