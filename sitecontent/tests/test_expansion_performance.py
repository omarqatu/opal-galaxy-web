"""Catalogue expansion query counts at growing catalogue sizes (measurements, not targets).

The matrix must not grow with the catalogue: it is one SQL statement for the page and the
totals, plus a constant number of lookups for the visible page. Proposals, preparation and
publication are measured per creation so that per-entry costs are visible and bounded.
FICTIONAL TEST DATA throughout.
"""
from __future__ import annotations

import os

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from catalog.models import Brand, KnowItem, ProductCategory, Supply
from sitecontent import expansion
from sitecontent.tests.base import CONTENT_ON, Fixture
from sitecontent.tests.expansion_base import EXPANSION_ON, ExpansionMixin, entry

RESULTS = []


def count(function):
    with CaptureQueriesContext(connection) as queries:
        function()
    return len(queries.captured_queries)


@override_settings(**CONTENT_ON, **EXPANSION_ON)
class ExpansionQueryCountTests(ExpansionMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        Fixture.build(cls, n_brands=2, n_categories=2)
        cls.build_expansion(cls)

    def grow(self, n_categories, n_brands, fill_every=3):
        """n_categories live categories x n_brands brands; one cell in ``fill_every`` filled."""
        brands = list(Brand.objects.order_by("pk"))
        for n in range(len(brands), n_brands):
            brands.append(Brand.objects.create(slug=f"pbrand{n}", name=f"Pbrand{n}",
                                               sort_order=100 + n))
        rows = []
        for c in range(n_categories):
            cat = ProductCategory.objects.filter(slug=f"tst-cat{c}").first()
            if cat is None:
                cat = ProductCategory.objects.create(slug=f"tst-cat{c}", name_en=f"TST {c}",
                                                     name_ar=f"فئة {c}", sort_order=c, live=True)
                KnowItem.objects.create(category=cat, title_en="Know", text_en="Text")
            have = set(Supply.objects.filter(category=cat).values_list("brand_id", flat=True))
            for n, brand in enumerate(brands[:n_brands]):
                if brand.pk not in have and (c + n) % fill_every == 0:
                    rows.append(Supply(category=cat, brand=brand, sort_order=n,
                                       models_text=f"ZP-{c}-{n}", source="TEST"))
        Supply.objects.bulk_create(rows)

    def matrix_queries(self, **kwargs):
        return count(lambda: expansion.catalogue_matrix(self.xpublisher, page_size=50, **kwargs))

    def test_matrix_query_count_does_not_grow_with_the_catalogue(self):
        batch = self.batch()
        self.propose_creation(batch, "tst-cat0", "zbrand0")
        measured = {}
        for size in ((5, 5), (20, 15), (40, 30)):
            self.grow(*size)
            cells = ProductCategory.objects.filter(live=True).count() * Brand.objects.count()
            measured[size] = {
                "cells": cells,
                "all": self.matrix_queries(),
                "missing": self.matrix_queries(relationship="missing"),
                "brand": self.matrix_queries(brand="zbrand0"),
                "category": self.matrix_queries(category="tst-cat0"),
                "last_page": self.matrix_queries(page=max(1, cells // 50)),
            }
        RESULTS.append(("matrix", measured))
        small, medium, large = measured.values()
        for key in ("all", "missing", "brand", "category", "last_page"):
            self.assertEqual(small[key], large[key], (key, measured))
            self.assertEqual(medium[key], large[key], (key, measured))
            self.assertLessEqual(large[key], 12, (key, measured))
        self.assertGreaterEqual(large["cells"], 1200)

    def test_proposing_and_publishing_scale_per_creation_not_per_catalogue(self):
        measured = {}
        for size, n_entries in (((5, 10), 1), ((5, 10), 5), ((20, 30), 5), ((20, 30), 15)):
            self.grow(*size)
            brands = list(Brand.objects.order_by("pk"))
            cat = f"tst-cat{size[0] - 1}"
            free = [b.slug for b in brands
                    if not Supply.objects.filter(category__slug=cat, brand=b).exists()]
            targets = free[:n_entries]
            assert len(targets) == n_entries, (size, free)
            rows_in_category = Supply.objects.filter(category__slug=cat).count()
            batch = self.batch()
            refs = {}
            for slug in targets:
                refs[slug] = self.source(cat, slug)
            entries = [entry(cat, slug, source_ids=[refs[slug]]) for slug in targets]
            add = count(lambda: self.add(batch, *entries))
            summary = {}

            def prepare():
                summary["s"] = self.prepare(batch)
            prep = count(prepare)
            execute = count(lambda: self.execute(summary["s"]))
            measured[(size, n_entries)] = {"add": add, "prepare": prep, "execute": execute,
                                           "rows_in_category": rows_in_category}
        RESULTS.append(("creations", measured))
        # The catalogue size does not change the cost of the same number of creations.
        a, b = measured[((5, 10), 5)], measured[((20, 30), 5)]
        for key in ("add", "prepare"):
            self.assertLessEqual(abs(a[key] - b[key]), 3, (key, measured))
        # Publishing goes through the category's Wagtail revision: Wagtail's with_content_json
        # and revision.publish load each of THAT category's rows' brand and category and write
        # each row (measured: about 4 queries per existing row of the category, the same for an
        # ordinary update and for an admin publication). Bounded by the category's own rows,
        # never by the rest of the catalogue.
        extra_rows = b["rows_in_category"] - a["rows_in_category"]
        self.assertLessEqual(b["execute"] - a["execute"], 5 * max(extra_rows, 0) + 3,
                             ("execute", measured))
        # Per creation, the cost is bounded (linear in the entries, never in the catalogue).
        one, fifteen = measured[((5, 10), 1)], measured[((20, 30), 15)]
        for key, per_entry in (("add", 25), ("prepare", 25), ("execute", 40)):
            self.assertLessEqual(fifteen[key] - one[key], 14 * per_entry, (key, measured))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        if os.environ.get("OPAL_PRINT_QUERY_COUNTS"):
            for name, measured in RESULTS:
                print(f"\n{name}:")
                for key, value in measured.items():
                    print(f"  {key}: {value}")
