"""Query counts do not grow with the catalogue: measured before and after growing the site.

The numbers are measurements, not targets: the assertion is that the grown site (6 categories x
12 brands = 72 catalogue rows) needs no more queries than the small one (2 x 2), i.e. there are
no per-row queries, plus a fixed ceiling so a regression that adds a large fixed cost is noticed.
"""
from __future__ import annotations

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from catalog.models import Brand, KnowItem, ProductCategory, Supply
from sitecontent import audit, operations, proposals, resources
from sitecontent.tests.base import CONTENT_ON, Fixture


def count(function):
    with CaptureQueriesContext(connection) as queries:
        function()
    return len(queries.captured_queries)


@override_settings(**CONTENT_ON)
class QueryCountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Fixture.build(cls, n_brands=2, n_categories=2)

    def grow(self, n_brands=12, n_categories=6):
        brands = list(Brand.objects.order_by("sort_order"))
        for n in range(len(brands), n_brands):
            brands.append(Brand.objects.create(slug=f"testbrand{n}", name=f"Testbrand{n}",
                                               sort_order=n))
        for c in range(n_categories):
            cat = ProductCategory.objects.filter(slug=f"tst-cat{c}").first()
            if cat is None:
                cat = ProductCategory.objects.create(slug=f"tst-cat{c}", name_en=f"TST {c}",
                                                     name_ar=f"فئة {c}", sort_order=c)
                KnowItem.objects.create(category=cat, title_en="Know", text_en="Text")
            for n, brand in enumerate(brands):
                Supply.objects.get_or_create(category=cat, brand=brand, defaults={
                    "sort_order": n, "models_text": f"Outdoor: ZX{c}{n}00A · Indoor: ZI{c}{n}",
                    "specs": "9,000 BTU/h\nR32", "source": "TEST p.1"})
            ProductCategory.objects.get(pk=cat.pk).save_revision().publish()

    def measurements(self):
        sid = f"supply:{self.cat.slug}/testbrand0"
        return {
            "list_supply": count(lambda: resources.list_resources("supply", page_size=100)),
            "list_missing_sources": count(lambda: resources.list_resources(
                "supply", missing="sources", page_size=100)),
            "catalogue_by_category": count(lambda: resources.catalogue(category=self.cat.slug)),
            "catalogue_by_brand": count(lambda: resources.catalogue(brand="testbrand0")),
            "audit_all": count(lambda: audit.audit(self.viewer, scope="all")),
            "get_one": count(lambda: resources.describe(resources.resolve(sid))),
            "list_faq": count(lambda: resources.list_resources("faq")),
        }

    def test_reads_do_not_grow_with_the_catalogue(self):
        small = self.measurements()
        self.grow()
        self.assertEqual(Supply.objects.count(), 72)
        large = self.measurements()
        for name, value in large.items():
            self.assertLessEqual(value, small[name], (name, small, large))
            self.assertLess(value, 40, (name, value))

    def test_preparing_and_publishing_is_bounded_by_boundaries_not_changes(self):
        def run(n_categories, n_brands):
            batch = proposals.create_batch(self.publisher, title="TEST",
                                           oauth_client=self.oauth_client)["batch_id"]
            changes = [{"resource_id": f"supply:tst-cat{c}/testbrand{n}",
                        "values": {"source": f"TEST p.{c}.{n}.{batch[:4]}"}}
                       for c in range(n_categories) for n in range(n_brands)]
            proposals.propose(self.publisher, batch_id=batch, changes=changes,
                              oauth_client=self.oauth_client)
            summary = {}
            prepared = count(lambda: summary.update(operations.prepare_publication(
                self.publisher, batch_id=batch, oauth_client=self.oauth_client)))
            self.assertEqual(summary["included_count"], n_categories * n_brands)
            executed = count(lambda: operations.execute(
                self.publisher, operation_id=summary["operation_id"],
                confirmation_reference_given=summary["confirmation_reference"], kind="publish",
                oauth_client=self.oauth_client))
            return prepared, executed

        # The boundary's size is fixed first: publishing a Wagtail revision saves every child row
        # of the boundary (modelcluster), which is Wagtail's cost per row of the category, not
        # ours per change. What must not grow is the cost per *selected change*.
        self.grow()
        small = run(1, 2)
        large = run(1, 12)  # same single boundary, six times the changes
        self.assertLessEqual(large[0], small[0] + 2, (small, large))
        self.assertLessEqual(large[1], small[1] + 2, (small, large))

    def test_proposing_reviewing_and_auditing_are_bounded_per_resource(self):
        """These paths are linear in the number of resources (each is validated and resolved);
        the bound below says how linear, so a new per-field or per-row query is noticed."""
        from sitecontent import audit as audit_module
        self.grow()

        def run(n):
            batch = proposals.create_batch(self.publisher, title="TEST",
                                           oauth_client=self.oauth_client)["batch_id"]
            changes = [{"resource_id": f"supply:tst-cat0/testbrand{b}",
                        "values": {"source": f"TEST {n}.{b}", "source_type": "official_site"}}
                       for b in range(n)]
            proposed = count(lambda: proposals.propose(self.publisher, batch_id=batch,
                                                       changes=changes,
                                                       oauth_client=self.oauth_client))
            reviewed = count(lambda: proposals.review_batch(self.publisher, batch_id=batch))
            summary = operations.prepare_publication(self.publisher, batch_id=batch,
                                                     oauth_client=self.oauth_client)
            operations.execute(self.publisher, operation_id=summary["operation_id"],
                               confirmation_reference_given=summary["confirmation_reference"],
                               kind="publish", oauth_client=self.oauth_client)
            audited = count(lambda: audit_module.audit(self.publisher,
                                                       operation_id=summary["operation_id"]))
            compared = count(lambda: audit_module.compare(self.publisher,
                                                          operation_id=summary["operation_id"]))
            return proposed, reviewed, audited, compared

        small, large = run(2), run(12)
        per_resource = [(l - s) / 10 for s, l in zip(small, large)]
        names = ("propose", "review_batch", "post_publication_audit", "compare")
        bounds = (16, 3, 12, 6)  # queries per additional resource (two fields each)
        for name, value, bound in zip(names, per_resource, bounds):
            self.assertLessEqual(value, bound, (name, small, large))
