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
