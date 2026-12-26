"""Real transactions on PostgreSQL: concurrent execution, races with admin edits, rollback.

``TransactionTestCase`` so every call runs in autocommit and each thread has its own database
connection, as gunicorn workers do. A ``TestCase`` wraps everything in one transaction and
would hide exactly the behaviour these tests are about.
"""
from __future__ import annotations

import threading
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase, override_settings

from catalog.models import ProductCategory, Supply
from sitecontent import engine, operations, proposals, sources
from sitecontent.models import ContentChange, ContentOperation, ContentOperationItem
from sitecontent.permissions import ContentError
from sitecontent.tests.base import CONTENT_ON, Fixture
from sitemcp.tests.albums_base import restore_wagtail_roots


def race(functions):
    barrier = threading.Barrier(len(functions))
    results = [None] * len(functions)

    def run(index, function):
        try:
            barrier.wait()
            results[index] = function()
        except Exception as problem:  # noqa: BLE001 - reported to the test
            results[index] = problem
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(functions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    return results


@override_settings(**CONTENT_ON)
class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)
        self.sid = f"supply:{self.cat.slug}/testbrand0"

    def prepared(self, specs="R32 · Inverter · TEST", user=None):
        user = user or self.publisher
        batch = proposals.create_batch(user, title="TEST", oauth_client=self.oauth_client)
        result = proposals.propose(user, batch_id=batch["batch_id"], changes=[
            {"resource_id": self.sid, "values": {"specs": specs}}],
            oauth_client=self.oauth_client)
        change_ids = [c["change_id"] for c in result["results"][0]["changes"]]
        sources.record_source(user, resource_id=self.sid, title="TEST catalogue",
                              status="verified", change_ids=change_ids,
                              oauth_client=self.oauth_client)
        return operations.prepare_publication(user, batch_id=batch["batch_id"],
                                              oauth_client=self.oauth_client)

    def execute(self, summary, user=None):
        return operations.execute(user or self.publisher, operation_id=summary["operation_id"],
                                  confirmation_reference_given=summary["confirmation_reference"],
                                  kind="publish", oauth_client=self.oauth_client)

    def test_simultaneous_executions_publish_once(self):
        summary = self.prepared()
        revisions_before = ProductCategory.objects.get(pk=self.cat.pk).revisions.count()
        results = race([lambda: self.execute(summary)] * 4)
        self.assertTrue(all(isinstance(r, dict) for r in results), results)
        self.assertEqual(sum(1 for r in results if not r["idempotent_replay"]), 1)
        self.assertEqual(ContentOperationItem.objects.count(), 1)
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.revisions.count(), revisions_before + 1)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).specs, "R32 · Inverter · TEST")

    def test_two_operations_on_one_field_cannot_both_win(self):
        first = self.prepared("R32 · First")
        second = self.prepared("R32 · Second", user=self.other_publisher)
        results = race([lambda: self.execute(first),
                        lambda: self.execute(second, user=self.other_publisher)])
        won = [r for r in results if isinstance(r, dict)]
        lost = [r for r in results if isinstance(r, ContentError)]
        self.assertEqual((len(won), len(lost)), (1, 1), results)
        specs = Supply.objects.get(pk=self.supply.pk).specs
        self.assertIn(specs, ("R32 · First", "R32 · Second"))
        states = sorted(ContentOperation.objects.values_list("state", flat=True))
        self.assertEqual(states, sorted([ContentOperation.EXECUTED, ContentOperation.CANCELLED]))

    def test_an_admin_draft_saved_after_preparation_stops_execution(self):
        summary = self.prepared()
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        cat.name_en = "Edited in the admin"
        cat.save_revision(user=self.publisher)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).specs, self.supply.specs)
        self.assertEqual(ContentOperation.objects.get().state, ContentOperation.CANCELLED)

    def test_preparation_in_autocommit_changes_no_content(self):
        before = (list(Supply.objects.order_by("pk").values()),
                  ProductCategory.objects.get(pk=self.cat.pk).latest_revision_id)
        self.prepared()
        after = (list(Supply.objects.order_by("pk").values()),
                 ProductCategory.objects.get(pk=self.cat.pk).latest_revision_id)
        self.assertEqual(before, after)
        self.assertEqual(ContentChange.objects.filter(status=ContentChange.PUBLISHED).count(), 0)

    def test_failure_after_writes_rolls_back_and_is_recorded(self):
        summary = self.prepared()
        real = engine._apply_revisioned

        def explode(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError("simulated crash after the write")

        with mock.patch.object(engine, "_apply_revisioned", side_effect=explode):
            with self.assertRaises(ContentError):
                self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).specs, self.supply.specs)
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.live_revision_id, self.cat.live_revision_id)
        operation = ContentOperation.objects.get()
        self.assertEqual(operation.state, ContentOperation.FAILED)
        self.assertIn(operation.reference, operation.failure)
        self.assertNotIn("simulated", operation.failure)  # internals are logged, not returned
        self.assertNotIn("RuntimeError", operation.failure)
        self.assertEqual(ContentOperationItem.objects.count(), 0)
