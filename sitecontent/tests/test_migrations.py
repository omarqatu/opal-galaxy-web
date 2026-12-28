"""sitecontent 0001 and sitemcp 0010, forwards and backwards, on PostgreSQL with data present."""
from __future__ import annotations

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

ALL_SCOPES = ("gallery:read gallery:write gallery:publish gallery:unpublish albums:read "
              "albums:write albums:publish albums:unpublish gallery:feed content:read "
              "content:write content:publish content:restore offline_access")


def leaf(app):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    leaves = [name for a, name in executor.loader.graph.leaf_nodes(app)]
    assert len(leaves) == 1, leaves
    return leaves[0]


class MigrationTests(TransactionTestCase):
    def setUp(self):
        targets = [("sitemcp", leaf("sitemcp")), ("sitecontent", leaf("sitecontent"))]
        self.addCleanup(self.migrate, targets)

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        # The state of what is applied now (a None target has no node of its own).
        return MigrationExecutor(connection)._create_project_state(
            with_applied_migrations=True).apps

    def tables(self):
        return set(connection.introspection.table_names())

    def test_sitecontent_0001_forward_and_reverse(self):
        self.migrate([("sitecontent", None)])
        self.assertNotIn("sitecontent_contentoperation", self.tables())
        apps = self.migrate([("sitecontent", "0001_initial")])
        for table in ("sitecontent_contentbatch", "sitecontent_contentchange",
                      "sitecontent_technicalsource", "sitecontent_contentoperation",
                      "sitecontent_contentoperationitem"):
            self.assertIn(table, self.tables())
        Batch = apps.get_model("sitecontent", "ContentBatch")
        Batch.objects.create(reference="CB-TEST-0001", title="TEST")
        # Reversing removes the tables and, with them, Content MCP's own records (documented).
        self.migrate([("sitecontent", None)])
        self.assertNotIn("sitecontent_contentbatch", self.tables())

    def test_sitecontent_does_not_touch_existing_catalogue_rows(self):
        apps = self.migrate([("sitecontent", None)])
        Brand = apps.get_model("catalog", "Brand")
        Brand.objects.create(slug="mig-test", name="Migration TEST")
        apps = self.migrate([("sitecontent", "0001_initial")])
        brand = apps.get_model("catalog", "Brand").objects.get(slug="mig-test")
        self.assertEqual(brand.name, "Migration TEST")

    def test_sitemcp_0010_widens_and_keeps_existing_tokens(self):
        apps = self.migrate([("sitemcp", "0009_album_management"), ("sitecontent", None)])
        Client = apps.get_model("sitemcp", "OAuthClient")
        client = Client.objects.create(client_id="mig-test", name="TEST",
                                       redirect_uris=["https://example.com/cb"],
                                       scope="gallery:read gallery:write")
        apps = self.migrate([("sitemcp", "0010_widen_scope_columns")])
        Client = apps.get_model("sitemcp", "OAuthClient")
        migrated = Client.objects.get(pk=client.pk)
        self.assertEqual(migrated.scope, "gallery:read gallery:write")
        migrated.scope = ALL_SCOPES
        self.assertGreater(len(ALL_SCOPES), 200)
        migrated.save()
        self.assertEqual(Client.objects.get(pk=client.pk).scope, ALL_SCOPES)
        # Reversible while every stored value fits the old width.
        migrated.scope = "gallery:read"
        migrated.save()
        apps = self.migrate([("sitemcp", "0009_album_management"), ("sitecontent", None)])
        self.assertEqual(apps.get_model("sitemcp", "OAuthClient").objects.get(
            pk=client.pk).scope, "gallery:read")


class CatalogueExpansionMigrationTests(MigrationTests):
    """sitecontent 0002 (catalogue expansion): additive, forwards and backwards, with data."""

    def test_0002_forward_keeps_existing_records_and_reverse_drops_only_its_columns(self):
        apps = self.migrate([("sitecontent", "0001_initial")])
        Brand = apps.get_model("catalog", "Brand")
        Category = apps.get_model("catalog", "ProductCategory")
        Supply = apps.get_model("catalog", "Supply")
        Batch = apps.get_model("sitecontent", "ContentBatch")
        Change = apps.get_model("sitecontent", "ContentChange")
        Source = apps.get_model("sitecontent", "TechnicalSource")
        brand = Brand.objects.create(slug="mig-brand", name="Migration TEST")
        cat = Category.objects.create(slug="mig-cat", name_en="Migration TEST", live=True)
        supply = Supply.objects.create(category=cat, brand=brand, models_text="MIG-1",
                                       sort_order=0)
        batch = Batch.objects.create(reference="CB-MIG-0002", title="TEST")
        change = Change.objects.create(batch=batch, kind="set", resource_type="supply",
                                       resource_id="supply:mig-cat/mig-brand", object_pk=supply.pk,
                                       boundary=f"productcategory:{cat.pk}", field="source",
                                       proposed_value="TEST")
        source = Source.objects.create(reference="SRC-MIG-1", supply=supply, title="TEST",
                                       category_slug="mig-cat", brand_slug="mig-brand")

        apps = self.migrate([("sitecontent", "0002_catalogue_expansion")])
        Change = apps.get_model("sitecontent", "ContentChange")
        Source = apps.get_model("sitecontent", "TechnicalSource")
        migrated = Change.objects.get(pk=change.pk)
        self.assertEqual((migrated.target_key, migrated.proposed_value), ("", "TEST"))
        old = Source.objects.get(pk=source.pk)
        # Existing sources keep their entry; the new identity columns start empty (the entry
        # itself identifies them, as before).
        self.assertEqual((old.supply_id, old.category_id, old.brand_id), (supply.pk, None, None))
        # New-style rows: a pending source and an active creation proposal.
        pending = Source.objects.create(reference="SRC-MIG-2", title="TEST", category_id=cat.pk,
                                        brand_id=brand.pk, category_slug="mig-cat",
                                        brand_slug="mig-brand")
        Change.objects.create(batch_id=batch.pk, kind="create", resource_type="supply",
                              resource_id="supply:mig-cat/mig-brand2",
                              boundary=f"productcategory:{cat.pk}", field="__create__",
                              target_key=f"{cat.pk}:999", proposed_value={"brand": 999})

        # Reverse: the columns go; every row stays (the pending source loses only its
        # category/brand link, documented in the migration).
        apps = self.migrate([("sitecontent", "0001_initial")])
        Change = apps.get_model("sitecontent", "ContentChange")
        Source = apps.get_model("sitecontent", "TechnicalSource")
        self.assertEqual(Change.objects.count(), 2)
        self.assertEqual(set(Source.objects.values_list("reference", flat=True)),
                         {"SRC-MIG-1", "SRC-MIG-2"})
        self.assertEqual(Source.objects.get(pk=pending.pk).brand_slug, "mig-brand")
        self.assertEqual(apps.get_model("catalog", "Supply").objects.get(pk=supply.pk)
                         .models_text, "MIG-1")

    def test_0002_constraint_allows_one_active_creation_per_cell_per_batch(self):
        from django.db import IntegrityError, transaction
        apps = self.migrate([("sitecontent", "0002_catalogue_expansion")])
        Batch = apps.get_model("sitecontent", "ContentBatch")
        Change = apps.get_model("sitecontent", "ContentChange")
        batch = Batch.objects.create(reference="CB-MIG-0003", title="TEST")

        def creation(status="proposed", key="1:2", kind="create"):
            return Change.objects.create(batch=batch, kind=kind, resource_type="supply",
                                         resource_id="supply:a/b", boundary="productcategory:1",
                                         field="__create__", target_key=key, status=status,
                                         proposed_value={"brand": 2})
        creation()
        creation(status="superseded")  # history is not constrained
        creation(key="1:3")
        with self.assertRaises(IntegrityError), transaction.atomic():
            creation()
