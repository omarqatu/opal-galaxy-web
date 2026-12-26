"""Pre-merge hardening round: one class per review finding, each test written to fail first."""
from __future__ import annotations

from django.test import override_settings

from catalog.models import Brand, Supply
from core.models import FaqItem, WorkingHours
from sitecontent import formatting, operations, proposals, sources
from sitecontent.models import ContentChange, ContentOperation, TechnicalSource
from sitecontent.permissions import ContentError
from sitecontent.tests.base import ContentTestCase
from sitecontent.tests.test_publication import Helpers


def brand_line(slug="testbrand0"):
    return Brand.objects.get(slug=slug).line_en


class BrandHelpers(Helpers):
    def three_brand_changes(self, batch, user=None):
        ids = []
        for n in range(3):
            ids += [c["change_id"] for c in self.propose(
                batch, f"brand:testbrand{n}", user=user, values={"line_en": f"New line {n}"})]
        return ids


# ------------------------------------------------------------ 2. superseded confirmations
class SupersededConfirmationTests(BrandHelpers, ContentTestCase):
    def test_a_replaced_selection_cannot_be_executed_and_the_new_one_can(self):
        batch = self.batch()
        a, b, c = self.three_brand_changes(batch)
        first = self.prepare(batch)
        second = self.prepare(batch, include_change_ids=[a, b])
        self.assertEqual(second["supersedes"], [first["reference"]])
        with self.assertRaises(ContentError) as caught:
            self.execute(first)
        self.assertIn("Superseded by " + second["reference"], str(caught.exception))
        self.assertEqual([brand_line(f"testbrand{n}") for n in range(3)],
                         ["Line 0", "Line 1", "Line 2"])  # nothing of the old one applied
        self.execute(second)
        self.assertEqual([brand_line(f"testbrand{n}") for n in range(3)],
                         ["New line 0", "New line 1", "Line 2"])
        old = ContentOperation.objects.get(uuid=first["operation_id"])
        self.assertEqual(old.state, ContentOperation.CANCELLED)  # kept on record, not deleted

    def test_a_failed_replacement_also_retires_the_old_confirmation(self):
        batch = self.batch()
        a, b, c = self.three_brand_changes(batch)
        first = self.prepare(batch)
        Brand.objects.filter(slug="testbrand0").update(line_en="Edited in the admin")
        with self.assertRaises(ContentError):  # A alone is now stale: nothing to publish
            self.prepare(batch, include_change_ids=[a])
        with self.assertRaises(ContentError) as caught:
            self.execute(first)
        self.assertIn("Superseded", str(caught.exception))
        self.assertEqual(brand_line("testbrand1"), "Line 1")

    def test_another_publisher_does_not_supersede(self):
        batch = self.batch(user=self.editor)
        self.three_brand_changes(batch, user=self.editor)
        mine = self.prepare(batch)
        self.prepare(batch, user=self.other_publisher)
        self.assertEqual(ContentOperation.objects.get(uuid=mine["operation_id"]).state,
                         ContentOperation.PREPARED)
        self.execute(mine)

    def test_another_connection_does_not_supersede(self):
        batch = self.batch()
        self.three_brand_changes(batch)
        through_claude = self.prepare(batch)
        self.prepare(batch, client=self.other_client)
        self.execute(through_claude)
        self.assertEqual(brand_line(), "New line 0")

    def test_another_batch_does_not_supersede(self):
        first_batch, second_batch = self.batch(), self.batch()
        self.propose(first_batch, "brand:testbrand0", values={"line_en": "From batch one"})
        self.propose(second_batch, "brand:testbrand1", values={"line_en": "From batch two"})
        one = self.prepare(first_batch)
        self.prepare(second_batch)
        self.execute(one)
        self.assertEqual(brand_line(), "From batch one")

    def test_an_executed_operation_still_replays_after_a_later_preparation(self):
        batch = self.batch()
        self.propose(batch, "brand:testbrand0", values={"line_en": "Published"})
        done = self.prepare(batch)
        self.execute(done)
        self.propose(batch, "brand:testbrand1", values={"line_en": "Later"})
        self.prepare(batch)
        replay = self.execute(done)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(ContentOperation.objects.get(uuid=done["operation_id"]).state,
                         ContentOperation.EXECUTED)

    def test_a_replaced_restoration_cannot_be_executed(self):
        batch = self.batch(user=self.restorer)
        self.propose(batch, "brand:testbrand0", user=self.restorer, values={"line_en": "X"})
        self.propose(batch, "brand:testbrand1", user=self.restorer, values={"line_en": "Y"})
        op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)
        full = operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                              oauth_client=self.oauth_client)
        part = operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                              resource_ids=["brand:testbrand0"],
                                              oauth_client=self.oauth_client)
        with self.assertRaises(ContentError):
            self.execute(full, user=self.restorer, kind="restore")
        self.execute(part, user=self.restorer, kind="restore")
        self.assertEqual((brand_line(), brand_line("testbrand1")), ("Line 0", "Y"))


# ------------------------------------------------------------ 3. reverting a proposal
class RevertingProposalTests(BrandHelpers, ContentTestCase):
    def proposed(self, batch, field="line_en"):
        return list(ContentChange.objects.filter(batch__uuid=batch, field=field,
                                                 status=ContentChange.PROPOSED))

    def submit(self, batch, values, resource="brand:testbrand0"):
        return proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": resource, "values": values}], oauth_client=self.oauth_client)

    def test_a_b_a_withdraws_the_pending_proposal(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B"})
        result = self.submit(batch, {"line_en": "Line 0"})
        self.assertEqual(result["results"][0]["status"], "withdrawn")
        self.assertEqual(self.proposed(batch), [])
        history = ContentChange.objects.filter(batch__uuid=batch, field="line_en")
        self.assertEqual([c.status for c in history], [ContentChange.WITHDRAWN])  # kept
        with self.assertRaises(ContentError):
            self.prepare(batch)
        self.assertEqual(brand_line(), "Line 0")

    def test_a_b_c_replaces(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B"})
        self.submit(batch, {"line_en": "C"})
        self.assertEqual([c.proposed_value for c in self.proposed(batch)], ["C"])

    def test_a_b_b_leaves_exactly_one_proposal(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B"})
        self.submit(batch, {"line_en": "B"})
        self.assertEqual([c.proposed_value for c in self.proposed(batch)], ["B"])

    def test_no_change_without_a_pending_proposal_is_reported_unchanged(self):
        batch = self.batch()
        result = self.submit(batch, {"line_en": "Line 0"})
        self.assertEqual(result["results"][0]["status"], "unchanged")

    def test_a_live_change_after_the_proposal_is_not_overwritten(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B"})
        Brand.objects.filter(slug="testbrand0").update(line_en="C")  # edited in the admin
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("changed after", str(caught.exception))
        # Submitting the new live value withdraws the stale proposal.
        self.assertEqual(self.submit(batch, {"line_en": "C"})["results"][0]["status"],
                         "withdrawn")
        self.assertEqual(self.proposed(batch), [])

    def test_only_the_reverted_field_is_withdrawn(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B", "about_en": "About B"})
        self.submit(batch, {"line_en": "Line 0"})
        self.assertEqual(self.proposed(batch), [])
        self.assertEqual([c.proposed_value for c in self.proposed(batch, "about_en")],
                         ["About B"])

    def test_another_batch_is_not_affected(self):
        mine, theirs = self.batch(), self.batch()
        self.submit(theirs, {"line_en": "Theirs"})
        self.submit(mine, {"line_en": "B"})
        self.submit(mine, {"line_en": "Line 0"})
        self.assertEqual([c.proposed_value for c in self.proposed(theirs)], ["Theirs"])

    def test_withdrawal_after_preparation_cancels_the_confirmation(self):
        batch = self.batch()
        self.submit(batch, {"line_en": "B"})
        summary = self.prepare(batch)
        self.submit(batch, {"line_en": "Line 0"})
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("withdrawn", str(caught.exception))
        self.assertEqual(brand_line(), "Line 0")

    def test_moving_an_faq_back_withdraws_its_earlier_move(self):
        batch = self.batch()
        ids = [f"faq:{f.pk}" for f in self.faqs]
        proposals.reorder_faq(self.publisher, batch_id=batch, faq_ids=list(reversed(ids)),
                              oauth_client=self.oauth_client)
        proposals.reorder_faq(self.publisher, batch_id=batch, faq_ids=ids,
                              oauth_client=self.oauth_client)
        self.assertFalse(ContentChange.objects.filter(batch__uuid=batch, field="sort_order",
                                                      status=ContentChange.PROPOSED).exists())


# ------------------------------------------------------------ 4. the final candidate
class FinalCandidateTests(BrandHelpers, ContentTestCase):
    def setUp(self):
        Supply.objects.filter(pk=self.supply.pk).update(nominal_tons_min="2.00",
                                                        nominal_tons_max="5.00")

    def tonnage(self):
        row = Supply.objects.get(pk=self.supply.pk)
        return str(row.nominal_tons_min), str(row.nominal_tons_max)

    def range_changes(self, batch, evidence=True, minimum="6", maximum="10"):
        changes = self.propose(batch, self.sid(self.supply), evidence=evidence, values={
            "nominal_tons_min": minimum, "nominal_tons_max": maximum})
        return {c["field"]: c["change_id"] for c in changes}

    def test_publishing_one_end_of_a_valid_range_is_refused(self):
        batch = self.batch()
        ids = self.range_changes(batch)
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch, include_change_ids=[ids["nominal_tons_min"]])
        self.assertIn("greater than", str(caught.exception))
        self.assertEqual(self.tonnage(), ("2.00", "5.00"))

    def test_excluding_the_other_end_is_refused(self):
        batch = self.batch()
        ids = self.range_changes(batch)
        with self.assertRaises(ContentError):
            self.prepare(batch, exclude_change_ids=[ids["nominal_tons_max"]])

    def test_an_end_excluded_for_missing_evidence_takes_the_other_with_it(self):
        batch = self.batch()
        ids = self.range_changes(batch, evidence=False)
        sources.record_source(self.publisher, resource_id=self.sid(self.supply), title="TEST",
                              status="verified", applies_to_field="nominal_tons_min",
                              change_ids=[ids["nominal_tons_min"]],
                              oauth_client=self.oauth_client)
        self.propose(batch, "brand:testbrand0", values={"line_en": "Independent"})
        summary = self.prepare(batch)
        codes = {e["field"]: e["code"] for e in summary["excluded"]}
        self.assertEqual(codes, {"nominal_tons_max": "evidence_required",
                                 "nominal_tons_min": "invalid_result"})
        self.execute(summary)
        self.assertEqual(self.tonnage(), ("2.00", "5.00"))
        self.assertEqual(brand_line(), "Independent")

    def test_an_exclusion_decided_after_the_engine_check_is_followed_to_a_clean_selection(self):
        """Exclusions decided outside the engine's own pass (here a forbidden term on one end of
        the range) can leave the other end alone; the selection is re-checked until clean."""
        from unittest import mock
        from sitecontent import engine
        batch = self.batch()
        self.range_changes(batch)
        self.propose(batch, "brand:testbrand0", values={"line_en": "Independent"})

        def flag_max(patches):
            return [engine.PatchProblem(p, "forbidden_term", "TEST") for p in patches
                    if p["field"] == "nominal_tons_max"]

        with mock.patch.object(operations, "_forbidden_problems", flag_max):
            summary = self.prepare(batch)
        codes = {e["field"]: e["code"] for e in summary["excluded"]}
        self.assertEqual(codes, {"nominal_tons_max": "forbidden_term",
                                 "nominal_tons_min": "invalid_result"})

    def test_the_whole_valid_range_publishes(self):
        batch = self.batch()
        self.range_changes(batch)
        self.execute(self.prepare(batch))
        self.assertEqual(self.tonnage(), ("6.00", "10.00"))

    def test_a_live_sibling_change_between_preparation_and_execution_is_caught(self):
        batch = self.batch()
        self.range_changes(batch, minimum="2", maximum="4")  # only max actually changes
        summary = self.prepare(batch)
        Supply.objects.filter(pk=self.supply.pk).update(nominal_tons_min="4.50")  # the admin
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertIn("greater than", str(caught.exception))
        self.assertEqual(self.tonnage(), ("4.50", "5.00"))

    def test_selective_restoration_cannot_produce_an_invalid_range(self):
        batch = self.batch(user=self.restorer)
        self.propose(batch, self.sid(self.supply), user=self.restorer, evidence=True, values={
            "nominal_tons_min": "6", "nominal_tons_max": "10"})
        op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)
        with self.assertRaises(ContentError) as caught:
            operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                           fields=["nominal_tons_max"],
                                           oauth_client=self.oauth_client)
        self.assertIn("greater than", str(caught.exception))
        self.assertEqual(self.tonnage(), ("6.00", "10.00"))

    def test_half_of_a_shift_change_is_refused(self):
        batch = self.batch()
        changes = self.propose(batch, "working_day:saturday",
                               values={"opens_at": "20:00", "closes_at": "22:00"})
        opens = [c["change_id"] for c in changes if c["field"] == "opens_at"]
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch, include_change_ids=opens)
        self.assertIn("day would be invalid", str(caught.exception))
        day = WorkingHours.objects.get(settings=self.contact, weekday=0)
        self.assertEqual(day.opens_at.hour, 8)

    def test_an_independent_partial_publication_is_allowed(self):
        batch = self.batch()
        changes = self.propose(batch, "brand:testbrand0",
                               values={"line_en": "Only this", "about_en": "Not this"})
        line = [c["change_id"] for c in changes if c["field"] == "line_en"]
        self.execute(self.prepare(batch, include_change_ids=line))
        brand = Brand.objects.get(slug="testbrand0")
        self.assertEqual((brand.line_en, brand.about_en), ("Only this", ""))

    def test_legacy_errors_already_live_do_not_block_an_unrelated_fix(self):
        Supply.objects.filter(pk=self.supply.pk).update(nominal_tons_min="9.00")  # 9 > 5 already
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"source": "TEST p.9"})
        self.execute(self.prepare(batch))
        self.assertEqual(Supply.objects.get(pk=self.supply.pk).source, "TEST p.9")


# ------------------------------------------------------------ 5. selections
class SelectionTests(BrandHelpers, ContentTestCase):
    def setUp(self):
        batch = self.batch(user=self.restorer)
        self.propose(batch, "brand:testbrand0", user=self.restorer,
                     values={"line_en": "X", "about_en": "About X"})
        self.propose(batch, "brand:testbrand1", user=self.restorer, values={"line_en": "Y"})
        self.op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)

    def restore(self, **kwargs):
        return operations.prepare_restoration(self.restorer, operation_id=self.op["operation_id"],
                                              oauth_client=self.oauth_client, **kwargs)

    def test_omitted_filters_mean_the_full_operation_and_say_so(self):
        summary = self.restore()
        self.assertEqual(summary["included_count"], 3)
        self.assertEqual(summary["restoration_scope"]["requested"], "full")
        self.assertTrue(summary["restoration_scope"]["complete"])

    def test_empty_lists_are_refused(self):
        for kwargs in ({"resource_ids": []}, {"fields": []}, {"resource_ids": [], "fields": []}):
            with self.assertRaises(ContentError, msg=kwargs) as caught:
                self.restore(**kwargs)
            self.assertIn("empty list", str(caught.exception))
        self.assertFalse(ContentOperation.objects.filter(operation="restore").exists())

    def test_unknown_and_mixed_selections_are_refused(self):
        for kwargs in ({"resource_ids": ["brand:nope"]}, {"fields": ["about_ar"]},
                       {"resource_ids": ["brand:testbrand0", "brand:nope"]},
                       {"resource_ids": "brand:testbrand0"}, {"fields": [3]}):
            with self.assertRaises(ContentError, msg=kwargs):
                self.restore(**kwargs)

    def test_a_selection_matching_nothing_is_refused(self):
        with self.assertRaises(ContentError):
            self.restore(resource_ids=["brand:testbrand1"], fields=["about_en"])

    def test_a_combined_selection_restores_exactly_that(self):
        summary = self.restore(resource_ids=["brand:testbrand0"], fields=["line_en"])
        self.assertEqual([(i["resource_id"], i["field"]) for i in summary["included"]],
                         [("brand:testbrand0", "line_en")])
        self.assertEqual(summary["restoration_scope"]["requested"], "partial")
        self.assertFalse(summary["restoration_scope"]["complete"])

    def test_publication_exclusions_naming_nothing_are_refused(self):
        batch = self.batch()
        self.propose(batch, "brand:testbrand2", values={"line_en": "Z"})
        for kwargs in ({"exclude_change_ids": ["00000000-0000-0000-0000-000000000000"]},
                       {"exclude_brands": ["no-such-brand"]},
                       {"exclude_categories": ["no-such-category"]},
                       {"exclude_resource_types": ["nonsense"]},
                       {"exclude_change_ids": "not a list"}, {"include_change_ids": []}):
            with self.assertRaises(ContentError, msg=kwargs):
                self.prepare(batch, **kwargs)
        self.assertEqual(self.prepare(batch, exclude_change_ids=[])["included_count"], 1)

    def test_malformed_selection_through_json_rpc(self):
        access = self.token(self.restorer)
        text = self.fails(access, "opal_content_prepare_restoration",
                          operation_id=self.op["operation_id"], resource_ids=[])
        self.assertIn("resource_ids", text)
        text = self.fails(access, "opal_content_prepare_restoration",
                          operation_id=self.op["operation_id"], fields="line_en")
        self.assertIn("fields", text)


# ------------------------------------------------------------ 6. evidence boundaries
class EvidenceBoundaryTests(Helpers, ContentTestCase):
    def test_a_source_for_models_does_not_authorise_capacity_changes(self):
        batch = self.batch()
        models_source = sources.record_source(
            self.publisher, resource_id=self.sid(self.supply), title="TEST models list",
            status="verified", applies_to_field="models_text",
            oauth_client=self.oauth_client)["source"]["source_id"]
        result = proposals.propose(self.publisher, batch_id=batch, changes=[{
            "resource_id": self.sid(self.supply), "source_ids": [models_source],
            "values": {"specs": "12,000 BTU/h\nR32", "nominal_tons_min": "1",
                       "nominal_tons_max": "2", "models_text": "Outdoor: ZX9"}}],
            oauth_client=self.oauth_client)
        linked = {c["field"]: c["source_references"] for c in result["results"][0]["changes"]}
        self.assertEqual(linked["models_text"], [models_source])
        self.assertEqual(linked["specs"], [])
        with self.assertRaises(ContentError):  # the source cannot be pushed onto them later
            proposals.review_batch(self.publisher, batch_id=batch,
                                   link_source_ids=[models_source],
                                   link_to_change_ids=[c["change_id"] for c in result[
                                       "results"][0]["changes"] if c["field"] == "specs"])
        summary = self.prepare(batch)
        self.assertEqual([i["field"] for i in summary["included"]], ["models_text"])
        self.assertEqual({e["field"] for e in summary["excluded"]},
                         {"specs", "nominal_tons_min", "nominal_tons_max"})

    def test_a_field_specific_source_linked_to_another_field_is_not_evidence(self):
        """Even when such a link exists (made before this rule, or directly in the database)."""
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "12,000 BTU/h"})
        models_source = TechnicalSource.objects.create(
            supply=self.supply, category_slug=self.cat.slug, brand_slug="testbrand0",
            title="TEST models list", status=TechnicalSource.VERIFIED,
            applies_to_field="models_text")
        ContentChange.objects.get(uuid=changes[0]["change_id"]).sources.add(models_source)
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("another field", str(caught.exception))

    def test_a_field_specific_source_cannot_be_linked_to_another_field_at_recording(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "R410A"})
        with self.assertRaises(ContentError):
            sources.record_source(self.publisher, resource_id=self.sid(self.supply),
                                  title="TEST", status="verified",
                                  applies_to_field="models_text",
                                  change_ids=[changes[0]["change_id"]],
                                  oauth_client=self.oauth_client)

    def test_a_whole_entry_source_covers_every_field(self):
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), evidence=True,
                     values={"specs": "12,000 BTU/h", "models_text": "Outdoor: ZX9"})
        self.assertEqual(self.prepare(batch)["included_count"], 2)

    def test_partial_evidence_is_never_silent(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "12,000 BTU/h"})
        self.source(self.sid(self.supply), status="partially_verified",
                    change_ids=[changes[0]["change_id"]])
        item = self.prepare(batch)["included"][0]
        self.assertTrue(any("partially verified" in w for w in item["warnings"]))

    def test_a_source_disconnected_from_its_entry_no_longer_counts(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "12,000 BTU/h"},
                               evidence=True)
        TechnicalSource.objects.filter(changes__uuid=changes[0]["change_id"]).update(supply=None)
        with self.assertRaises(ContentError):
            self.prepare(batch)

    def test_a_conflicting_source_for_another_field_does_not_block(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "12,000 BTU/h"},
                               evidence=True)
        sources.record_source(self.publisher, resource_id=self.sid(self.supply), title="TEST",
                              status="conflicting", applies_to_field="models_text",
                              oauth_client=self.oauth_client)
        self.assertEqual(self.prepare(batch)["included_count"], 1)
        conflicting = sources.record_source(
            self.publisher, resource_id=self.sid(self.supply), title="TEST", status="conflicting",
            change_ids=[changes[0]["change_id"]], oauth_client=self.oauth_client)
        self.assertTrue(conflicting)
        with self.assertRaises(ContentError):
            self.prepare(batch)

    def test_evidence_changed_after_preparation_cancels(self):
        batch = self.batch()
        changes = self.propose(batch, self.sid(self.supply), values={"specs": "12,000 BTU/h"},
                               evidence=True)
        summary = self.prepare(batch)
        TechnicalSource.objects.filter(changes__uuid=changes[0]["change_id"]).update(
            status=TechnicalSource.SUPERSEDED)
        with self.assertRaises(ContentError):
            self.execute(summary)


# ------------------------------------------------------------ 7. material changes
class MaterialChangeTests(Helpers, ContentTestCase):
    MATERIAL = [("Operating temperature: -10 °C", "Operating temperature: 10 °C"),
                ("≤ 55 °C", "≥ 55 °C"), ("± 2 °C", "2 °C"), ("5%", "5"),
                ("ABC-123", "ABC123"), ("ABC/123", "ABC-123"), ("ABC 123", "ABC123"),
                ("abc-123", "ABC-123"), ("1.5 kW", "15 kW"), ("2.5 m²", "2.5 m2"),
                ("220-240V/1Ph/50Hz", "380-415V/3Ph/50Hz"), ("9,000 – 24,000", "9,000"),
                ("R410A", "R32"), ("<50 dB", ">50 dB"), ("ZX1 · ZX2", "ZX2 · ZX1")]
    LAYOUT = [("Outdoor: ZX1 · ZX2", "Outdoor:  ZX1  ·  ZX2"),
              ("9,000 BTU/h\nR32", "9,000 BTU/h · R32"),
              ("ZX1, ZX2", "ZX1 · ZX2"), ("R32 \n Inverter", "R32\nInverter")]

    def test_meaningful_differences_are_material(self):
        for before, after in self.MATERIAL:
            self.assertNotEqual(formatting.material_tokens(before),
                                formatting.material_tokens(after), (before, after))

    def test_layout_only_differences_are_not(self):
        for before, after in self.LAYOUT:
            self.assertEqual(formatting.material_tokens(before),
                             formatting.material_tokens(after), (before, after))

    def test_a_sign_change_cannot_use_the_formatting_exemption(self):
        Supply.objects.filter(pk=self.supply.pk).update(specs="Operating range -10 °C to 46 °C")
        batch = self.batch()
        self.propose(batch, self.sid(self.supply),
                     values={"specs": "Operating range 10 °C to 46 °C"})
        with self.assertRaises(ContentError) as caught:
            self.prepare(batch)
        self.assertIn("technical claim", str(caught.exception))

    def test_a_pure_reformat_still_needs_no_source(self):
        Supply.objects.filter(pk=self.supply.pk).update(specs="9,000 BTU/h\nR32 · Inverter")
        batch = self.batch()
        self.propose(batch, self.sid(self.supply), values={"specs": "9,000 BTU/h · R32 · Inverter"})
        self.assertEqual(self.prepare(batch)["included_count"], 1)


# ------------------------------------------------------------ 9. restoration and history
class RestorationHistoryTests(BrandHelpers, ContentTestCase):
    def published(self):
        batch = self.batch(user=self.restorer)
        self.propose(batch, self.sid(self.supply), user=self.restorer, evidence=True,
                     values={"source": "B", "specs": "R32 · TEST"})
        return self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)

    def test_a_value_changed_and_changed_back_is_restorable_and_the_history_is_shown(self):
        op = self.published()
        from catalog.models import ProductCategory
        for value in ("C", "B"):  # admin edits: B -> C -> B, each published
            cat = ProductCategory.objects.get(pk=self.cat.pk)
            for row in cat.supplies.all():
                if row.pk == self.supply.pk:
                    row.source = value
            cat.save_revision().publish()
        summary = operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                                 fields=["source"],
                                                 oauth_client=self.oauth_client)
        self.assertEqual(summary["included_count"], 1)
        self.assertEqual(len(summary["intervening_publications"]), 1)
        self.execute(summary, user=self.restorer, kind="restore")
        row = Supply.objects.get(pk=self.supply.pk)
        self.assertEqual((row.source, row.specs), ("TEST catalogue p.1", "R32 · TEST"))

    def test_a_restoration_with_a_created_faq_is_not_complete(self):
        batch = self.batch(user=self.restorer)
        proposals.add_faq(self.restorer, batch_id=batch, question_en="New TEST?", answer_en="A",
                          question_ar="س؟", answer_ar="ج", oauth_client=self.oauth_client)
        self.propose(batch, "brand:testbrand0", user=self.restorer, values={"line_en": "Z"})
        op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)
        summary = operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                                 oauth_client=self.oauth_client)
        self.assertFalse(summary["restoration_scope"]["complete"])
        self.assertIn("not a complete restoration", summary["restoration_scope"]["note"])
        self.assertEqual([e["code"] for e in summary["excluded"]], ["not_restorable"])
        result = self.execute(summary, user=self.restorer, kind="restore")
        self.assertEqual(result["applied_count"], 1)
        self.assertTrue(FaqItem.objects.filter(question_en="New TEST?").exists())
        original = ContentOperation.objects.get(uuid=op["operation_id"])
        self.assertEqual(original.items.count(), 2)  # history traceable

    def test_evidence_references_stay_on_the_record(self):
        op = self.published()
        items = ContentOperation.objects.get(uuid=op["operation_id"]).items.all()
        self.assertTrue(all(i.source_references for i in items if i.field == "specs"))


# ------------------------------------------------------------ 10. forbidden terms
@override_settings(OPAL_CONTENT_FORBIDDEN_TERMS=["Restrictedname"])
class ForbiddenTermExecutionTests(BrandHelpers, ContentTestCase):
    def test_a_term_configured_after_preparation_blocks_execution(self):
        batch = self.batch()
        with override_settings(OPAL_CONTENT_FORBIDDEN_TERMS=[]):
            self.propose(batch, "brand:testbrand0", values={"line_en": "By Restrictedname"})
            summary = self.prepare(batch)
        with self.assertRaises(ContentError) as caught:
            self.execute(summary)
        self.assertNotIn("Restrictedname", str(caught.exception))
        self.assertEqual(brand_line(), "Line 0")

    def test_restoring_an_old_value_with_the_term_is_refused(self):
        Brand.objects.filter(slug="testbrand0").update(line_en="Founded by Restrictedname")
        batch = self.batch(user=self.restorer)
        self.propose(batch, "brand:testbrand0", user=self.restorer, values={"line_en": "Clean"})
        op = self.execute(self.prepare(batch, user=self.restorer), user=self.restorer)
        with self.assertRaises(ContentError) as caught:
            operations.prepare_restoration(self.restorer, operation_id=op["operation_id"],
                                           oauth_client=self.oauth_client)
        self.assertNotIn("Restrictedname", str(caught.exception))
        self.assertEqual(brand_line(), "Clean")

    def test_the_terms_are_not_exposed(self):
        access = self.token(self.viewer)
        response = self.rpc("tools/list", access=access)
        self.assertNotIn("Restrictedname", response.content.decode())
        capabilities = self.call(access, "opal_content_capabilities")
        self.assertNotIn("Restrictedname", capabilities.content.decode())


# ------------------------------------------------------------ 11. scope consistency
class ScopeConsistencyTests(BrandHelpers, ContentTestCase):
    def test_contact_details_are_not_editable(self):
        batch = self.batch()
        for field in ("call_number", "whatsapp_number", "email", "address_en", "map_url"):
            result = proposals.propose(self.publisher, batch_id=batch, changes=[
                {"resource_id": "working_hours", "values": {field: "x"}}],
                oauth_client=self.oauth_client)
            self.assertEqual(result["results"][0]["status"], "rejected", field)

    def test_a_holiday_note_warns_that_it_never_expires(self):
        batch = self.batch()
        result = proposals.propose(self.publisher, batch_id=batch, changes=[
            {"resource_id": "working_hours", "values": {"working_hours_note_en": "Closed Eid"}}],
            oauth_client=self.oauth_client)
        self.assertTrue(any("no automatic expiry" in w for w in result["results"][0]["warnings"]))

    def test_a_truncated_audit_says_it_is_incomplete(self):
        from sitecontent import audit
        with self.settings():
            original = audit.MAX_FINDINGS
            audit.MAX_FINDINGS = 1
            try:
                Supply.objects.update(models_text="ZX1·ZX2")
                result = audit.audit(self.viewer, scope="all")
            finally:
                audit.MAX_FINDINGS = original
        self.assertTrue(result["truncated"])
        self.assertFalse(result["complete"])
        self.assertIn("not complete", result["truncation_note"])
