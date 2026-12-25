"""Phase 3: browsing the published gallery, and taking a photograph back off it.

The questions this file exists to answer, each asserted on its own rather than argued for in a
docstring:

* can an ordinary editor, with no superuser anywhere in sight, read the gallery and nothing more;
* does a publisher's prepared removal stop working the moment their permission does;
* is a prepared request bound to the exact photographs -- their text, their settings, their file
  and their publication state -- so that anything moved in between refuses the whole operation;
* can a publication request and an unpublication request ever be used for one another;
* does unpublishing remove the photographs from every public listing, in both languages, while
  deleting nothing and preserving every historical record;
* and does the audit table answer "who took this down, when, and through which connection".

No superuser appears in this file. A superuser passes every ``has_perm``, so a permission suite
written with one proves that the code runs, not that the permissions hold.
"""
from __future__ import annotations

import threading

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import ContentPage, FieldPhoto, GalleryCategory, HomePage
from sitemcp import unpublication
from sitemcp.models import (PhotoBatchItem, PublicationRecord, PublicationRequest,
                            UnpublicationRecord, UnpublicationRequest)
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_mcp import BASE, McpTestCase

#: Both phase-3 capabilities on. Previews are a phase-2 flag and are reused deliberately.
ON = dict(OPAL_MCP_UNPUBLICATION_ENABLED=True, OPAL_MCP_IMAGE_PREVIEW_ENABLED=True,
          OPAL_MCP_PUBLICATION_ENABLED=True)

READ_SCOPES = "gallery:read gallery:write"
FULL_SCOPES = "gallery:read gallery:write gallery:publish gallery:unpublish"


def a_wagtail_image(name="legacy.jpg", colour=(90, 120, 150)):
    """An image in the Field gallery collection, as Wagtail's own uploader would make it.

    The post_save signal makes the FieldPhoto, exactly as it does for a photograph somebody drags
    into the admin -- which is how photographs that predate all of this got onto the site.
    """
    from django.core.files.uploadedfile import SimpleUploadedFile
    from wagtail.images import get_image_model

    from core.models import field_gallery_collection
    from sitemcp.tests.test_batches import photo_bytes

    data = photo_bytes(colour=colour)
    image = get_image_model()(title=name, collection=field_gallery_collection(create=True),
                              width=600, height=400)
    image.file = SimpleUploadedFile(name, data, content_type="image/jpeg")
    image.save()
    return image



def gallery_photo_ids(category_slug=""):
    """The standalone photographs the gallery page would show, in its order.

    Since albums share the feed its context holds *cards*, and a card is an album or a
    photograph. Reading that shape in one place keeps these tests about unpublication rather
    than about the gallery's internals.
    """
    from core.models import ContentPage
    cards = ContentPage.gallery_context(category_slug)["cards"]
    return [card.pk for card in cards if not card.is_album]


class UnpublicationTestCase(McpTestCase):
    """A gallery page, a home page, an editor, a publisher, and photographs already published."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        call_command("seed_site", verbosity=0)
        home = HomePage.objects.get()
        self.gallery_page = ContentPage(title="Gallery", slug="gallery", kind="gallery",
                                        title_en="Our work", show_quote_form=False)
        home.add_child(instance=self.gallery_page)
        self.gallery_page.save_revision().publish()

        self.maintenance = GalleryCategory.objects.create(name_en="Maintenance",
                                                          name_ar="الصيانة", slug="maintenance")

        # The editor: uploads and describes, and that is all. The publisher: the same plus
        # core.approve_fieldphoto. Both ordinary accounts from BatchTestCase.
        self.editor, self.publisher = self.uploader, self.approver
        self.editor_token, self.editor_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.editor,
            scope=FULL_SCOPES, audience=f"{BASE}/mcp")
        self.publisher_token, self.publisher_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.publisher,
            scope=FULL_SCOPES, audience=f"{BASE}/mcp")
        # A publisher whose token was granted before gallery:unpublish existed.
        self.old_token, self.old_access, _ = AccessToken.issue(
            client=self.oauth_client, user=self.publisher,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")

    # ------------------------------------------------------------ fixtures
    def a_published_photo(self, *, title_en="Rooftop unit", title_ar="وحدة على السطح",
                          alt_en="A rooftop condensing unit.", alt_ar="وحدة تكثيف على السطح.",
                          caption_en="", caption_ar="", category=None, featured=False,
                          show_on_homepage=False, home_order=0, sort_order=None,
                          approved=True, colour=(90, 120, 150)):
        """A published photograph with no MCP batch behind it: the legacy and Wagtail case."""
        image = a_wagtail_image(f"{title_en}.jpg", colour=colour)
        photo = FieldPhoto.objects.get(image=image)
        photo.title_en, photo.title_ar = title_en, title_ar
        photo.alt_en, photo.alt_ar = alt_en, alt_ar
        photo.caption_en, photo.caption_ar = caption_en, caption_ar
        photo.category = category if category is not None else self.category
        photo.featured, photo.show_on_homepage = featured, show_on_homepage
        photo.home_order, photo.sort_order = home_order, sort_order
        photo.approved_for_publication = approved
        photo.save()
        return photo

    def a_photo_published_through_mcp(self, **extra):
        """A photograph that went up through the MCP publication flow, record and all."""
        item = self.add_item(**extra)
        photo = item.publish(self.publisher, audit={"channel": PublicationRecord.MCP})
        return item, photo

    # ------------------------------------------------------------ helpers
    def listing(self, arguments=None, *, access=None):
        return self.structured("opal_gallery_list_published", arguments or {},
                               access=access or self.publisher_access)

    def prepare(self, photo_ids, *, access=None):
        return self.call("opal_gallery_prepare_unpublication",
                         {"photo_ids": [int(p) for p in photo_ids]},
                         access=access or self.publisher_access)

    def prepared(self, photo_ids, *, access=None):
        result = self.prepare(photo_ids, access=access)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def unpublish(self, summary, *, access=None, reference=None, request_id=None):
        return self.call("opal_gallery_unpublish", {
            "unpublication_request_id": (request_id if request_id is not None
                                         else summary["unpublication_request_id"]),
            "confirmation_reference": (reference if reference is not None
                                       else summary["confirmation_reference"])},
            access=access or self.publisher_access)


# ---------------------------------------------------------------- listing
@override_settings(**ON)
class ListPublishedTests(UnpublicationTestCase):
    def test_only_published_photographs_are_listed(self):
        published = self.a_published_photo(title_en="On the site")
        hidden = self.a_published_photo(title_en="Not approved", approved=False)
        result = self.listing()
        ids = [row["photo_id"] for row in result["photographs"]]
        self.assertIn(published.pk, ids)
        self.assertNotIn(hidden.pk, ids)
        self.assertEqual(result["total"], 1)

    def test_an_entry_carries_both_languages_the_category_and_the_urls(self):
        photo = self.a_published_photo(caption_en="On a rooftop.", caption_ar="على السطح.",
                                        category=self.maintenance, featured=True)
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        self.assertEqual(row["photo_id"], photo.pk)
        self.assertEqual(row["title_ar"], "وحدة على السطح")
        self.assertEqual(row["alt_ar"], "وحدة تكثيف على السطح.")
        self.assertEqual(row["caption_ar"], "على السطح.")
        self.assertEqual(row["category"], "maintenance")
        self.assertEqual(row["category_name_ar"], "الصيانة")
        self.assertTrue(row["featured"])
        self.assertEqual(row["publication_status"], "published")
        self.assertTrue(row["version"])
        self.assertEqual(row["gallery_url"], f"{BASE}/gallery/#gallery")
        self.assertEqual(row["category_url"], f"{BASE}/gallery/?category=maintenance#gallery")

    def test_every_public_url_uses_the_canonical_host(self):
        self.a_published_photo()
        result = self.listing()
        for value in [result["gallery_url"]] + [
                u for row in result["photographs"] for u in (row["gallery_url"],
                                                             row["category_url"])]:
            self.assertTrue(value.startswith(BASE), value)
            self.assertNotIn("localhost", value)

    def test_no_individual_photograph_url_is_invented(self):
        photo = self.a_published_photo()
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        self.assertNotIn(str(photo.pk), row["gallery_url"])
        self.assertIn("no individual photograph URL", row["note"])

    def test_searching_english_text(self):
        wanted = self.a_published_photo(title_en="Chiller installation", alt_en="An installation.")
        self.a_published_photo(title_en="Duct cleaning", alt_en="Cleaning.")
        result = self.listing({"search": "installation"})
        self.assertEqual([r["photo_id"] for r in result["photographs"]], [wanted.pk])

    def test_searching_arabic_text(self):
        wanted = self.a_published_photo(title_en="Maintenance visit", title_ar="زيارة صيانة",
                                         alt_ar="أعمال صيانة دورية.")
        self.a_published_photo(title_en="New install", title_ar="تركيب جديد",
                                alt_ar="تركيب وحدة جديدة.")
        result = self.listing({"search": "صيانة"})
        self.assertEqual([r["photo_id"] for r in result["photographs"]], [wanted.pk])

    def test_filtering_by_category(self):
        wanted = self.a_published_photo(title_en="A", category=self.maintenance)
        self.a_published_photo(title_en="B", category=self.category)
        result = self.listing({"category": "maintenance"})
        self.assertEqual([r["photo_id"] for r in result["photographs"]], [wanted.pk])

    def test_an_unknown_category_is_an_error_not_an_empty_list(self):
        """Empty results and a typo are different answers, and a model cannot tell them apart."""
        result = self.call("opal_gallery_list_published", {"category": "nonsense"},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("No gallery category", result["content"][0]["text"])

    def test_filtering_by_featured_and_homepage(self):
        featured = self.a_published_photo(title_en="Featured", featured=True)
        homepage = self.a_published_photo(title_en="Homepage", show_on_homepage=True)
        self.a_published_photo(title_en="Ordinary")
        self.assertEqual([r["photo_id"] for r in self.listing({"featured": True})["photographs"]],
                         [featured.pk])
        self.assertEqual(
            [r["photo_id"] for r in self.listing({"show_on_homepage": True})["photographs"]],
            [homepage.pk])

    def test_actual_homepage_visibility_is_reported_not_merely_the_tick(self):
        """Nine ticked, eight slots: the ninth is ticked and not on the home page."""
        photos = [self.a_published_photo(title_en=f"Home {i}", show_on_homepage=True,
                                          home_order=i)
                  for i in range(HomePage.HOME_GALLERY_LIMIT + 1)]
        result = self.listing({"show_on_homepage": True, "page_size": 50})
        visible = {r["photo_id"]: r["visible_on_homepage"] for r in result["photographs"]}
        self.assertEqual(sum(visible.values()), HomePage.HOME_GALLERY_LIMIT)
        self.assertFalse(visible[photos[-1].pk])
        self.assertEqual(len(result["homepage_photo_ids"]), HomePage.HOME_GALLERY_LIMIT)

    def test_pagination_defaults_to_ten_and_is_capped_at_fifty(self):
        for index in range(12):
            self.a_published_photo(title_en=f"Photo {index}")
        first = self.listing()
        self.assertEqual(first["page_size"], 10)
        self.assertEqual(len(first["photographs"]), 10)
        self.assertEqual(first["total"], 12)
        self.assertTrue(first["has_more"])
        second = self.listing({"page": 2})
        self.assertEqual(len(second["photographs"]), 2)
        self.assertFalse(second["has_more"])
        self.assertEqual(self.listing({"page_size": 500})["page_size"], 50)

    def test_pagination_is_deterministic_and_does_not_repeat_or_drop_photographs(self):
        for index in range(25):
            self.a_published_photo(title_en=f"Photo {index}")
        seen = []
        for page in (1, 2, 3):
            seen += [r["photo_id"] for r in self.listing({"page": page, "page_size": 10,
                                                          "sort": "gallery"})["photographs"]]
        self.assertEqual(len(seen), 25)
        self.assertEqual(len(set(seen)), 25)

    def test_the_gallery_sort_matches_the_order_the_website_shows(self):
        first = self.a_published_photo(title_en="Manual first", sort_order=1)
        second = self.a_published_photo(title_en="Manual second", sort_order=2)
        unordered = self.a_published_photo(title_en="No manual order")
        listed = [r["photo_id"] for r in self.listing({"sort": "gallery"})["photographs"]]
        on_page = gallery_photo_ids()
        self.assertEqual(listed, on_page)
        self.assertEqual(listed[:2], [first.pk, second.pk])
        self.assertIn(unordered.pk, listed)

    def test_newest_and_oldest_are_opposites_and_say_what_they_sort_by(self):
        first = self.a_published_photo(title_en="First")
        last = self.a_published_photo(title_en="Last")
        newest = self.listing({"sort": "newest"})
        self.assertEqual(newest["photographs"][0]["photo_id"], last.pk)
        self.assertIn("not necessarily when it was published", newest["sort_note"])
        self.assertEqual(self.listing({"sort": "oldest"})["photographs"][0]["photo_id"], first.pk)

    def test_an_unknown_sort_is_refused(self):
        result = self.call("opal_gallery_list_published", {"sort": "sideways"},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])

    def test_a_legacy_photograph_has_no_publication_timestamp_and_says_why(self):
        photo = self.a_published_photo()
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        self.assertIsNone(row["published_at"])
        self.assertEqual(row["published_at_source"], "no_publication_record")
        self.assertIn("no publication record", row["published_at_note"])

    def test_created_is_never_passed_off_as_a_publication_time(self):
        photo = self.a_published_photo()
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        self.assertIsNone(row["published_at"])
        self.assertNotIn(photo.created.isoformat(), str(row))

    def test_a_photograph_published_through_mcp_reports_its_publication_time(self):
        _item, photo = self.a_photo_published_through_mcp()
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        record = PublicationRecord.objects.get(photo_pk=photo.pk)
        self.assertEqual(row["published_at"], record.approved_at.isoformat())
        self.assertEqual(row["published_at_source"], "publication_record")

    def test_a_photograph_republished_by_hand_reports_no_time_rather_than_the_old_one(self):
        """Unpublished, then re-ticked in Wagtail. Wagtail records no time, so neither do we."""
        _item, photo = self.a_photo_published_through_mcp()
        self.unpublish(self.prepared([photo.pk]))
        photo.refresh_from_db()
        photo.approved_for_publication = True
        photo.save()
        row = self.listing({"photo_id": photo.pk})["photographs"][0]
        self.assertIsNone(row["published_at"])
        self.assertEqual(row["published_at_source"], "republished_manually")
        self.assertIn("published again by hand", row["published_at_note"])

    def test_a_date_range_filters_on_recorded_publication_times(self):
        _item, published = self.a_photo_published_through_mcp()
        legacy = self.a_published_photo(title_en="Legacy")
        today = timezone.localtime().date().isoformat()
        result = self.listing({"published_from": today})
        ids = [r["photo_id"] for r in result["photographs"]]
        self.assertIn(published.pk, ids)
        self.assertNotIn(legacy.pk, ids)
        self.assertIn("no recorded publication time", result["date_filter_note"])

    def test_a_date_range_that_excludes_everything_returns_nothing(self):
        self.a_photo_published_through_mcp()
        result = self.listing({"published_to": "2020-01-01"})
        self.assertEqual(result["total"], 0)

    def test_a_malformed_date_is_refused(self):
        result = self.call("opal_gallery_list_published", {"published_from": "last Tuesday"},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])

    def test_the_listing_says_a_position_is_not_an_id(self):
        self.a_published_photo()
        self.assertIn("is not an id", self.listing()["note"])


# ---------------------------------------------------------------- previews
@override_settings(**ON)
class PublishedPreviewTests(UnpublicationTestCase):
    def preview(self, photo_id, *, size=None, access=None):
        arguments = {"photo_id": int(photo_id)}
        if size:
            arguments["size"] = size
        return self.call("opal_gallery_get_published_preview", arguments,
                         access=access or self.publisher_access)

    def test_a_preview_comes_back_as_mcp_image_content(self):
        photo = self.a_published_photo()
        result = self.preview(photo.pk)
        self.assertFalse(result.get("isError"), result)
        image = next(c for c in result["content"] if c["type"] == "image")
        self.assertEqual(image["mimeType"], "image/jpeg")
        self.assertTrue(image["data"])
        # Carried once: the base64 is in the content block and not repeated in the data.
        self.assertNotIn("_image", result["structuredContent"])

    def test_a_legacy_photograph_with_no_batch_previews_fine(self):
        """Nothing in private storage, no PhotoBatchItem, no PublicationRecord. It still works."""
        photo = self.a_published_photo()
        self.assertFalse(PhotoBatchItem.objects.filter(published_photo=photo).exists())
        result = self.preview(photo.pk)
        self.assertFalse(result.get("isError"), result)

    def test_a_photograph_whose_batch_has_been_cleaned_up_still_previews(self):
        item, photo = self.a_photo_published_through_mcp()
        from sitemcp import storage
        storage.discard_batch(self.batch.uuid)
        self.batch.delete()
        self.assertFalse(PhotoBatchItem.objects.filter(pk=item.pk).exists())
        result = self.preview(photo.pk)
        self.assertFalse(result.get("isError"), result)

    def test_the_three_sizes_bound_the_longest_edge(self):
        photo = self.a_published_photo()
        for size, edge in (("small", 512), ("medium", 896), ("large", 1280)):
            result = self.preview(photo.pk, size=size)["structuredContent"]
            self.assertLessEqual(max(result["preview_dimensions"].values()), edge)

    def test_the_aspect_ratio_is_preserved(self):
        photo = self.a_published_photo()
        result = self.preview(photo.pk, size="small")["structuredContent"]
        original = result["original_dimensions"]
        shown = result["preview_dimensions"]
        self.assertAlmostEqual(original["width"] / original["height"],
                               shown["width"] / shown["height"], places=1)

    def test_the_preview_carries_no_exif_or_gps(self):
        import base64
        import io

        from PIL import Image
        photo = self.a_published_photo()
        result = self.preview(photo.pk)["structuredContent"]
        image = next(c for c in self.preview(photo.pk)["content"] if c["type"] == "image")
        with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as rendered:
            self.assertFalse(dict(rendered.getexif()))
            self.assertIsNone(rendered.info.get("icc_profile"))
        self.assertEqual(result["preview_media_type"], "image/jpeg")

    def test_no_storage_path_or_url_for_the_original_is_returned(self):
        photo = self.a_published_photo()
        result = self.preview(photo.pk)["structuredContent"]
        body = str(result)
        self.assertNotIn(photo.image.file.name, body)
        self.assertNotIn("/media/original_images", body)

    def test_identifying_metadata_comes_with_the_preview(self):
        photo = self.a_published_photo(category=self.maintenance, featured=True)
        result = self.preview(photo.pk)["structuredContent"]
        self.assertEqual(result["photo_id"], photo.pk)
        self.assertEqual(result["title_ar"], "وحدة على السطح")
        self.assertEqual(result["category"], "maintenance")
        self.assertTrue(result["featured"])
        self.assertTrue(result["version"])

    def test_the_note_treats_text_in_the_photograph_as_untrusted(self):
        photo = self.a_published_photo()
        self.assertIn("untrusted content", self.preview(photo.pk)["structuredContent"]["note"])

    def test_an_unpublished_photograph_is_never_returned(self):
        photo = self.a_published_photo(approved=False)
        result = self.preview(photo.pk)
        self.assertTrue(result["isError"])
        self.assertIn("No published photograph", result["content"][0]["text"])

    def test_a_photograph_that_does_not_exist_reads_the_same_way(self):
        result = self.preview(999999)
        self.assertTrue(result["isError"])
        self.assertIn("No published photograph", result["content"][0]["text"])

    @override_settings(OPAL_MCP_IMAGE_PREVIEW_ENABLED=False)
    def test_the_preview_flag_still_governs_published_photographs(self):
        photo = self.a_published_photo()
        result = self.preview(photo.pk)
        self.assertTrue(result["isError"])
        self.assertIn("OPAL_MCP_IMAGE_PREVIEW_ENABLED", result["content"][0]["text"])


# ---------------------------------------------------------------- the gates
@override_settings(**ON)
class PermissionTests(UnpublicationTestCase):
    def test_an_editor_may_browse_the_published_gallery(self):
        photo = self.a_published_photo()
        result = self.listing(access=self.editor_access)
        self.assertEqual([r["photo_id"] for r in result["photographs"]], [photo.pk])

    def test_an_editor_may_preview_a_published_photograph(self):
        photo = self.a_published_photo()
        result = self.call("opal_gallery_get_published_preview", {"photo_id": photo.pk},
                           access=self.editor_access)
        self.assertFalse(result.get("isError"), result)

    def test_an_editor_may_not_prepare_an_unpublication(self):
        photo = self.a_published_photo()
        result = self.prepare([photo.pk], access=self.editor_access)
        self.assertTrue(result["isError"])
        self.assertIn("core.approve_fieldphoto", result["content"][0]["text"])
        self.assertEqual(UnpublicationRequest.objects.count(), 0)

    def test_an_editor_may_not_execute_one_prepared_by_a_publisher(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        result = self.unpublish(summary, access=self.editor_access)
        self.assertTrue(result["isError"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_an_editor_cannot_modify_published_content_through_any_tool(self):
        """There is no tool that edits a published photograph; the editor has no door to one."""
        photo = self.a_published_photo()
        from sitemcp import tools
        names = [t["name"] for t in tools.public_listing()]
        self.assertNotIn("opal_gallery_update_published_metadata", names)
        before = (photo.title_en, photo.alt_ar, photo.featured)
        self.listing(access=self.editor_access)
        photo.refresh_from_db()
        self.assertEqual((photo.title_en, photo.alt_ar, photo.featured), before)

    def test_a_publisher_prepares_and_executes(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        result = self.unpublish(summary)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["structuredContent"]["unpublished_count"], 1)
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)

    def test_a_token_without_the_unpublish_scope_is_refused_with_a_challenge(self):
        photo = self.a_published_photo()
        response = self.rpc("tools/call", {"name": "opal_gallery_prepare_unpublication",
                                           "arguments": {"photo_ids": [photo.pk]}},
                            access=self.old_access)
        self.assertEqual(response.status_code, 403)
        self.assertIn("gallery:unpublish", response["WWW-Authenticate"])

    def test_a_token_without_the_scope_is_not_even_shown_the_tools(self):
        """A connector authorised before this existed sees the connector it has always seen."""
        listed = self.rpc("tools/list", access=self.old_access).json()["result"]["tools"]
        names = [tool["name"] for tool in listed]
        self.assertIn("opal_gallery_list_published", names)
        self.assertNotIn("opal_gallery_prepare_unpublication", names)
        self.assertNotIn("opal_gallery_unpublish", names)

    def test_browsing_needs_only_the_read_scope(self):
        self.a_published_photo()
        _t, read_only, _r = AccessToken.issue(
            client=self.oauth_client, user=self.publisher, scope="gallery:read",
            audience=f"{BASE}/mcp")
        result = self.call("opal_gallery_list_published", {}, access=read_only)
        self.assertFalse(result.get("isError"), result)

    def test_a_publisher_downgraded_to_editor_after_preparing_cannot_execute(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        self.publisher.user_permissions.remove(
            Permission.objects.get(codename="approve_fieldphoto",
                                   content_type__app_label="core"))
        self.publisher = type(self.publisher).objects.get(pk=self.publisher.pk)
        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("core.approve_fieldphoto", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_revoked_token_cannot_execute_a_prepared_request(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        AccessToken.objects.filter(pk=self.publisher_token.pk).update(
            revoked_at=timezone.now())
        response = self.rpc("tools/call", {"name": "opal_gallery_unpublish", "arguments": {
            "unpublication_request_id": summary["unpublication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]}},
            access=self.publisher_access)
        self.assertEqual(response.status_code, 401)
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_deactivated_account_cannot_execute_a_prepared_request(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        self.publisher.is_active = False
        self.publisher.save()
        response = self.rpc("tools/call", {"name": "opal_gallery_unpublish", "arguments": {
            "unpublication_request_id": summary["unpublication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]}},
            access=self.publisher_access)
        self.assertEqual(response.status_code, 401)
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_an_account_with_no_gallery_permissions_cannot_even_browse(self):
        from django.contrib.auth.models import Group
        self.publisher.groups.remove(Group.objects.get(name="gallery"))
        self.publisher.user_permissions.remove(
            Permission.objects.get(codename="approve_fieldphoto",
                                   content_type__app_label="core"))
        result = self.call("opal_gallery_list_published", {}, access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("no gallery permissions", result["content"][0]["text"])


@override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=False, OPAL_MCP_IMAGE_PREVIEW_ENABLED=True,
                   OPAL_MCP_PUBLICATION_ENABLED=True)
class FeatureFlagTests(UnpublicationTestCase):
    def test_browsing_still_works_with_the_flag_off(self):
        photo = self.a_published_photo()
        self.assertEqual([r["photo_id"] for r in self.listing()["photographs"]], [photo.pk])

    def test_previews_still_work_with_the_flag_off(self):
        photo = self.a_published_photo()
        result = self.call("opal_gallery_get_published_preview", {"photo_id": photo.pk},
                           access=self.publisher_access)
        self.assertFalse(result.get("isError"), result)

    def test_preparing_is_refused_and_names_the_setting(self):
        photo = self.a_published_photo()
        result = self.prepare([photo.pk])
        self.assertTrue(result["isError"])
        self.assertIn("OPAL_MCP_UNPUBLICATION_ENABLED", result["content"][0]["text"])
        self.assertEqual(UnpublicationRequest.objects.count(), 0)

    def test_executing_is_refused_even_for_a_request_prepared_while_it_was_on(self):
        photo = self.a_published_photo()
        with override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=True):
            summary = self.prepared([photo.pk])
        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("OPAL_MCP_UNPUBLICATION_ENABLED", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_publication_through_mcp_is_unaffected(self):
        item = self.add_item()
        prepared = self.structured("opal_gallery_prepare_publication",
                                   {"batch_id": str(self.batch.uuid),
                                    "item_ids": [str(item.uuid)]},
                                   access=self.publisher_access)
        result = self.call("opal_gallery_publish", {
            "publication_request_id": prepared["publication_request_id"],
            "confirmation_reference": prepared["confirmation_reference"]},
            access=self.publisher_access)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["structuredContent"]["published_count"], 1)

    def test_the_consent_page_does_not_offer_a_switched_off_capability(self):
        self.client.force_login(self.publisher)
        page = self.client.get(self.authorize_url())
        self.assertNotContains(page, "grant_unpublish")

    def authorize_url(self):
        import base64
        import hashlib
        verifier = "a" * 64
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return (f"{reverse('sitemcp_oauth_authorize')}?client_id={self.oauth_client.client_id}"
                f"&redirect_uri={self.oauth_client.redirect_uris[0]}&response_type=code"
                f"&code_challenge={challenge}&code_challenge_method=S256")


# ---------------------------------------------------------------- preparation
@override_settings(**ON)
class PrepareTests(UnpublicationTestCase):
    def test_preparation_changes_nothing(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)
        self.assertTrue(summary["nothing_changed_yet"])
        self.assertEqual(UnpublicationRecord.objects.count(), 0)

    def test_the_summary_names_what_a_person_has_to_decide_about(self):
        photo = self.a_published_photo(title_en="Rooftop unit", title_ar="وحدة على السطح",
                                        category=self.maintenance, featured=True,
                                        show_on_homepage=True)
        summary = self.prepared([photo.pk])
        self.assertEqual(summary["affected_count"], 1)
        self.assertEqual(summary["affected_featured_count"], 1)
        self.assertEqual(summary["affected_on_homepage_count"], 1)
        self.assertEqual(summary["categories"], ["maintenance"])
        self.assertEqual(summary["included"][0]["title_ar"], "وحدة على السطح")
        self.assertIn("Rooftop unit", summary["human_summary"])
        self.assertIn("ask them plainly", summary["human_summary"])
        self.assertFalse(summary["is_deletion"])
        self.assertIn("deletes nothing", summary["deletion_note"])

    def test_the_request_expires_in_ten_minutes_and_is_bound_to_the_user_and_client(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        record = UnpublicationRequest.objects.get(uuid=summary["unpublication_request_id"])
        self.assertEqual(record.user, self.publisher)
        self.assertEqual(record.oauth_client, self.oauth_client)
        self.assertLessEqual(summary["expires_in_seconds"], 600)
        self.assertGreater(summary["expires_in_seconds"], 540)

    def test_the_request_records_each_photograph_s_fingerprint(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        self.assertEqual(summary["included"][0]["version"], photo.fingerprint())

    def test_a_mixed_selection_includes_what_it_can_and_says_why_for_the_rest(self):
        published = self.a_published_photo(title_en="Published")
        already = self.a_published_photo(title_en="Already off", approved=False)
        summary = self.prepared([published.pk, already.pk, 999999])
        self.assertEqual(summary["included_photo_ids"], [published.pk])
        excluded = {e["photo_id"]: e["reasons"] for e in summary["excluded"]}
        self.assertIn("already not published", " ".join(excluded[already.pk]))
        self.assertIn("no photograph with this id", " ".join(excluded[999999]).lower())

    def test_a_selection_with_nothing_usable_is_refused(self):
        already = self.a_published_photo(approved=False)
        result = self.prepare([already.pk])
        self.assertTrue(result["isError"])
        self.assertEqual(UnpublicationRequest.objects.count(), 0)

    def test_there_is_no_unpublish_everything(self):
        self.a_published_photo()
        result = self.call("opal_gallery_prepare_unpublication", {"photo_ids": []},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("no wildcard", result["content"][0]["text"])

    def test_the_schema_offers_no_wildcard_argument(self):
        from sitemcp import tools
        schema = tools.BY_NAME["opal_gallery_prepare_unpublication"]["inputSchema"]
        self.assertEqual(set(schema["properties"]), {"photo_ids"})
        self.assertEqual(schema["properties"]["photo_ids"]["maxItems"], 50)

    def test_more_than_fifty_photographs_is_refused(self):
        result = self.call("opal_gallery_prepare_unpublication",
                           {"photo_ids": list(range(1, 60))},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("At most 50", result["content"][0]["text"])

    def test_duplicate_ids_are_counted_once(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk, photo.pk, photo.pk])
        self.assertEqual(summary["included_photo_ids"], [photo.pk])

    def test_the_homepage_effect_reports_a_photograph_moving_up(self):
        """Nine ticked, eight shown. Removing one of the eight promotes the ninth, by itself."""
        photos = [self.a_published_photo(title_en=f"Home {i}", show_on_homepage=True,
                                          home_order=i)
                  for i in range(HomePage.HOME_GALLERY_LIMIT + 1)]
        summary = self.prepared([photos[0].pk])
        effect = summary["homepage_effect"]
        self.assertIn(photos[0].pk, effect["removed_from_homepage"])
        self.assertEqual(effect["promoted_into_homepage"], [photos[-1].pk])
        self.assertEqual(effect["homepage_count_after"], HomePage.HOME_GALLERY_LIMIT)
        self.assertIn("will move up", effect["note"])

    def test_the_homepage_effect_reports_a_slot_simply_emptying(self):
        photo = self.a_published_photo(show_on_homepage=True)
        effect = self.prepared([photo.pk])["homepage_effect"]
        self.assertEqual(effect["homepage_count_after"], 0)
        self.assertEqual(effect["promoted_into_homepage"], [])
        self.assertIn("nothing ticked and waiting", effect["note"])


# ---------------------------------------------------------------- execution
@override_settings(**ON)
class UnpublishTests(UnpublicationTestCase):
    def test_the_photograph_leaves_every_public_listing(self):
        photo = self.a_published_photo(category=self.maintenance, featured=True,
                                        show_on_homepage=True)
        self.unpublish(self.prepared([photo.pk]))

        self.assertNotIn(photo.pk, [p.pk for p in HomePage.objects.get().home_gallery()])
        self.assertNotIn(photo.pk, gallery_photo_ids())
        self.assertNotIn(photo.pk, gallery_photo_ids("maintenance"))
        self.assertFalse(FieldPhoto.objects.filter(pk=photo.pk, featured=True,
                                                   approved_for_publication=True).exists())
        self.assertNotIn(self.maintenance.pk,
                         [c.pk for c in GalleryCategory.with_approved_photos()])
        self.assertEqual(self.listing({"photo_id": photo.pk})["total"], 0)

    def test_it_is_gone_from_the_public_pages_in_both_languages(self):
        photo = self.a_published_photo(title_en="Rooftop unit", title_ar="وحدة على السطح",
                                        alt_en="A rooftop condensing unit.",
                                        alt_ar="وحدة تكثيف على السطح.")
        self.assertContains(self.client.get("/gallery/"), "A rooftop condensing unit.")
        self.assertContains(self.client.get("/ar/gallery/"), "وحدة تكثيف على السطح.")

        self.unpublish(self.prepared([photo.pk]))
        for path in ("/gallery/", "/ar/gallery/"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "A rooftop condensing unit.")
            self.assertNotContains(page, "وحدة تكثيف على السطح.")

    def test_the_result_counts_and_names_every_photograph(self):
        first = self.a_published_photo(title_en="First")
        second = self.a_published_photo(title_en="Second")
        result = self.unpublish(self.prepared([first.pk, second.pk]))["structuredContent"]
        self.assertEqual(result["unpublished_count"], 2)
        self.assertEqual(result["already_unpublished_count"], 0)
        self.assertEqual(result["failed_count"], 0)
        self.assertEqual({r["photo_id"] for r in result["results"]}, {first.pk, second.pk})
        self.assertTrue(all(r["status"] == "unpublished" for r in result["results"]))
        self.assertTrue(result["audit_recorded"])
        self.assertEqual(result["gallery_url"], f"{BASE}/gallery/")
        self.assertEqual(result["results"][0]["gallery_url"], f"{BASE}/gallery/#gallery")

    def test_the_result_reports_the_updated_homepage(self):
        photos = [self.a_published_photo(title_en=f"Home {i}", show_on_homepage=True,
                                          home_order=i)
                  for i in range(HomePage.HOME_GALLERY_LIMIT + 1)]
        result = self.unpublish(self.prepared([photos[0].pk]))["structuredContent"]
        self.assertNotIn(photos[0].pk, result["homepage"]["photo_ids_now"])
        self.assertEqual(result["homepage"]["promoted_into_homepage"], [photos[-1].pk])
        self.assertEqual(result["homepage"]["count_now"], HomePage.HOME_GALLERY_LIMIT)

    def test_nothing_is_deleted(self):
        item, photo = self.a_photo_published_through_mcp()
        image_id = photo.image_id
        file_name = photo.image.file.name
        photo.image.get_rendition("fill-96x96|format-webp")
        rendition_count = photo.image.renditions.count()

        self.unpublish(self.prepared([photo.pk]))

        from wagtail.images import get_image_model
        self.assertTrue(FieldPhoto.objects.filter(pk=photo.pk).exists())
        self.assertTrue(get_image_model().objects.filter(pk=image_id).exists())
        self.assertEqual(get_image_model().objects.get(pk=image_id).file.name, file_name)
        self.assertEqual(get_image_model().objects.get(pk=image_id).renditions.count(),
                         rendition_count)
        self.assertTrue(PhotoBatchItem.objects.filter(pk=item.pk).exists())
        self.assertEqual(PublicationRecord.objects.filter(photo_pk=photo.pk).count(), 1)

    def test_the_result_distinguishes_removal_from_deletion_and_from_revoking_urls(self):
        photo = self.a_published_photo()
        result = self.unpublish(self.prepared([photo.pk]))["structuredContent"]
        self.assertIn("Nothing was deleted", result["deletion_note"])
        self.assertIn("does not revoke direct media URLs", result["cache_note"])
        self.assertIn("for as long as the file exists", result["cache_note"])
        self.assertIn("Approved for publication", result["restore_note"])

    def test_metadata_and_settings_are_untouched(self):
        photo = self.a_published_photo(title_en="Rooftop unit", title_ar="وحدة على السطح",
                                        caption_en="On a rooftop.", caption_ar="على السطح.",
                                        category=self.maintenance, featured=True,
                                        show_on_homepage=True, home_order=3, sort_order=7)
        before = FieldPhoto.objects.values().get(pk=photo.pk)
        self.unpublish(self.prepared([photo.pk]))
        after = FieldPhoto.objects.values().get(pk=photo.pk)
        changed = {k for k in before if before[k] != after[k]}
        self.assertEqual(changed, {"approved_for_publication", "updated"})

    def test_the_publication_record_is_preserved_exactly(self):
        _item, photo = self.a_photo_published_through_mcp()
        before = list(PublicationRecord.objects.filter(photo_pk=photo.pk).values())
        self.unpublish(self.prepared([photo.pk]))
        after = list(PublicationRecord.objects.filter(photo_pk=photo.pk).values())
        self.assertEqual(before, after)
        self.assertEqual(after[0]["outcome"], PublicationRecord.PUBLISHED)

    def test_nothing_republishes_a_photograph_automatically(self):
        photo = self.a_published_photo()
        self.unpublish(self.prepared([photo.pk]))
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)
        self.listing()
        self.call("opal_gallery_get_published_preview", {"photo_id": photo.pk},
                  access=self.publisher_access)
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)

    def test_an_old_publication_request_cannot_be_replayed_to_republish(self):
        item = self.add_item()
        prepared = self.structured("opal_gallery_prepare_publication",
                                   {"batch_id": str(self.batch.uuid),
                                    "item_ids": [str(item.uuid)]},
                                   access=self.publisher_access)
        self.call("opal_gallery_publish", {
            "publication_request_id": prepared["publication_request_id"],
            "confirmation_reference": prepared["confirmation_reference"]},
            access=self.publisher_access)
        item.refresh_from_db()
        photo = item.published_photo
        self.unpublish(self.prepared([photo.pk]))

        replay = self.call("opal_gallery_publish", {
            "publication_request_id": prepared["publication_request_id"],
            "confirmation_reference": prepared["confirmation_reference"]},
            access=self.publisher_access)
        self.assertTrue(replay["structuredContent"].get("idempotent_replay"))
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)

    def test_preparing_a_fresh_publication_for_the_same_item_does_not_republish_it(self):
        item, photo = self.a_photo_published_through_mcp()
        self.unpublish(self.prepared([photo.pk]))
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(self.batch.uuid), "item_ids": [str(item.uuid)]},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)


# ---------------------------------------------------------------- binding and replay
@override_settings(**ON)
class RequestBindingTests(UnpublicationTestCase):
    def test_an_expired_request_is_refused(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        UnpublicationRequest.objects.filter(uuid=summary["unpublication_request_id"]).update(
            expires=timezone.now() - timezone.timedelta(seconds=1))
        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("expired", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_wrong_confirmation_reference_is_refused(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        result = self.unpublish(summary, reference="000000000000")
        self.assertTrue(result["isError"])
        self.assertIn("confirmation reference", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_an_empty_confirmation_reference_is_refused(self):
        photo = self.a_published_photo()
        result = self.unpublish(self.prepared([photo.pk]), reference="")
        self.assertTrue(result["isError"])

    def test_another_user_s_request_is_refused(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        other = type(self.publisher).objects.create_user("other-publisher", password="x" * 14)
        other.user_permissions.add(Permission.objects.get(
            codename="approve_fieldphoto", content_type__app_label="core"))
        other.user_permissions.add(Permission.objects.get(
            codename="add_fieldphoto", content_type__app_label="core"))
        _t, other_access, _r = AccessToken.issue(
            client=self.oauth_client, user=other, scope=FULL_SCOPES, audience=f"{BASE}/mcp")
        result = self.unpublish(summary, access=other_access)
        self.assertTrue(result["isError"])
        self.assertIn("No unpublication request", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_another_oauth_client_s_request_is_refused(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        second_client, _ = OAuthClient.register(name="ChatGPT",
                                                redirect_uris=["https://chatgpt.com/cb"])
        _t, other_access, _r = AccessToken.issue(
            client=second_client, user=self.publisher, scope=FULL_SCOPES,
            audience=f"{BASE}/mcp")
        result = self.unpublish(summary, access=other_access)
        self.assertTrue(result["isError"])
        self.assertIn("different OAuth client", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_publication_request_id_is_not_accepted_here(self):
        item = self.add_item()
        publication = self.structured("opal_gallery_prepare_publication",
                                      {"batch_id": str(self.batch.uuid),
                                       "item_ids": [str(item.uuid)]},
                                      access=self.publisher_access)
        result = self.call("opal_gallery_unpublish", {
            "unpublication_request_id": publication["publication_request_id"],
            "confirmation_reference": publication["confirmation_reference"]},
            access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("No unpublication request", result["content"][0]["text"])
        self.assertEqual(
            PublicationRequest.objects.get(uuid=publication["publication_request_id"]).state,
            PublicationRequest.PENDING)

    def test_an_unpublication_request_id_is_not_accepted_by_publish(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        result = self.call("opal_gallery_publish", {
            "publication_request_id": summary["unpublication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]},
            access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("No publication request", result["content"][0]["text"])
        self.assertEqual(
            UnpublicationRequest.objects.get(uuid=summary["unpublication_request_id"]).state,
            UnpublicationRequest.PENDING)

    def test_a_nonsense_request_id_reads_as_not_found_rather_than_a_server_fault(self):
        result = self.call("opal_gallery_unpublish", {
            "unpublication_request_id": "not-a-uuid", "confirmation_reference": "abc"},
            access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("No unpublication request", result["content"][0]["text"])

    def test_a_photograph_edited_after_preparation_refuses_the_whole_request(self):
        first = self.a_published_photo(title_en="First")
        second = self.a_published_photo(title_en="Second")
        summary = self.prepared([first.pk, second.pk])
        second.caption_en = "Edited after the summary was read."
        second.save()

        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        message = result["content"][0]["text"]
        self.assertIn("changed after the summary was prepared", message)
        self.assertIn("nothing on the website has changed", message)
        for photo in (first, second):
            photo.refresh_from_db()
            self.assertTrue(photo.approved_for_publication)
        self.assertEqual(UnpublicationRecord.objects.count(), 0)

    def test_a_setting_changed_after_preparation_refuses_it_too(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        photo.featured = True
        photo.save()
        self.assertTrue(self.unpublish(summary)["isError"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_photograph_unpublished_and_republished_in_between_refuses_it(self):
        """The state is back where it started, and the request is still stale."""
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        photo.approved_for_publication = False
        photo.save()
        photo.approved_for_publication = True
        photo.save()

        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("changed after the summary", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_replacing_the_image_file_refuses_it_even_with_the_same_image_id(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        from django.core.files.uploadedfile import SimpleUploadedFile

        from sitemcp.tests.test_batches import photo_bytes
        image = photo.image
        image_id = image.pk
        image.file = SimpleUploadedFile("swapped.jpg", photo_bytes(colour=(5, 5, 5)),
                                        content_type="image/jpeg")
        # What Wagtail's own image form does when somebody replaces the file: the hash and the
        # size are recomputed. The image id does not change, which is the point of the test.
        image._set_image_file_metadata()
        image.save()
        self.assertEqual(photo.image_id, image_id)

        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("changed after the summary", result["content"][0]["text"])
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)

    def test_a_refused_request_cannot_be_retried_and_must_be_prepared_again(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        photo.caption_en = "Edited."
        photo.save()
        self.assertTrue(self.unpublish(summary)["isError"])

        photo.refresh_from_db()
        second = self.unpublish(summary)
        self.assertTrue(second["isError"])
        self.assertIn("no longer valid", second["content"][0]["text"])

        fresh = self.prepared([photo.pk])
        self.assertFalse(self.unpublish(fresh).get("isError"))

    def test_a_deleted_photograph_refuses_the_whole_request(self):
        first = self.a_published_photo(title_en="First")
        second = self.a_published_photo(title_en="Second")
        summary = self.prepared([first.pk, second.pk])
        FieldPhoto.objects.filter(pk=second.pk).delete()
        result = self.unpublish(summary)
        self.assertTrue(result["isError"])
        self.assertIn("no longer exists", result["content"][0]["text"])
        first.refresh_from_db()
        self.assertTrue(first.approved_for_publication)

    def test_a_repeated_call_replays_the_first_outcome(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        first = self.unpublish(summary)["structuredContent"]
        second = self.unpublish(summary)["structuredContent"]
        self.assertTrue(second.get("idempotent_replay"))
        self.assertEqual(first["unpublished_count"], second["unpublished_count"])
        self.assertEqual(UnpublicationRecord.objects.count(), 1)

    def test_a_photograph_already_unpublished_by_hand_is_reported_not_failed(self):
        """Idempotent from the other direction: somebody unticked it in Wagtail first."""
        first = self.a_published_photo(title_en="First")
        second = self.a_published_photo(title_en="Second")
        summary = self.prepared([first.pk, second.pk])
        FieldPhoto.objects.filter(pk=second.pk).update(approved_for_publication=False)

        result = self.unpublish(summary)["structuredContent"]
        self.assertEqual(result["unpublished_count"], 1)
        self.assertEqual(result["already_unpublished_count"], 1)
        self.assertEqual(result["failed_count"], 0)
        statuses = {r["photo_id"]: r["status"] for r in result["results"]}
        self.assertEqual(statuses[second.pk], "already_unpublished")


# ---------------------------------------------------------------- audit
@override_settings(**ON)
class AuditTests(UnpublicationTestCase):
    def test_a_record_is_written_for_every_unpublished_photograph(self):
        photo = self.a_published_photo(title_en="Rooftop unit", title_ar="وحدة على السطح",
                                        category=self.maintenance, featured=True,
                                        show_on_homepage=True)
        summary = self.prepared([photo.pk])
        self.unpublish(summary)

        record = UnpublicationRecord.objects.get(photo_pk=photo.pk)
        self.assertEqual(record.outcome, UnpublicationRecord.UNPUBLISHED)
        self.assertEqual(record.unpublished_by, self.publisher)
        self.assertEqual(record.unpublished_by_username, self.publisher.username)
        self.assertEqual(record.channel, UnpublicationRecord.MCP)
        self.assertEqual(record.oauth_client_id, self.oauth_client.client_id)
        self.assertEqual(record.oauth_client_name, self.oauth_client.name)
        self.assertEqual(str(record.unpublication_request_uuid),
                         summary["unpublication_request_id"])
        self.assertTrue(record.previous_approved_for_publication)
        self.assertFalse(record.new_approved_for_publication)
        self.assertTrue(record.was_featured)
        self.assertTrue(record.was_on_homepage)
        self.assertEqual(record.previous_publication_settings["home_order"], 0)
        self.assertEqual(record.title_ar, "وحدة على السطح")
        self.assertEqual(record.category_slug, "maintenance")
        self.assertIsNotNone(record.unpublished_at)

    def test_the_record_carries_both_fingerprints(self):
        photo = self.a_published_photo()
        summary = self.prepared([photo.pk])
        prepared_version = summary["included"][0]["version"]
        self.unpublish(summary)
        record = UnpublicationRecord.objects.get(photo_pk=photo.pk)
        self.assertEqual(record.prepared_fingerprint, prepared_version)
        self.assertEqual(record.executed_fingerprint, prepared_version)

    def test_the_record_never_claims_verified_human_approval(self):
        photo = self.a_published_photo()
        result = self.unpublish(self.prepared([photo.pk]))["structuredContent"]
        record = UnpublicationRecord.objects.get(photo_pk=photo.pk)
        self.assertFalse(record.independently_verified_approval)
        self.assertEqual(record.approval_mechanism, "mcp_client_mediated_confirmation")
        self.assertFalse(result["independently_verified_human_approval"])
        self.assertIn("cannot verify that a person approved this", result["approval_note"])

    def test_no_token_or_secret_is_written_to_the_record(self):
        photo = self.a_published_photo()
        self.unpublish(self.prepared([photo.pk]))
        record = UnpublicationRecord.objects.values().get(photo_pk=photo.pk)
        body = str(record)
        for secret in (self.publisher_access, self.editor_access):
            self.assertNotIn(secret, body)

    def test_the_record_survives_the_photograph_being_deleted(self):
        photo = self.a_published_photo()
        self.unpublish(self.prepared([photo.pk]))
        photo_pk = photo.pk
        FieldPhoto.objects.filter(pk=photo_pk).delete()
        record = UnpublicationRecord.objects.get(photo_pk=photo_pk)
        self.assertIsNone(record.photo_id)
        self.assertEqual(record.photo_pk, photo_pk)

    def test_an_administrator_can_see_who_unpublished_what_and_when(self):
        photo = self.a_published_photo(title_en="Rooftop unit")
        self.unpublish(self.prepared([photo.pk]))
        self.publisher.user_permissions.add(Permission.objects.get(
            codename="view_unpublicationrecord", content_type__app_label="sitemcp"))
        self.publisher = type(self.publisher).objects.get(pk=self.publisher.pk)
        self.client.force_login(self.publisher)
        page = self.client.get("/admin/unpublication_records/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Rooftop unit")
        self.assertContains(page, self.publisher.username)

    def test_the_admin_screen_is_read_only(self):
        photo = self.a_published_photo()
        self.unpublish(self.prepared([photo.pk]))
        self.publisher.user_permissions.add(Permission.objects.get(
            codename="view_unpublicationrecord", content_type__app_label="sitemcp"))
        self.publisher = type(self.publisher).objects.get(pk=self.publisher.pk)
        self.client.force_login(self.publisher)
        record = UnpublicationRecord.objects.get(photo_pk=photo.pk)
        for path in ("/admin/unpublication_records/new/",
                     f"/admin/unpublication_records/edit/{record.pk}/",
                     f"/admin/unpublication_records/delete/{record.pk}/"):
            self.assertIn(self.client.get(path).status_code, (302, 403, 404))
        self.assertTrue(UnpublicationRecord.objects.filter(pk=record.pk).exists())


# ---------------------------------------------------------------- existing workflows
@override_settings(**ON)
class ExistingWorkflowsStillWorkTests(UnpublicationTestCase):
    def test_the_browser_review_page_still_publishes(self):
        item = self.add_item()
        self.client.force_login(self.publisher)
        self.publish_through_page(selected=[item.uuid])
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.APPROVED)
        self.assertTrue(item.published_photo.approved_for_publication)

    def test_the_mcp_upload_and_publication_workflow_still_works(self):
        item = self.add_item()
        prepared = self.structured("opal_gallery_prepare_publication",
                                   {"batch_id": str(self.batch.uuid),
                                    "item_ids": [str(item.uuid)]},
                                   access=self.publisher_access)
        result = self.structured("opal_gallery_publish", {
            "publication_request_id": prepared["publication_request_id"],
            "confirmation_reference": prepared["confirmation_reference"]},
            access=self.publisher_access)
        self.assertEqual(result["published_count"], 1)

    def test_wagtail_can_put_an_unpublished_photograph_back(self):
        photo = self.a_published_photo()
        self.unpublish(self.prepared([photo.pk]))
        photo.refresh_from_db()
        photo.approved_for_publication = True
        photo.save()
        self.assertIn(photo.pk, gallery_photo_ids())

    def test_the_server_instructions_explain_the_whole_workflow(self):
        from sitemcp.server import INSTRUCTIONS
        for phrase in ("opal_gallery_list_published", "opal_gallery_prepare_unpublication",
                       "opal_gallery_unpublish", "stable photo_id"):
            self.assertIn(phrase, INSTRUCTIONS)
        self.assertIn("NEVER an id", INSTRUCTIONS)

    def test_every_new_tool_is_listed_with_a_scope_and_an_annotation(self):
        from sitemcp import tools
        for name in ("opal_gallery_list_published", "opal_gallery_get_published_preview",
                     "opal_gallery_prepare_unpublication", "opal_gallery_unpublish"):
            tool = tools.BY_NAME[name]
            self.assertIn(tool["scope"], ("gallery:read", "gallery:unpublish"))
            self.assertIn("readOnlyHint", tool["annotations"])
        self.assertTrue(tools.BY_NAME["opal_gallery_unpublish"]["annotations"]["destructiveHint"])


# ---------------------------------------------------------------- concurrency
class ConcurrentUnpublicationTests(TransactionTestCase):
    """Two executions of the same request, at the same time, on real connections.

    TransactionTestCase, not TestCase: the point is what two database connections do to one
    another, and a test wrapped in one transaction cannot show that.
    """

    def setUp(self):
        from django.contrib.auth.models import Group, Permission, User
        from wagtail.models import Collection, GroupCollectionPermission

        self.publisher = User.objects.create_user("publisher", password="x" * 14)
        group = Group.objects.create(name="gallery-unpublish-race")
        group.permissions.add(Permission.objects.get(codename="add_fieldphoto",
                                                     content_type__app_label="core"))
        # TransactionTestCase flushes the tables between tests, which takes Wagtail's root
        # collection with it, so it is made again here rather than assumed.
        root = Collection.get_first_root_node() or Collection.add_root(name="Root")
        GroupCollectionPermission.objects.create(
            group=group, collection=root,
            permission=Permission.objects.get(codename="add_image",
                                              content_type__app_label="wagtailimages"))
        self.publisher.groups.add(group)
        self.publisher.user_permissions.add(Permission.objects.get(
            codename="approve_fieldphoto", content_type__app_label="core"))
        self.publisher = User.objects.get(pk=self.publisher.pk)
        self.photo = self._a_photo()

    def _a_photo(self):
        image = a_wagtail_image("concurrent.jpg")
        photo = FieldPhoto.objects.get(image=image)
        photo.title_en = "Concurrent"
        photo.approved_for_publication = True
        photo.save()
        return photo

    @override_settings(**ON)
    def test_two_executions_of_one_request_unpublish_once(self):
        record, summary = unpublication.prepare(self.publisher, photo_ids=[self.photo.pk])
        outcomes, errors = [], []

        def run():
            try:
                outcomes.append(unpublication.execute(
                    self.publisher, str(record.uuid),
                    confirmation_reference_given=summary["confirmation_reference"]))
            except Exception as problem:                      # noqa: BLE001 - recorded, asserted
                errors.append(problem)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.photo.refresh_from_db()
        self.assertFalse(self.photo.approved_for_publication)
        # One record, however the two calls interleaved: one wins and unpublishes, the other
        # either replays its stored result or is told the request is used. Never two.
        self.assertEqual(UnpublicationRecord.objects.filter(photo_pk=self.photo.pk).count(), 1)
        self.assertEqual(len(outcomes) + len(errors), 2)
        unpublished = sum(o.get("unpublished_count", 0) for o in outcomes
                          if not o.get("idempotent_replay"))
        self.assertEqual(unpublished, 1)

    @override_settings(**ON)
    def test_two_separate_requests_for_one_photograph_do_not_both_unpublish_it(self):
        first, first_summary = unpublication.prepare(self.publisher, photo_ids=[self.photo.pk])
        second, second_summary = unpublication.prepare(self.publisher, photo_ids=[self.photo.pk])

        unpublication.execute(self.publisher, str(first.uuid),
                              confirmation_reference_given=first_summary[
                                  "confirmation_reference"])
        result = unpublication.execute(
            self.publisher, str(second.uuid),
            confirmation_reference_given=second_summary["confirmation_reference"])

        self.assertEqual(result["unpublished_count"], 0)
        self.assertEqual(result["already_unpublished_count"], 1)
        self.photo.refresh_from_db()
        self.assertFalse(self.photo.approved_for_publication)


# ---------------------------------------------------------------- the service layer itself
@override_settings(**ON)
class ServiceLayerTests(UnpublicationTestCase):
    """The rules live below the tools, so that something which is not MCP can reuse them.

    These call the service functions directly, with no token, no JSON-RPC and no tool registry --
    the way a future authenticated REST API for a mobile application would.
    """

    def test_listing_previewing_preparing_and_executing_work_without_the_mcp_layer(self):
        photo = self.a_published_photo()
        listed = unpublication.list_published(self.publisher, search="Rooftop")
        self.assertEqual([r["photo_id"] for r in listed["photographs"]], [photo.pk])

        shown = unpublication.published_preview(self.publisher, photo_id=photo.pk, size="small")
        self.assertTrue(shown["_image"]["data"])

        record, summary = unpublication.prepare(self.publisher, photo_ids=[photo.pk])
        result = unpublication.execute(
            self.publisher, str(record.uuid),
            confirmation_reference_given=summary["confirmation_reference"])
        self.assertEqual(result["unpublished_count"], 1)
        photo.refresh_from_db()
        self.assertFalse(photo.approved_for_publication)

    def test_the_permission_is_enforced_below_the_tool_layer(self):
        photo = self.a_published_photo()
        with self.assertRaises(unpublication.PermissionRefused):
            unpublication.prepare(self.editor, photo_ids=[photo.pk])

    def test_the_feature_flag_is_enforced_below_the_tool_layer(self):
        photo = self.a_published_photo()
        with override_settings(OPAL_MCP_UNPUBLICATION_ENABLED=False):
            with self.assertRaises(unpublication.UnpublicationError):
                unpublication.prepare(self.publisher, photo_ids=[photo.pk])

    def test_the_tool_layer_adds_no_rules_of_its_own(self):
        """Every refusal a tool can produce comes from the service layer, not from the adapter."""
        import inspect

        from sitemcp import tools
        for name in ("list_published", "get_published_preview", "prepare_unpublication",
                     "unpublish"):
            source = inspect.getsource(getattr(tools, name))
            self.assertNotIn("_require(", source,
                             f"{name} should delegate its checks to sitemcp.unpublication")
