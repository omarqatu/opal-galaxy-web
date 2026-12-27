"""Final concurrency round (review of 489d848).

1. Simultaneous preparations of one workflow (user, OAuth client, kind, batch or restored
   operation) on real PostgreSQL connections: at most one actionable confirmation survives.
2. The admin form marker follows the order changes were *committed*, not the order operations
   were *prepared*.
3. Missing markers, the page edit save window, and a recoverable response instead of a 500.
4. A proposal is never withdrawn or replaced while an execution that includes it commits.

Threads synchronise with ``threading.Barrier``/``Event`` and bounded timeouts, never with sleeps
alone: where the fix makes one side wait for a row lock, the other side's bounded wait expires
and it carries on, so the tests finish either way and the assertions decide.
"""
from __future__ import annotations

import threading
from unittest import mock

from django.db import connection
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from catalog.models import Brand
from core.models import ContactNumbers, FaqItem, WorkingHours
from sitecontent import engine, operations, proposals
from sitecontent.models import ContentChange, ContentOperation
from sitecontent.permissions import ContentError
from sitecontent.tests.base import CONTENT_ON, ContentTestCase, Fixture
from sitecontent.tests.test_admin_concurrency import form_data
from sitecontent.tests.test_publication import Helpers
from sitemcp.tests.albums_base import restore_wagtail_roots

WAIT = 3  # seconds: the longest any thread waits for another


def run_together(functions):
    """Start the functions at the same moment, each on its own database connection."""
    start = threading.Barrier(len(functions))
    results = [None] * len(functions)

    def run(index, function):
        try:
            start.wait(timeout=WAIT)
            results[index] = function()
        except Exception as problem:  # noqa: BLE001 - reported to the test
            results[index] = problem
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, f), name=f"racer-{i}")
               for i, f in enumerate(functions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive(), "a racing thread did not finish"
    return results


def meet_before(target, name, parties):
    """Patch ``target.name`` so each caller waits (bounded) until ``parties`` callers arrived.

    Placed right after the "is there an earlier confirmation?" query and before the insert, it
    makes every racer look before any of them writes, which is exactly the window in question.
    With the fix the second racer is held by a row lock before it gets here; the first one's
    bounded wait then expires and it carries on."""
    real = getattr(target, name)
    meeting = threading.Barrier(parties)

    def wrapper(*args, **kwargs):
        try:
            meeting.wait(timeout=WAIT)
        except threading.BrokenBarrierError:
            pass
        return real(*args, **kwargs)

    return mock.patch.object(target, name, wrapper)


def actionable(**filters):
    return ContentOperation.objects.filter(state=ContentOperation.PREPARED, **filters)


@override_settings(**CONTENT_ON)
class SimultaneousPreparationTests(TransactionTestCase):
    """Finding 1. Every test asserts persisted operation states."""

    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=3, n_categories=1)

    def batch(self, user=None, n=3):
        user = user or self.publisher
        batch = proposals.create_batch(user, title="TEST", oauth_client=self.oauth_client)
        ids = []
        for b in range(n):
            result = proposals.propose(user, batch_id=batch["batch_id"], changes=[
                {"resource_id": f"brand:testbrand{b}", "values": {"line_en": f"New {b}"}}],
                oauth_client=self.oauth_client)
            ids += [c["change_id"] for c in result["results"][0]["changes"]]
        return batch["batch_id"], ids

    def prepare(self, batch, user=None, client=None, **kwargs):
        return lambda: operations.prepare_publication(
            user or self.publisher, batch_id=batch, oauth_client=client or self.oauth_client,
            **kwargs)

    def execute(self, summary, user=None, client=None, kind="publish"):
        return operations.execute(user or self.publisher, operation_id=summary["operation_id"],
                                  confirmation_reference_given=summary["confirmation_reference"],
                                  kind=kind, oauth_client=client or self.oauth_client)

    def executable(self, summaries, **kwargs):
        """How many of these confirmations can still be executed (each is tried)."""
        done = 0
        for summary in summaries:
            if isinstance(summary, Exception):
                continue
            try:
                self.execute(summary, **kwargs)
                done += 1
            except ContentError:
                pass
        return done

    def lines(self):
        return sorted(Brand.objects.filter(slug__startswith="testbrand").values_list(
            "line_en", flat=True))

    def test_two_simultaneous_first_preparations_leave_one_confirmation(self):
        batch, ids = self.batch()
        with meet_before(ContentOperation.objects, "create", 2):
            results = run_together([self.prepare(batch),
                                    self.prepare(batch, include_change_ids=ids[:2])])
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
        self.assertEqual(actionable(batch__uuid=batch).count(), 1)
        cancelled = ContentOperation.objects.get(batch__uuid=batch,
                                                 state=ContentOperation.CANCELLED)
        self.assertTrue(cancelled.failure.startswith(operations.SUPERSEDED_PREFIX))
        self.assertEqual(self.executable(results), 1)
        self.assertEqual(ContentOperation.objects.filter(
            batch__uuid=batch, state=ContentOperation.EXECUTED).count(), 1)

    def test_two_simultaneous_replacements_leave_one_confirmation(self):
        batch, ids = self.batch()
        first = self.prepare(batch)()
        with meet_before(ContentOperation.objects, "create", 2):
            results = run_together([self.prepare(batch, include_change_ids=ids[:2]),
                                    self.prepare(batch, include_change_ids=ids[1:])])
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
        self.assertEqual(actionable(batch__uuid=batch).count(), 1)
        self.assertEqual(ContentOperation.objects.get(uuid=first["operation_id"]).state,
                         ContentOperation.CANCELLED)
        self.assertEqual(self.executable([first] + results), 1)
        self.assertEqual(self.lines().count("Line 0") + self.lines().count("Line 2"), 1)

    def test_two_simultaneous_restoration_preparations_leave_one_confirmation(self):
        batch, ids = self.batch(user=self.restorer)
        op = self.execute(self.prepare(batch, user=self.restorer)(), user=self.restorer)

        def restore(**kwargs):
            return lambda: operations.prepare_restoration(
                self.restorer, operation_id=op["operation_id"], oauth_client=self.oauth_client,
                **kwargs)

        with meet_before(ContentOperation.objects, "create", 2):
            results = run_together([restore(), restore(resource_ids=["brand:testbrand0"])])
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
        source = ContentOperation.objects.get(uuid=op["operation_id"])
        self.assertEqual(actionable(restores=source).count(), 1)
        self.assertEqual(self.executable(results, user=self.restorer, kind="restore"), 1)

    def test_preparation_racing_execution(self):
        batch, ids = self.batch()
        old = self.prepare(batch)()
        real_apply = engine.apply
        applied = threading.Event()

        def apply_then_wait(*args, **kwargs):
            out = real_apply(*args, **kwargs)
            applied.set()
            # Hold the execution open (bounded) so the preparation runs into it.
            threading.Event().wait(1.0)
            return out

        def prepare_after_apply():
            applied.wait(timeout=WAIT)
            return self.prepare(batch, include_change_ids=ids[:2])()

        with mock.patch.object(engine, "apply", apply_then_wait):
            executed, replacement = run_together([lambda: self.execute(old),
                                                  prepare_after_apply])
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertEqual(ContentOperation.objects.get(uuid=old["operation_id"]).state,
                         ContentOperation.EXECUTED)
        # The preparation waited for the execution and then found its changes published: it
        # prepared nothing, so no stale confirmation exists.
        self.assertIsInstance(replacement, ContentError)
        self.assertEqual(actionable(batch__uuid=batch).count(), 0)
        self.assertEqual(self.lines(), ["New 0", "New 1", "New 2"])
        # The executed operation stays replayable.
        self.assertTrue(self.execute(old)["idempotent_replay"])

    def test_failed_replacement_racing_a_valid_preparation(self):
        batch, ids = self.batch()
        old = self.prepare(batch)()
        Brand.objects.filter(slug="testbrand0").update(line_en="Edited in the admin")
        with meet_before(operations, "_earlier_scope", 2):
            valid, failed = run_together([
                self.prepare(batch, include_change_ids=ids[1:]),
                self.prepare(batch, include_change_ids=ids[:1])])  # stale: nothing to prepare
        self.assertNotIsInstance(valid, Exception, valid)
        self.assertIsInstance(failed, ContentError)
        self.assertEqual(ContentOperation.objects.get(uuid=old["operation_id"]).state,
                         ContentOperation.CANCELLED)
        self.assertLessEqual(actionable(batch__uuid=batch).count(), 1)
        self.assertLessEqual(self.executable([old, valid]), 1)

    def test_a_failed_replacement_that_arrives_later_retires_the_newer_confirmation(self):
        """The failed request comes while the valid one is committing: it waits for it and then
        retires its confirmation too, because the person's latest request produced nothing."""
        batch, ids = self.batch()
        old = self.prepare(batch)()
        Brand.objects.filter(slug="testbrand0").update(line_en="Edited in the admin")
        real_create = ContentOperation.objects.create
        inserting, failing_started = threading.Event(), threading.Event()

        def create_and_hold(**kwargs):
            out = real_create(**kwargs)
            inserting.set()
            failing_started.wait(timeout=WAIT)
            threading.Event().wait(0.5)  # bounded: let the failing request reach its lock
            return out

        def failing():
            inserting.wait(timeout=WAIT)
            failing_started.set()
            return self.prepare(batch, include_change_ids=ids[:1])()

        with mock.patch.object(ContentOperation.objects, "create", create_and_hold):
            valid, failed = run_together([self.prepare(batch, include_change_ids=ids[1:]),
                                          failing])
        self.assertNotIsInstance(valid, Exception, valid)
        self.assertIsInstance(failed, ContentError)
        self.assertEqual(ContentOperation.objects.get(uuid=valid["operation_id"]).state,
                         ContentOperation.CANCELLED)
        self.assertEqual(actionable(batch__uuid=batch).count(), 0)
        self.assertEqual(self.executable([old, valid]), 0)

    def test_different_publishers_prepare_independently(self):
        batch, ids = self.batch()
        with meet_before(ContentOperation.objects, "create", 2):
            mine, theirs = run_together([self.prepare(batch),
                                         self.prepare(batch, user=self.other_publisher)])
        self.assertNotIsInstance(mine, Exception, mine)
        self.assertNotIsInstance(theirs, Exception, theirs)
        self.assertEqual(actionable(batch__uuid=batch, user=self.publisher).count(), 1)
        self.assertEqual(actionable(batch__uuid=batch, user=self.other_publisher).count(), 1)

    def test_different_oauth_clients_prepare_independently(self):
        batch, ids = self.batch()
        with meet_before(ContentOperation.objects, "create", 2):
            one, two = run_together([self.prepare(batch),
                                     self.prepare(batch, client=self.other_client)])
        self.assertNotIsInstance(one, Exception, one)
        self.assertNotIsInstance(two, Exception, two)
        self.assertEqual(actionable(batch__uuid=batch).count(), 2)
        self.assertEqual(set(actionable(batch__uuid=batch).values_list("oauth_client_id",
                                                                       flat=True)),
                         {self.oauth_client.client_id, self.other_client.client_id})

    def test_independent_batches_prepare_independently(self):
        first, _ = self.batch(n=1)
        second = proposals.create_batch(self.publisher, title="TEST 2",
                                        oauth_client=self.oauth_client)["batch_id"]
        proposals.propose(self.publisher, batch_id=second, changes=[
            {"resource_id": "brand:testbrand2", "values": {"line_en": "Other"}}],
            oauth_client=self.oauth_client)
        with meet_before(ContentOperation.objects, "create", 2):
            a, b = run_together([self.prepare(first), self.prepare(second)])
        self.assertNotIsInstance(a, Exception, a)
        self.assertNotIsInstance(b, Exception, b)
        self.assertEqual(actionable().count(), 2)
        self.assertEqual(self.executable([a, b]), 2)

    def test_repeated_execution_after_publication_is_a_replay(self):
        batch, ids = self.batch()
        summary = self.prepare(batch)()
        self.execute(summary)
        with self.assertRaises(ContentError):  # nothing left to publish
            self.prepare(batch)()
        results = run_together([lambda: self.execute(summary)] * 3)
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
            self.assertTrue(result["idempotent_replay"])
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         ContentOperation.EXECUTED)
        self.assertEqual(self.lines(), ["New 0", "New 1", "New 2"])


@override_settings(**CONTENT_ON)
class WithdrawalDuringExecutionTests(TransactionTestCase):
    """Finding 4: a change is never withdrawn while an execution that includes it commits."""

    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)
        self.batch = proposals.create_batch(self.publisher, title="TEST",
                                            oauth_client=self.oauth_client)["batch_id"]
        result = proposals.propose(self.publisher, batch_id=self.batch, changes=[
            {"resource_id": "brand:testbrand0", "values": {"line_en": "Published"}}],
            oauth_client=self.oauth_client)
        self.change_id = result["results"][0]["changes"][0]["change_id"]
        self.summary = operations.prepare_publication(self.publisher, batch_id=self.batch,
                                                      oauth_client=self.oauth_client)

    def race_with(self, writer):
        real_apply = engine.apply
        applied, written = threading.Event(), threading.Event()

        def apply_then_wait(*args, **kwargs):
            out = real_apply(*args, **kwargs)
            applied.set()
            written.wait(timeout=WAIT)  # the writer gets its chance before this commits
            return out

        def write():
            applied.wait(timeout=WAIT)
            try:
                return writer()
            finally:
                written.set()

        with mock.patch.object(engine, "apply", apply_then_wait):
            return run_together([lambda: operations.execute(
                self.publisher, operation_id=self.summary["operation_id"],
                confirmation_reference_given=self.summary["confirmation_reference"],
                kind="publish", oauth_client=self.oauth_client), write])

    def assert_consistent(self, executed):
        self.assertNotIsInstance(executed, Exception, executed)
        change = ContentChange.objects.get(uuid=self.change_id)
        self.assertEqual(change.status, ContentChange.PUBLISHED)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Published")

    def test_withdrawing_in_review_waits_and_reports_the_publication(self):
        executed, reviewed = self.race_with(lambda: proposals.review_batch(
            self.publisher, batch_id=self.batch, withdraw_change_ids=[self.change_id]))
        self.assert_consistent(executed)
        self.assertNotIsInstance(reviewed, Exception, reviewed)
        reported = [c for c in reviewed["changes"] if c["change_id"] == self.change_id][0]
        self.assertEqual(reported["status"], ContentChange.PUBLISHED)  # never "withdrawn"

    def test_proposing_the_old_value_again_waits_and_uses_the_new_live_value(self):
        executed, proposed = self.race_with(lambda: proposals.propose(
            self.publisher, batch_id=self.batch, changes=[
                {"resource_id": "brand:testbrand0", "values": {"line_en": "Line 0"}}],
            oauth_client=self.oauth_client))
        self.assert_consistent(executed)
        self.assertNotIsInstance(proposed, Exception, proposed)
        # Read after the execution committed: "Line 0" is no longer live, so this is a new
        # proposal from the published value, not a withdrawal of a change already published.
        result = proposed["results"][0]
        self.assertEqual(result["status"], "proposed", result)
        self.assertEqual(result["changes"][0]["baseline_value"], "Published")

    def test_replacing_the_proposal_waits(self):
        executed, proposed = self.race_with(lambda: proposals.propose(
            self.publisher, batch_id=self.batch, changes=[
                {"resource_id": "brand:testbrand0", "values": {"line_en": "Replacement"}}],
            oauth_client=self.oauth_client))
        self.assert_consistent(executed)
        self.assertNotIsInstance(proposed, Exception, proposed)
        self.assertEqual(ContentChange.objects.filter(
            uuid=self.change_id, status=ContentChange.SUPERSEDED).count(), 0)


    def test_linking_evidence_waits_and_is_refused_for_a_published_change(self):
        from catalog.models import Supply
        from sitecontent import sources
        from sitecontent.models import TechnicalSource
        sid = f"supply:{self.cat.slug}/testbrand0"
        batch = proposals.create_batch(self.publisher, title="TEST supply",
                                       oauth_client=self.oauth_client)["batch_id"]
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": sid, "values": {"source": "TEST p.2"}}],
            oauth_client=self.oauth_client)
        change_id = result["results"][0]["changes"][0]["change_id"]
        self.summary = operations.prepare_publication(self.publisher, batch_id=batch,
                                                      oauth_client=self.oauth_client)
        executed, linked = self.race_with(lambda: sources.record_source(
            self.publisher, resource_id=sid, title="TEST late source", status="verified",
            change_ids=[change_id], oauth_client=self.oauth_client))
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST p.2")
        self.assertIsInstance(linked, ContentError)  # not linked to a published change
        self.assertFalse(TechnicalSource.objects.filter(title="TEST late source").exists())
        self.assertEqual(ContentChange.objects.get(uuid=change_id).sources.count(), 0)


# ------------------------------------------------------------ 2 and 3. the admin marker
class AdminMarkerOrderTests(Helpers, ContentTestCase):
    """Finding 2: the marker follows committed changes, whatever order operations were
    prepared in."""

    def setUp(self):
        self.client.force_login(self.publisher)

    def prepared(self, resource_id, values, user=None, client=None, evidence=False):
        user = user or self.publisher
        batch = proposals.create_batch(user, title="TEST",
                                       oauth_client=client or self.oauth_client)["batch_id"]
        result = proposals.propose(user, batch_id=batch, changes=[
            {"resource_id": resource_id, "values": values}],
            oauth_client=client or self.oauth_client)
        if evidence:
            self.source(resource_id, user=user, change_ids=[
                c["change_id"] for c in result["results"][0]["changes"]])
        return operations.prepare_publication(user, batch_id=batch,
                                              oauth_client=client or self.oauth_client)

    def refused(self, url, opened, extra=None):
        response = self.client.post(url, {**opened, **(extra or {})})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed through Content MCP")
        return response

    def saved(self, url, opened, extra=None):
        response = self.client.post(url, {**opened, **(extra or {})})
        self.assertEqual(response.status_code, 302, response.content[:3000])

    def brand_url(self, n=0):
        return reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[n].pk])

    def settings_url(self):
        return reverse("wagtailsettings:edit", args=["core", "contactnumbers",
                                                     self.contact.site_id])

    def test_reverse_execution_order_on_a_brand(self):
        first = self.prepared("brand:testbrand0", {"line_en": "Prepared first"})
        second = self.prepared("brand:testbrand0", {"line_ar": "سطر جديد"})
        self.assertLess(ContentOperation.objects.get(uuid=first["operation_id"]).pk,
                        ContentOperation.objects.get(uuid=second["operation_id"]).pk)
        self.execute(second)
        opened = form_data(self.client.get(self.brand_url()))
        self.execute(first)  # permitted: another field of a plain object
        response = self.refused(self.brand_url(), opened)
        self.assertContains(response, first["reference"])
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Prepared first")

    def test_two_fields_of_the_contact_settings(self):
        first = self.prepared("working_hours", {"hours_short_en": "Sat – Thu 9:00 – 17:00"})
        second = self.prepared("working_hours", {"hours_short_ar": "السبت – الخميس 9:00 – 17:00"})
        self.execute(second)
        opened = form_data(self.client.get(self.settings_url()))
        self.execute(first)
        self.refused(self.settings_url(), opened)
        self.assertEqual(ContactNumbers.objects.get(pk=self.contact.pk).hours_short_en,
                         "Sat – Thu 9:00 – 17:00")

    def test_different_working_day_rows(self):
        first = self.prepared("working_day:saturday", {"closes_at": "13:00"})
        second = self.prepared("working_day:sunday", {"closes_at": "14:00"},
                               user=self.other_publisher, client=self.other_client)
        self.execute(second, user=self.other_publisher, client=self.other_client)
        opened = form_data(self.client.get(self.settings_url()))
        self.execute(first)
        self.refused(self.settings_url(), opened)
        self.assertEqual(WorkingHours.objects.get(settings=self.contact, weekday=0)
                         .closes_at.strftime("%H:%M"), "13:00")

    def test_revisioned_category_cannot_execute_out_of_order(self):
        """Revision binding already prevents the sequence: the first operation's confirmation
        names the live revision, which the second execution replaced."""
        first = self.prepared(self.sid(self.supply), {"specs": "R32 · First"}, evidence=True)
        second = self.prepared(self.sid(self.sibling), {"specs": "R32 · Second"}, evidence=True)
        self.execute(second)
        with self.assertRaises(ContentError):
            self.execute(first)
        self.assertEqual(ContentOperation.objects.get(uuid=first["operation_id"]).state,
                         ContentOperation.CANCELLED)

    def test_home_page_faq_cannot_execute_out_of_order(self):
        first = self.prepared(f"faq:{self.faqs[0].pk}", {"answer_en": "First answer."})
        second = self.prepared(f"faq:{self.faqs[1].pk}", {"answer_en": "Second answer."})
        self.execute(second)
        with self.assertRaises(ContentError):
            self.execute(first)
        self.assertEqual(FaqItem.objects.get(pk=self.faqs[0].pk).answer_en, "Test answer 0.")

    def test_publication_then_restoration(self):
        batch = self.batch(user=self.restorer)
        self.propose(batch, "brand:testbrand0", user=self.restorer, values={"line_en": "MCP"})
        op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)
        opened = form_data(self.client.get(self.brand_url()))
        restoration = operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                                     oauth_client=self.oauth_client)
        self.execute(restoration, user=self.restorer, kind="restore")
        response = self.refused(self.brand_url(), opened)
        self.assertContains(response, restoration["reference"])

    def test_failed_publication_does_not_move_the_marker(self):
        summary = self.prepared("brand:testbrand0", {"line_en": "Never"})
        opened = form_data(self.client.get(self.brand_url()))
        with mock.patch.object(engine, "apply", side_effect=ContentError("simulated")):
            with self.assertRaises(ContentError):
                self.execute(summary)
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         ContentOperation.FAILED)
        opened["line_en"] = ["Admin edit"]
        self.saved(self.brand_url(), opened)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Admin edit")

    def test_rolled_back_publication_does_not_move_the_marker(self):
        summary = self.prepared("brand:testbrand0", {"line_en": "Rolled back"})
        opened = form_data(self.client.get(self.brand_url()))
        real_record = operations._record

        def record_then_crash(*args, **kwargs):
            real_record(*args, **kwargs)  # items written...
            raise RuntimeError("simulated crash after recording")  # ...and rolled back

        with mock.patch.object(operations, "_record", record_then_crash):
            with self.assertRaises(ContentError):
                self.execute(summary)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Line 0")
        opened["line_en"] = ["Admin edit"]
        self.saved(self.brand_url(), opened)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Admin edit")

    def test_cancelled_and_expired_operations_do_not_move_the_marker(self):
        cancelled = self.prepared("brand:testbrand0", {"line_en": "Cancelled"})
        opened = form_data(self.client.get(self.brand_url()))
        self.prepared("brand:testbrand0", {"line_en": "Expires"})
        ContentOperation.objects.filter(uuid=cancelled["operation_id"]).update(
            state=ContentOperation.CANCELLED)
        ContentOperation.objects.exclude(uuid=cancelled["operation_id"]).update(
            state=ContentOperation.EXPIRED)
        opened["line_en"] = ["Admin edit"]
        self.saved(self.brand_url(), opened)

    def test_ordinary_editing_without_any_mcp_activity(self):
        opened = form_data(self.client.get(self.brand_url(1)))
        opened["line_en"] = ["Admin edit"]
        self.saved(self.brand_url(1), opened)
        self.assertEqual(Brand.objects.get(slug="testbrand1").line_en, "Admin edit")

    def test_a_form_opened_before_a_publication_is_refused(self):
        summary = self.prepared("brand:testbrand0", {"line_en": "MCP"})
        opened = form_data(self.client.get(self.brand_url()))
        self.execute(summary)
        self.refused(self.brand_url(), opened)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "MCP")

    def test_a_form_opened_after_the_last_publication_saves(self):
        first = self.prepared("brand:testbrand0", {"line_en": "First"})
        second = self.prepared("brand:testbrand0", {"line_ar": "سطر"})
        self.execute(second)
        self.execute(first)
        opened = form_data(self.client.get(self.brand_url()))
        opened["about_en"] = ["Admin about"]
        self.saved(self.brand_url(), opened)
        brand = Brand.objects.get(slug="testbrand0")
        self.assertEqual((brand.line_en, brand.about_en), ("First", "Admin about"))


class MissingMarkerTests(Helpers, ContentTestCase):
    """Finding 3A."""

    def setUp(self):
        self.client.force_login(self.publisher)

    def test_every_guarded_edit_form_renders_the_marker(self):
        from sitecontent import admin_guard
        urls = {
            "category": reverse("wagtailsnippets_catalog_productcategory:edit",
                                args=[self.cat.pk]),
            "brand": reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[0].pk]),
            "contact settings": reverse("wagtailsettings:edit",
                                        args=["core", "contactnumbers", self.contact.site_id]),
            "home page": reverse("wagtailadmin_pages:edit", args=[self.home.pk]),
            "service page": reverse("wagtailadmin_pages:edit", args=[self.service.pk]),
            "content page": reverse("wagtailadmin_pages:edit", args=[self.faq_page.pk]),
        }
        for name, url in urls.items():
            with self.subTest(name):
                self.assertIn(admin_guard.FIELD, form_data(self.client.get(url)))

    def test_without_mcp_history_a_form_without_the_marker_saves(self):
        from sitecontent import admin_guard
        url = reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[0].pk])
        data = form_data(self.client.get(url))
        del data[admin_guard.FIELD]
        data["line_en"] = ["Admin edit"]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Admin edit")

    def test_after_an_mcp_change_a_form_without_the_marker_is_refused(self):
        from sitecontent import admin_guard
        url = reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[0].pk])
        batch = self.batch()
        self.propose(batch, "brand:testbrand0", values={"line_en": "MCP"})
        self.execute(self.prepare(batch))
        data = form_data(self.client.get(url))
        del data[admin_guard.FIELD]
        data["about_en"] = ["Admin about"]
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed through Content MCP")
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "MCP")

    def test_the_marker_costs_one_query_when_mcp_was_never_used(self):
        from sitecontent import admin_guard
        brand = Brand.objects.get(slug="testbrand0")
        with self.assertNumQueries(1):
            self.assertEqual(admin_guard.latest(brand), (0, None))


@override_settings(**CONTENT_ON)
class PageSaveWindowTests(TransactionTestCase):
    """Finding 3B: an MCP execution committing between the page form's save-time check and
    Wagtail's save of the page."""

    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)

    def test_an_execution_cannot_slip_between_the_check_and_the_page_save(self):
        from wagtail.models import Page
        batch = proposals.create_batch(self.publisher, title="TEST",
                                       oauth_client=self.oauth_client)["batch_id"]
        proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": f"faq:{self.faqs[0].pk}", "values": {"answer_en": "MCP answer."}}],
            oauth_client=self.oauth_client)
        summary = operations.prepare_publication(self.publisher, batch_id=batch,
                                                 oauth_client=self.oauth_client)
        url = reverse("wagtailadmin_pages:edit", args=[self.home.pk])
        admin = Client()
        admin.force_login(self.other_publisher)
        opened = form_data(admin.get(url))
        opened["hero_title_en"] = ["Admin hero"]
        opened["action-publish"] = ["action-publish"]
        checked, executed = threading.Event(), threading.Event()
        real_save_revision = Page.save_revision

        def save_revision(page, *args, **kwargs):
            if threading.current_thread().name == "racer-1":  # the admin request only
                checked.set()  # the form's save-time check has passed
                executed.wait(timeout=WAIT)  # give the MCP execution its chance to commit
            return real_save_revision(page, *args, **kwargs)

        def mcp():
            checked.wait(timeout=WAIT)
            try:
                return operations.execute(
                    self.publisher, operation_id=summary["operation_id"],
                    confirmation_reference_given=summary["confirmation_reference"],
                    kind="publish", oauth_client=self.oauth_client)
            finally:
                executed.set()

        with mock.patch.object(Page, "save_revision", save_revision):
            mcp_result, admin_result = run_together([mcp, lambda: admin.post(url, opened)])
        answer = FaqItem.objects.get(pk=self.faqs[0].pk).answer_en
        home = Page.objects.get(pk=self.home.pk).specific
        if isinstance(mcp_result, Exception):
            # The admin save held the page lock through its publication; the execution found
            # the page changed and was cancelled. Nothing of either is lost or half-applied.
            self.assertEqual(admin_result.status_code, 302)
            self.assertEqual(home.hero_title_en, "Admin hero")
            self.assertEqual(answer, "Test answer 0.")
            self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                             ContentOperation.CANCELLED)
        else:
            # The execution committed first: the admin form must not have put the old answer
            # back.
            self.assertEqual(answer, "MCP answer.")
            self.assertNotEqual(home.hero_title_en, "Admin hero")
