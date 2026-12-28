"""Catalogue expansion: end-to-end acceptance through the real MCP JSON-RPC endpoint.

LOCAL JSON-RPC INTEGRATION: real local OAuth consent and token exchange, ordinary non-superuser
accounts, an isolated PostgreSQL 17 test database and FICTIONAL catalogue data ("Zbrand0" is a
made-up manufacturer; every model and capacity is TEST DATA). This is not acceptance through the
real ChatGPT or Claude connectors: that is listed as NOT VERIFIED in
docs/content-mcp-catalogue-expansion-acceptance.md.

Scenarios 1-19 are one continuous workflow (each step builds on the previous); 20-25 are
separate tests. The scenario numbers match the assignment's acceptance list.
"""
from __future__ import annotations

from django.urls import reverse

from catalog.models import KnowItem, ProductCategory, Supply
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.tests.base import perm
from sitecontent.tests.expansion_base import ExpansionTestCase, entry

PUBLISH_BOXES = {"grant_content": "yes", "grant_content_publish": "yes",
                 "grant_content_expand": "yes"}
RESTORE_BOXES = {**PUBLISH_BOXES, "grant_content_restore": "yes"}
MISSING = [f"tst-cat{c}" for c in range(2, 7)]  # five categories without Zbrand0


class ExpansionAcceptance(ExpansionTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # Zbrand0 (fictional) already sits in two categories; five more categories exist
        # without it.
        for c in range(2):
            cat = ProductCategory.objects.get(slug=f"tst-cat{c}")
            Supply.objects.create(category=cat, brand=cls.zbrands[0], sort_order=50,
                                  models_text=f"Inverter: ZQ-OLD{c}00 · ZQ-OLD{c}01",
                                  specs="9,000 BTU/h (TEST)\nR32 (TEST)", pending=False,
                                  source="TEST old catalogue", source_type="manufacturer_catalogue")
            ProductCategory.objects.get(pk=cat.pk).save_revision().publish()
        for c in range(2, 7):
            cat = ProductCategory.objects.create(slug=f"tst-cat{c}", name_en=f"TST Category {c}",
                                                 name_ar=f"فئة اختبار {c}", sort_order=c,
                                                 capacity_range="18,000 – 48,000 BTU")
            KnowItem.objects.create(category=cat, title_en="Know", title_ar="معلومة",
                                    text_en="Text", text_ar="نص")
            Supply.objects.create(category=cat, brand=cls.brands[0], sort_order=0,
                                  models_text=f"ZX-{c}00", specs="R32", source="TEST")
            ProductCategory.objects.get(pk=cat.pk).save_revision().publish()

    def setUp(self):
        self.pub, self.pub_scopes = self.connect(self.xpublisher, PUBLISH_BOXES)

    # ------------------------------------------------------------ 1-19: one workflow
    def test_scenarios_01_to_19_full_workflow(self):
        self.assertIn("content:expand", self.pub_scopes)
        before = {s.pk: (s.category_id, s.brand_id, s.models_text) for s in Supply.objects.all()}

        # 1. Inspect a fictional manufacturer's current portfolio.
        portfolio = self.ok(self.pub, "opal_content_catalogue_matrix", brand="zbrand0",
                            relationship="existing")
        self.assertEqual([c["category"] for c in portfolio["cells"]], ["tst-cat0", "tst-cat1"])
        current = self.ok(self.pub, "opal_content_get", resource_id="supply:tst-cat0/zbrand0")
        self.assertIn("ZQ-OLD000", current["live_values"]["models_text"])

        # 2. Discover five missing relationships.
        missing = self.ok(self.pub, "opal_content_catalogue_matrix", brand="zbrand0",
                          relationship="missing")
        self.assertEqual(missing["missing_count"], 5)
        self.assertEqual([c["category"] for c in missing["cells"]], MISSING)
        self.assertTrue(all(c["requires_commercial_confirmation"] for c in missing["cells"]))

        # 6. Validate structured model groups and specifications (before anything is stored).
        entries = [entry(cat, "zbrand0", tag=f"N{i}") for i, cat in enumerate(MISSING)]
        checked = self.ok(self.pub, "opal_content_add_supply", batch_id="", validate_only=True,
                          entries=entries)
        self.assertEqual([r["status"] for r in checked["results"]], ["valid"] * 5)
        self.assertEqual(checked["results"][0]["values"]["models_text"],
                         "Inverter: ZQ-N0100 · ZQ-N0101 · Indoor: ZQI-N01")
        self.assertFalse(ContentChange.objects.exists())

        # 5. Record technical evidence for the new relationships (before they exist).
        refs = {}
        for cat in MISSING:
            refs[cat] = self.ok(self.pub, "opal_content_record_source",
                                resource_id=f"supply:{cat}/zbrand0",
                                title=f"TEST Zbrand0 UAE catalogue 2026 ({cat})", status="verified",
                                document_type="manufacturer_catalogue", pages="4-5",
                                market="UAE")["source"]["source_id"]
        self.assertEqual(TechnicalSource.objects.filter(supply__isnull=True).count(), 5)

        # 3. Prepare five new relationships (proposals in a batch; nothing public).
        batch = self.ok(self.pub, "opal_content_create_batch",
                        title="TEST Zbrand0 expansion")["batch_id"]
        for e in entries:
            e["source_ids"] = [refs[e["category"]]]
        added = self.ok(self.pub, "opal_content_add_supply", batch_id=batch, entries=entries)
        self.assertEqual(added["counts"], {"proposed": 5})
        creation_ids = {r["category"]: r["change_id"] for r in added["results"]}
        self.assertEqual(Supply.objects.filter(brand=self.zbrands[0]).count(), 2)

        # 4. Update two existing relationships in the same batch.
        proposed = self.ok(self.pub, "opal_content_propose_changes", batch_id=batch, changes=[
            {"resource_id": "supply:tst-cat0/zbrand0",
             "model_groups": [{"heading": "Inverter", "items": ["ZQ-OLD000", "ZQ-NEW002"]}]},
            {"resource_id": "supply:tst-cat1/zbrand0", "values": {"source": "TEST 2026 p.8"}}])
        update_ids = [c["change_id"] for r in proposed["results"] for c in r["changes"]]
        self.assertEqual(len(update_ids), 2)
        self.ok(self.pub, "opal_content_record_source", resource_id="supply:tst-cat0/zbrand0",
                title="TEST Zbrand0 UAE catalogue 2026", status="verified",
                change_ids=[update_ids[0]])

        # 7. Review the combined seven-entry batch.
        review = self.ok(self.pub, "opal_content_review_batch", batch_id=batch)
        self.assertEqual(len(review["changes"]), 7)
        new = [c for c in review["changes"] if c.get("new_commercial_relationship")]
        self.assertEqual(len(new), 5)
        self.assertTrue(all(c["relationship_now"] == "not_associated" for c in new))

        # 8 + 9. Exclude one proposed relationship; prepare the six selected entries.
        excluded_id = creation_ids["tst-cat6"]
        summary = self.ok(self.pub, "opal_content_prepare_publication", batch_id=batch,
                          exclude_change_ids=[excluded_id])
        self.assertEqual(summary["included_count"], 6)
        catalogue = summary["catalogue"]
        self.assertEqual(catalogue["human_readable"],
                         "2 existing catalogue entries will be updated. 4 new brand-category "
                         "relationships will be created. 4 catalogue categories will contain new "
                         "brands. No existing catalogue entry will be deleted.")
        self.assertEqual(catalogue["A_existing_catalogue_updates"]["entries"],
                         ["supply:tst-cat0/zbrand0", "supply:tst-cat1/zbrand0"])
        self.assertEqual(catalogue["B_new_commercial_relationships"]["count"], 4)
        self.assertEqual([e["change_id"] for e in catalogue["C_excluded"]], [excluded_id])
        self.assertEqual(catalogue["deletions"], 0)

        # 10. Confirm and publish the six selected entries (one explicit confirmation).
        result = self.ok(self.pub, "opal_content_publish", operation_id=summary["operation_id"],
                         confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(len(result["created"]), 4)
        published_cats = MISSING[:4]

        # 11. Verify all affected category pages.
        for cat in published_cats + ["tst-cat0"]:
            page = self.client.get(f"/products/{cat}/")
            self.assertEqual(page.status_code, 200, cat)
            self.assertContains(page, "Zbrand0")
        self.assertContains(self.client.get("/products/tst-cat0/"), "ZQ-NEW002")
        for i, cat in enumerate(published_cats):
            self.assertContains(self.client.get(f"/products/{cat}/"), f"ZQ-N{i}100")

        # 12. Verify all affected brand pages.
        brand_page = self.client.get("/brands/zbrand0/").content.decode()
        for i in range(4):
            self.assertIn(f"ZQ-N{i}100", brand_page)
        self.assertIn("ZQ-NEW002", brand_page)
        self.assertNotIn("ZQ-N4100", brand_page)

        # 13. Verify Arabic and English technical rendering.
        for url in ("/ar/products/tst-cat2/", "/ar/brands/zbrand0/", "/products/tst-cat2/"):
            html = self.client.get(url).content.decode()
            self.assertIn('class="tech__data" dir="ltr" lang="en"', html, url)
            self.assertIn('<ul class="tech__specs" dir="ltr" lang="en">', html, url)
            self.assertIn("ZQ-N0100", html, url)

        # 14. Confirm the excluded proposal remains unpublished.
        self.assertEqual(ContentChange.objects.get(uuid=excluded_id).status, "proposed")
        self.assertFalse(Supply.objects.filter(category__slug="tst-cat6",
                                               brand=self.zbrands[0]).exists())
        self.assertNotContains(self.client.get("/products/tst-cat6/"), "ZQ-N4100")

        # 15. Confirm no duplicate Supply rows exist; existing rows kept their ids and brands.
        pairs = list(Supply.objects.values_list("category_id", "brand_id"))
        self.assertEqual(len(pairs), len(set(pairs)))
        for pk, (cat_id, brand_id, _) in before.items():
            row = Supply.objects.get(pk=pk)
            self.assertEqual((row.category_id, row.brand_id), (cat_id, brand_id))
        self.assertEqual(Supply.objects.count(), len(before) + 4)

        # 16. Replay the successful execution.
        replay = self.ok(self.pub, "opal_content_publish", operation_id=summary["operation_id"],
                         confirmation_reference=summary["confirmation_reference"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["created"], result["created"])
        self.assertEqual(Supply.objects.count(), len(before) + 4)

        # 17. Verify correct source mapping (by category and brand, never by order).
        for created in result["created"]:
            supply = Supply.objects.get(pk=created["supply_id"])
            cat = supply.category.slug
            self.assertEqual(created["resource_id"], f"supply:{cat}/zbrand0")
            self.assertEqual(list(supply.technical_sources.values_list("reference", flat=True)),
                             [refs[cat]])
            listed = self.ok(self.pub, "opal_content_get_sources",
                             resource_id=f"supply:{cat}/zbrand0")
            self.assertEqual([s["source_id"] for s in listed["sources"]], [refs[cat]])
        self.assertIsNone(TechnicalSource.objects.get(reference=refs["tst-cat6"]).supply_id)

        # 18. Audit the publication operation.
        audit = self.ok(self.pub, "opal_content_audit", operation_id=summary["operation_id"])
        self.assertTrue(audit["all_application_checks_passed"], audit)
        created_items = [i for i in audit["items"] if i.get("identity_verified") is not None]
        self.assertEqual(len(created_items), 4)
        self.assertTrue(all(i["identity_verified"] and i["sources_verified"]
                            for i in created_items))

        # 19. Restore an ordinary update without deleting a creation.
        self.xpublisher.user_permissions.add(perm("sitecontent.restore_content"))
        restorer, _ = self.connect(self.xpublisher, RESTORE_BOXES)
        restoration = self.ok(restorer, "opal_content_prepare_restoration",
                              operation_id=summary["operation_id"])
        scope = restoration["restoration_scope"]
        self.assertFalse(scope["complete"])
        self.assertEqual(sorted(scope["non_restorable_creations"]),
                         sorted(f"supply:{c}/zbrand0" for c in published_cats))
        self.assertEqual(sorted(i["resource_id"] for i in restoration["included"]),
                         ["supply:tst-cat0/zbrand0", "supply:tst-cat1/zbrand0"])
        restored = self.ok(restorer, "opal_content_restore",
                           operation_id=restoration["operation_id"],
                           confirmation_reference=restoration["confirmation_reference"])
        self.assertTrue(restored["operation_id"])
        self.assertNotContains(self.client.get("/products/tst-cat0/"), "ZQ-NEW002")
        self.assertEqual(Supply.objects.get(category__slug="tst-cat1", brand=self.zbrands[0])
                         .source, "TEST old catalogue")
        self.assertEqual(Supply.objects.filter(brand=self.zbrands[0]).count(), 6)

    # ------------------------------------------------------------ 20-25
    def test_scenario_20_duplicate_relationship_creation(self):
        batch = self.ok(self.pub, "opal_content_create_batch", title="TEST")["batch_id"]
        result = self.ok(self.pub, "opal_content_add_supply", batch_id=batch,
                         entries=[entry("tst-cat0", "zbrand0")])
        row = result["results"][0]
        self.assertEqual(row["status"], "already_exists")
        self.assertEqual(row["resource_id"], "supply:tst-cat0/zbrand0")
        self.assertFalse(ContentChange.objects.filter(kind="create").exists())

    def test_scenario_21_creation_without_expansion_permission(self):
        # The ordinary publisher (no expand_catalogue) is never offered the box...
        access, scopes = self.connect(self.publisher, PUBLISH_BOXES)
        self.assertNotIn("content:expand", scopes)
        names = {t["name"] for t in self.rpc("tools/list", access=access).json()["result"]["tools"]}
        self.assertNotIn("opal_content_add_supply", names)
        self.assertEqual(self.call(access, "opal_content_add_supply", batch_id="x", entries=[
            entry("tst-cat2", "zbrand0")]).status_code, 403)
        # ...and an editor holding the scope but not the role is refused by the server.
        editor_token = self.xtoken(self.editor)
        text = self.fails(editor_token, "opal_content_add_supply", batch_id="x",
                          entries=[entry("tst-cat2", "zbrand0")])
        self.assertIn("expand_catalogue", text)
        self.assertFalse(ContentChange.objects.filter(kind="create").exists())

    def test_scenario_22_publication_after_permission_revocation(self):
        batch = self.ok(self.pub, "opal_content_create_batch", title="TEST")["batch_id"]
        ref = self.ok(self.pub, "opal_content_record_source", resource_id="supply:tst-cat2/zbrand0",
                      title="TEST", status="verified")["source"]["source_id"]
        self.ok(self.pub, "opal_content_add_supply", batch_id=batch,
                entries=[entry("tst-cat2", "zbrand0", source_ids=[ref])])
        summary = self.ok(self.pub, "opal_content_prepare_publication", batch_id=batch)
        self.xpublisher.user_permissions.remove(perm("sitecontent.expand_catalogue"))
        text = self.fails(self.pub, "opal_content_publish", operation_id=summary["operation_id"],
                          confirmation_reference=summary["confirmation_reference"])
        self.assertIn("expand_catalogue", text)
        self.assertFalse(Supply.objects.filter(category__slug="tst-cat2",
                                               brand=self.zbrands[0]).exists())
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         "prepared")

    def test_scenario_23_creation_from_two_batches(self):
        """Sequential at the JSON-RPC level; the truly simultaneous version runs on two database
        connections in test_expansion_concurrency (two users, two batches, one row)."""
        other, _ = self.connect(self.xpublisher2, PUBLISH_BOXES)
        refs = [self.ok(access, "opal_content_record_source",
                        resource_id="supply:tst-cat3/zbrand0", title="TEST",
                        status="verified")["source"]["source_id"] for access in (self.pub, other)]
        summaries = []
        for access, ref in zip((self.pub, other), refs):
            batch = self.ok(access, "opal_content_create_batch", title="TEST")["batch_id"]
            self.ok(access, "opal_content_add_supply", batch_id=batch,
                    entries=[entry("tst-cat3", "zbrand0", source_ids=[ref])])
            summaries.append((access, self.ok(access, "opal_content_prepare_publication",
                                              batch_id=batch)))
        (a1, s1), (a2, s2) = summaries
        first = self.ok(a1, "opal_content_publish", operation_id=s1["operation_id"],
                        confirmation_reference=s1["confirmation_reference"])
        self.assertEqual(len(first["created"]), 1)
        text = self.fails(a2, "opal_content_publish", operation_id=s2["operation_id"],
                          confirmation_reference=s2["confirmation_reference"])
        self.assertIn("already listed", text)
        self.assertEqual(Supply.objects.filter(category__slug="tst-cat3",
                                               brand=self.zbrands[0]).count(), 1)
        # Only the winner's linked evidence belongs to the entry; the other publisher's stays
        # their pending research (explicit association).
        supply = Supply.objects.get(category__slug="tst-cat3", brand=self.zbrands[0])
        self.assertEqual(list(supply.technical_sources.values_list("reference", flat=True)),
                         [refs[0]])
        self.assertEqual(list(TechnicalSource.objects.filter(supply__isnull=True).values_list(
            "reference", flat=True)), [refs[1]])

    def test_scenario_24_unrelated_administrator_draft_is_preserved(self):
        cat = ProductCategory.objects.get(slug="tst-cat4")
        content = cat.serializable_data()
        content["lead_en"] = "TEST administrator draft lead"
        cat.with_content_json(content).save_revision(user=self.publisher)
        batch = self.ok(self.pub, "opal_content_create_batch", title="TEST")["batch_id"]
        ref = self.ok(self.pub, "opal_content_record_source", resource_id="supply:tst-cat4/zbrand0",
                      title="TEST", status="verified")["source"]["source_id"]
        self.ok(self.pub, "opal_content_add_supply", batch_id=batch,
                entries=[entry("tst-cat4", "zbrand0", source_ids=[ref])])
        summary = self.ok(self.pub, "opal_content_prepare_publication", batch_id=batch)
        self.assertTrue(summary["draft_preservation"])
        self.ok(self.pub, "opal_content_publish", operation_id=summary["operation_id"],
                confirmation_reference=summary["confirmation_reference"])
        cat = ProductCategory.objects.get(pk=cat.pk)
        self.assertTrue(cat.has_unpublished_changes)
        self.assertEqual(cat.latest_revision.content["lead_en"], "TEST administrator draft lead")
        self.assertNotEqual(cat.lead_en, "TEST administrator draft lead")
        created = Supply.objects.get(category=cat, brand=self.zbrands[0])
        self.assertIn(created.pk, [r["pk"] for r in cat.latest_revision.content["supplies"]])
        url = reverse("wagtailsnippets_catalog_productcategory:edit", args=[cat.pk])
        self.client.force_login(self.publisher)
        self.assertContains(self.client.get(url), "TEST administrator draft lead")

    def test_scenario_25_old_connector_keeps_existing_behaviour(self):
        old = self.token(self.xpublisher)  # every content scope, granted before content:expand
        names = {t["name"] for t in self.rpc("tools/list", access=old).json()["result"]["tools"]}
        self.assertNotIn("opal_content_add_supply", names)
        self.assertIn("opal_content_propose_changes", names)
        batch = self.ok(old, "opal_content_create_batch", title="TEST")["batch_id"]
        self.ok(old, "opal_content_propose_changes", batch_id=batch, changes=[
            {"resource_id": "supply:tst-cat1/zbrand0", "values": {"source": "TEST old token"}}])
        summary = self.ok(old, "opal_content_prepare_publication", batch_id=batch)
        self.assertEqual(summary["catalogue"]["B_new_commercial_relationships"]["count"], 0)
        self.ok(old, "opal_content_publish", operation_id=summary["operation_id"],
                confirmation_reference=summary["confirmation_reference"])
        self.assertEqual(Supply.objects.get(category__slug="tst-cat1", brand=self.zbrands[0])
                         .source, "TEST old token")
        matrix = self.ok(old, "opal_content_catalogue_matrix", brand="zbrand0")
        self.assertFalse(matrix["expansion"]["you_may_propose"])
