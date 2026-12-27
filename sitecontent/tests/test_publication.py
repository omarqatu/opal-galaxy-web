"""Bulk publication: field-level isolation, draft preservation, binding, idempotence, rollback."""
from __future__ import annotations

import json
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from catalog.models import ProductCategory, Supply
from core.models import FaqItem, HomePage
from sitecontent import engine, operations, proposals, sources
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.permissions import ContentError
from sitecontent.tests.base import ContentTestCase


class Helpers:
    def batch(self, user=None):
        return proposals.create_batch(user or self.publisher, title="TEST batch",
                                      oauth_client=self.oauth_client)["batch_id"]

    def propose(self, batch_id, resource_id, user=None, evidence=False, **kwargs):
        entry = {"resource_id": resource_id, **kwargs}
        result = proposals.propose(user or self.publisher, batch_id=batch_id, changes=[entry],
                                   oauth_client=self.oauth_client)
        self.assertEqual(result["results"][0]["status"], "proposed", result)
        changes = result["results"][0]["changes"]
        if evidence:
            self.source(resource_id, change_ids=[c["change_id"] for c in changes])
        return changes

    def source(self, resource_id, status="verified", change_ids=None, user=None):
        return sources.record_source(
            user or self.publisher, resource_id=resource_id, title="TEST catalogue 2026",
            status=status, document_type="manufacturer_catalogue", pages="4",
            change_ids=change_ids, oauth_client=self.oauth_client)["source"]["source_id"]

    def prepare(self, batch_id, user=None, client=None, **kwargs):
        return operations.prepare_publication(user or self.publisher, batch_id=batch_id,
                                              oauth_client=client or self.oauth_client, **kwargs)

    def execute(self, summary, user=None, client=None, kind="publish"):
        return operations.execute(user or self.publisher, operation_id=summary["operation_id"],
                                  confirmation_reference_given=summary["confirmation_reference"],
                                  kind=kind, oauth_client=client or self.oauth_client)

    def sid(self, supply):
        return f"supply:{supply.category.slug}/{supply.brand.slug}"


class SupplyPublicationTests(Helpers, ContentTestCase):
    def test_one_supply_changes_and_nothing_else_does(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "R32 · Inverter"}, evidence=True)
        summary = self.prepare(batch)
        self.assertEqual(summary["included_count"], 1)
        before_sibling = Supply.objects.get(pk=self.sibling.pk)
        result = self.execute(summary)
        self.assertEqual(result["applied_count"], 1)
        supply = Supply.objects.get(pk=self.supply.pk)
        self.assertEqual(supply.specs, "R32 · Inverter")
        sibling = Supply.objects.get(pk=self.sibling.pk)
        for field in ("models_text", "specs", "pending", "source", "sort_order", "brand_id"):
            self.assertEqual(getattr(sibling, field), getattr(before_sibling, field))
        self.assertEqual(Supply.objects.filter(category=self.cat).count(), 3)
        self.assertEqual(ContentChange.objects.get(uuid=changes[0]["change_id"]).status,
                         ContentChange.PUBLISHED)
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.live_revision_id, result["applied"][0]["live_revision_after"])
        self.assertFalse(cat.has_unpublished_changes)

    def test_child_identities_are_preserved(self):
        ids = sorted(Supply.objects.filter(category=self.cat).values_list("pk", flat=True))
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.9"})
        self.execute(self.prepare(batch))
        self.assertEqual(sorted(Supply.objects.filter(category=self.cat).values_list(
            "pk", flat=True)), ids)

    def test_unrelated_draft_is_preserved_and_carries_the_change(self):
        # An editor has an unpublished draft that changes the sibling brand's row.
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        draft = cat.serializable_data()
        for row in draft["supplies"]:
            if row["pk"] == self.sibling.pk:
                row["specs"] = "DRAFT ONLY specs"
        cat.with_content_json(draft).save_revision(user=self.other_publisher)
        draft_rev = ProductCategory.objects.get(pk=cat.pk).latest_revision_id

        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"specs": "R32 · Inverter"}, evidence=True)
        summary = self.prepare(batch)
        self.assertTrue(summary["draft_preservation"])
        self.execute(summary)

        cat = ProductCategory.objects.get(pk=self.cat.pk)
        # The sibling's draft value did not go live...
        self.assertNotEqual(Supply.objects.get(pk=self.sibling.pk).specs, "DRAFT ONLY specs")
        # ...the draft is still the latest, unpublished revision...
        self.assertTrue(cat.has_unpublished_changes)
        self.assertNotEqual(cat.latest_revision_id, cat.live_revision_id)
        self.assertNotEqual(cat.latest_revision_id, draft_rev)
        rows = {r["pk"]: r for r in cat.latest_revision.content["supplies"]}
        self.assertEqual(rows[self.sibling.pk]["specs"], "DRAFT ONLY specs")
        # ...and it now also contains the published change rather than reverting it.
        self.assertEqual(rows[self.supply.pk]["specs"], "R32 · Inverter")

    def test_draft_changing_the_same_field_is_a_conflict(self):
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        draft = cat.serializable_data()
        for row in draft["supplies"]:
            if row["pk"] == self.supply.pk:
                row["specs"] = "Editor's other specs"
        cat.with_content_json(draft).save_revision(user=self.other_publisher)
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"specs": "R32 · Inverter"}, evidence=True)
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("draft", str(caught.exception))
        self.assertNotEqual(Supply.objects.get(pk=self.supply.pk).specs, "R32 · Inverter")

    def test_live_change_after_proposal_is_a_conflict(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.2"})
        Supply.objects.filter(pk=self.supply.pk).update(source="Changed in admin")
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("changed after", str(caught.exception))

    def test_material_change_after_preparation_refuses_everything(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.2"})
        self.propose(batch, self.sid(self.sibling), values={"source": "TEST p.3"})
        summary = self.prepare(batch)
        Supply.objects.filter(pk=self.sibling.pk).update(source="Edited meanwhile")
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")
        self.assertEqual(ContentOperation.objects.get(uuid=summary["operation_id"]).state,
                         ContentOperation.CANCELLED)

    def test_new_draft_saved_after_preparation_invalidates_the_confirmation(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.2"})
        summary = self.prepare(batch)
        ProductCategory.objects.get(pk=self.cat.pk).save_revision(user=self.other_publisher)
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")

    def test_scheduled_category_is_refused(self):
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        rev = cat.save_revision()
        rev.approved_go_live_at = timezone.now() + timezone.timedelta(days=1)
        rev.save()
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.2"})
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("scheduled", str(caught.exception))

    def test_unpublished_category_is_refused(self):
        # Unpublished in the admin after the proposal was made: the engine refuses it. (Reading or
        # proposing for a category that is not live is refused earlier; see the next test.)
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.2"})
        ProductCategory.objects.filter(pk=self.cat.pk).update(live=False)
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("not live", str(caught.exception))


class BulkTests(Helpers, ContentTestCase):
    def test_multiple_products_brands_and_shared_parent_with_exclusion(self):
        batch = self.batch()
        cat1 = self.categories[1]
        s_other_cat = Supply.objects.get(category=cat1, brand=self.brands[0])
        for supply in (self.supply, self.sibling, s_other_cat):
            self.propose(batch, self.sid(supply), values={"source": f"TEST {supply.pk}"})
        summary = self.prepare(batch, exclude_categories=[cat1.slug])
        self.assertEqual(summary["included_count"], 2)
        self.assertEqual(summary["excluded_count"], 1)
        self.assertEqual(summary["excluded"][0]["code"], "excluded_by_request")
        self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, f"TEST {self.supply.pk}")
        self.assertEqual(Supply.objects.get(pk=self.sibling.pk).source, f"TEST {self.sibling.pk}")
        self.assertEqual(Supply.objects.get(pk=s_other_cat.pk).source, "TEST catalogue p.1")
        # The excluded change stays a proposal.
        self.assertEqual(ContentChange.objects.filter(status="proposed").count(), 1)
        # Both changes on one category were published as ONE revision.
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        self.assertEqual(cat.revisions.count(), 2)

    def test_selected_subset_only(self):
        batch = self.batch()
        a = self.propose(batch, self.sid(self.supply), values={"source": "A"})[0]
        self.propose(batch, self.sid(self.sibling), values={"source": "B"})
        summary = self.prepare(batch, include_change_ids=[a["change_id"]])
        self.assertEqual(summary["included_count"], 1)
        self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.sibling.pk).source, "TEST catalogue p.1")

    def test_duplicate_execution_returns_the_stored_result(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "Once"})
        summary = self.prepare(batch)
        first = self.execute(summary)
        revisions = ProductCategory.objects.get(pk=self.cat.pk).revisions.count()
        second = self.execute(summary)
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["applied"], first["applied"])
        self.assertEqual(ProductCategory.objects.get(pk=self.cat.pk).revisions.count(), revisions)
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertEqual(op.items.count(), 1)

    def test_expired_confirmation_is_refused(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "Late"})
        summary = self.prepare(batch)
        ContentOperation.objects.filter(uuid=summary["operation_id"]).update(
            expires=timezone.now() - timezone.timedelta(seconds=1))
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("expired", str(caught.exception))
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")

    def test_wrong_confirmation_reference(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        summary = self.prepare(batch)
        with self.assertRaises(ContentError):
            operations.execute(self.publisher, operation_id=summary["operation_id"],
                               confirmation_reference_given="000000000000", kind="publish",
                               oauth_client=self.oauth_client)

    def test_cross_user_and_cross_client_execution_refused(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        summary = self.prepare(batch)
        with self.assertRaises(ContentError):
            self.execute(summary, user=self.other_publisher)
        with self.assertRaises(ContentError):
            self.execute(summary, client=self.other_client)
        with self.assertRaises(ContentError):  # cross-operation: a publication is not a restore
            self.execute(summary, user=self.restorer, kind="restore")
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")

    def test_revoked_permission_after_preparation(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        summary = self.prepare(batch)
        from sitecontent.tests.base import perm
        self.publisher.user_permissions.remove(perm("sitecontent.publish_content"))
        from django.contrib.auth.models import User
        user = User.objects.get(pk=self.publisher.pk)
        with self.assertRaises(ContentError):
            self.execute(summary, user=user)

    def test_revoked_native_permission_after_preparation(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        summary = self.prepare(batch)
        from django.contrib.auth.models import User
        from sitecontent.tests.base import perm
        self.publisher.user_permissions.remove(perm("catalog.publish_productcategory"))
        user = User.objects.get(pk=self.publisher.pk)
        with self.assertRaises(ContentError):
            self.execute(summary, user=user)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")

    def test_mid_operation_failure_rolls_back_every_boundary(self):
        batch = self.batch()
        cat1 = self.categories[1]
        other = Supply.objects.get(category=cat1, brand=self.brands[0])
        self.propose(batch, self.sid(self.supply), values={"source": "First"})
        self.propose(batch, self.sid(other), values={"source": "Second"})
        summary = self.prepare(batch)
        real = engine._apply_revisioned
        calls = []

        def failing(user, obj, patches):
            calls.append(obj.pk)
            if len(calls) == 2:
                raise RuntimeError("simulated failure on the second category")
            return real(user, obj, patches)

        revisions_before = ProductCategory.objects.get(pk=self.cat.pk).revisions.count()
        with mock.patch.object(engine, "_apply_revisioned", failing):
            with self.assertRaises(ContentError):
                self.execute(summary)
        self.assertEqual(len(calls), 2)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")
        self.assertEqual(Supply.objects.get(pk=other.pk).source, "TEST catalogue p.1")
        self.assertEqual(ProductCategory.objects.get(pk=self.cat.pk).revisions.count(),
                         revisions_before)
        op = ContentOperation.objects.get(uuid=summary["operation_id"])
        self.assertEqual(op.state, ContentOperation.FAILED)
        self.assertEqual(op.items.count(), 0)

    def test_unknown_policy_fails_closed(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        for policy in ("autonomous_publishing", "manual_review", "nonsense"):
            with override_settings(OPAL_CONTENT_PUBLISHING_POLICY=policy):
                with self.assertRaises(ContentError):
                    self.prepare(batch)

    def test_policy_change_after_preparation_fails_closed(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "X"})
        summary = self.prepare(batch)
        with override_settings(OPAL_CONTENT_PUBLISHING_POLICY="autonomous_publishing"):
            with self.assertRaises(ContentError):
                self.execute(summary)


class EvidenceTests(Helpers, ContentTestCase):
    def test_material_model_change_without_evidence_is_excluded(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply),
                     model_groups=[{"heading": "Outdoor", "items": ["ZX9999A"]}])
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("source", str(caught.exception))

    def test_material_change_with_verified_evidence_publishes(self):
        batch = self.batch()
        change = self.propose(batch, self.sid(self.supply),
                              model_groups=[{"heading": "Outdoor", "items": ["ZX9999A"]}])[0]
        self.source(self.sid(self.supply), change_ids=[change["change_id"]])
        summary = self.prepare(batch)
        self.assertEqual(summary["included"][0]["source_references"].__len__(), 1)
        self.execute(summary)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).models_text, "Outdoor: ZX9999A")

    def test_requires_confirmation_or_conflicting_evidence_blocks(self):
        for status in ("requires_confirmation", "conflicting"):
            batch = self.batch()
            change = self.propose(batch, self.sid(self.supply), values={"specs": f"7,000 BTU/h {status}"})[0]
            self.source(self.sid(self.supply), status=status, change_ids=[change["change_id"]])
            with self.assertRaises(ContentError):
                self.prepare(batch)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).specs,
                         "9,000 – 24,000 BTU/h\nR32 · Inverter")

    def test_layout_only_change_needs_no_evidence(self):
        Supply.objects.filter(pk=self.supply.pk).update(models_text="ZX0000A ·ZX0001A")
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        cat.save_revision().publish()
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"models_text": "ZX0000A · ZX0001A"})
        self.execute(self.prepare(batch))
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).models_text, "ZX0000A · ZX0001A")

    def test_hiding_specs_needs_no_evidence_but_revealing_does(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"pending": True})
        self.execute(self.prepare(batch))
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"pending": False})
        with self.assertRaises(ContentError):
            self.prepare(batch)

    def test_legacy_rows_without_sources_do_not_block_editorial_fixes(self):
        Supply.objects.filter(pk=self.supply.pk).update(source="")
        batch = self.batch()
        self.propose(batch, f"category:{self.cat.slug}", values={"lead_en": "TEST new lead"})
        self.propose(batch, self.sid(self.supply), values={"source_type": "official_site"})
        summary = self.prepare(batch)
        self.assertEqual(summary["included_count"], 2)

    def test_source_history_is_kept_when_superseded(self):
        first = self.source(self.sid(self.supply), status="conflicting")
        second = sources.record_source(self.publisher, resource_id=self.sid(self.supply),
                                       title="TEST newer catalogue", status="verified",
                                       supersedes=first)["source"]
        self.assertEqual(TechnicalSource.objects.get(reference=first).status, "superseded")
        self.assertEqual(TechnicalSource.objects.get(reference=first).title,
                         "TEST catalogue 2026")
        listed = sources.list_sources(self.viewer, resource_id=self.sid(self.supply))
        self.assertEqual(listed["total"], 2)
        self.assertEqual(second["supersedes"], first)

    def test_source_validation(self):
        with self.assertRaises(ContentError):
            sources.record_source(self.publisher, resource_id=self.sid(self.supply), title="x",
                                  status="verified", document_type="brochure")
        with self.assertRaises(ContentError):
            sources.record_source(self.publisher, resource_id=self.sid(self.supply), title="x",
                                  status="superseded")
        with self.assertRaises(ContentError):
            sources.record_source(self.publisher, resource_id=self.sid(self.supply),
                                  title="x" * 301, status="verified")
        with self.assertRaises(ContentError):
            sources.record_source(self.publisher, resource_id=self.sid(self.supply), title="x",
                                  status="verified", url="javascript:alert(1)")
        many = [sources.record_source(self.publisher, resource_id=self.sid(self.supply),
                                      title=f"TEST doc {n}", status="partially_verified")
                for n in range(3)]
        self.assertEqual(len(many), 3)
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")


class FaqPublicationTests(Helpers, ContentTestCase):
    def home_draft(self, change):
        home = HomePage.objects.get(pk=self.home.pk)
        content = home.serializable_data()
        change(content)
        home.with_content_json(content).save_revision(user=self.other_publisher)

    def test_add_faq_unfeatured_preserving_home_draft(self):
        self.home_draft(lambda c: c.update({"hero_lead_en": "DRAFT hero lead"}))
        batch = self.batch()
        added = proposals.add_faq(self.publisher, batch_id=batch, question_en="TEST new?",
                                  question_ar="سؤال جديد؟", answer_en="TEST yes.",
                                  answer_ar="نعم.", oauth_client=self.oauth_client)
        self.assertEqual(len(added["public_locations_after_publication"]), 2)  # FAQ page only
        self.execute(self.prepare(batch))
        faq = FaqItem.objects.get(question_en="TEST new?")
        self.assertFalse(faq.featured)
        self.assertEqual(faq.sort_order, 3)
        home = HomePage.objects.get(pk=self.home.pk)
        self.assertNotIn(faq, home.home_faqs())
        self.assertEqual(home.hero_lead_en, "")  # the draft did not go live
        self.assertTrue(home.has_unpublished_changes)
        draft = home.latest_revision.content
        self.assertEqual(draft["hero_lead_en"], "DRAFT hero lead")
        self.assertIn(faq.pk, [row["pk"] for row in draft["faqs"]])
        self.assertEqual(FaqItem.objects.filter(page=home).count(), 4)

    def test_feature_reorder_and_edit(self):
        batch = self.batch()
        f0, f1, f2 = self.faqs
        self.propose(batch, f"faq:{f2.pk}", values={"featured": True,
                                                    "answer_ar": "إجابة محدثة."})
        proposals.reorder_faq(self.publisher, batch_id=batch,
                              faq_ids=[f"faq:{f2.pk}", f"faq:{f0.pk}", f"faq:{f1.pk}"])
        self.execute(self.prepare(batch))
        order = list(FaqItem.objects.filter(page=self.home).order_by("sort_order")
                     .values_list("pk", flat=True))
        self.assertEqual(order, [f2.pk, f0.pk, f1.pk])
        self.assertTrue(FaqItem.objects.get(pk=f2.pk).featured)
        home = HomePage.objects.get(pk=self.home.pk)
        self.assertEqual([f.pk for f in home.home_faqs()], [f2.pk, f0.pk])

    def test_reorder_needs_every_id_and_never_positions(self):
        batch = self.batch()
        with self.assertRaises(ContentError):
            proposals.reorder_faq(self.publisher, batch_id=batch, faq_ids=["1", "2"])
        with self.assertRaises(ContentError):
            proposals.reorder_faq(self.publisher, batch_id=batch, faq_ids=["third"])

    def test_locked_home_page_is_refused(self):
        batch = self.batch()
        self.propose(batch, f"faq:{self.faqs[1].pk}", values={"featured": True})
        HomePage.objects.filter(pk=self.home.pk).update(locked=True, locked_by=self.other_publisher,
                                                        locked_at=timezone.now())
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("locked", str(caught.exception))

    def test_workflow_in_progress_is_refused(self):
        batch = self.batch()
        self.propose(batch, f"faq:{self.faqs[1].pk}", values={"featured": True})
        with mock.patch.object(HomePage, "workflow_in_progress", new=True):
            with self.assertRaises(ContentError) as caught:
                self.prepare(batch)
        self.assertIn("workflow", str(caught.exception))


class WorkingHoursTests(Helpers, ContentTestCase):
    def test_update_hours_and_holiday_note(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": "working_day:thursday", "values": {"closes_at": "14:00"}},
            {"resource_id": "working_hours", "values": {
                "working_hours_note_en": "Closed on 2 December (TEST).",
                "working_hours_note_ar": "مغلق يوم 2 ديسمبر (اختبار)."}}])
        self.assertEqual(result["accepted"], 2)
        warnings = " ".join(result["results"][0]["warnings"] + result["results"][1]["warnings"])
        self.assertIn("summary", warnings)
        self.assertIn("no automatic expiry", warnings)
        self.execute(self.prepare(batch))
        from core.models import ContactNumbers, WorkingHours
        contact = ContactNumbers.objects.get(pk=self.contact.pk)
        self.assertEqual(WorkingHours.objects.get(settings=contact, weekday=5).closes_at.hour, 14)
        self.assertEqual(contact.working_hours_note_en, "Closed on 2 December (TEST).")
        self.assertEqual(contact.call_number, "971500000000")
        self.assertTrue(contact.summary_needs_review)
        self.assertEqual(WorkingHours.objects.filter(settings=contact).count(), 7)

    def test_invalid_schedule_and_closed_day(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": "working_day:monday", "values": {"closes_at": "07:00"}},
            {"resource_id": "working_day:friday", "values": {"opens_at": "09:00"}},
            {"resource_id": "working_day:sunday", "values": {"is_closed": True, "opens_at": None,
                                                              "closes_at": None}}])
        statuses = [r["status"] for r in result["results"]]
        self.assertEqual(statuses, ["rejected", "rejected", "proposed"])

    def test_protected_contact_fields_are_refused(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": "working_hours", "values": {"call_number": "971511111111"}},
            {"resource_id": "working_hours", "values": {"email": "x@example.com"}},
            {"resource_id": "working_hours", "values": {"google_maps_url": "https://x.test"}}])
        self.assertEqual(result["rejected"], 3)
        self.assertIn("protected", result["results"][0]["error"])

    def test_concurrent_settings_modification_is_detected(self):
        batch = self.batch()
        self.propose(batch, "working_hours", values={"hours_short_en": "Sat – Thu 9 – 17"})
        summary = self.prepare(batch)
        from core.models import ContactNumbers
        ContactNumbers.objects.filter(pk=self.contact.pk).update(hours_short_en="Edited")
        with self.assertRaises(ContentError):
            self.execute(summary)
        self.assertEqual(ContactNumbers.objects.get(pk=self.contact.pk).hours_short_en, "Edited")

    def test_holiday_note_and_summary_bilingual(self):
        batch = self.batch()
        self.propose(batch, "working_hours", values={"hours_short_en": "Sat – Thu 9:00 – 17:00",
                                                     "hours_short_ar": "السبت – الخميس 9:00 – 17:00"})
        self.execute(self.prepare(batch))
        from core.models import ContactNumbers
        contact = ContactNumbers.objects.get(pk=self.contact.pk)
        self.assertEqual(contact.hours_short_ar, "السبت – الخميس 9:00 – 17:00")
        self.assertFalse(contact.summary_needs_review)


class RestorationTests(Helpers, ContentTestCase):
    def publish_two(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "New A", "specs": "R32"},
                     evidence=True)
        self.propose(batch, f"faq:{self.faqs[1].pk}", values={"answer_en": "TEST new answer."})
        return self.execute(self.prepare(batch))

    def prepare_restore(self, op, **kwargs):
        return operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                              oauth_client=self.oauth_client, **kwargs)

    def test_full_restoration(self):
        op = self.publish_two()
        summary = self.prepare_restore(op)
        self.assertEqual(summary["included_count"], 3)
        result = self.execute(summary, user=self.restorer, kind="restore")
        self.assertEqual(result["restores"], op["reference"])
        supply = Supply.objects.get(pk=self.supply.pk)
        self.assertEqual((supply.source, supply.specs),
                         ("TEST catalogue p.1", "9,000 – 24,000 BTU/h\nR32 · Inverter"))
        self.assertEqual(FaqItem.objects.get(pk=self.faqs[1].pk).answer_en, "Test answer 1.")
        # History kept: both operations exist, the original is unchanged.
        original = ContentOperation.objects.get(uuid=op["operation_id"])
        self.assertEqual(original.items.count(), 3)
        self.assertEqual(original.restorations.count(), 1)

    def test_field_level_restoration(self):
        op = self.publish_two()
        summary = self.prepare_restore(op, fields=["source"])
        self.assertEqual(summary["included_count"], 1)
        self.execute(summary, user=self.restorer, kind="restore")
        supply = Supply.objects.get(pk=self.supply.pk)
        self.assertEqual(supply.source, "TEST catalogue p.1")
        self.assertEqual(supply.specs, "R32")

    def test_subsequent_edit_is_never_overwritten(self):
        op = self.publish_two()
        Supply.objects.filter(pk=self.supply.pk).update(source="Newer edit")
        summary = self.prepare_restore(op, resource_ids=[self.sid(self.supply)])
        codes = {e["field"]: e["code"] for e in summary["excluded"]}
        self.assertEqual(codes, {"source": "live_changed"})
        self.execute(summary, user=self.restorer, kind="restore")
        supply = Supply.objects.get(pk=self.supply.pk)
        self.assertEqual(supply.source, "Newer edit")
        self.assertEqual(supply.specs, "9,000 – 24,000 BTU/h\nR32 · Inverter")

    def test_restoration_rejected_when_everything_conflicts(self):
        op = self.publish_two()
        Supply.objects.filter(pk=self.supply.pk).update(source="Newer", specs="Newer")
        FaqItem.objects.filter(pk=self.faqs[1].pk).update(answer_en="Newer")
        with self.assertRaises(ContentError) as caught:
            self.prepare_restore(op)
        self.assertIn("changed after", str(caught.exception))

    def test_duplicate_restoration_and_publisher_without_restore(self):
        op = self.publish_two()
        summary = self.prepare_restore(op)
        self.execute(summary, user=self.restorer, kind="restore")
        again = self.execute(summary, user=self.restorer, kind="restore")
        self.assertTrue(again["idempotent_replay"])
        with self.assertRaises(ContentError):
            operations.prepare_restoration(self.publisher, operation_id=op["operation_id"])

    def test_created_faq_is_not_deleted_by_restoration(self):
        batch = self.batch()
        proposals.add_faq(self.publisher, batch_id=batch, question_en="TEST q?",
                          answer_en="TEST a.")
        op = self.execute(self.prepare(batch))
        with self.assertRaises(ContentError) as caught:
            self.prepare_restore(op)
        self.assertIn("not supported", str(caught.exception))
        self.assertTrue(FaqItem.objects.filter(question_en="TEST q?").exists())

    def test_restore_preserves_unrelated_changes(self):
        op = self.publish_two()
        batch = self.batch()
        self.propose(batch, self.sid(self.sibling), values={"source": "Later unrelated"})
        self.execute(self.prepare(batch))
        self.execute(self.prepare_restore(op), user=self.restorer, kind="restore")
        self.assertEqual(Supply.objects.get(pk=self.sibling.pk).source, "Later unrelated")


class SummaryContentTests(Helpers, ContentTestCase):
    def test_summary_names_everything_a_person_must_hear(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"specs": "R32 · Inverter"}, evidence=True)
        summary = self.prepare(batch)
        item = summary["included"][0]
        for key in ("before", "after", "public_locations", "source_references", "rendering"):
            self.assertIn(key, item)
        for key in ("operation_id", "confirmation_reference", "expires_at", "excluded",
                    "baseline", "expected_impact", "boundaries"):
            self.assertIn(key, summary)
        json.dumps(summary)  # serialisable


class IntegrityGuardTests(Helpers, ContentTestCase):
    """The after-write checks are defence in depth: they fire only if the engine itself writes
    more than it was asked to. These tests inject exactly that bug and expect the guard to stop
    the publication with nothing changed."""

    def test_a_write_to_an_unselected_catalogue_row_is_caught(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.42"})
        summary = self.prepare(batch)
        real = engine._apply_to_content
        sibling_pk = self.sibling.pk

        def leaky(content, patches, **kwargs):
            real(content, patches, **kwargs)
            for row in content.get("supplies", []):
                if row["pk"] == sibling_pk:
                    row["source"] = "Leaked into a sibling"

        with mock.patch.object(engine, "_apply_to_content", side_effect=leaky):
            with self.assertRaises(ContentError) as caught:
                self.execute(summary)
        self.assertIn("not selected", str(caught.exception))
        self.assertEqual(Supply.objects.get(pk=sibling_pk).source, "TEST catalogue p.1")
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST catalogue p.1")

    def test_a_write_to_an_unselected_settings_field_is_caught(self):
        from core.models import ContactNumbers
        batch = self.batch()
        self.propose(batch, "working_hours", values={"working_hours_note_en": "TEST note"})
        summary = self.prepare(batch)
        real_clean = ContactNumbers.clean

        def leaky_clean(obj):
            real_clean(obj)
            obj.hours_short_en = "Leaked"

        with mock.patch.object(ContactNumbers, "clean", leaky_clean):
            with self.assertRaises(ContentError) as caught:
                self.execute(summary)
        self.assertIn("not selected", str(caught.exception))
        contact = ContactNumbers.objects.get(pk=self.contact.pk)
        self.assertEqual(contact.hours_short_en, "Sat – Thu 8:00 – 18:00")
        self.assertEqual(contact.working_hours_note_en, "")

    def test_protected_fields_are_named_as_protected(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": "working_hours", "values": {"call_number": "971599999999"}},
            {"resource_id": self.sid(self.supply), "values": {"brand": 3}}],
            oauth_client=self.oauth_client)
        for entry in result["results"]:
            self.assertEqual(entry["status"], "rejected")
            self.assertIn("protected", entry["error"])


class ReviewFindingTests(Helpers, ContentTestCase):
    """Regression tests for the independent review passes."""

    def test_a_change_withdrawn_after_preparation_is_not_published(self):
        batch = self.batch()
        changes = self.propose(batch, "brand:testbrand0", values={"line_en": "Withdrawn"})
        summary = self.prepare(batch)
        proposals.review_batch(self.publisher, batch_id=batch,
                               withdraw_change_ids=[changes[0]["change_id"]])
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("withdrawn", str(caught.exception))
        from catalog.models import Brand
        self.assertEqual(Brand.objects.get(slug="testbrand0").line_en, "Line 0")
        self.assertEqual(ContentChange.objects.get(uuid=changes[0]["change_id"]).status,
                         ContentChange.WITHDRAWN)

    def test_editors_see_only_their_own_batches_and_operations(self):
        from django.contrib.auth.models import User
        from sitecontent.tests.base import perm
        other_editor = User.objects.create_user("editor2", password="x")
        for p in ("sitecontent.view_content", "sitecontent.propose_content"):
            other_editor.user_permissions.add(perm(p))
        other_editor = User.objects.get(pk=other_editor.pk)
        theirs = self.batch(user=self.editor)
        with self.assertRaises(ContentError):
            proposals.get_batch(other_editor, theirs)
        with self.assertRaises(ContentError):
            operations.history(other_editor, batch_id=theirs)
        batch = self.batch()
        self.propose(batch, "brand:testbrand0", values={"line_en": "X"})
        summary = self.prepare(batch)
        self.execute(summary)
        with self.assertRaises(ContentError):
            operations.history(self.viewer, operation_id=summary["operation_id"])
        listing = operations.history(self.viewer)
        self.assertEqual(listing["operations"], [])
        self.assertEqual(listing["recent_batches"], [])
        by_resource = operations.history(self.viewer, resource_id="brand:testbrand0")
        self.assertIsNone(by_resource["items"][0]["by"])
        # Publishers review everyone's work.
        self.assertEqual(operations.history(self.other_publisher, operation_id=summary[
            "operation_id"])["operation"]["by"], "publisher")
        from sitecontent import audit
        with self.assertRaises(ContentError):
            audit.audit(self.viewer, operation_id=summary["operation_id"])

    def test_sources_hide_who_recorded_them_from_non_publishers(self):
        self.source(self.sid(self.supply))
        listed = sources.list_sources(self.viewer, resource_id=self.sid(self.supply))
        self.assertIsNone(listed["sources"][0]["recorded_by"])
        self.assertEqual(listed["total"], 1)
        listed = sources.list_sources(self.other_publisher, resource_id=self.sid(self.supply))
        self.assertEqual(listed["sources"][0]["recorded_by"], "publisher")

    def test_unpublished_and_restricted_pages_are_not_readable(self):
        from wagtail.models import PageViewRestriction
        from sitecontent import resources
        self.service.unpublish()
        with self.assertRaises(ContentError):
            resources.resolve(f"page:{self.service.pk}")
        self.service.save_revision().publish()
        PageViewRestriction.objects.create(page=self.faq_page, restriction_type="password",
                                           password="x")
        with self.assertRaises(ContentError):
            resources.resolve(f"page:{self.faq_page.pk}")
        ids = [i["object_id"] for i in resources.list_resources("page_content")["items"]]
        self.assertNotIn(self.faq_page.pk, ids)

    def test_unpublished_category_is_not_readable(self):
        from sitecontent import resources
        ProductCategory.objects.filter(pk=self.cat.pk).update(live=False)
        with self.assertRaises(ContentError):
            resources.resolve(self.sid(self.supply))
        listed = resources.list_resources("supply", page_size=100)
        self.assertFalse(any(i["resource_id"].startswith(f"supply:{self.cat.slug}/")
                             for i in listed["items"]))

    def test_a_legal_page_renamed_stays_out_of_reach(self):
        from core.models import ContentPage
        from sitecontent import resources
        terms = ContentPage(title="Terms", slug="our-small-print", kind="text",
                            title_en="Terms and conditions")
        self.home.add_child(instance=terms)
        terms.save_revision().publish()
        with self.assertRaises(ContentError):
            resources.resolve(f"page:{terms.pk}")

    def test_a_page_that_becomes_legal_after_the_proposal_is_refused_at_preparation(self):
        batch = self.batch()
        self.propose(batch, f"page:{self.faq_page.pk}", values={"lead_en": "New lead"})
        from core.models import ContentPage
        ContentPage.objects.filter(pk=self.faq_page.pk).update(title_en="Privacy notice")
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("Legal", str(caught.exception))

    @override_settings(OPAL_CONTENT_FORBIDDEN_TERMS=["Forbiddenname"])
    def test_forbidden_terms_are_refused_and_audited(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": f"faq:{self.faqs[0].pk}",
             "values": {"answer_en": "Founded by FORBIDDENNAME in 2000."}}],
            oauth_client=self.oauth_client)
        self.assertEqual(result["results"][0]["status"], "rejected")
        self.assertNotIn("FORBIDDENNAME", result["results"][0]["error"])
        with self.assertRaises(ContentError):
            proposals.add_faq(self.publisher, batch_id=batch, question_en="Who is Forbiddenname?",
                              answer_en="x", oauth_client=self.oauth_client)
        FaqItem.objects.filter(pk=self.faqs[1].pk).update(answer_en="forbiddenname said so")
        from sitecontent import audit
        found = audit.audit(self.viewer, scope="all")["findings"]
        self.assertIn((f"faq:{self.faqs[1].pk}", "forbidden_term"),
                      {(f["resource_id"], f["code"]) for f in found})

    def test_the_summary_carries_labels_warnings_and_positions(self):
        batch = self.batch(user=self.editor)
        proposals.propose(self.editor, batch_id=batch, changes=[
            {"resource_id": "working_hours", "values": {"working_hours_note_ar": "Closed"}}],
            oauth_client=self.oauth_client)
        proposals.reorder_faq(self.editor, batch_id=batch,
                              faq_ids=[f"faq:{f.pk}" for f in reversed(self.faqs)],
                              oauth_client=self.oauth_client)
        summary = self.prepare(batch)  # a publisher prepares the editor's batch
        note = [i for i in summary["included"] if i["field"] == "working_hours_note_ar"][0]
        self.assertEqual(note["label"], "Working hours")
        self.assertTrue(any("Arabic" in w for w in note["warnings"]))
        self.assertTrue(any("expires" in w for w in note["warnings"]))
        moves = [i for i in summary["included"] if i["field"] == "sort_order"]
        first = [m for m in moves if m["resource_id"] == f"faq:{self.faqs[0].pk}"][0]
        self.assertEqual((first["position_before"], first["position_after"]), (1, 3))
        self.assertEqual(first["label"], self.faqs[0].question_en)

    def test_one_sided_and_clearing_edits_are_warned(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": f"faq:{self.faqs[0].pk}", "values": {"answer_en": "New answer."}},
            {"resource_id": f"faq:{self.faqs[1].pk}", "values": {"answer_ar": ""}}],
            oauth_client=self.oauth_client)
        warnings = [r["warnings"] for r in result["results"]]
        self.assertTrue(any("answer_ar" in w for w in warnings[0]), warnings)
        self.assertTrue(any("emptied" in w for w in warnings[1]), warnings)

    def test_audit_orders_by_severity_and_filters(self):
        from sitecontent import audit
        Supply.objects.filter(pk=self.supply.pk).update(models_text="ZX1·ZX2")
        Supply.objects.filter(category=self.cat).exclude(pk=self.supply.pk).update(pending=True)
        result = audit.audit(self.viewer, scope="all")
        severities = [f["severity"] for f in result["findings"]]
        self.assertEqual(severities, sorted(severities, key=audit.SEVERITY_ORDER.get))
        errors = audit.audit(self.viewer, scope="all", min_severity="error")
        self.assertTrue(errors["findings"])
        self.assertTrue(all(f["severity"] == "error" for f in errors["findings"]))


class DataIntegrityFindingTests(Helpers, ContentTestCase):
    def test_the_first_faq_can_be_added_to_an_empty_collection(self):
        home = HomePage.objects.get(pk=self.home.pk)
        home.faqs = []
        home.save_revision().publish()
        self.assertEqual(FaqItem.objects.count(), 0)
        batch = self.batch()
        proposals.add_faq(self.publisher, batch_id=batch, question_en="First TEST question?",
                          answer_en="Yes.", question_ar="سؤال؟", answer_ar="نعم.",
                          oauth_client=self.oauth_client)
        result = self.execute(self.prepare(batch))
        self.assertEqual(result["applied_count"], 1)
        self.assertEqual(FaqItem.objects.get().question_en, "First TEST question?")

    def test_a_created_faq_keeps_its_live_position_in_the_preserved_draft(self):
        home = HomePage.objects.get(pk=self.home.pk)
        draft = home.serializable_data()
        draft["faqs"] = [r for r in draft["faqs"] if r["pk"] != self.faqs[1].pk]  # draft drops one
        draft["faqs"].append({"pk": None, "question_en": "Draft-only question", "sort_order": 9,
                              "question_ar": "", "answer_en": "x", "answer_ar": "",
                              "featured": False})
        home.with_content_json(draft).save_revision(user=self.other_publisher)
        batch = self.batch()
        proposals.add_faq(self.publisher, batch_id=batch, question_en="Added TEST question?",
                          answer_en="Yes.", question_ar="سؤال؟", answer_ar="نعم.",
                          oauth_client=self.oauth_client)
        try:
            self.execute(self.prepare(batch))
        except ContentError as problem:
            # A draft that removes an FAQ does not block adding one; anything else is a bug.
            self.fail(str(problem))
        live = FaqItem.objects.get(question_en="Added TEST question?")
        rows = HomePage.objects.get(pk=self.home.pk).latest_revision.content["faqs"]
        in_draft = [r for r in rows if r.get("pk") == live.pk]
        self.assertEqual(len(in_draft), 1)
        self.assertEqual(in_draft[0]["sort_order"], live.sort_order)

    def test_a_reorder_is_published_whole_or_not_at_all(self):
        batch = self.batch()
        proposals.reorder_faq(self.publisher, batch_id=batch,
                              faq_ids=[f"faq:{f.pk}" for f in reversed(self.faqs)],
                              oauth_client=self.oauth_client)
        moves = ContentChange.objects.filter(field="sort_order", status=ContentChange.PROPOSED)
        self.assertGreater(moves.count(), 1)
        one = moves.first()
        summary_error = None
        try:
            summary = self.prepare(batch, exclude_change_ids=[str(one.uuid)])
        except ContentError as problem:
            summary_error = str(problem)
            summary = None
        if summary is not None:
            self.assertFalse([i for i in summary["included"] if i["field"] == "sort_order"])
        else:
            self.assertIn("reorder", summary_error)
        before = list(FaqItem.objects.order_by("pk").values_list("sort_order", flat=True))
        self.assertEqual(before, [0, 1, 2])

    def test_a_field_missing_from_an_old_draft_is_not_a_conflict(self):
        cat = ProductCategory.objects.get(pk=self.cat.pk)
        draft = cat.serializable_data()
        for row in draft["supplies"]:
            if row["pk"] == self.supply.pk:
                del row["source"]  # as if the field had been added after the draft was saved
        cat.with_content_json(draft).save_revision(user=self.other_publisher)
        revision = ProductCategory.objects.get(pk=self.cat.pk).latest_revision
        content = revision.content
        for row in content["supplies"]:
            row.pop("source", None) if row["pk"] == self.supply.pk else None
        revision.content = content
        revision.save(update_fields=["content"])
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.77"})
        summary = self.prepare(batch)
        self.assertEqual(summary["included_count"], 1)
