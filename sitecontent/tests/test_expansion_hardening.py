"""Pre-merge hardening of catalogue expansion (review round 2 on PR #67).

Finding 1: pending-source privacy and authorisation on every access path.
Finding 2: the evidence a preparation checks is the evidence its confirmation binds, and an
           execution re-validates eligibility itself (a matching fingerprint is not enough).
Finding 3: publication links only the sources explicitly linked to the published proposal.

FICTIONAL TEST DATA throughout (Zbrand*, ZQ-* models).
"""
from __future__ import annotations

from unittest import mock

from catalog.models import Supply
from sitecontent import operations, proposals, sources
from sitecontent.models import ContentChange, ContentOperationItem, TechnicalSource
from sitecontent.permissions import ContentError, ContentNotFound, ContentPermissionRefused
from sitecontent.tests.expansion_base import (EDITOR_PERMS, EXPAND, ExpansionTestCase, entry,
                                              make_user)


def live_supply(cat, brand):
    return Supply.objects.filter(category__slug=cat, brand__slug=brand).first()


class HardeningBase(ExpansionTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # Restoring permission without publishing: may read others' batches and operations
        # (established), but NOT unpublished research.
        cls.pure_restorer = make_user("purerestorer", ["sitecontent.view_content",
                                                       "sitecontent.restore_content"])

    def refs(self, user, **kwargs):
        return sorted(s["source_id"] for s in sources.list_sources(user, **kwargs)["sources"])

    def propose_with(self, batch, cat, brand, refs, user, tag="A"):
        row = self.add(batch, entry(cat, brand, tag, source_ids=refs), user=user)["results"][0]
        self.assertIn(row["status"], ("proposed", "replaced"), row)
        return row["change_id"]

    def publish_creation(self, cat, brand, user=None, tag="P"):
        """Create the entry through a publisher's own proposal with its own evidence."""
        user = user or self.xpublisher
        batch = self.batch(user)
        ref = self.source(cat, brand, user=user)
        self.propose_with(batch, cat, brand, [ref], user, tag)
        return self.execute(self.prepare(batch, user=user), user=user), ref


# ================================================================ Finding 1
class PendingSourcePrivacyTests(HardeningBase):
    RID = "supply:tst-cat0/zbrand0"

    def setUp(self):
        self.batch_a = self.batch(self.expander)
        self.a1 = self.source("tst-cat0", "zbrand0", user=self.expander)
        self.change_a = self.propose_with(self.batch_a, "tst-cat0", "zbrand0", [self.a1],
                                          self.expander)

    def test_author_reads_own_pending_source_both_ways(self):
        self.assertEqual(self.refs(self.expander, resource_id=self.RID), [self.a1])
        self.assertEqual(self.refs(self.expander, change_id=self.change_a), [self.a1])

    def test_other_editor_cannot_read_it_by_resource_id(self):
        self.assertEqual(self.refs(self.expander2, resource_id=self.RID), [])

    def test_other_editor_cannot_read_it_by_change_id(self):
        with self.assertRaises(ContentNotFound) as hidden:
            sources.list_sources(self.expander2, change_id=self.change_a)
        with self.assertRaises(ContentNotFound) as absent:
            sources.list_sources(self.expander2,
                                 change_id="00000000-0000-4000-8000-000000000000")
        # Indistinguishable from a change that does not exist.
        self.assertEqual(str(hidden.exception).split(" ")[:2], str(absent.exception).split(" ")[:2])
        self.assertEqual(type(hidden.exception), type(absent.exception))

    def test_viewer_cannot_read_it_either_way(self):
        self.assertEqual(self.refs(self.viewer, resource_id=self.RID), [])
        with self.assertRaises(ContentNotFound):
            sources.list_sources(self.viewer, change_id=self.change_a)

    def test_restoring_permission_alone_does_not_open_unpublished_research(self):
        self.assertEqual(self.refs(self.pure_restorer, resource_id=self.RID), [])
        # The batch itself is visible to restorers (established), its private evidence is not.
        self.assertEqual(self.refs(self.pure_restorer, change_id=self.change_a), [])
        batch = proposals.batch_summary(proposals.get_batch(self.pure_restorer, self.batch_a),
                                        viewer=self.pure_restorer)
        self.assertEqual(batch["changes"][0]["source_references"], [])

    def test_publisher_reviews_it(self):
        self.assertEqual(self.refs(self.xpublisher, resource_id=self.RID), [self.a1])
        self.assertEqual(self.refs(self.xpublisher, change_id=self.change_a), [self.a1])
        batch_p = self.batch()
        self.propose_with(batch_p, "tst-cat0", "zbrand0", [self.a1], self.xpublisher)

    def test_other_editor_cannot_link_it_and_learns_nothing(self):
        batch_b = self.batch(self.expander2)
        bogus = self.add(batch_b, entry("tst-cat0", "zbrand0", source_ids=["SRC-NOPE"]),
                         user=self.expander2)["results"][0]
        stolen = self.add(batch_b, entry("tst-cat0", "zbrand0", source_ids=[self.a1]),
                          user=self.expander2)["results"][0]
        self.assertEqual(stolen["status"], "rejected")
        self.assertEqual(stolen["error"].replace(self.a1, "X"),
                         bogus["error"].replace("SRC-NOPE", "X"))
        self.assertFalse(ContentChange.objects.filter(batch__uuid=batch_b).exists())

    def test_other_editor_cannot_link_it_through_review_batch(self):
        batch_b = self.batch(self.expander2)
        change_b = self.propose_with(batch_b, "tst-cat0", "zbrand0",
                                     [self.source("tst-cat0", "zbrand0", user=self.expander2)],
                                     self.expander2, tag="B")
        with self.assertRaises(ContentError) as refused:
            proposals.review_batch(self.expander2, batch_id=batch_b, link_source_ids=[self.a1],
                                   link_to_change_ids=[change_b])
        self.assertIn("Unknown source", str(refused.exception))
        self.assertNotIn(self.a1, self.refs(self.expander2, change_id=change_b))

    def test_other_editor_cannot_supersede_it(self):
        with self.assertRaises(ContentNotFound):
            self.source("tst-cat0", "zbrand0", user=self.expander2, supersedes=self.a1)
        self.assertEqual(TechnicalSource.objects.get(reference=self.a1).status, "verified")
        self.assertEqual(TechnicalSource.objects.filter(recorded_by=self.expander2).count(), 0)

    def test_author_and_publisher_may_supersede_it(self):
        newer = self.source("tst-cat0", "zbrand0", user=self.expander, supersedes=self.a1)
        self.assertEqual(TechnicalSource.objects.get(reference=self.a1).status, "superseded")
        self.source("tst-cat0", "zbrand0", user=self.xpublisher, supersedes=newer)

    def test_revoked_permissions_take_effect_immediately(self):
        demoted = make_user("demoted", EDITOR_PERMS + [EXPAND])
        demoted.user_permissions.add(*self.xpublisher.user_permissions.all())
        demoted = type(demoted).objects.get(pk=demoted.pk)
        self.assertEqual(self.refs(demoted, resource_id=self.RID), [self.a1])
        demoted.user_permissions.remove(*demoted.user_permissions.filter(
            codename="publish_content"))
        demoted = type(demoted).objects.get(pk=demoted.pk)  # fresh permission cache
        self.assertEqual(self.refs(demoted, resource_id=self.RID), [])
        # Editing implies reading; revoking the author's content roles closes it at once.
        self.expander.user_permissions.remove(*self.expander.user_permissions.filter(
            codename__in=["view_content", "propose_content"]))
        author = type(self.expander).objects.get(pk=self.expander.pk)
        with self.assertRaises(ContentPermissionRefused):
            sources.list_sources(author, resource_id=self.RID)

    def test_a_source_of_another_combination_is_rejected(self):
        other = self.source("tst-cat1", "zbrand0", user=self.expander)
        row = self.add(self.batch(self.expander), entry("tst-cat0", "zbrand0",
                                                        source_ids=[other]),
                       user=self.expander)["results"][0]
        self.assertEqual(row["status"], "rejected")

    def test_entry_evidence_keeps_its_established_behaviour(self):
        rid = "supply:tst-cat0/testbrand0"
        mine = self.source("tst-cat0", "testbrand0", user=self.expander)
        listed = sources.list_sources(self.expander2, resource_id=rid)["sources"]
        self.assertEqual([s["source_id"] for s in listed], [mine])
        self.assertIsNone(listed[0]["recorded_by"])  # people hidden, as before
        self.assertEqual(self.refs(self.viewer, resource_id=rid), [mine])
        self.source("tst-cat0", "testbrand0", user=self.expander2, supersedes=mine)

    def test_generic_proposal_tools_cannot_bypass_it(self):
        # Once the entry exists, A's unlinked research is still private: B cannot cite it in an
        # ordinary update of the entry.
        lonely = self.source("tst-cat1", "zbrand1", user=self.expander)
        self.publish_creation("tst-cat1", "zbrand1")
        batch_b = self.batch(self.expander2)
        result = proposals.propose(self.expander2, batch_id=batch_b, changes=[{
            "resource_id": "supply:tst-cat1/zbrand1", "values": {"models_text": "ZQ-STOLEN1"},
            "source_ids": [lonely]}])
        self.assertEqual(result["results"][0]["status"], "rejected", result)
        self.assertIn("Unknown source", result["results"][0]["error"])
        ok = proposals.propose(self.expander2, batch_id=batch_b, changes=[{
            "resource_id": "supply:tst-cat1/zbrand1", "values": {"models_text": "ZQ-OWN1"}}])
        change_b = ok["results"][0]["changes"][0]["change_id"]
        with self.assertRaises(ContentError) as refused:
            proposals.review_batch(self.expander2, batch_id=batch_b, link_source_ids=[lonely],
                                   link_to_change_ids=[change_b])
        self.assertIn("Unknown source", str(refused.exception))


# ================================================================ Finding 2
class PreparationEvidenceConsistencyTests(HardeningBase):
    def _interleave(self, action):
        """Run ``action`` after the preparation checked evidence, before it bound it."""
        real = operations._drop_problems

        def hooked(*args, **kwargs):
            action()
            return real(*args, **kwargs)
        return mock.patch.object(operations, "_drop_problems", hooked)

    def test_source_superseded_during_preparation_creation(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0")
        self.propose_with(batch, "tst-cat0", "zbrand0", [ref], self.xpublisher)
        with self._interleave(lambda: self.source("tst-cat0", "zbrand0", status="conflicting",
                                                  supersedes=ref)):
            with self.assertRaises(ContentError):
                self.prepare(batch)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_conflicting_source_linked_during_preparation_update(self):
        batch = self.batch()
        rid = "supply:tst-cat0/testbrand0"
        ref = sources.record_source(self.xpublisher, resource_id=rid, title="TEST",
                                    status="verified")["source"]["source_id"]
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": rid, "values": {"models_text": "ZQ-UPD1"}, "source_ids": [ref]}])
        change_id = result["results"][0]["changes"][0]["change_id"]
        with self._interleave(lambda: sources.record_source(
                self.xpublisher, resource_id=rid, title="TEST", status="conflicting",
                change_ids=[change_id])):
            with self.assertRaises(ContentError):
                self.prepare(batch)

    def test_mixed_batch_with_evidence_change_during_preparation(self):
        batch = self.batch()
        rid = "supply:tst-cat0/testbrand0"
        upd = sources.record_source(self.xpublisher, resource_id=rid, title="TEST",
                                    status="verified")["source"]["source_id"]
        proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": rid, "values": {"models_text": "ZQ-MIX1"}, "source_ids": [upd]}])
        ref = self.source("tst-cat1", "zbrand0")
        self.propose_with(batch, "tst-cat1", "zbrand0", [ref], self.xpublisher)
        with self._interleave(lambda: self.source("tst-cat1", "zbrand0", status="conflicting",
                                                  supersedes=ref)):
            with self.assertRaises(ContentError):
                self.prepare(batch)
        self.assertIsNone(live_supply("tst-cat1", "zbrand0"))
        self.assertNotIn("ZQ-MIX1", live_supply("tst-cat0", "testbrand0").models_text)

    def test_execution_revalidates_eligibility_even_when_the_fingerprint_matches(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0")
        self.propose_with(batch, "tst-cat0", "zbrand0", [ref], self.xpublisher)
        with mock.patch.object(operations, "_evidence_facts", lambda *a, **k: {}):
            summary = self.prepare(batch)
            self.source("tst-cat0", "zbrand0", status="conflicting", supersedes=ref)
            with self.assertRaises(ContentError) as refused:
                self.execute(summary)
        self.assertIn("evidence", str(refused.exception).lower())
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_a_failed_preparation_leaves_no_actionable_confirmation(self):
        batch = self.batch()
        ref = self.source("tst-cat0", "zbrand0")
        self.propose_with(batch, "tst-cat0", "zbrand0", [ref], self.xpublisher)
        first = self.prepare(batch)
        with self._interleave(lambda: self.source("tst-cat0", "zbrand0", status="conflicting",
                                                  supersedes=ref)):
            with self.assertRaises(ContentError):
                self.prepare(batch)
        with self.assertRaises(ContentError):
            self.execute(first)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_unchanged_evidence_still_prepares_and_replays_idempotently(self):
        batch = self.batch()
        self.propose_with(batch, "tst-cat0", "zbrand0", [self.source("tst-cat0", "zbrand0")],
                          self.xpublisher)
        summary = self.prepare(batch)
        first = self.execute(summary)
        again = self.execute(summary)
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(first["created"], again["created"])


# ================================================================ Finding 3
class ExplicitEvidenceAssociationTests(HardeningBase):
    def setUp(self):
        self.batch_a = self.batch(self.expander)
        self.a1 = self.source("tst-cat0", "zbrand0", user=self.expander, field="models_text")
        self.a2 = self.source("tst-cat0", "zbrand0", user=self.expander)
        self.change_a = self.propose_with(self.batch_a, "tst-cat0", "zbrand0",
                                          [self.a1, self.a2], self.expander)
        self.batch_b = self.batch(self.expander2)
        self.b1 = self.source("tst-cat0", "zbrand0", user=self.expander2)
        self.b2 = self.source("tst-cat0", "zbrand0", user=self.expander2, status="conflicting")
        self.change_b = self.propose_with(self.batch_b, "tst-cat0", "zbrand0", [self.b1],
                                          self.expander2, tag="B")
        self.mine_unlinked = self.source("tst-cat0", "zbrand0", user=self.expander)

    def publish_a(self):
        return self.execute(self.prepare(self.batch_a, include_change_ids=[self.change_a]))

    def test_only_the_approved_sources_are_published(self):
        result = self.publish_a()
        supply = live_supply("tst-cat0", "zbrand0")
        self.assertEqual(sorted(supply.technical_sources.values_list("reference", flat=True)),
                         sorted([self.a1, self.a2]))
        self.assertEqual(result["created"][0]["supply_id"], supply.pk)

    def test_unlinked_research_stays_private_pending_and_retrievable(self):
        self.publish_a()
        rid = "supply:tst-cat0/zbrand0"
        for ref in (self.b1, self.b2, self.mine_unlinked):
            src = TechnicalSource.objects.get(reference=ref)
            self.assertIsNone(src.supply_id)
            self.assertIsNotNone(src.category_id)
        b_view = sources.list_sources(self.expander2, resource_id=rid)["sources"]
        self.assertEqual(sorted(s["source_id"] for s in b_view if s["for_proposed_relationship"]),
                         sorted([self.b1, self.b2]))
        a_view = self.refs(self.expander, resource_id=rid)
        self.assertNotIn(self.b1, a_view)
        self.assertIn(self.mine_unlinked, a_view)
        self.assertEqual(self.refs(self.viewer, resource_id=rid), sorted([self.a1, self.a2]))

    def test_unrelated_research_does_not_invalidate_a_valid_confirmation(self):
        summary = self.prepare(self.batch_a, include_change_ids=[self.change_a])
        self.source("tst-cat0", "zbrand0", user=self.expander2, status="conflicting")
        self.execute(summary)
        self.assertIsNotNone(live_supply("tst-cat0", "zbrand0"))

    def test_a_change_to_the_approved_evidence_still_invalidates_it(self):
        summary = self.prepare(self.batch_a, include_change_ids=[self.change_a])
        self.source("tst-cat0", "zbrand0", user=self.expander, status="conflicting",
                    supersedes=self.a2)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertIsNone(live_supply("tst-cat0", "zbrand0"))

    def test_the_losing_proposal_cannot_create_a_duplicate(self):
        self.publish_a()
        with self.assertRaises(ContentError) as nothing:
            self.prepare(self.batch_b)
        self.assertIn("already", str(nothing.exception).lower())
        again = self.add(self.batch_b, entry("tst-cat0", "zbrand0", "B2"),
                         user=self.expander2)["results"][0]
        self.assertEqual(again["status"], "already_exists")
        self.assertEqual(Supply.objects.filter(category__slug="tst-cat0",
                                               brand__slug="zbrand0").count(), 1)

    def test_owner_deliberately_reuses_research_for_an_ordinary_update(self):
        self.publish_a()
        batch = self.batch(self.expander2)
        result = proposals.propose(self.expander2, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat0/zbrand0",
            "model_groups": [{"heading": "Inverter", "items": ["ZQ-REUSE1"]}],
            "source_ids": [self.b1]}])
        self.assertEqual(result["results"][0]["status"], "proposed", result)
        summary = self.prepare(batch)
        self.assertEqual(summary["excluded"], [])
        self.execute(summary)
        supply = live_supply("tst-cat0", "zbrand0")
        self.assertIn("ZQ-REUSE1", supply.models_text)
        b1 = TechnicalSource.objects.get(reference=self.b1)
        self.assertEqual((b1.supply_id, b1.category_id), (supply.pk, None))
        b2 = TechnicalSource.objects.get(reference=self.b2)  # never linked: still private
        self.assertEqual((b2.supply_id, b2.category_id), (None, b2.category_id))
        self.assertIsNotNone(b2.category_id)

    def test_publication_history_attributes_only_the_approved_sources(self):
        result = self.publish_a()
        item = ContentOperationItem.objects.get(operation__uuid=result["operation_id"],
                                                kind="create")
        self.assertEqual(sorted(item.source_references), sorted([self.a1, self.a2]))

    def test_a_failed_publication_preserves_every_pending_source(self):
        summary = self.prepare(self.batch_a, include_change_ids=[self.change_a])
        with mock.patch.object(operations, "_record", side_effect=RuntimeError("TEST crash")):
            with self.assertRaises(ContentError):
                self.execute(summary)
        for ref in (self.a1, self.a2, self.b1, self.b2, self.mine_unlinked):
            src = TechnicalSource.objects.get(reference=ref)
            self.assertIsNone(src.supply_id)
            self.assertIsNotNone(src.category_id)

    def test_deleting_the_entry_never_reactivates_its_evidence_for_a_new_proposal(self):
        self.publish_a()
        Supply.objects.filter(category__slug="tst-cat0", brand__slug="zbrand0").delete()
        row = self.add(self.batch(self.expander), entry("tst-cat0", "zbrand0", "C",
                                                        source_ids=[self.a2]),
                       user=self.expander)["results"][0]
        self.assertEqual(row["status"], "rejected")
        # The unlinked research is still the author's own, for the cell, and may be cited again.
        row = self.add(self.batch(self.expander), entry("tst-cat0", "zbrand0", "C",
                                                        source_ids=[self.mine_unlinked]),
                       user=self.expander)["results"][0]
        self.assertEqual(row["status"], "proposed")


# ================================================================ performance of the policy
class EvidenceAccessQueryCountTests(HardeningBase):
    """The access policy is a query filter, not a per-row check: listing, authorising and
    reviewing cost the same number of queries for 3 or 30 sources from several people."""

    def counts(self, n):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        cat = f"tst-cat{n % 2}"
        brand = f"zbrand{2 + n % 3}"
        batch = self.batch(self.expander)
        refs = [self.source(cat, brand, user=(self.expander, self.expander2)[i % 2])
                for i in range(n)]
        mine = [r for i, r in enumerate(refs) if i % 2 == 0]
        change = self.propose_with(batch, cat, brand, mine, self.expander)
        out = {}
        for name, call in (
                ("list_resource", lambda: sources.list_sources(
                    self.expander, resource_id=f"supply:{cat}/{brand}")),
                ("list_change", lambda: sources.list_sources(self.expander, change_id=change)),
                ("list_publisher", lambda: sources.list_sources(
                    self.xpublisher, resource_id=f"supply:{cat}/{brand}")),
                ("authorise", lambda: __import__(
                    "sitecontent.evidence_access", fromlist=["x"]).usable_sources(
                    self.expander2, refs)),
                ("review", lambda: proposals.review_batch(self.xpublisher, batch_id=batch))):
            call()  # warm Django's per-user permission cache (2 queries, once per user)
            with CaptureQueriesContext(connection) as ctx:
                call()
            out[name] = len(ctx.captured_queries)
        return out

    def test_constant_in_the_number_of_sources(self):
        small, large = self.counts(3), self.counts(30)
        self.assertEqual(small, large)
        import os
        if os.environ.get("OPAL_PRINT_QUERY_COUNTS"):
            print("\nevidence access:", small)


# ================================================================ final independent review
class FinalReviewTests(HardeningBase):
    def test_add_supply_never_echoes_research_a_publisher_linked_for_someone_else(self):
        batch_a = self.batch(self.expander)
        mine = self.source("tst-cat0", "zbrand0", user=self.expander)
        change = self.propose_with(batch_a, "tst-cat0", "zbrand0", [mine], self.expander)
        theirs = self.source("tst-cat0", "zbrand0", user=self.expander2)
        proposals.review_batch(self.xpublisher, batch_id=batch_a, link_source_ids=[theirs],
                               link_to_change_ids=[change])
        same = self.add(batch_a, entry("tst-cat0", "zbrand0", "A"),
                        user=self.expander)["results"][0]
        self.assertEqual(same["status"], "unchanged")
        self.assertEqual(same["source_references"], [mine])
        replaced = self.add(batch_a, entry("tst-cat0", "zbrand0", "A2"),
                            user=self.expander)["results"][0]
        self.assertEqual(replaced["replaced"][0]["source_references"], [mine])
        self.assertNotIn(theirs, " ".join(replaced["warnings"]))

    def test_superseded_private_reference_is_not_shown_through_entry_evidence(self):
        self.publish_creation("tst-cat1", "zbrand1")
        private = sources.record_source(self.expander2, resource_id="supply:tst-cat0/zbrand1",
                                        title="TEST", status="verified")["source"]["source_id"]
        self.publish_creation("tst-cat0", "zbrand1")
        newer = sources.record_source(self.xpublisher, resource_id="supply:tst-cat0/zbrand1",
                                      title="TEST", status="verified", supersedes=private)
        listed = {s["source_id"]: s for s in sources.list_sources(
            self.viewer, resource_id="supply:tst-cat0/zbrand1")["sources"]}
        self.assertIsNone(listed[newer["source"]["source_id"]]["supersedes"])
        mine = {s["source_id"]: s for s in sources.list_sources(
            self.expander2, resource_id="supply:tst-cat0/zbrand1")["sources"]}
        self.assertEqual(mine[newer["source"]["source_id"]]["supersedes"], private)

    def test_pending_research_is_never_evidence_for_other_resource_types(self):
        mine = self.source("tst-cat0", "zbrand0", user=self.xpublisher)
        with self.assertRaises(ContentError) as refused:
            proposals._sources([mine], None, user=self.xpublisher)
        self.assertIn("not evidence", str(refused.exception))

    def test_sources_are_listed_newest_first_as_before(self):
        rid = "supply:tst-cat0/testbrand0"
        first = self.source("tst-cat0", "testbrand0")
        second = self.source("tst-cat0", "testbrand0")
        listed = [s["source_id"] for s in sources.list_sources(self.viewer,
                                                               resource_id=rid)["sources"]]
        self.assertEqual(listed, [second, first])

    def test_a_source_orphaned_after_preparation_invalidates_the_confirmation(self):
        rid = "supply:tst-cat0/testbrand0"
        batch = self.batch()
        ref = self.source("tst-cat0", "testbrand0")
        proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": "supply:tst-cat0/testbrand1", "values": {"models_text": "ZQ-ORPH1"}}])
        result = proposals.propose(self.xpublisher, batch_id=batch, changes=[{
            "resource_id": rid, "values": {"models_text": "ZQ-ORPH2"}, "source_ids": [ref]}])
        self.assertEqual(result["results"][0]["status"], "proposed")
        summary = self.prepare(batch)
        # Re-pointed behind the workflow's back (as a deletion's SET NULL would): refused.
        TechnicalSource.objects.filter(reference=ref).update(supply=None)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertNotIn("ZQ-ORPH2", live_supply("tst-cat0", "testbrand0").models_text)
