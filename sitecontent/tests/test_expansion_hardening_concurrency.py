"""Finding 2 and 3 under real concurrency (PostgreSQL 17, one connection per thread).

Each race holds one side at the exact window with threading.Event and bounded waits (WAIT);
where a lock makes the other side wait, the held side's wait expires and it commits, so every
test finishes and the persisted state decides. FICTIONAL TEST DATA throughout.
"""
from __future__ import annotations

import threading
from unittest import mock

from django.test import TransactionTestCase, override_settings

from catalog.models import Supply
from sitecontent import operations, proposals, sources
from sitecontent.models import ContentOperation, TechnicalSource
from sitecontent.permissions import ContentError
from sitecontent.tests.base import CONTENT_ON, Fixture
from sitecontent.tests.expansion_base import EXPANSION_ON, ExpansionMixin, entry
from sitecontent.tests.test_final_concurrency import WAIT, run_together
from sitemcp.tests.albums_base import restore_wagtail_roots


def cell(cat="tst-cat0", brand="zbrand0"):
    return Supply.objects.filter(category__slug=cat, brand__slug=brand)


@override_settings(**CONTENT_ON, **EXPANSION_ON)
class PreparationEvidenceRaceTests(ExpansionMixin, TransactionTestCase):
    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=2)
        self.build_expansion(self)

    def hold(self, name, then):
        """Hold the PREPARATION right after ``operations.name`` returns, run ``then`` on its
        own connection meanwhile (bounded), then let the preparation continue."""
        real = getattr(operations, name)
        reached, done = threading.Event(), threading.Event()
        holder = []

        def wrapper(*args, **kwargs):
            out = real(*args, **kwargs)
            if not holder:
                holder.append(threading.current_thread().name)
                reached.set()
                done.wait(timeout=WAIT)
            return out

        def other():
            reached.wait(timeout=WAIT)
            try:
                return then()
            finally:
                done.set()

        return mock.patch.object(operations, name, wrapper), other

    def creation(self, batch, cat="tst-cat0", brand="zbrand0"):
        ref = self.source(cat, brand)
        row = self.add(batch, entry(cat, brand, source_ids=[ref]))["results"][0]
        return row["change_id"], ref

    def update(self, batch, rid="supply:tst-cat0/testbrand0", models="ZQ-UPD1"):
        ref = sources.record_source(self.xpublisher, resource_id=rid, title="TEST",
                                    status="verified")["source"]["source_id"]
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": rid, "values": {"models_text": models}, "source_ids": [ref]}])
        return result["results"][0]["changes"][0]["change_id"], ref

    # ------------------------------------------------------------ before the evidence lock
    def test_supersession_after_the_check_and_before_the_lock_refuses_the_preparation(self):
        batch = self.batch()
        _change, ref = self.creation(batch)
        patch, supersede = self.hold("_drop_problems", lambda: self.source(
            "tst-cat0", "zbrand0", status="conflicting", supersedes=ref))
        with patch:
            prepared, superseded = run_together([lambda: self.prepare(batch), supersede])
        self.assertNotIsInstance(superseded, Exception, superseded)
        self.assertIsInstance(prepared, ContentError, prepared)
        self.assertIn("evidence", str(prepared))
        self.assertFalse(ContentOperation.objects.filter(state="prepared").exists())

    def test_conflicting_source_linked_before_the_lock_refuses_the_preparation(self):
        batch = self.batch()
        change_id, _ref = self.update(batch)
        patch, link = self.hold("_drop_problems", lambda: sources.record_source(
            self.xpublisher, resource_id="supply:tst-cat0/testbrand0", title="TEST",
            status="conflicting", change_ids=[change_id]))
        with patch:
            prepared, linked = run_together([lambda: self.prepare(batch), link])
        self.assertNotIsInstance(linked, Exception, linked)
        self.assertIsInstance(prepared, ContentError, prepared)
        self.assertFalse(ContentOperation.objects.filter(state="prepared").exists())

    def test_withdrawal_during_preparation_refuses_it(self):
        batch = self.batch()
        change_id, _ref = self.creation(batch)
        patch, withdraw = self.hold("_drop_problems", lambda: proposals.review_batch(
            self.xpublisher, batch_id=batch, withdraw_change_ids=[change_id]))
        with patch:
            prepared, withdrawn = run_together([lambda: self.prepare(batch), withdraw])
        self.assertNotIsInstance(withdrawn, Exception, withdrawn)
        self.assertIsInstance(prepared, ContentError, prepared)
        self.assertFalse(ContentOperation.objects.filter(state="prepared").exists())

    # ------------------------------------------------------------ while the evidence is locked
    def test_supersession_while_preparation_holds_the_evidence_waits_then_invalidates(self):
        batch = self.batch()
        _change, ref = self.creation(batch)
        patch, supersede = self.hold("_lock_evidence", lambda: self.source(
            "tst-cat0", "zbrand0", status="conflicting", supersedes=ref))
        with patch:
            prepared, superseded = run_together([lambda: self.prepare(batch), supersede])
        # The supersession waited for the preparation's row lock; the confirmation was bound to
        # the evidence as checked, so the later supersession invalidates it.
        self.assertNotIsInstance(prepared, Exception, prepared)
        self.assertNotIsInstance(superseded, Exception, superseded)
        with self.assertRaises(ContentError):
            self.execute(prepared)
        self.assertFalse(cell().exists())

    def test_supersession_between_the_recheck_and_the_fingerprint(self):
        """The window the finding describes: eligibility re-checked, fingerprint not yet read.
        The preparation's row lock makes the supersession wait (the confirmation binds the
        evidence as checked, and the supersession then invalidates it); the execution's own
        re-validation is a second, independent guard. Removing both publishes on superseded
        evidence -- the mutation check shows this test catching that."""
        batch = self.batch()
        _change, ref = self.creation(batch)
        patch, supersede = self.hold("_evidence_recheck", lambda: self.source(
            "tst-cat0", "zbrand0", status="conflicting", supersedes=ref))
        with patch:
            prepared, superseded = run_together([lambda: self.prepare(batch), supersede])
        self.assertNotIsInstance(superseded, Exception, superseded)
        if not isinstance(prepared, Exception):
            with self.assertRaises(ContentError):
                self.execute(prepared)
        self.assertFalse(cell().exists())

    def test_link_while_preparation_holds_the_batch_waits_then_invalidates(self):
        batch = self.batch()
        change_id, _ref = self.update(batch)
        patch, link = self.hold("_lock_evidence", lambda: sources.record_source(
            self.xpublisher, resource_id="supply:tst-cat0/testbrand0", title="TEST",
            status="conflicting", change_ids=[change_id]))
        with patch:
            prepared, linked = run_together([lambda: self.prepare(batch), link])
        self.assertNotIsInstance(prepared, Exception, prepared)
        self.assertNotIsInstance(linked, Exception, linked)
        with self.assertRaises(ContentError):
            self.execute(prepared)
        self.assertNotIn("ZQ-UPD1", cell("tst-cat0", "testbrand0").get().models_text)

    def test_mixed_batch_evidence_change_after_preparation_publishes_nothing(self):
        batch = self.batch()
        _upd, _upd_ref = self.update(batch, models="ZQ-MIX9")
        _new, ref = self.creation(batch, "tst-cat1", "zbrand0")
        summary = self.prepare(batch)
        self.source("tst-cat1", "zbrand0", status="conflicting", supersedes=ref)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertFalse(cell("tst-cat1", "zbrand0").exists())
        self.assertNotIn("ZQ-MIX9", cell("tst-cat0", "testbrand0").get().models_text)

    # ------------------------------------------------------------ during execution
    def test_supersession_during_execution_waits_for_the_commit(self):
        batch = self.batch()
        _change, ref = self.creation(batch)
        summary = self.prepare(batch)
        patch, supersede = self.hold("_lock_evidence", lambda: self.source(
            "tst-cat0", "zbrand0", status="conflicting", supersedes=ref))
        with patch:
            executed, superseded = run_together([lambda: self.execute(summary), supersede])
        # The supersession waited for the execution's locks: the entry was published on the
        # evidence as confirmed.
        # Either the supersession then lands on the entry's evidence, or (the entry now exists)
        # it is refused cleanly and must be recorded against the entry. Both are safe; what
        # never happens is a publication resting on a source already superseded.
        self.assertNotIsInstance(executed, Exception, executed)
        supply = cell().get()
        src = TechnicalSource.objects.get(reference=ref)
        self.assertEqual(src.supply_id, supply.pk)
        if isinstance(superseded, Exception):
            self.assertIn("meanwhile", str(superseded))
            self.assertEqual(src.status, "verified")
        else:
            self.assertEqual(src.status, "superseded")

    # ------------------------------------------------------------ explicit association
    def test_two_batches_publishing_one_relationship_link_only_the_winners_evidence(self):
        batch_a, batch_b = self.batch(self.xpublisher), self.batch(self.xpublisher2)
        ref_a = self.source("tst-cat0", "zbrand0", user=self.xpublisher)
        ref_b = self.source("tst-cat0", "zbrand0", user=self.xpublisher2)
        self.add(batch_a, entry("tst-cat0", "zbrand0", "A", source_ids=[ref_a]))
        self.add(batch_b, entry("tst-cat0", "zbrand0", "B", source_ids=[ref_b]),
                 user=self.xpublisher2)
        sum_a = self.prepare(batch_a)
        sum_b = self.prepare(batch_b, user=self.xpublisher2)
        results = run_together([lambda: self.execute(sum_a),
                                lambda: self.execute(sum_b, user=self.xpublisher2)])
        winners = [r for r in results if not isinstance(r, Exception)]
        self.assertEqual(len(winners), 1, results)
        supply = cell().get()
        won, lost = (ref_a, ref_b) if results[0] is winners[0] else (ref_b, ref_a)
        self.assertEqual(list(supply.technical_sources.values_list("reference", flat=True)),
                         [won])
        loser = TechnicalSource.objects.get(reference=lost)
        self.assertEqual((loser.supply_id, loser.category_id is not None), (None, True))
