"""Content MCP and the Wagtail admin editing the same objects.

The admin cases use the real admin edit views: the form is fetched (GET), its fields are read
back from the rendered HTML exactly as a browser would submit them, and it is posted later. The
threaded cases use ``TransactionTestCase`` and separate database connections.

Findings (also in docs/content-mcp.md, "Concurrency with the Wagtail admin"):

A. A form opened before an MCP publication and saved after it: REFUSED by the form marker
   (sitecontent/admin_guard.py) for categories (and their brand rows), the home page (FAQ),
   service and content pages, brands and the working hours. Before the marker, the save
   silently put the old values back.
B. An admin draft saved while MCP prepares: DETECTED, the execution is cancelled (the impact
   hash includes the latest revision).
C. An admin save whose form passed validation *before* an MCP execution committed and whose
   save lands *after* it: REFUSED for every guarded model. The form re-checks the marker when
   saving, under the execution's own row lock, inside the transaction Wagtail saves snippets and
   settings in, and inside the transaction ContentMcpAdminMiddleware runs the page edit view in;
   the save waits, sees the new marker, rolls back, and the person is sent back to the current
   edit form with the explanation (no server error). See test_final_concurrency for pages.
D. Admin and MCP changing the same catalogue row: the admin save first -> the MCP execution is
   cancelled; the MCP publication first -> the stale admin form is refused (A).
E. Working hours: as A and D.
F. An unrelated unpublished admin draft: preserved and rebased (test_publication).
"""
from __future__ import annotations

import threading
import time
from html.parser import HTMLParser
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from catalog.models import Brand, ProductCategory, Supply
from core.models import FaqItem, WorkingHours
from sitecontent import admin_guard, engine, operations, proposals
from sitecontent.permissions import ContentError
from sitecontent.tests.base import CONTENT_ON, ContentTestCase, Fixture
from sitecontent.tests.test_publication import Helpers
from sitemcp.tests.albums_base import restore_wagtail_roots


class FormReader(HTMLParser):
    """The fields a browser would submit, for every POST form on the page."""

    def __init__(self):
        super().__init__()
        self.forms, self._current = [], None
        self._textarea = self._select = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and (a.get("method") or "").lower() == "post":
            self._current = []
            return
        if self._current is None:
            return
        name = a.get("name")
        if tag == "input" and name and "disabled" not in a:
            kind = (a.get("type") or "text").lower()
            if kind in ("submit", "button", "file", "image"):
                return
            if kind in ("checkbox", "radio") and "checked" not in a:
                return
            self._current.append((name, a.get("value", "on" if kind == "checkbox" else "")))
        elif tag == "textarea" and name:
            self._textarea, self._text = name, []
        elif tag == "select" and name:
            self._select = [name, None, False]
        elif tag == "option" and self._select is not None:
            if "selected" in a or self._select[1] is None:
                if not self._select[2]:
                    self._select[1] = a.get("value", "")
                    self._select[2] = "selected" in a

    def handle_endtag(self, tag):
        if tag == "form" and self._current is not None:
            self.forms.append(self._current)
            self._current = None
        elif tag == "textarea" and self._textarea:
            self._current.append((self._textarea, "".join(self._text).lstrip("\n")))
            self._textarea = None
        elif tag == "select" and self._select is not None:
            self._current.append((self._select[0], self._select[1] or ""))
            self._select = None

    def handle_data(self, data):
        if self._textarea:
            self._text.append(data)


def form_data(response):
    """The edit form: the POST form with the most fields on the page."""
    reader = FormReader()
    reader.feed(response.content.decode())
    out = {}
    for name, value in max(reader.forms, key=len):
        out.setdefault(name, []).append(value)
    return out


class AdminFormTests(Helpers, ContentTestCase):
    """Case A, D and E through the real admin edit views."""

    def setUp(self):
        self.client.force_login(self.publisher)

    def publish_through_mcp(self, resource_id, values):
        batch = self.batch()
        self.propose(batch, resource_id, values=values, evidence=resource_id.startswith("supply"))
        return self.execute(self.prepare(batch))

    def stale_then_fresh(self, url, mcp, check_unchanged, extra=None):
        opened = form_data(self.client.get(url))
        self.assertIn(admin_guard.FIELD, opened, "the marker must be rendered")
        result = mcp()
        stale = self.client.post(url, {**opened, **(extra or {})})
        self.assertEqual(stale.status_code, 200)  # the form again, with the refusal
        self.assertContains(stale, result["reference"])
        self.assertContains(stale, "changed through Content MCP")
        check_unchanged()
        # Reloading gives a current form, and that one saves.
        fresh = self.client.post(url, {**form_data(self.client.get(url)), **(extra or {})})
        self.assertEqual(fresh.status_code, 302, fresh.content[:2000])
        check_unchanged()

    def test_a_category_form_opened_before_a_publication_cannot_overwrite_it(self):
        url = reverse("wagtailsnippets_catalog_productcategory:edit", args=[self.cat.pk])

        def unchanged():
            self.assertEqual(Supply.objects.get(pk=self.supply.pk).specs, "R32 · MCP")
            cat = ProductCategory.objects.get(pk=self.cat.pk)
            latest = cat.latest_revision.content
            row = [r for r in latest["supplies"] if r["pk"] == self.supply.pk][0]
            self.assertEqual(row["specs"], "R32 · MCP")  # nor in the latest draft

        self.stale_then_fresh(url, lambda: self.publish_through_mcp(
            self.sid(self.supply), {"specs": "R32 · MCP"}), unchanged,
            extra={"action-publish": "action-publish"})

    def test_a_home_page_form_cannot_overwrite_a_published_faq_answer(self):
        url = reverse("wagtailadmin_pages:edit", args=[self.home.pk])

        def unchanged():
            self.assertEqual(FaqItem.objects.get(pk=self.faqs[0].pk).answer_en, "MCP answer.")

        self.stale_then_fresh(url, lambda: self.publish_through_mcp(
            f"faq:{self.faqs[0].pk}", {"answer_en": "MCP answer."}), unchanged,
            extra={"action-publish": "action-publish"})

    def test_a_brand_form_cannot_overwrite_a_published_line(self):
        url = reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[0].pk])
        self.stale_then_fresh(
            url, lambda: self.publish_through_mcp("brand:testbrand0", {"line_en": "MCP line"}),
            lambda: self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "MCP line"))

    def test_a_working_hours_form_cannot_overwrite_published_hours(self):
        url = reverse("wagtailsettings:edit", args=["core", "contactnumbers", self.contact.site_id])

        def unchanged():
            day = WorkingHours.objects.get(settings=self.contact, weekday=5)
            self.assertEqual(day.closes_at.strftime("%H:%M"), "14:00")

        self.stale_then_fresh(url, lambda: self.publish_through_mcp(
            "working_day:thursday", {"closes_at": "14:00"}), unchanged)

    def test_ordinary_admin_editing_is_unchanged(self):
        url = reverse("wagtailsnippets_catalog_brand:edit", args=[self.brands[1].pk])
        data = form_data(self.client.get(url))
        data["line_en"] = ["Edited in the admin"]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Brand.objects.get(slug="testbrand1").line_en, "Edited in the admin")

    def test_admin_first_then_mcp_is_cancelled(self):
        """Case D: the admin publishes the same row first; the MCP confirmation is cancelled."""
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"specs": "R32 · MCP"}, evidence=True)
        summary = self.prepare(batch)
        url = reverse("wagtailsnippets_catalog_productcategory:edit", args=[self.cat.pk])
        data = form_data(self.client.get(url))
        name = [k for k, v in data.items() if k.endswith("-specs") and v[0].startswith("9,000")][0]
        data[name] = ["R32 · ADMIN"]
        data["action-publish"] = ["action-publish"]
        self.assertEqual(self.client.post(url, data).status_code, 302)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertIn("ADMIN", Supply.objects.get(pk=self.supply.pk).specs)


def race(functions, stagger=()):
    barrier = threading.Barrier(len(functions))
    results = [None] * len(functions)

    def run(index, function):
        try:
            barrier.wait()
            if index < len(stagger):
                time.sleep(stagger[index])
            results[index] = function()
        except Exception as problem:  # noqa: BLE001 - reported to the test
            results[index] = problem
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(functions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    return results


@override_settings(**CONTENT_ON)
class ThreadedAdminTests(TransactionTestCase):
    def setUp(self):
        restore_wagtail_roots()
        Fixture.build(self, n_brands=2, n_categories=1)
        self.sid = f"supply:{self.cat.slug}/testbrand0"

    def prepared(self, specs="R32 · MCP"):
        from sitecontent import sources
        batch = proposals.create_batch(self.publisher, title="TEST",
                                       oauth_client=self.oauth_client)["batch_id"]
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": self.sid, "values": {"specs": specs}}],
            oauth_client=self.oauth_client)
        sources.record_source(self.publisher, resource_id=self.sid, title="TEST",
                              status="verified", change_ids=[
                                  c["change_id"] for c in result["results"][0]["changes"]],
                              oauth_client=self.oauth_client)
        return operations.prepare_publication(self.publisher, batch_id=batch,
                                              oauth_client=self.oauth_client)

    def execute(self, summary):
        return operations.execute(self.publisher, operation_id=summary["operation_id"],
                                  confirmation_reference_given=summary["confirmation_reference"],
                                  kind="publish", oauth_client=self.oauth_client)

    def test_b_an_admin_draft_saved_after_preparation_cancels_the_execution(self):
        summary = self.prepared()
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        cat.lead_en = "Admin draft"
        cat.save_revision(user=self.other_publisher)
        with self.assertRaises(ContentError):
            self.execute(summary)
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.latest_revision.content["lead_en"], "Admin draft")  # not lost

    def test_b_an_admin_draft_racing_the_preparation_is_never_lost(self):
        def admin_draft():
            cat = ProductCategory.objects.get(pk=self.cat.pk)
            cat.lead_en = "Admin draft"
            cat.save_revision(user=self.other_publisher)

        summary, _ = race([self.prepared, admin_draft], stagger=(0, 0.05))
        if isinstance(summary, Exception):
            raise summary
        try:
            self.execute(summary)  # either the draft was in the baseline (and is preserved)...
        except ContentError:
            pass  # ...or it came after, and the execution is cancelled
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.latest_revision.content["lead_en"], "Admin draft")

    def test_c_an_admin_save_racing_an_execution_waits_and_is_refused(self):
        """The admin form was validated before the MCP execution committed and its save lands
        after: the save-time re-check, under the execution's own row lock, refuses it."""
        from django.test import Client
        summary = self.prepared()
        url = reverse("wagtailsnippets_catalog_productcategory:edit", args=[self.cat.pk])
        admin = Client()
        admin.force_login(self.other_publisher)
        opened = form_data(admin.get(url))  # opened before the execution
        opened["lead_en"] = ["Admin publication"]
        opened["action-publish"] = ["action-publish"]
        real_apply, real_recheck = engine.apply, admin_guard._recheck_under_lock
        applied, validated = threading.Event(), threading.Event()

        def apply_then_hold(*args, **kwargs):
            out = real_apply(*args, **kwargs)
            applied.set()  # MCP has written and still holds its row lock, uncommitted
            validated.wait(timeout=5)  # until the admin form has passed validation
            return out

        def recheck(form):
            validated.set()  # the form was validated against the old marker...
            return real_recheck(form)  # ...and its save now waits for MCP's lock

        def admin_save():
            applied.wait(timeout=5)
            return admin.post(url, opened)

        with mock.patch.object(engine, "apply", apply_then_hold), \
                mock.patch.object(admin_guard, "_recheck_under_lock", recheck):
            mcp_result, admin_result = race([lambda: self.execute(summary), admin_save])
        self.assertNotIsInstance(mcp_result, Exception, mcp_result)
        # Not a server error: the save was rolled back and the person is sent back to the
        # current edit form with the explanation.
        self.assertEqual(admin_result.status_code, 302, admin_result)
        self.assertEqual(admin_result.url, url)
        page = admin.get(url)
        self.assertContains(page, "changed through Content MCP")
        self.assertContains(page, mcp_result["reference"])
        self.assertIn("MCP", Supply.objects.get(pk=self.supply.pk).specs)
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertNotEqual(cat.lead_en, "Admin publication")
        self.assertIn("MCP", [r for r in cat.latest_revision.content["supplies"]
                              if r["pk"] == self.supply.pk][0]["specs"])
