"""sitemcp 0005 run for real, forwards and backwards, against a populated database.

The migration backfills a judgement about rows it did not write: every publication record that
existed before phase 2 came from the browser review page, because that was the only path there
was, so each one gets the mechanism that produced it and the flag saying a person was verified.
Getting that wrong in either direction matters -- understating it loses the strongest evidence
this system collects, overstating it would claim verification for publications that never had it.

The executor is driven directly rather than the function being replayed, so what is tested is the
migration as it will actually run on Opal's database.
"""
from __future__ import annotations

import uuid

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

LATEST = "0005_backfill_browser_publication_records"
BEFORE = "0004_publication_settings_and_requests"
MECHANISM = "browser_confirmation_page_signed_in"


class PublicationRecordBackfillTests(TransactionTestCase):
    def setUp(self):
        self.addCleanup(self.migrate, LATEST)   # leave the database at the top, whatever happens

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([("sitemcp", target)])
        executor.loader.build_graph()
        return executor.loader.project_state([("sitemcp", target)]).apps

    def an_old_record(self, apps, **overrides):
        """A record as 0004 leaves it: no mechanism, no verification flag."""
        PublicationRecord = apps.get_model("sitemcp", "PublicationRecord")
        values = {
            "batch_uuid": uuid.uuid4(), "item_uuid": uuid.uuid4(),
            "original_name": "rooftop.jpg", "sha256": "a" * 64,
            "privacy_notice_version": "2026-12-22",
            "published_metadata": {"title_en": "Rooftop unit"},
        }
        values.update(overrides)
        return PublicationRecord.objects.create(**values)

    def reread(self, apps, record):
        return apps.get_model("sitemcp", "PublicationRecord").objects.get(pk=record.pk)

    def test_an_existing_record_is_described_as_the_browser_publication_it_was(self):
        apps = self.migrate(BEFORE)
        old = self.an_old_record(apps)
        self.assertEqual(old.approval_mechanism, "")
        self.assertFalse(old.independently_verified_approval)

        apps = self.migrate(LATEST)
        migrated = self.reread(apps, old)
        self.assertEqual(migrated.channel, "browser")
        self.assertEqual(migrated.approval_mechanism, MECHANISM)
        self.assertTrue(migrated.independently_verified_approval)

    def test_nothing_else_about_the_record_is_touched(self):
        apps = self.migrate(BEFORE)
        old = self.an_old_record(apps, original_name="jebel-ali.jpg", sha256="b" * 64,
                                 approved_by_username="omar")
        apps = self.migrate(LATEST)
        migrated = self.reread(apps, old)
        self.assertEqual(migrated.original_name, "jebel-ali.jpg")
        self.assertEqual(migrated.sha256, "b" * 64)
        self.assertEqual(migrated.approved_by_username, "omar")
        self.assertEqual(migrated.published_metadata, {"title_en": "Rooftop unit"})
        self.assertEqual(migrated.item_uuid, old.item_uuid)

    def test_a_record_that_already_names_its_mechanism_is_left_alone(self):
        """An MCP record written between the two migrations must not be relabelled as a browser
        publication with a verified human behind it. The filter is on the empty mechanism for
        exactly this reason."""
        apps = self.migrate(BEFORE)
        mcp = self.an_old_record(
            apps, channel="mcp", approval_mechanism="mcp_client_mediated_confirmation",
            independently_verified_approval=False)
        apps = self.migrate(LATEST)
        migrated = self.reread(apps, mcp)
        self.assertEqual(migrated.channel, "mcp")
        self.assertEqual(migrated.approval_mechanism, "mcp_client_mediated_confirmation")
        self.assertFalse(migrated.independently_verified_approval)

    def test_going_back_undoes_only_what_it_did(self):
        apps = self.migrate(BEFORE)
        browser = self.an_old_record(apps)
        mcp = self.an_old_record(
            apps, channel="mcp", approval_mechanism="mcp_client_mediated_confirmation")
        self.migrate(LATEST)
        apps = self.migrate(BEFORE)

        back = self.reread(apps, browser)
        self.assertEqual(back.approval_mechanism, "")
        self.assertFalse(back.independently_verified_approval)
        untouched = self.reread(apps, mcp)
        self.assertEqual(untouched.approval_mechanism, "mcp_client_mediated_confirmation")

    def test_an_empty_table_migrates_both_ways(self):
        self.migrate(BEFORE)
        apps = self.migrate(LATEST)
        self.assertEqual(
            apps.get_model("sitemcp", "PublicationRecord").objects.count(), 0)
        apps = self.migrate(BEFORE)
        self.assertEqual(
            apps.get_model("sitemcp", "PublicationRecord").objects.count(), 0)
