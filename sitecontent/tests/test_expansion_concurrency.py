"""Catalogue expansion under real concurrency (PostgreSQL connections, one per thread).

Each race holds one side at the exact window in question with ``threading.Event`` and bounded
waits (never sleeps alone): where a lock makes the other side wait, the held side's bounded wait
expires and it commits, so the test finishes either way and the persisted state decides.
FICTIONAL TEST DATA throughout.
"""
from __future__ import annotations

import threading
from unittest import mock

from django.db import IntegrityError
from django.test import TransactionTestCase, override_settings

from catalog.models import ProductCategory, Supply
from sitecontent import engine, expansion, proposals, sources
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.permissions import ContentError
from sitecontent.tests.base import CONTENT_ON, Fixture
from sitecontent.tests.expansion_base import EXPANSION_ON, ExpansionMixin, entry
from sitecontent.tests.test_final_concurrency import WAIT, run_together
from sitemcp.tests.albums_base import restore_wagtail_roots


def cell(cat="tst-cat0", brand="zbrand0"):
    return Supply.objects.filter(category__slug=cat, brand__slug=brand)


@override_settings(**CONTENT_ON, **EXPANSION_ON)
class ExpansionRaceTests(ExpansionMixin, TransactionTestCase):
    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)
        self.build_expansion(self)

    def hold_after(self, target, name, *, then):
        """Patch ``target.name``: run it, signal, then wait (bounded) until ``then`` ran."""
        real = getattr(target, name)
        reached, done = threading.Event(), threading.Event()

        def wrapper(*args, **kwargs):
            out = real(*args, **kwargs)
            reached.set()
            done.wait(timeout=WAIT)
            return out

        def other():
            reached.wait(timeout=WAIT)
            try:
                return then()
            finally:
                done.set()

        return mock.patch.object(target, name, wrapper), other

    # ------------------------------------------------------------ proposals
    def test_simultaneous_proposals_of_one_cell_in_one_batch_leave_one(self):
        batch = self.batch()
        results = run_together([
            lambda: self.add(batch, entry("tst-cat0", "zbrand0", "A")),
            lambda: self.add(batch, entry("tst-cat0", "zbrand0", "B"))])
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
        active = ContentChange.objects.filter(kind="create", status="proposed")
        self.assertEqual(active.count(), 1)
        self.assertEqual(sorted(r["results"][0]["status"] for r in results),
                         ["proposed", "replaced"])

    def test_simultaneous_preparations_leave_one_confirmation(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        results = run_together([lambda: self.prepare(batch), lambda: self.prepare(batch)])
        good = [r for r in results if not isinstance(r, Exception)]
        self.assertTrue(good)
        self.assertEqual(ContentOperation.objects.filter(state="prepared").count(), 1)

    # ------------------------------------------------------------ executions
    def test_simultaneous_executions_of_one_operation_create_one_row(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        results = run_together([lambda: self.execute(summary), lambda: self.execute(summary)])
        for result in results:
            self.assertNotIsInstance(result, Exception, result)
        self.assertEqual(sum(bool(r.get("idempotent_replay")) for r in results), 1)
        self.assertEqual(cell().count(), 1)
        self.assertEqual(results[0]["created"], results[1]["created"])
        self.assertEqual(ContentOperation.objects.get(
            uuid=summary["operation_id"]).items.count(), 1)

    def test_two_users_publishing_the_same_cell_from_two_batches(self):
        first, second = self.batch(self.xpublisher), self.batch(self.xpublisher2)
        self.propose_creation(first, "tst-cat0", "zbrand0", "A", user=self.xpublisher)
        self.propose_creation(second, "tst-cat0", "zbrand0", "B", user=self.xpublisher2)
        s1 = self.prepare(first, user=self.xpublisher)
        s2 = self.prepare(second, user=self.xpublisher2)
        results = run_together([lambda: self.execute(s1, user=self.xpublisher),
                                lambda: self.execute(s2, user=self.xpublisher2)])
        failures = [r for r in results if isinstance(r, Exception)]
        self.assertEqual(len(failures), 1, results)
        self.assertIsInstance(failures[0], ContentError)
        self.assertIn("already listed", str(failures[0]))
        self.assertEqual(cell().count(), 1)
        states = sorted(ContentOperation.objects.filter(
            uuid__in=[s1["operation_id"], s2["operation_id"]]).values_list("state", flat=True))
        self.assertEqual(states, ["cancelled", "executed"])
        # The loser's proposal is still a proposal, and its evidence is NOT attached to the
        # winner's row (explicit association): it stays the loser's pending research.
        self.assertEqual(ContentChange.objects.filter(status="published").count(), 1)
        loser = ContentChange.objects.get(status="proposed", kind="create")
        self.assertEqual(list(TechnicalSource.objects.filter(supply__isnull=True).values_list(
            "pk", flat=True)), list(loser.sources.values_list("pk", flat=True)))

    def test_admin_creating_the_relationship_while_a_publication_commits(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)

        def admin_adds_row():
            cat = ProductCategory.objects.get(slug="tst-cat0")
            content = cat.serializable_data()
            content["supplies"].append({
                "pk": None, "brand": self.zbrands[0].pk, "models_text": "ADMIN ZQ",
                "specs": "", "pending": True, "source": "", "source_type": "unknown",
                "nominal_tons_min": None, "nominal_tons_max": None, "sort_order": 99})
            cat.with_content_json(content).save_revision(user=self.publisher).publish()
            return "admin published"

        patch, other = self.hold_after(engine, "apply", then=admin_adds_row)
        with patch:
            executed, admin = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        # The direct API save (no admin form) waited for the category lock held by the
        # publication. Whatever it then did -- hit the one-row-per-cell constraint, or replace
        # the children with the stale revision it was built from, as any stale Wagtail revision
        # does -- there is never more than one row for a category and brand. The admin EDIT FORM
        # is additionally refused when stale (WagtailIntegrityTests.test_admin_form_opened_
        # before_a_creation_is_refused).
        self.assertTrue(admin == "admin published" or isinstance(admin, IntegrityError), admin)
        self.assertEqual(cell().count(), 1)
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         "executed")

    def test_withdrawal_racing_the_publication_of_a_creation(self):
        batch = self.batch()
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        patch, other = self.hold_after(engine, "apply", then=lambda: proposals.review_batch(
            self.xpublisher, batch_id=batch, withdraw_change_ids=[change_id]))
        with patch:
            executed, reviewed = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertNotIsInstance(reviewed, Exception, reviewed)
        self.assertEqual(ContentChange.objects.get(uuid=change_id).status, "published")
        reported = [c for c in reviewed["changes"] if c["change_id"] == change_id][0]
        self.assertEqual(reported["status"], "published")
        self.assertEqual(cell().count(), 1)

    # ------------------------------------------------------------ evidence
    def test_source_superseded_while_a_publication_commits(self):
        """The race: a source is superseded after the execution checked the evidence and before
        it committed. The execution locks the evidence rows first and the supersession locks the
        row it supersedes, so the supersession waits and lands after the publication: the entry
        was published on evidence that was current when it was published."""
        batch = self.batch()
        old = self.source("tst-cat0", "zbrand0")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[old]))
        summary = self.prepare(batch)
        patch, other = self.hold_after(engine, "apply", then=lambda: self.source(
            "tst-cat0", "zbrand0", status="requires_confirmation", supersedes=old))
        with patch:
            executed, superseding = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        # The newer source arrived after the publication, for an entry that now exists.
        self.assertIsInstance(superseding, ContentError, superseding)
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertEqual(TechnicalSource.objects.get(reference=old).status, "verified")
        self.assertEqual(TechnicalSource.objects.filter(supersedes__reference=old).count(), 0)
        self.assertEqual(op.state, "executed")

    def test_source_superseded_while_an_update_commits(self):
        """The same race for an ordinary update of an existing entry: the supersession waits for
        the commit, so it can never land between the evidence check and the commit."""
        sid = "supply:tst-cat0/testbrand0"
        batch = self.batch()
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": sid, "model_groups": [{"heading": "", "items": ["ZX-RACE1"]}]}])
        change_id = result["results"][0]["changes"][0]["change_id"]
        old = sources.record_source(self.xpublisher, resource_id=sid, title="TEST", status="verified",
                                    change_ids=[change_id])["source"]["source_id"]
        summary = self.prepare(batch)
        patch, other = self.hold_after(engine, "apply", then=lambda: sources.record_source(
            self.xpublisher, resource_id=sid, title="TEST newer", status="conflicting",
            supersedes=old))
        with patch:
            executed, superseding = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertNotIsInstance(superseding, Exception, superseding)
        newer = TechnicalSource.objects.get(reference=superseding["source"]["source_id"])
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertGreater(newer.created, op.executed_at)  # recorded after the commit

    def test_source_superseded_before_the_evidence_lock_refuses_the_publication(self):
        batch = self.batch()
        old = self.source("tst-cat0", "zbrand0")
        self.add(batch, entry("tst-cat0", "zbrand0", source_ids=[old]))
        summary = self.prepare(batch)
        real_group = engine.group_by_boundary
        superseded = threading.Event()
        racer = []

        def lock_after_supersession(patches):
            # Held once, in the execution, right before it takes its first lock (the boundary).
            if threading.current_thread().name == racer[0]:
                racer.append("held")
                superseded.wait(timeout=WAIT)
            return real_group(patches)

        def supersede():
            try:
                return self.source("tst-cat0", "zbrand0", status="conflicting", supersedes=old)
            finally:
                superseded.set()

        def execute():
            racer.insert(0, threading.current_thread().name)
            return self.execute(summary)

        with mock.patch.object(engine, "group_by_boundary", lock_after_supersession):
            executed, recorded = run_together([execute, supersede])
        self.assertNotIsInstance(recorded, Exception, recorded)
        self.assertIsInstance(executed, ContentError)
        self.assertEqual(cell().count(), 0)

    def test_pending_source_recorded_while_the_relationship_is_created(self):
        """A source recorded for the proposed relationship during the publication either is
        linked to the new row or is refused: never left pointing at nothing."""
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        patch, other = self.hold_after(expansion, "link_sources_to_created", then=lambda: self.source(
            "tst-cat0", "zbrand0", status="verified"))
        with patch:
            executed, late = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertIsInstance(late, ContentError, late)
        self.assertIn("meanwhile", str(late))
        self.assertFalse(TechnicalSource.objects.filter(supply__isnull=True).exists())
        self.assertEqual(cell().get().technical_sources.count(), 1)

    def test_linking_evidence_to_a_creation_while_it_publishes(self):
        batch = self.batch()
        change_id = self.propose_creation(batch, "tst-cat0", "zbrand0")
        summary = self.prepare(batch)
        patch, other = self.hold_after(engine, "apply", then=lambda: self.source(
            "tst-cat0", "zbrand0", change_ids=[change_id]))
        with patch:
            executed, linked = run_together([lambda: self.execute(summary), other])
        self.assertNotIsInstance(executed, Exception, executed)
        self.assertIsInstance(linked, ContentError, linked)
        self.assertEqual(ContentChange.objects.get(uuid=change_id).sources.count(), 1)
        self.assertFalse(TechnicalSource.objects.filter(supply__isnull=True).exists())


@override_settings(**CONTENT_ON, **EXPANSION_ON)
class LockOrderTests(ExpansionMixin, TransactionTestCase):
    """Review finding: the admin deleting a row (category lock, then Django nulls the row's
    sources) racing an execution whose evidence is those sources. Executions now lock the
    category before the sources, the admin's order, so there is no deadlock: the execution
    waits, then sees the entry gone and is refused cleanly."""

    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)
        self.build_expansion(self)

    def test_admin_deleting_a_row_while_its_update_publishes(self):
        from django.db import transaction
        sid = "supply:tst-cat0/testbrand0"
        batch = self.batch()
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": sid, "model_groups": [{"heading": "", "items": ["ZX-LOCK1"]}]}])
        change_id = result["results"][0]["changes"][0]["change_id"]
        sources.record_source(self.xpublisher, resource_id=sid, title="TEST", status="verified",
                              change_ids=[change_id])
        summary = self.prepare(batch)
        locked = threading.Event()

        def admin_deletes():
            with transaction.atomic():
                ProductCategory.objects.select_for_update().get(slug="tst-cat0")
                locked.set()
                threading.Event().wait(1.0)  # bounded: let the execution reach its locks
                Supply.objects.filter(category__slug="tst-cat0",
                                      brand__slug="testbrand0").delete()
            return "deleted"

        def execute():
            locked.wait(timeout=WAIT)
            return self.execute(summary)

        admin, executed = run_together([admin_deletes, execute])
        self.assertEqual(admin, "deleted")
        self.assertIsInstance(executed, ContentError, executed)  # refused, not a deadlock
        self.assertFalse(Supply.objects.filter(category__slug="tst-cat0",
                                               brand__slug="testbrand0").exists())
