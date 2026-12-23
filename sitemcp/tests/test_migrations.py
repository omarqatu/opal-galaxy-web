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

#: The migration under test, and the one before it.
LATEST = "0005_backfill_browser_publication_records"
BEFORE = "0004_publication_settings_and_requests"
MECHANISM = "browser_confirmation_page_signed_in"


class PublicationRecordBackfillTests(TransactionTestCase):
    def setUp(self):
        # Leave the database at the newest migration, whatever happens -- and whatever number
        # that is today. This used to migrate back up to 0005 by name, which was the top when it
        # was written. It stopped being the top, and the cleanup then left every later migration
        # unapplied for the rest of the run: the tables they create were gone, and the next
        # TransactionTestCase to touch one failed with "relation does not exist", a long way from
        # the cause. Asking the graph which migration is last cannot go stale.
        self.addCleanup(self.migrate, self.newest())

    def newest(self) -> str:
        """The name of the last sitemcp migration, according to the migration graph itself."""
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        leaves = [name for app, name in executor.loader.graph.leaf_nodes("sitemcp")]
        assert len(leaves) == 1, f"sitemcp has more than one migration leaf: {leaves}"
        return leaves[0]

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


UNPUBLICATION = "0007_unpublication"
BEFORE_UNPUBLICATION = "0006_mcp_token_revocation_permission"


class UnpublicationMigrationTests(TransactionTestCase):
    """0007 run for real, both ways, against a database that already holds records.

    Two separate questions, and only one of them has a comfortable answer.

    Forwards and backwards, **existing data is untouched**: 0007 adds two tables and alters no
    column of any other, so publication records, field photos and photographs' published state
    all survive in either direction. That is asserted below rather than argued.

    Reversing is still **not a lossless rollback**, because the unpublication records themselves
    go with the table, and nothing else in the schema holds what they held. The last test says so
    in the only way a test can: it shows the rows existing, reverses, and shows them gone.
    """

    def setUp(self):
        self.addCleanup(self.migrate, self.newest())

    def newest(self) -> str:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        return executor.loader.graph.leaf_nodes("sitemcp")[0][1]

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([("sitemcp", target)])
        executor.loader.build_graph()
        return executor.loader.project_state([("sitemcp", target)]).apps

    def a_publication_record(self, apps):
        return apps.get_model("sitemcp", "PublicationRecord").objects.create(
            batch_uuid=uuid.uuid4(), item_uuid=uuid.uuid4(),
            original_name="rooftop.jpg", sha256="b" * 64,
            privacy_notice_version="2026-12-22",
            published_metadata={"title_en": "Rooftop unit"},
            channel="mcp", approval_mechanism="mcp_client_mediated_confirmation")

    def test_existing_publication_records_survive_the_migration_both_ways(self):
        apps = self.migrate(BEFORE_UNPUBLICATION)
        record = self.a_publication_record(apps)

        apps = self.migrate(UNPUBLICATION)
        after = apps.get_model("sitemcp", "PublicationRecord").objects.get(pk=record.pk)
        self.assertEqual(after.original_name, "rooftop.jpg")
        self.assertEqual(after.approval_mechanism, "mcp_client_mediated_confirmation")

        apps = self.migrate(BEFORE_UNPUBLICATION)
        reversed_back = apps.get_model("sitemcp", "PublicationRecord").objects.get(pk=record.pk)
        self.assertEqual(reversed_back.original_name, "rooftop.jpg")
        self.assertEqual(reversed_back.approval_mechanism,
                         "mcp_client_mediated_confirmation")

    def test_published_photographs_are_unaffected_in_either_direction(self):
        """The column that decides what a visitor sees predates all of this and is not touched."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        from wagtail.images import get_image_model
        from wagtail.models import Collection

        from core.models import FieldPhoto, field_gallery_collection
        from sitemcp.tests.test_batches import photo_bytes

        # TransactionTestCase flushes the tables, which takes Wagtail's root collection with it.
        if Collection.get_first_root_node() is None:
            Collection.add_root(name="Root")
        image = get_image_model()(title="live.jpg", width=600, height=400,
                                  collection=field_gallery_collection(create=True))
        image.file = SimpleUploadedFile("live.jpg", photo_bytes(), content_type="image/jpeg")
        image.save()
        photo = FieldPhoto.objects.get(image=image)
        photo.title_en = "Still published"
        photo.approved_for_publication = True
        photo.save()

        self.migrate(BEFORE_UNPUBLICATION)
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)
        self.assertEqual(photo.title_en, "Still published")

        self.migrate(UNPUBLICATION)
        photo.refresh_from_db()
        self.assertTrue(photo.approved_for_publication)
        self.assertEqual(photo.title_en, "Still published")

    def test_reversing_destroys_the_unpublication_audit_and_nothing_else_keeps_it(self):
        """Not a complaint about the migration -- a statement of what reversing costs.

        The documentation says to export the records first. This is why.
        """
        apps = self.migrate(UNPUBLICATION)
        UnpublicationRecord = apps.get_model("sitemcp", "UnpublicationRecord")
        UnpublicationRecord.objects.create(
            photo_pk=4321, title_en="Rooftop unit",
            unpublished_by_username="publisher", channel="mcp",
            approval_mechanism="mcp_client_mediated_confirmation")
        self.assertEqual(UnpublicationRecord.objects.count(), 1)

        apps = self.migrate(BEFORE_UNPUBLICATION)
        with self.assertRaises(LookupError):
            apps.get_model("sitemcp", "UnpublicationRecord")

        apps = self.migrate(UNPUBLICATION)
        self.assertEqual(
            apps.get_model("sitemcp", "UnpublicationRecord").objects.count(), 0,
            "the table comes back empty: the schema is reversible, the audit trail is not")
