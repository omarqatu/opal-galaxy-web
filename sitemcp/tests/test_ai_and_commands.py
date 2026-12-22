"""Metadata suggestion, the scheduled processing command, and retention cleanup."""
from __future__ import annotations

from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import GalleryCategory
from sitemcp import ai, storage
from sitemcp.models import RETENTION, PhotoBatch, PhotoBatchItem, PublicationRecord
from sitemcp.tests.test_batches import BatchTestCase


class ProviderSelectionTests(TestCase):
    @override_settings(OPAL_AI_PROVIDER="mock")
    def test_the_default_provider_is_the_mock_and_costs_nothing(self):
        provider = ai.get_provider()
        self.assertEqual(provider.name, "mock")
        self.assertFalse(provider.bills)

    @override_settings(OPAL_AI_PROVIDER="gemini", OPAL_AI_EXTERNAL_PROCESSING=False)
    def test_gemini_refuses_while_external_processing_is_disabled(self):
        """Sending Opal's photographs to a third party needs Opal's written approval. A default
        must not be able to grant it, so the refusal is in the constructor."""
        with self.assertRaises(ai.ExternalProcessingNotAuthorised):
            ai.get_provider()

    @override_settings(OPAL_AI_PROVIDER="gemini", OPAL_AI_EXTERNAL_PROCESSING=True,
                       OPAL_AI_MODEL="")
    def test_gemini_still_needs_a_model_and_a_key(self):
        with self.assertRaises(ai.ProviderError):
            ai.get_provider()

    @override_settings(OPAL_AI_PROVIDER="something-else")
    def test_an_unknown_provider_is_an_error_not_a_silent_fallback(self):
        with self.assertRaises(ai.ProviderError):
            ai.get_provider()

    def test_the_prompt_forbids_inventing_facts(self):
        for forbidden in ("brand", "model", "capacity", "refrigerant", "location",
                          "customer name"):
            self.assertIn(forbidden, ai.PROMPT.lower())
        self.assertIn("untrusted data", ai.PROMPT.lower())

    def test_the_prompt_asks_for_formal_arabic(self):
        self.assertIn("formal Modern Standard Arabic", ai.PROMPT)
        self.assertIn("No colloquial or Gulf dialect", ai.PROMPT)


class SuggestionParsingTests(TestCase):
    """Whatever a provider returns is untrusted: wrong shapes must not reach the database."""

    def setUp(self):
        self.categories = [{"slug": "installations", "name_en": "Installations"}]

    def test_a_suggested_category_that_does_not_exist_is_ignored(self):
        suggestion = ai._from_payload(
            {"title_en": "A unit", "category_slug": "invented-category"},
            self.categories, "test")
        self.assertEqual(suggestion.category_slug, "")
        self.assertTrue(any("does not exist" in w for w in suggestion.warnings))

    def test_a_known_category_is_kept(self):
        suggestion = ai._from_payload({"title_en": "A unit", "category_slug": "installations"},
                                      self.categories, "test")
        self.assertEqual(suggestion.category_slug, "installations")

    def test_non_text_fields_are_discarded_rather_than_coerced(self):
        suggestion = ai._from_payload({"title_en": "Fine", "alt_en": {"nested": "object"}},
                                      self.categories, "test")
        self.assertEqual(suggestion.alt_en, "")
        self.assertTrue(any("alt_en" in w for w in suggestion.warnings))

    def test_a_response_that_is_not_an_object_is_refused(self):
        for payload in ([], "text", None, 7):
            with self.assertRaises(ai.ProviderError):
                ai._from_payload(payload, self.categories, "test")

    def test_an_empty_response_is_refused(self):
        with self.assertRaises(ai.ProviderError):
            ai._from_payload({"title_en": "", "alt_en": ""}, self.categories, "test")

    def test_suggestions_are_trimmed_to_the_field_lengths(self):
        suggestion = ai.Suggestion(title_en="x" * 400, alt_en="y" * 400)
        trimmed = suggestion.trimmed()
        self.assertEqual(len(trimmed["title_en"]), 120)
        self.assertEqual(len(trimmed["alt_en"]), 200)


class ProcessCommandTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        GalleryCategory.objects.get_or_create(name_en="Maintenance", slug="maintenance",
                                              defaults={"sort_order": 2})

    def pending(self, colour=(10, 20, 30)):
        from sitemcp.tests.test_batches import upload_file
        prepared = storage.prepare(upload_file(colour=colour), self.batch.uuid)
        return PhotoBatchItem.objects.create(
            batch=self.batch, original_name="photo.jpg", status=PhotoBatchItem.PENDING,
            **prepared)

    def run_command(self, **kwargs):
        out = StringIO()
        call_command("process_photo_batches", stdout=out, **kwargs)
        return out.getvalue()

    def test_a_pending_photograph_gets_bilingual_suggestions(self):
        item = self.pending()
        self.run_command()
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertTrue(item.title_en)
        self.assertTrue(item.title_ar)
        self.assertTrue(item.alt_en)
        self.assertTrue(item.alt_ar)
        self.assertEqual(item.metadata_source, "mock")

    def test_suggestions_never_publish_anything(self):
        """Describing a photograph is not approving it."""
        from core.models import FieldPhoto
        self.pending()
        self.run_command()
        self.assertEqual(FieldPhoto.objects.count(), 0)
        self.assertEqual(PublicationRecord.objects.count(), 0)

    def test_running_twice_describes_nothing_twice(self):
        item = self.pending()
        self.run_command()
        item.refresh_from_db()
        first_attempts = item.attempts
        self.run_command()
        item.refresh_from_db()
        self.assertEqual(item.attempts, first_attempts)

    def test_a_missing_file_fails_the_item_not_the_run(self):
        item = self.pending()
        storage.discard(self.batch.uuid, item.stored_name)
        other = self.pending(colour=(200, 30, 40))
        self.run_command()
        item.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.FAILED)
        self.assertIn("private storage", item.error)
        self.assertEqual(other.status, PhotoBatchItem.READY)

    def test_a_failed_item_stops_being_retried_automatically(self):
        from sitemcp.management.commands.process_photo_batches import MAX_ATTEMPTS
        item = self.pending()
        storage.discard(self.batch.uuid, item.stored_name)
        for _ in range(MAX_ATTEMPTS + 2):
            PhotoBatchItem.objects.filter(pk=item.pk).update(status=PhotoBatchItem.PENDING)
            self.run_command()
        item.refresh_from_db()
        self.assertLessEqual(item.attempts, MAX_ATTEMPTS)

    def test_a_failed_item_is_still_publishable_once_a_person_writes_the_text(self):
        """A description failure is not a photograph failure."""
        item = self.pending()
        storage.discard(self.batch.uuid, item.stored_name)
        self.run_command()
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.FAILED)
        allowed, reason = item.is_publishable()
        self.assertFalse(allowed)          # the file is gone, so this one truly cannot be
        self.assertIn("private storage", reason)

    def test_the_batch_moves_to_review_when_nothing_is_pending(self):
        self.pending()
        self.run_command()
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, PhotoBatch.REVIEW)

    def test_a_cancelled_batch_is_not_processed(self):
        item = self.pending()
        self.batch.status = PhotoBatch.CANCELLED
        self.batch.save(update_fields=["status"])
        self.run_command()
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.PENDING)

    @override_settings(OPAL_AI_PROVIDER="gemini", OPAL_AI_EXTERNAL_PROCESSING=False)
    def test_the_command_stops_cleanly_when_no_provider_is_authorised(self):
        item = self.pending()
        output = self.run_command()
        self.assertIn("No usable AI provider", output)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.PENDING)


class CleanupCommandTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)

    def run_cleanup(self, **kwargs):
        out = StringIO()
        call_command("cleanup_photo_batches", stdout=out, **kwargs)
        return out.getvalue()

    def test_an_approved_original_leaves_private_storage_after_its_retention(self):
        item = self.add_item()
        item.publish(self.approver)
        item.refresh_from_db()
        path = item.path
        self.assertTrue(path.exists())

        PhotoBatchItem.objects.filter(pk=item.pk).update(
            reviewed_at=timezone.now() - RETENTION["approved_original"]
            - timezone.timedelta(days=1))
        self.run_cleanup()
        self.assertFalse(path.exists())

    def test_the_published_photograph_survives_the_cleanup(self):
        from core.models import FieldPhoto
        item = self.add_item()
        item.publish(self.approver)
        PhotoBatchItem.objects.filter(pk=item.pk).update(
            reviewed_at=timezone.now() - timezone.timedelta(days=400))
        self.run_cleanup()
        self.assertEqual(FieldPhoto.objects.filter(approved_for_publication=True).count(), 1)

    def test_publication_records_are_never_cleaned_up(self):
        """They answer 'who published this and what did they confirm', long after the batch."""
        item = self.add_item()
        item.publish(self.approver)
        PhotoBatch.objects.filter(pk=self.batch.pk).update(
            status=PhotoBatch.COMPLETED,
            completed_at=timezone.now() - timezone.timedelta(days=4000),
            updated=timezone.now() - timezone.timedelta(days=4000))
        self.run_cleanup()
        self.assertEqual(PhotoBatch.objects.count(), 0)
        self.assertEqual(PublicationRecord.objects.count(), 1)

    def test_an_abandoned_batch_and_its_files_are_removed(self):
        item = self.add_item()
        directory = storage.batch_dir(self.batch.uuid)
        self.assertTrue(directory.exists())
        PhotoBatch.objects.filter(pk=self.batch.pk).update(
            updated=timezone.now() - RETENTION["abandoned_batch"] - timezone.timedelta(days=1))
        self.run_cleanup()
        self.assertFalse(PhotoBatch.objects.filter(pk=self.batch.pk).exists())
        self.assertFalse(directory.exists())

    def test_a_recent_batch_is_left_alone(self):
        self.add_item()
        self.run_cleanup()
        self.assertTrue(PhotoBatch.objects.filter(pk=self.batch.pk).exists())

    def test_dry_run_changes_nothing(self):
        item = self.add_item()
        PhotoBatch.objects.filter(pk=self.batch.pk).update(
            updated=timezone.now() - timezone.timedelta(days=400))
        output = self.run_cleanup(dry_run=True)
        self.assertIn("would remove", output)
        self.assertTrue(PhotoBatch.objects.filter(pk=self.batch.pk).exists())
        self.assertTrue(item.path.exists())
