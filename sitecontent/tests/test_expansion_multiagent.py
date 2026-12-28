"""Multi-agent acceptance: two editors' AI agents and a manager, through the real /mcp endpoint.

LOCAL JSON-RPC INTEGRATION with real local OAuth consent and token exchange, ordinary
non-superuser accounts and FICTIONAL catalogue data (Zbrand0, ZQ-* models). Not acceptance
through the real Claude / ChatGPT connectors (NOT VERIFIED; see the acceptance checklist).

Identities: editorial ownership is the DJANGO USER. Agent A and Agent B are separate accounts,
each with its own OAuth client; the test also connects Agent A's account through a second client
to show that two connections of one account are one editorial identity (they share that
account's private research), while two accounts are isolated from each other.

The numbered steps match the assignment's twenty-step scenario.
"""
from __future__ import annotations

from catalog.models import Supply
from sitecontent.models import ContentChange, ContentOperationItem, TechnicalSource
from sitecontent.tests.expansion_base import EXPAND, EDITOR_PERMS, ExpansionTestCase, entry, \
    make_user

EDITOR_BOXES = {"grant_content": "yes", "grant_content_expand": "yes"}
MANAGER_BOXES = {"grant_content": "yes", "grant_content_publish": "yes",
                 "grant_content_expand": "yes"}
RID = "supply:tst-cat0/zbrand0"


class MultiAgentAcceptance(ExpansionTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.agent_a = make_user("agent-a", EDITOR_PERMS + [EXPAND])
        cls.agent_b = make_user("agent-b", EDITOR_PERMS + [EXPAND])

    def setUp(self):
        self.a, a_scopes = self.connect(self.agent_a, EDITOR_BOXES, client_name="Claude")
        self.b, b_scopes = self.connect(self.agent_b, EDITOR_BOXES, client_name="ChatGPT")
        self.m, m_scopes = self.connect(self.xpublisher, MANAGER_BOXES, client_name="Claude")
        for scopes in (a_scopes, b_scopes, m_scopes):
            self.assertIn("content:expand", scopes)
        self.assertNotIn("content:publish", a_scopes + b_scopes)

    def record(self, access, notes, status="verified", field=""):
        return self.ok(access, "opal_content_record_source", resource_id=RID,
                       title="TEST catalogue (fictional)", status=status,
                       applies_to_field=field, notes=notes)["source"]["source_id"]

    def source_ids(self, access, **where):
        return sorted(s["source_id"] for s in
                      self.ok(access, "opal_content_get_sources", **where)["sources"])

    def test_twenty_step_multi_agent_workflow(self):
        # 1-2. Both agents discover the same missing relationship.
        for access in (self.a, self.b):
            missing = self.ok(access, "opal_content_catalogue_matrix", brand="zbrand0",
                              relationship="missing")
            self.assertIn("tst-cat0", [c["category"] for c in missing["cells"]])

        # 3. Independent private batches.
        batch_a = self.ok(self.a, "opal_content_create_batch", title="TEST A")["batch_id"]
        batch_b = self.ok(self.b, "opal_content_create_batch", title="TEST B")["batch_id"]

        # 5. Separate evidence with private notes (recorded first: evidence before creation).
        a1 = self.record(self.a, "A private note 1 (TEST)", field="models_text")
        a2 = self.record(self.a, "A private note 2 (TEST)")
        b1 = self.record(self.b, "B private note 1 (TEST)")

        # 4. Both propose the same combination, each citing only their own evidence.
        change_a = self.ok(self.a, "opal_content_add_supply", batch_id=batch_a, entries=[
            entry("tst-cat0", "zbrand0", "MA", source_ids=[a1, a2])])["results"][0]
        change_b = self.ok(self.b, "opal_content_add_supply", batch_id=batch_b, entries=[
            entry("tst-cat0", "zbrand0", "MB", source_ids=[b1])])["results"][0]
        self.assertEqual((change_a["status"], change_b["status"]), ("proposed", "proposed"))

        # 6. Neither editor can see, cite or supersede the other's private evidence.
        self.assertEqual(self.source_ids(self.a, resource_id=RID), sorted([a1, a2]))
        self.assertEqual(self.source_ids(self.b, resource_id=RID), [b1])
        self.fails(self.b, "opal_content_get_sources", change_id=change_a["change_id"])
        self.fails(self.a, "opal_content_get_sources", change_id=change_b["change_id"])
        self.fails(self.b, "opal_content_review_batch", batch_id=batch_a)
        stolen = self.ok(self.b, "opal_content_add_supply", batch_id=batch_b, entries=[
            entry("tst-cat0", "zbrand0", "MB", source_ids=[a1])])["results"][0]
        self.assertEqual(stolen["status"], "rejected")
        self.fails(self.b, "opal_content_record_source", resource_id=RID, title="TEST",
                   status="conflicting", supersedes=a1)
        self.assertEqual(TechnicalSource.objects.get(reference=a1).status, "verified")
        # Same account, second connection: one editorial identity (ownership is the account).
        a_other, _ = self.connect(self.agent_a, EDITOR_BOXES, client_name="ChatGPT")
        self.assertEqual(self.source_ids(a_other, resource_id=RID), sorted([a1, a2]))

        # 7. The manager reviews Agent A's proposal and its evidence.
        review = self.ok(self.m, "opal_content_review_batch", batch_id=batch_a)
        self.assertEqual(sorted(review["changes"][0]["source_references"]), sorted([a1, a2]))
        self.assertEqual(self.source_ids(self.m, change_id=change_a["change_id"]),
                         sorted([a1, a2]))

        # 8. The manager prepares the publication.
        summary = self.ok(self.m, "opal_content_prepare_publication", batch_id=batch_a)
        self.assertEqual(summary["catalogue"]["B_new_commercial_relationships"]["count"], 1)

        # 9. Agent B keeps researching privately (an unrelated conflicting note).
        b2 = self.record(self.b, "B private note 2 (TEST)", status="conflicting")

        # 10-11. A's confirmation is bound only to A's approved evidence, so it stays valid.
        result = self.ok(self.m, "opal_content_publish", operation_id=summary["operation_id"],
                         confirmation_reference=summary["confirmation_reference"])

        # 12. Exactly one entry.
        supply = Supply.objects.get(category__slug="tst-cat0", brand__slug="zbrand0")
        self.assertEqual(result["created"][0]["supply_id"], supply.pk)

        # 13. Only Agent A's approved evidence is associated.
        self.assertEqual(sorted(supply.technical_sources.values_list("reference", flat=True)),
                         sorted([a1, a2]))

        # 14. Agent B's research is preserved, private and still B's to find.
        b_view = self.ok(self.b, "opal_content_get_sources", resource_id=RID)["sources"]
        mine = {s["source_id"]: s for s in b_view}
        self.assertEqual({b1, b2} & set(mine), {b1, b2})
        self.assertEqual({mine[b1]["evidence_kind"], mine[b2]["evidence_kind"]}, {"pending"})
        self.assertNotIn(b1, self.source_ids(self.a, resource_id=RID))
        self.assertEqual(self.source_ids(self.m, resource_id=RID), sorted([a1, a2, b1, b2]))

        # 15-16. B's original creation: accurate already-exists answers, never a duplicate.
        again = self.ok(self.b, "opal_content_add_supply", batch_id=batch_b, entries=[
            entry("tst-cat0", "zbrand0", "MB")])["results"][0]
        self.assertEqual(again["status"], "already_exists")
        refused = self.fails(self.m, "opal_content_prepare_publication", batch_id=batch_b)
        self.assertIn("already listed", refused)
        self.assertEqual(Supply.objects.filter(category__slug="tst-cat0",
                                               brand__slug="zbrand0").count(), 1)

        # 17. B prepares an ordinary update of the entry, deliberately reusing own research.
        batch_b2 = self.ok(self.b, "opal_content_create_batch", title="TEST B2")["batch_id"]
        proposed = self.ok(self.b, "opal_content_propose_changes", batch_id=batch_b2, changes=[{
            "resource_id": RID, "source_ids": [b1],
            "model_groups": [{"heading": "Inverter", "items": ["ZQ-MB900", "ZQ-MB901"]}]}])
        self.assertEqual(proposed["results"][0]["status"], "proposed", proposed)

        # 18. The manager reviews and publishes it.
        self.assertEqual(self.ok(self.m, "opal_content_review_batch", batch_id=batch_b2)
                         ["changes"][0]["source_references"], [b1])
        upd = self.ok(self.m, "opal_content_prepare_publication", batch_id=batch_b2)
        self.assertEqual(upd["excluded"], [])
        upd_result = self.ok(self.m, "opal_content_publish", operation_id=upd["operation_id"],
                             confirmation_reference=upd["confirmation_reference"])

        # 19. History and source attribution.
        created = ContentOperationItem.objects.get(operation__uuid=result["operation_id"],
                                                   kind="create")
        self.assertEqual(sorted(created.source_references), sorted([a1, a2]))
        updated = ContentOperationItem.objects.get(operation__uuid=upd_result["operation_id"])
        self.assertEqual(updated.source_references, [b1])
        history = self.ok(self.m, "opal_content_get_history",
                          operation_id=upd_result["operation_id"])
        self.assertEqual(history["operation"]["items"][0]["source_references"], [b1])
        self.assertEqual(TechnicalSource.objects.get(reference=b1).supply_id, supply.pk)
        self.assertIsNone(TechnicalSource.objects.get(reference=b2).supply_id)  # still private
        self.assertEqual(ContentChange.objects.get(uuid=change_b["change_id"]).status,
                         "proposed")

        # 20. Arabic and English public rendering.
        for url in ("/products/tst-cat0/", "/ar/products/tst-cat0/", "/ar/brands/zbrand0/"):
            html = self.client.get(url).content.decode()
            self.assertIn("ZQ-MB900", html, url)
            self.assertIn('class="tech__data" dir="ltr" lang="en"', html, url)
            self.assertNotIn("private note", html, url)
            self.assertNotIn("ZQ-MA100", html, url)  # replaced by the update
