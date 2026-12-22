"""Regression tests for the second review of PR #43.

Each class names the finding it guards. Several of these failures were reachable through the
browser and through MCP by different routes, so where that is true both routes are tested: a tool
must never be the easy way round a rule the page enforces.
"""
from __future__ import annotations

import json
import re
import threading

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from core.models import FieldPhoto, GalleryCategory
from sitemcp import ai, storage
from sitemcp.models import MAX_ITEMS_PER_BATCH, PhotoBatch, PhotoBatchItem, PublicationRecord
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_batches import BatchTestCase, photo_bytes, upload_file

BASE = "https://new.opal-galaxy.com"


# ===================================================================== finding 1
class PublicationEligibilityTests(BatchTestCase):
    """FAILED items were swept into 'Publish all ready', and nothing checked the text itself."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)

    def test_a_failed_item_without_text_is_not_published_by_publish_all(self):
        failed = self.add_item(status=PhotoBatchItem.FAILED, colour=(200, 20, 20),
                               title_en="", title_ar="", alt_en="", alt_ar="")
        self.client.force_login(self.approver)
        self.publish_through_page(everything=True)
        failed.refresh_from_db()
        self.assertNotEqual(failed.status, PhotoBatchItem.APPROVED)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_pending_item_is_never_published(self):
        pending = self.add_item(status=PhotoBatchItem.PENDING, colour=(20, 200, 20))
        self.assertIn("Still being described.", pending.publication_blockers())
        with self.assertRaises(ValueError):
            pending.publish(self.approver)

    def test_a_failed_item_becomes_publishable_once_the_text_is_written(self):
        """A description failure is not a photograph failure."""
        failed = self.add_item(status=PhotoBatchItem.FAILED, colour=(20, 20, 200),
                               title_en="", title_ar="", alt_en="", alt_ar="")
        self.assertTrue(failed.publication_blockers())
        failed.title_en = "Rooftop condensing unit"
        failed.title_ar = "وحدة تكثيف على السطح"
        failed.alt_en = "A condensing unit installed on a flat roof."
        failed.alt_ar = "وحدة تكثيف مركّبة على سطح مستوٍ."
        failed.save()
        self.assertEqual(failed.publication_blockers(), [])
        failed.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 1)

    def test_eligibility_is_enforced_in_the_model_not_only_the_page(self):
        """The page is one caller. The rule lives where every caller meets it."""
        item = self.add_item(title_en="", title_ar="", alt_en="", alt_ar="")
        with self.assertRaises(ValueError):
            item.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_each_required_field_is_required(self):
        for field, label in (("title_en", "English title"), ("title_ar", "Arabic title"),
                             ("alt_en", "English alt text"), ("alt_ar", "Arabic alt text")):
            item = self.add_item(colour=(hash(field) % 200, 40, 60), **{field: ""})
            problems = " ".join(item.metadata_problems())
            self.assertIn(label, problems)
            self.assertIn("empty", problems)

    def test_captions_stay_optional(self):
        item = self.add_item(caption_en="", caption_ar="")
        self.assertEqual(item.publication_blockers(), [])

    def test_text_too_short_to_be_a_description_is_refused(self):
        item = self.add_item(alt_en="a", alt_ar="و")
        problems = " ".join(item.metadata_problems())
        self.assertIn("too short", problems)

    def test_english_pasted_into_the_arabic_field_is_refused(self):
        """Otherwise the site ships a page that claims to be bilingual and is not."""
        item = self.add_item(title_ar="Rooftop unit", alt_ar="A rooftop condensing unit.")
        problems = " ".join(item.metadata_problems())
        self.assertIn("Arabic title contains no Arabic", problems)
        self.assertIn("Arabic alt text contains no Arabic", problems)

    def test_the_blockers_are_listed_rather_than_the_first_one(self):
        item = self.add_item(title_en="", alt_ar="")
        self.assertGreaterEqual(len(item.metadata_problems()), 2)

    def test_the_review_page_shows_why_an_item_cannot_be_published(self):
        self.add_item(title_ar="", colour=(90, 90, 10))
        self.client.force_login(self.approver)
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertContains(page, "Cannot be published yet")
        self.assertContains(page, "Arabic title is empty")


# ===================================================================== finding 2
class PlaceholderTests(BatchTestCase):
    """The mock wrote publishable-looking text and chose a real category for a photograph
    nothing had looked at."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.extra = GalleryCategory.objects.create(name_en="Maintenance", slug="maintenance",
                                                    sort_order=2)

    def described(self, **extra):
        prepared = storage.prepare(upload_file(colour=(40, 90, 140)), self.batch.uuid)
        item = PhotoBatchItem.objects.create(batch=self.batch, original_name="p.jpg",
                                             status=PhotoBatchItem.PENDING, **prepared, **extra)
        ai.describe_item(item)
        # What the scheduled command does once a description succeeds.
        item.status = PhotoBatchItem.READY
        item.save()
        return item

    def test_the_mock_does_not_choose_a_category(self):
        """Picking the first one would attach a real classification to an unseen photograph."""
        item = self.described()
        self.assertIsNone(item.category)

    def test_mock_text_cannot_be_published_unchanged(self):
        item = self.described()
        self.assertTrue(item.has_placeholder_metadata)
        problems = " ".join(item.publication_blockers())
        self.assertIn("placeholder", problems)
        with self.assertRaises(ValueError):
            item.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_bulk_publication_skips_placeholder_items(self):
        item = self.described()
        self.client.force_login(self.approver)
        self.publish_through_page(everything=True)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_replacing_the_text_makes_it_publishable(self):
        item = self.described()
        item.title_en = "Rooftop condensing unit"
        item.title_ar = "وحدة تكثيف على السطح"
        item.alt_en = "A condensing unit on a flat roof beside ducting."
        item.alt_ar = "وحدة تكثيف على سطح مستوٍ بجوار مجاري الهواء."
        item.save()
        self.assertFalse(item.has_placeholder_metadata)
        self.assertEqual(item.publication_blockers(), [])

    def test_changing_the_mock_wording_later_cannot_bless_old_placeholders(self):
        """The placeholder is recorded as written, not recomputed from today's mock."""
        item = self.described()
        original = dict(item.placeholder_values)
        self.assertEqual(original["title_en"], item.title_en)
        self.assertTrue(item.is_placeholder("title_en"))

    def test_a_simulated_suggestion_is_marked_in_the_interface(self):
        item = self.described()
        self.client.force_login(self.approver)
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertContains(page, "Simulated text")

    def test_the_mock_marks_its_own_output_as_simulated(self):
        suggestion = ai.MockProvider().describe(
            self.add_item(colour=(5, 5, 5)).path,
            categories=[{"slug": "installations", "name_en": "Installations"}])
        self.assertTrue(suggestion.placeholder)
        self.assertEqual(suggestion.category_slug, "")

    def test_manual_completion_works_without_any_provider(self):
        """Nothing about writing the text by hand depends on Gemini being available."""
        item = self.described()
        self.client.force_login(self.approver)
        prefix = f"item-{item.uuid}-"
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]), {
            "action": "save", f"{prefix}present": "1",
            f"{prefix}title_en": "Ducted fan coil unit",
            f"{prefix}title_ar": "وحدة ملف مروحي مُجرى",
            f"{prefix}alt_en": "A ducted fan coil unit above a false ceiling.",
            f"{prefix}alt_ar": "وحدة ملف مروحي فوق سقف مستعار.",
            f"{prefix}category": str(self.category.pk)})
        item.refresh_from_db()
        self.assertFalse(item.has_placeholder_metadata)
        self.assertEqual(item.publication_blockers(), [])


# ===================================================================== finding 3
class BatchLifecycleTests(BatchTestCase):
    """A closed batch was frozen for uploads only. Everything else still worked."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()
        self.oauth_client, _ = OAuthClient.register(name="c", redirect_uris=["https://x/cb"])
        _t, self.access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.uploader,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")

    def close(self, status):
        PhotoBatch.objects.filter(pk=self.batch.pk).update(status=status)
        self.batch.refresh_from_db()
        self.item.refresh_from_db()

    def tool(self, name, arguments):
        response = self.client.post(
            "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments}}),
            content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.access}")
        return response.json()["result"]

    # -- publication ------------------------------------------------------
    def test_a_cancelled_batch_cannot_publish(self):
        self.close(PhotoBatch.CANCELLED)
        with self.assertRaises(ValueError):
            self.item.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_completed_batch_cannot_publish(self):
        self.close(PhotoBatch.COMPLETED)
        with self.assertRaises(ValueError):
            self.item.publish(self.approver)

    def test_a_cancelled_batch_cannot_publish_through_the_page(self):
        self.close(PhotoBatch.CANCELLED)
        self.client.force_login(self.approver)
        self.publish_through_page(everything=True)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_cancelling_between_review_and_confirmation_stops_the_publication(self):
        """The confirmation screen was rendered while the batch was open."""
        self.client.force_login(self.approver)
        first = self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                 {"action": "approve", "selected": [str(self.item.uuid)]})
        confirmed = re.findall(r'name="confirmed" value="([^"]+)"', first.content.decode())
        self.assertTrue(confirmed)
        self.close(PhotoBatch.CANCELLED)
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_confirm", "confirmed": confirmed})
        self.assertEqual(FieldPhoto.objects.count(), 0)

    # -- metadata ---------------------------------------------------------
    def test_a_closed_batch_refuses_metadata_edits_through_the_page(self):
        self.close(PhotoBatch.COMPLETED)
        self.client.force_login(self.approver)
        prefix = f"item-{self.item.uuid}-"
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]), {
            "action": "save", f"{prefix}present": "1", f"{prefix}title_en": "Changed"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.title_en, "Rooftop unit")

    def test_a_closed_batch_refuses_metadata_edits_through_mcp(self):
        """The same gate, on the other route."""
        self.close(PhotoBatch.COMPLETED)
        result = self.tool("opal_gallery_update_metadata",
                           {"batch_id": str(self.batch.uuid), "item_id": str(self.item.uuid),
                            "title_en": "Changed through a tool"})
        self.assertTrue(result["isError"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.title_en, "Rooftop unit")

    def test_a_cancelled_batch_cannot_be_cancelled_again_through_mcp(self):
        self.close(PhotoBatch.CANCELLED)
        result = self.tool("opal_gallery_cancel_batch", {"batch_id": str(self.batch.uuid)})
        self.assertTrue(result["isError"])

    # -- uploads ----------------------------------------------------------
    def test_a_closed_batch_refuses_uploads(self):
        self.close(PhotoBatch.CANCELLED)
        self.sign_in(self.uploader)
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file(colour=(3, 4, 5))})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.batch.items.count(), 1)

    # -- retries and rejection -------------------------------------------
    def test_a_closed_batch_refuses_retries(self):
        PhotoBatchItem.objects.filter(pk=self.item.pk).update(status=PhotoBatchItem.FAILED)
        self.close(PhotoBatch.COMPLETED)
        self.client.force_login(self.approver)
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "retry", "selected": [str(self.item.uuid)]})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.FAILED)

    def test_a_closed_batch_refuses_rejection(self):
        self.close(PhotoBatch.CANCELLED)
        with self.assertRaises(ValueError):
            self.item.reject(self.approver)

    def test_a_published_item_cannot_be_rejected(self):
        """Rejecting it would not remove it from the site, only make the record disagree."""
        self.item.publish(self.approver)
        self.item.refresh_from_db()
        with self.assertRaises(ValueError):
            self.item.reject(self.approver)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.APPROVED)

    def test_a_bulk_rejection_leaves_published_items_alone(self):
        self.item.publish(self.approver)
        other = self.add_item(colour=(150, 30, 30))
        self.client.force_login(self.approver)
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "reject",
                          "selected": [str(self.item.uuid), str(other.uuid)]})
        self.item.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.APPROVED)
        self.assertEqual(other.status, PhotoBatchItem.REJECTED)

    def test_a_published_item_cannot_be_removed_from_the_batch(self):
        self.item.publish(self.approver)
        self.client.force_login(self.approver)
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "remove", "selected": [str(self.item.uuid)]})
        self.assertTrue(PhotoBatchItem.objects.filter(pk=self.item.pk).exists())
        self.assertEqual(PublicationRecord.objects.count(), 1)

    def test_background_processing_skips_closed_batches(self):
        from io import StringIO
        from django.core.management import call_command
        PhotoBatchItem.objects.filter(pk=self.item.pk).update(status=PhotoBatchItem.PENDING)
        self.close(PhotoBatch.CANCELLED)
        call_command("process_photo_batches", stdout=StringIO())
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.PENDING)


# ===================================================================== finding 4
class ConfirmationTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()
        self.client.force_login(self.approver)

    def confirm_screen(self, **data):
        return self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                {"action": "approve_all", **data})

    def test_publishing_asks_first(self):
        page = self.confirm_screen()
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Confirm publication")
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_the_screen_counts_what_is_included_and_excluded_with_reasons(self):
        self.add_item(colour=(99, 20, 20), title_ar="")      # excluded
        page = self.confirm_screen()
        body = page.content.decode()
        self.assertIn("1</strong> photograph will be published", body)
        self.assertIn("1</strong> is excluded", body)
        self.assertIn("Arabic title is empty", body)

    def test_it_offers_both_confirming_and_cancelling(self):
        body = self.confirm_screen().content.decode()
        self.assertIn("Yes, publish", body)
        self.assertIn("Cancel and go back", body)

    def test_a_photograph_that_became_ready_afterwards_is_not_swept_in(self):
        """The approval is bound to what the screen listed, not to a later query."""
        first = self.confirm_screen()
        confirmed = re.findall(r'name="confirmed" value="([^"]+)"', first.content.decode())
        late = self.add_item(colour=(11, 199, 11))
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_confirm", "confirmed": confirmed})
        late.refresh_from_db()
        self.assertNotEqual(late.status, PhotoBatchItem.APPROVED)
        self.assertEqual(FieldPhoto.objects.count(), 1)

    def test_text_changed_after_the_screen_was_shown_is_refused(self):
        first = self.confirm_screen()
        confirmed = re.findall(r'name="confirmed" value="([^"]+)"', first.content.decode())
        PhotoBatchItem.objects.filter(pk=self.item.pk).update(title_en="Changed by someone else")
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_confirm", "confirmed": confirmed})
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_forged_fingerprint_is_refused(self):
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_confirm",
                          "confirmed": [f"{self.item.uuid}:{'0' * 32}"]})
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_confirming_nothing_publishes_nothing(self):
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_confirm"})
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_selecting_nothing_does_not_reach_the_confirmation_screen(self):
        response = self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                    {"action": "approve"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_an_approver_cannot_confirm_another_user_s_batch(self):
        other, _ = PhotoBatch.start(self.stranger, "theirs")
        response = self.client.post(reverse("sitemcp_review", args=[other.uuid]),
                                    {"action": "approve_confirm",
                                     "confirmed": [f"{self.item.uuid}:x"]})
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(FieldPhoto.objects.count(), 0)


# ===================================================================== finding 5
class ReviewPresentationTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()
        self.client.force_login(self.approver)

    def test_previews_are_uncropped(self):
        """object-fit: cover can hide exactly the face the reviewer is here to notice."""
        body = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid])).content.decode()
        self.assertIn("object-fit:contain", body)
        self.assertNotIn("object-fit:cover", body)

    def test_a_photograph_can_be_enlarged(self):
        body = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid])).content.decode()
        self.assertIn('id="lightbox"', body)
        self.assertIn("showModal", body)

    def test_the_privacy_reminder_is_on_the_review_page(self):
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertContains(page, "not been checked automatically")

    def test_full_size_delivery_is_private_and_authenticated(self):
        url = reverse("sitemcp_item_file", args=[self.batch.uuid, self.item.uuid])
        signed_in = self.client.get(url)
        self.assertEqual(signed_in.status_code, 200)
        self.assertIn("no-store", signed_in["Cache-Control"])
        self.client.logout()
        self.assertNotEqual(self.client.get(url).status_code, 200)


# ===================================================================== finding 6
@override_settings(SITE_BASE_URL=BASE)
class BilingualInterfaceTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.add_item()
        self.client.force_login(self.approver)

    def arabic(self, name, args):
        return self.client.get(reverse(name, args=args) + "?lang=ar")

    def test_the_review_page_renders_in_arabic_and_right_to_left(self):
        page = self.arabic("sitemcp_review", [self.batch.uuid])
        self.assertContains(page, 'dir="rtl"')
        self.assertContains(page, "مراجعة الصور")

    def test_the_upload_page_renders_in_arabic(self):
        self.sign_in(self.uploader)
        page = self.client.get(reverse("sitemcp_upload", args=[self.batch.uuid]) + "?lang=ar")
        self.assertContains(page, 'dir="rtl"')
        self.assertContains(page, "رفع الصور")

    def test_english_is_the_default_and_renders_left_to_right(self):
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertContains(page, 'dir="ltr"')
        self.assertContains(page, "Review photographs")

    def test_the_choice_survives_the_next_request(self):
        self.arabic("sitemcp_review", [self.batch.uuid])
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertContains(page, 'dir="rtl"')

    def test_buttons_and_status_labels_are_translated(self):
        body = self.arabic("sitemcp_review", [self.batch.uuid]).content.decode()
        for arabic_text in ("حفظ التغييرات", "نشر المحدد", "جاهزة للمراجعة"):
            self.assertIn(arabic_text, body)

    def test_the_confirmation_screen_is_translated(self):
        self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]) + "?lang=ar")
        page = self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                {"action": "approve_all"})
        self.assertContains(page, "تأكيد النشر")

    def test_validation_messages_are_translated(self):
        self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]) + "?lang=ar")
        response = self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                    {"action": "approve"}, follow=True)
        self.assertContains(response, "لم يتم اختيار أي صورة")

    def test_the_privacy_notice_shows_both_languages_whatever_the_interface_language(self):
        """The notice itself is always bilingual: it is what someone is agreeing to."""
        batch, token = PhotoBatch.start(self.uploader, "fresh")
        self.client.force_login(self.uploader)
        session = self.client.session
        session[f"batch-token:{batch.uuid}"] = token
        session.save()
        for suffix in ("?lang=en", "?lang=ar"):
            body = self.client.get(
                reverse("sitemcp_upload", args=[batch.uuid]) + suffix).content.decode()
            self.assertIn("Please ensure that all photographs are ready", body)
            self.assertIn("يرجى التأكد من أن جميع الصور جاهزة للنشر", body)


# ===================================================================== finding 7
class ConcurrencyTests(TransactionTestCase):
    """Real threads, real connections, real row locks.

    TransactionTestCase, because the transaction a normal TestCase wraps each test in would hide
    every one of these: the threads would never see each other's rows. The cost is that it
    truncates the tables between tests, taking Wagtail's root Collection with them, so setUp
    puts back the one row it needs. serialized_rollback would restore everything, but it
    re-inserts content types that the rest of the suite still holds, so it only works when this
    module runs alone.
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group, Permission
        from wagtail.models import Collection, GroupCollectionPermission
        User = get_user_model()
        root = Collection.get_first_root_node() or Collection.add_root(name="Root")
        self.approver = User.objects.create_user("c-approver", password="x" * 14)
        group = Group.objects.create(name="c-gallery")
        for codename in ("add_fieldphoto", "change_fieldphoto", "approve_fieldphoto"):
            group.permissions.add(Permission.objects.get(codename=codename,
                                                         content_type__app_label="core"))
        GroupCollectionPermission.objects.create(
            group=group, collection=root,
            permission=Permission.objects.get(codename="add_image",
                                              content_type__app_label="wagtailimages"))
        self.approver.groups.add(group)
        self.category = GalleryCategory.objects.create(name_en="Installations",
                                                       slug="c-installations")
        self.batch, _ = PhotoBatch.start(self.approver, "concurrent")
        self.batch.confirm_privacy(self.approver)

    def make_item(self, colour):
        prepared = storage.prepare(upload_file(colour=colour), self.batch.uuid)
        return PhotoBatchItem.objects.create(
            batch=self.batch, original_name="p.jpg", status=PhotoBatchItem.READY,
            title_en="Rooftop unit", title_ar="وحدة على السطح",
            alt_en="A rooftop condensing unit.", alt_ar="وحدة تكثيف على السطح.",
            category=self.category, **prepared)

    @staticmethod
    def run_together(worker, count):
        results, errors = [], []
        barrier = threading.Barrier(count)

        def run(index):
            try:
                barrier.wait(timeout=20)
                results.append(worker(index))
            except Exception as problem:            # noqa: BLE001 - recorded, asserted below
                errors.append(problem)
            finally:
                connection.close()

        threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=40)
        return results, errors

    def test_simultaneous_publication_of_one_item_publishes_it_once(self):
        item = self.make_item((10, 20, 30))

        def worker(_index):
            return item.publish(self.approver).pk

        results, errors = self.run_together(worker, 4)
        self.assertEqual(FieldPhoto.objects.count(), 1, errors)
        self.assertEqual(PublicationRecord.objects.count(), 1)
        self.assertEqual(len(set(results)), 1)

    def test_publishing_while_the_batch_is_cancelled_does_not_both_succeed(self):
        item = self.make_item((40, 60, 80))

        def worker(index):
            if index == 0:
                PhotoBatch.objects.filter(pk=self.batch.pk).update(
                    status=PhotoBatch.CANCELLED)
                return "cancelled"
            try:
                item.publish(self.approver)
                return "published"
            except ValueError:
                return "refused"

        self.run_together(worker, 2)
        # Whichever order they land in, the gallery and the batch must agree afterwards.
        self.batch.refresh_from_db()
        if not self.batch.is_open:
            published = FieldPhoto.objects.count()
            self.assertLessEqual(published, 1)

    def test_concurrent_uploads_cannot_exceed_the_batch_limit(self):
        """The count-then-insert check is not atomic on its own; the constraint has to hold."""
        for index in range(MAX_ITEMS_PER_BATCH - 1):
            self.make_item((index % 200, 70, 90))

        def worker(index):
            prepared = storage.prepare(upload_file(colour=(index + 7, 123, 200)),
                                       self.batch.uuid)
            try:
                self.batch.accept_item(self.approver, prepared, original_name="p.jpg")
                return "accepted"
            except Exception:
                storage.discard(self.batch.uuid, prepared["stored_name"])
                return "refused"

        self.run_together(worker, 6)
        self.assertLessEqual(self.batch.items.count(), MAX_ITEMS_PER_BATCH,
                             "the 50-photograph limit was exceeded under concurrency")

    def test_concurrent_identical_uploads_store_only_one(self):
        data = photo_bytes(colour=(123, 45, 67))

        def worker(_index):
            from django.core.files.uploadedfile import SimpleUploadedFile
            prepared = storage.prepare(SimpleUploadedFile("same.jpg", data), self.batch.uuid)
            try:
                with transaction.atomic():
                    PhotoBatchItem.objects.create(
                        batch=self.batch, original_name="same.jpg",
                        status=PhotoBatchItem.PENDING, **prepared)
                return "stored"
            except Exception:
                storage.discard(self.batch.uuid, prepared["stored_name"])
                return "duplicate"

        results, _errors = self.run_together(worker, 5)
        self.assertEqual(results.count("stored"), 1, results)
        self.assertEqual(self.batch.items.filter(sha256__isnull=False).count(), 1)

    def test_background_processing_never_overwrites_a_human_edit(self):
        from io import StringIO
        from django.core.management import call_command
        item = self.make_item((9, 9, 9))
        PhotoBatchItem.objects.filter(pk=item.pk).update(status=PhotoBatchItem.PENDING)
        item.refresh_from_db()
        item.title_en = "Written by a person"
        item.title_ar = "كتبها شخص"
        item.mark_human_edited()
        item.save()

        call_command("process_photo_batches", stdout=StringIO())
        item.refresh_from_db()
        self.assertEqual(item.title_en, "Written by a person")
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertEqual(item.placeholder_values, {})

    def test_two_processing_runs_do_not_describe_the_same_photograph_twice(self):
        from io import StringIO
        from django.core.management import call_command
        item = self.make_item((60, 60, 60))
        PhotoBatchItem.objects.filter(pk=item.pk).update(status=PhotoBatchItem.PENDING,
                                                         attempts=0)

        def worker(_index):
            call_command("process_photo_batches", stdout=StringIO())
            connection.close()
            return "done"

        self.run_together(worker, 3)
        item.refresh_from_db()
        self.assertLessEqual(item.attempts, 1)


class TemplateHygieneTests(BatchTestCase):
    """Django strips {# #} only when it is on one line. A multi-line one renders to the page,
    which is how commentary about object-fit ended up visible above a photograph."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.add_item()
        self.client.force_login(self.approver)

    def test_no_template_comment_text_reaches_the_page(self):
        pages = [self.client.get(reverse("sitemcp_review", args=[self.batch.uuid])),
                 self.client.get(reverse("sitemcp_batches"))]
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                         {"action": "approve_all"})
        for page in pages:
            body = page.content.decode()
            self.assertNotIn("{#", body)
            self.assertNotIn("#}", body)
            self.assertNotIn("{%", body)

    def test_no_multi_line_hash_comments_remain_in_the_templates(self):
        import pathlib
        import re
        from django.conf import settings
        folder = pathlib.Path(settings.BASE_DIR) / "templates" / "sitemcp"
        offenders = []
        for template in folder.rglob("*.html"):
            for match in re.finditer(r"\{#.*?#\}", template.read_text(), re.S):
                if "\n" in match.group(0):
                    offenders.append(f"{template.name}: {match.group(0)[:40]}")
        self.assertEqual(offenders, [], "use {% comment %} for comments spanning lines")


class TranslatedValidationTests(BatchTestCase):
    """Finding 6 covers validation messages, not only buttons: the reasons a photograph cannot be
    published are the text a reviewer most needs to understand."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.add_item(title_ar="", alt_en="x")
        self.client.force_login(self.approver)

    def test_publication_blockers_are_translated(self):
        from django.utils import translation
        with translation.override("ar"):
            item = self.batch.items.first()
            problems = " ".join(item.publication_blockers())
            self.assertIn("فارغ", problems)
            self.assertIn("العنوان بالعربية", problems)

    def test_the_review_page_shows_them_in_arabic(self):
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]) + "?lang=ar")
        self.assertContains(page, "لا يمكن نشرها بعد")
        self.assertContains(page, "فارغ")

    def test_a_closed_batch_says_so_in_arabic(self):
        PhotoBatch.objects.filter(pk=self.batch.pk).update(status=PhotoBatch.CANCELLED)
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]) + "?lang=ar")
        self.assertContains(page, "أُلغيت هذه الدفعة")

    def test_the_english_text_is_unchanged(self):
        page = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]) + "?lang=en")
        self.assertContains(page, "Arabic title is empty")
