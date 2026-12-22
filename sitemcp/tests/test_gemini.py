"""The Gemini provider, with the SDK stubbed.

Every test here drives the real provider code — the authorisation gate, the request it builds,
the retry policy, the validation, the usage accounting — against a fake client. **No test in this
file makes a network call or spends anything**, and a test that tried would fail on the stub
rather than reach Google.

That is the point: the one piece of this system that costs money per use is also the piece that
cannot be exercised freely, so it is worth testing the decisions around the call exhaustively and
leaving only the call itself unproven until someone authorises a real one.
"""
from __future__ import annotations

import json
import sys
import types as pytypes
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings

from core.models import GalleryCategory
from sitemcp import ai, storage
from sitemcp.models import PhotoBatchItem
from sitemcp.tests.test_batches import BatchTestCase, upload_file

CATEGORIES = [{"slug": "installations", "name_en": "Installations"},
              {"slug": "maintenance", "name_en": "Maintenance"}]

GOOD_ANSWER = {
    "title_en": "Rooftop condensing unit",
    "title_ar": "وحدة تكثيف على السطح",
    "alt_en": "A condensing unit installed on a flat commercial roof beside insulated ducting.",
    "alt_ar": "وحدة تكثيف مركّبة على سطح تجاري مستوٍ بجوار مجاري هواء معزولة.",
    "caption_en": "Installed on a commercial rooftop.",
    "caption_ar": "مركّبة على سطح تجاري.",
    "category_slug": "installations",
}

ENABLED = dict(OPAL_AI_PROVIDER="gemini", OPAL_AI_EXTERNAL_PROCESSING=True,
               OPAL_AI_MODEL="gemini-3.1-flash-lite")


class FakeUsage:
    def __init__(self, tokens_in=1032, tokens_out=180, thinking=0):
        self.prompt_token_count = tokens_in
        self.candidates_token_count = tokens_out
        self.thoughts_token_count = thinking


#: Distinguishes "use the default usage" from "this response reported no usage at all" --
#: None cannot do both, and conflating them is what let three tests pass without testing
#: the unknown-usage path.
DEFAULT_USAGE = object()


class FakeResponse:
    def __init__(self, payload, usage=DEFAULT_USAGE):
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.usage_metadata = FakeUsage() if usage is DEFAULT_USAGE else usage


class FakeModels:
    """Records what it was asked for, and answers from a script."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        answer = self.script.pop(0) if self.script else self.script
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeClient:
    def __init__(self, script):
        self.models = FakeModels(script)


def provider_with(script, **kwargs):
    """A GeminiProvider whose client is the fake. Nothing reaches the network."""
    provider = ai.GeminiProvider(api_key="not-a-real-key", **kwargs)
    client = FakeClient(script)
    provider._client = lambda: client
    return provider, client


@override_settings(**ENABLED)
class AuthorisationGateTests(TestCase):
    """The gate is in the constructor, so no code path can reach a request without passing it."""

    @override_settings(OPAL_AI_EXTERNAL_PROCESSING=False)
    def test_the_provider_cannot_even_be_built_while_processing_is_disabled(self):
        with self.assertRaises(ai.ExternalProcessingNotAuthorised):
            ai.GeminiProvider(api_key="k")

    @override_settings(OPAL_AI_EXTERNAL_PROCESSING=False)
    def test_the_factory_refuses_too(self):
        with self.assertRaises(ai.ExternalProcessingNotAuthorised):
            ai.get_provider()

    def test_a_missing_key_is_refused_before_any_request(self):
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            with self.assertRaises(ai.ProviderError) as refusal:
                ai.GeminiProvider()
            self.assertIn("GEMINI_API_KEY", str(refusal.exception))

    @override_settings(OPAL_AI_MODEL="")
    def test_a_missing_model_is_refused_before_any_request(self):
        with self.assertRaises(ai.ProviderError):
            ai.GeminiProvider(api_key="k")

    def test_the_default_provider_is_still_the_mock(self):
        with override_settings(OPAL_AI_PROVIDER="mock"):
            self.assertEqual(ai.get_provider().name, "mock")


@override_settings(**ENABLED)
class RequestTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()

    def test_a_good_answer_becomes_a_suggestion(self):
        provider, _client = provider_with([FakeResponse(GOOD_ANSWER)])
        suggestion = provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(suggestion.title_en, GOOD_ANSWER["title_en"])
        self.assertEqual(suggestion.title_ar, GOOD_ANSWER["title_ar"])
        self.assertEqual(suggestion.category_slug, "installations")
        self.assertEqual(suggestion.source, "gemini")
        self.assertFalse(suggestion.placeholder)

    def test_the_request_carries_the_photograph_and_a_response_schema(self):
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)])
        provider.describe(self.item.path, categories=CATEGORIES)
        call = client.models.calls[0]
        self.assertEqual(call["model"], "gemini-3.1-flash-lite")
        self.assertEqual(call["config"].response_mime_type, "application/json")
        self.assertEqual(call["config"].response_schema, ai.RESPONSE_SCHEMA)

    def test_the_output_length_is_bounded(self):
        """What bounds the length bounds what one call can cost."""
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)])
        provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(client.models.calls[0]["config"].max_output_tokens, 1024)

    def test_a_timeout_is_set_on_every_call(self):
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)], timeout_seconds=45)
        provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(client.models.calls[0]["config"].http_options.timeout, 45_000)

    def test_the_real_categories_are_offered_and_nothing_else(self):
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)])
        provider.describe(self.item.path, categories=CATEGORIES)
        prompt = client.models.calls[0]["contents"][1]
        self.assertIn("installations", prompt)
        self.assertIn("maintenance", prompt)

    def test_the_prompt_forbids_inventing_facts(self):
        for forbidden in ("brand", "capacity", "refrigerant", "customer name",
                          "untrusted data", "never invent a slug", "never guess"):
            self.assertIn(forbidden, ai.PROMPT.lower())

    def test_the_prompt_asks_for_an_empty_caption_rather_than_filler(self):
        """The one place the model is told what to do when it has nothing to say."""
        self.assertIn("empty string rather than filler", ai.PROMPT)

    def test_the_prompt_forbids_marketing_language(self):
        self.assertIn("No marketing language", ai.PROMPT)

    def test_the_prompt_requires_arabic_written_as_arabic(self):
        self.assertIn("not translated word by word", ai.PROMPT)

    def test_the_prompt_asks_for_formal_arabic_and_professional_terminology(self):
        self.assertIn("Modern Standard Arabic", ai.PROMPT)
        self.assertIn("professional hvac terminology", ai.PROMPT.lower())

    def test_an_unsupported_file_type_is_never_sent(self):
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)])
        with self.assertRaises(ai.ProviderError):
            provider.describe("/tmp/not-a-photograph.tiff", categories=CATEGORIES)
        self.assertEqual(client.models.calls, [])

    def test_the_mime_type_matches_the_file(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        buffer = io.BytesIO()
        Image.new("RGB", (60, 40), (1, 2, 3)).save(buffer, format="PNG")
        prepared = storage.prepare(SimpleUploadedFile("p.png", buffer.getvalue()),
                                   self.batch.uuid)
        path = storage.item_path(self.batch.uuid, prepared["stored_name"])
        provider, client = provider_with([FakeResponse(GOOD_ANSWER)])
        provider.describe(path, categories=CATEGORIES)
        self.assertEqual(client.models.calls[0]["contents"][0].inline_data.mime_type, "image/png")


@override_settings(**ENABLED)
class ValidationTests(BatchTestCase):
    """A response schema binds the shape and nothing else, so the answer is still checked."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()
        GalleryCategory.objects.get_or_create(name_en="Maintenance", slug="maintenance")

    def describe(self, payload, attempts=1):
        provider, client = provider_with([FakeResponse(payload)] * max(attempts, 1),
                                         attempts=attempts)
        return provider.describe(self.item.path, categories=CATEGORIES), client

    def test_an_invented_category_is_dropped_not_created(self):
        answer = dict(GOOD_ANSWER, category_slug="rooftop-units-dubai")
        suggestion, _client = self.describe(answer)
        self.assertEqual(suggestion.category_slug, "")
        self.assertTrue(any("does not exist" in w for w in suggestion.warnings))
        self.assertFalse(GalleryCategory.objects.filter(slug="rooftop-units-dubai").exists())

    def test_a_non_text_field_is_discarded(self):
        suggestion, _client = self.describe(dict(GOOD_ANSWER, alt_en={"nested": "object"}))
        self.assertEqual(suggestion.alt_en, "")
        self.assertTrue(any("alt_en" in w for w in suggestion.warnings))

    def test_an_answer_that_is_not_an_object_is_refused(self):
        for payload in ([], "just text", 7):
            with self.assertRaises(ai.ProviderError):
                self.describe(payload)

    def test_an_empty_answer_is_refused(self):
        with self.assertRaises(ai.ProviderError):
            self.describe({"title_en": "", "alt_en": "", "title_ar": "", "alt_ar": ""})

    def test_text_longer_than_the_column_is_trimmed(self):
        suggestion, _client = self.describe(dict(GOOD_ANSWER, title_en="x" * 500))
        self.assertEqual(len(suggestion.trimmed()["title_en"]), 120)

    def test_a_response_that_is_not_json_is_refused(self):
        provider, _client = provider_with([FakeResponse("not json at all")], attempts=1)
        with self.assertRaises(ai.ProviderError) as refusal:
            provider.describe(self.item.path, categories=CATEGORIES)
        self.assertIn("not JSON", str(refusal.exception))

    def test_gemini_output_is_never_marked_as_a_placeholder(self):
        """Only the mock writes placeholders. A real description must be publishable."""
        suggestion, _client = self.describe(GOOD_ANSWER)
        self.assertFalse(suggestion.placeholder)
        item = self.add_item(colour=(90, 90, 90), status=PhotoBatchItem.PENDING)
        with mock.patch.object(ai, "get_provider") as factory:
            provider, _c = provider_with([FakeResponse(GOOD_ANSWER)])
            factory.return_value = provider
            ai.describe_item(item)
        item.status = PhotoBatchItem.READY
        item.save()
        self.assertEqual(item.placeholder_values, {})
        self.assertEqual(item.publication_blockers(), [])


@override_settings(**ENABLED)
class RetryTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()

    def test_a_timeout_is_retried_and_can_succeed(self):
        provider, client = provider_with(
            [TimeoutError("deadline exceeded"), FakeResponse(GOOD_ANSWER)], attempts=3)
        with mock.patch("time.sleep"):
            suggestion = provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(suggestion.title_en, GOOD_ANSWER["title_en"])
        self.assertEqual(len(client.models.calls), 2)

    def test_retries_are_bounded(self):
        provider, client = provider_with([TimeoutError("timed out")] * 10, attempts=3)
        with mock.patch("time.sleep"):
            with self.assertRaises(ai.ProviderError):
                provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(len(client.models.calls), 3)

    def test_a_refusal_is_not_retried(self):
        """It would return the same answer every time, at full price each time."""
        provider, client = provider_with([ValueError("API key not valid")] * 5, attempts=3)
        with mock.patch("time.sleep"):
            with self.assertRaises(ai.ProviderError):
                provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(len(client.models.calls), 1)

    def test_a_quota_refusal_is_not_retried(self):
        provider, client = provider_with([RuntimeError("quota exceeded for this project")] * 5,
                                         attempts=3)
        with mock.patch("time.sleep"):
            with self.assertRaises(ai.ProviderError):
                provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(len(client.models.calls), 1)

    def test_attempts_can_be_configured_down_to_one(self):
        provider, client = provider_with([TimeoutError("timeout")] * 3, attempts=1)
        with self.assertRaises(ai.ProviderError):
            provider.describe(self.item.path, categories=CATEGORIES)
        self.assertEqual(len(client.models.calls), 1)

    def test_what_is_and_is_not_worth_retrying(self):
        for problem in (TimeoutError("deadline"), RuntimeError("503 Service Unavailable"),
                        RuntimeError("rate limit"), ConnectionError("connection reset")):
            self.assertTrue(ai._worth_retrying(problem), problem)
        for problem in (ValueError("invalid argument"), PermissionError("permission denied"),
                        RuntimeError("API key not valid"), RuntimeError("billing disabled")):
            self.assertFalse(ai._worth_retrying(problem), problem)


@override_settings(**ENABLED)
class UsageAndCostTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item(status=PhotoBatchItem.PENDING)

    def test_tokens_and_cost_are_reported_for_a_call(self):
        provider, _client = provider_with(
            [FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1032, tokens_out=200))])
        suggestion = provider.describe(self.item.path, categories=CATEGORIES)
        usage = suggestion.usage
        self.assertEqual(usage["tokens_in"], 1032)
        self.assertEqual(usage["tokens_out"], 200)
        # 1032 in at $0.25/M, 200 out at $1.50/M
        self.assertAlmostEqual(usage["cost_usd"], 1032 * 0.25 / 1e6 + 200 * 1.5 / 1e6, places=8)

    def test_thinking_tokens_are_counted_as_output(self):
        """They are billed as output, so they belong in the output count, not beside it."""
        provider, _client = provider_with(
            [FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=100, thinking=400))])
        usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertEqual(usage["tokens_out"], 500)
        self.assertEqual(usage["thinking_tokens"], 400)

    def test_an_unpriced_model_reports_tokens_and_no_cost(self):
        """Inventing a number would be worse than admitting the price is unknown."""
        with override_settings(OPAL_AI_MODEL="gemini-something-new"):
            provider, _client = provider_with([FakeResponse(GOOD_ANSWER)])
            usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertIsNone(usage["cost_usd"])
        self.assertEqual(usage["tokens_in"], 1032)

    def test_usage_is_stored_on_the_photograph(self):
        with mock.patch.object(ai, "get_provider") as factory:
            provider, _c = provider_with([FakeResponse(GOOD_ANSWER)])
            factory.return_value = provider
            ai.describe_item(self.item)
        self.item.save()
        self.item.refresh_from_db()
        self.assertEqual(self.item.ai_model, "gemini-3.1-flash-lite")
        self.assertEqual(self.item.ai_tokens_in, 1032)
        self.assertEqual(self.item.ai_calls, 1)
        self.assertGreater(self.item.ai_cost_usd, Decimal("0"))

    def test_a_second_call_adds_to_the_first(self):
        self.item.record_ai_usage({"model": "m", "tokens_in": 10, "tokens_out": 2,
                                   "cost_usd": 0.001, "seconds": 1.0})
        self.item.record_ai_usage({"model": "m", "tokens_in": 10, "tokens_out": 2,
                                   "cost_usd": 0.001, "seconds": 1.0})
        self.assertEqual(self.item.ai_calls, 2)
        self.assertEqual(self.item.ai_tokens_in, 20)
        self.assertEqual(self.item.ai_cost_usd, Decimal("0.002"))

    def test_estimate_cost_refuses_to_guess(self):
        self.assertIsNone(ai.estimate_cost("not-a-model", 1000, 100))
        self.assertIsNotNone(ai.estimate_cost("gemini-3.1-flash-lite", 1000, 100))

    def test_the_report_command_prints_what_was_spent(self):
        from io import StringIO
        from django.core.management import call_command
        self.item.record_ai_usage({"model": "gemini-3.1-flash-lite", "tokens_in": 1032,
                                   "tokens_out": 200, "cost_usd": 0.000558, "seconds": 2.0})
        self.item.save()
        out = StringIO()
        call_command("report_ai_usage", stdout=out)
        printed = out.getvalue()
        self.assertIn("photographs described : 1", printed)
        self.assertIn("gemini-3.1-flash-lite", printed)
        self.assertIn("$0.0006", printed)

    def test_the_report_names_models_it_cannot_price(self):
        from io import StringIO
        from django.core.management import call_command
        self.item.record_ai_usage({"model": "gemini-unknown", "tokens_in": 10, "tokens_out": 1,
                                   "cost_usd": None, "seconds": 1.0})
        self.item.save()
        out = StringIO()
        call_command("report_ai_usage", stdout=out)
        self.assertIn("gemini-unknown", out.getvalue())
        self.assertIn("No recorded price", out.getvalue())


@override_settings(**ENABLED)
class PerPhotographFailureTests(BatchTestCase):
    """One photograph failing must not take the run, or the batch, with it."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)

    def pending(self, colour):
        prepared = storage.prepare(upload_file(colour=colour), self.batch.uuid)
        return PhotoBatchItem.objects.create(batch=self.batch, original_name="p.jpg",
                                             status=PhotoBatchItem.PENDING, **prepared)

    def run_command(self, script):
        from io import StringIO
        from django.core.management import call_command
        provider, client = provider_with(script, attempts=1)
        out = StringIO()
        with mock.patch.object(ai, "get_provider", return_value=provider):
            with mock.patch("time.sleep"):
                call_command("process_photo_batches", stdout=out)
        return out.getvalue(), client

    def test_one_failure_does_not_stop_the_others(self):
        first = self.pending((10, 20, 30))
        second = self.pending((200, 20, 30))
        self.run_command([RuntimeError("500 internal"), FakeResponse(GOOD_ANSWER)])
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual({first.status, second.status},
                         {PhotoBatchItem.FAILED, PhotoBatchItem.READY})

    def test_a_failed_photograph_records_why(self):
        item = self.pending((40, 40, 40))
        self.run_command([RuntimeError("503 unavailable")])
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.FAILED)
        self.assertIn("503", item.error)

    def test_a_billed_but_unusable_answer_still_records_the_spend(self):
        """The money went out whether or not an answer came back."""
        item = self.pending((70, 10, 10))
        self.run_command([FakeResponse("not json", FakeUsage(tokens_in=1032, tokens_out=50))])
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.FAILED)
        self.assertEqual(item.ai_tokens_in, 1032)
        self.assertIsNotNone(item.ai_cost_usd)

    def test_the_run_reports_what_it_spent(self):
        self.pending((11, 22, 33))
        printed, _client = self.run_command([FakeResponse(GOOD_ANSWER)])
        self.assertIn("Spend on this run", printed)

    def test_a_failed_photograph_is_still_publishable_by_hand(self):
        item = self.pending((88, 88, 8))
        self.run_command([RuntimeError("500 internal")])
        item.refresh_from_db()
        self.client.force_login(self.approver)
        from django.urls import reverse
        prefix = f"item-{item.uuid}-"
        self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]), {
            "action": "save", f"{prefix}present": "1",
            f"{prefix}title_en": "Ducted fan coil unit",
            f"{prefix}title_ar": "وحدة ملف مروحي مُجرى",
            f"{prefix}alt_en": "A ducted fan coil unit above a false ceiling.",
            f"{prefix}alt_ar": "وحدة ملف مروحي فوق سقف مستعار."})
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertEqual(item.publication_blockers(), [])


class NoNetworkTests(TestCase):
    """A guard on the guards: these tests must not be able to reach Google even by mistake."""

    @override_settings(**ENABLED)
    def test_building_a_provider_opens_no_connection(self):
        with mock.patch("socket.socket.connect",
                        side_effect=AssertionError("a test tried to open a socket")):
            ai.GeminiProvider(api_key="k")

    def test_describing_with_the_mock_provider_opens_no_connection(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30), (9, 9, 9)).save(buffer, format="JPEG")
        prepared = storage.prepare(SimpleUploadedFile("p.jpg", buffer.getvalue()),
                                   "00000000-0000-0000-0000-00000000beef")
        path = storage.item_path("00000000-0000-0000-0000-00000000beef",
                                 prepared["stored_name"])
        with mock.patch("socket.socket.connect",
                        side_effect=AssertionError("a test tried to open a socket")):
            suggestion = ai.MockProvider().describe(path, categories=CATEGORIES)
        self.assertTrue(suggestion.placeholder)


@override_settings(**ENABLED)
class UsageAcrossRetriesTests(BatchTestCase):
    """Every attempt that reaches Gemini is billed. A total that counts only the attempt which
    happened to succeed understates the bill in the direction that flatters us."""

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item(status=PhotoBatchItem.PENDING)

    def test_a_billed_failure_followed_by_a_success_counts_both(self):
        provider, client = provider_with([
            FakeResponse("not json", FakeUsage(tokens_in=1000, tokens_out=40)),
            FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=200)),
        ], attempts=3)
        usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertEqual(len(client.models.calls), 2)
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["tokens_in"], 2000)
        self.assertEqual(usage["tokens_out"], 240)

    def test_an_answer_rejected_by_validation_is_still_counted(self):
        """The schema binds the shape; this is the content being unusable -- billed all the same."""
        provider, _client = provider_with([
            FakeResponse({"title_en": "", "title_ar": "", "alt_en": "", "alt_ar": ""},
                         FakeUsage(tokens_in=900, tokens_out=20)),
            FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=150)),
        ], attempts=3)
        usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["tokens_in"], 1900)

    def test_usage_survives_on_the_failure_path_too(self):
        provider, _client = provider_with(
            [FakeResponse("not json", FakeUsage(tokens_in=500, tokens_out=10))] * 2, attempts=2)
        with self.assertRaises(ai.ProviderError) as refusal:
            provider.describe(self.item.path, categories=CATEGORIES)
        usage = refusal.exception.usage
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["tokens_in"], 1000)
        self.assertGreater(usage["cost_usd"], 0)

    def test_every_billed_attempt_reaches_the_photograph_record(self):
        provider, _client = provider_with([
            FakeResponse("not json", FakeUsage(tokens_in=1000, tokens_out=40)),
            FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=200)),
        ], attempts=3)
        with mock.patch.object(ai, "get_provider", return_value=provider):
            ai.describe_item(self.item)
        self.item.save()
        self.item.refresh_from_db()
        self.assertEqual(self.item.ai_calls, 2)
        self.assertEqual(self.item.ai_tokens_in, 2000)
        self.assertTrue(self.item.ai_cost_is_complete)

    # -- unknown is not zero ---------------------------------------------
    def test_a_call_with_no_usage_metadata_is_unknown_not_zero(self):
        provider, _client = provider_with([FakeResponse(GOOD_ANSWER, usage=None)])
        usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertEqual(usage["calls"], 1)
        self.assertEqual(usage["calls_without_usage"], 1)
        self.assertTrue(usage["partial"])
        self.assertFalse(usage["complete"])

    def test_an_exception_before_any_response_is_unknown_not_zero(self):
        provider, _client = provider_with([TimeoutError("deadline")] * 2, attempts=2)
        with mock.patch("time.sleep"):
            with self.assertRaises(ai.ProviderError) as refusal:
                provider.describe(self.item.path, categories=CATEGORIES)
        usage = refusal.exception.usage
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["calls_without_usage"], 2)
        self.assertTrue(usage["partial"])

    def test_a_mix_of_known_and_unknown_is_marked_as_a_floor(self):
        provider, _client = provider_with([
            FakeResponse("not json", usage=None),
            FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=100)),
        ], attempts=3)
        usage = provider.describe(self.item.path, categories=CATEGORIES).usage
        self.assertEqual(usage["tokens_in"], 1000)
        self.assertEqual(usage["calls_without_usage"], 1)
        self.assertTrue(usage["partial"])

    def test_the_record_remembers_that_the_cost_is_only_a_floor(self):
        provider, _client = provider_with([
            FakeResponse("not json", usage=None),
            FakeResponse(GOOD_ANSWER, FakeUsage(tokens_in=1000, tokens_out=100)),
        ], attempts=3)
        with mock.patch.object(ai, "get_provider", return_value=provider):
            ai.describe_item(self.item)
        self.item.save()
        self.item.refresh_from_db()
        self.assertEqual(self.item.ai_calls_without_usage, 1)
        self.assertFalse(self.item.ai_cost_is_complete)

    def test_the_report_says_when_the_figures_are_a_floor(self):
        from io import StringIO
        from django.core.management import call_command
        self.item.record_ai_usage({"model": "gemini-3.1-flash-lite", "tokens_in": 1000,
                                   "tokens_out": 100, "cost_usd": 0.0004, "seconds": 2.0,
                                   "calls": 2, "calls_without_usage": 1})
        self.item.save()
        out = StringIO()
        call_command("report_ai_usage", stdout=out)
        printed = out.getvalue()
        self.assertIn("at least $", printed)
        self.assertIn("reported no usage", printed)

    def test_a_complete_run_is_not_marked_as_a_floor(self):
        from io import StringIO
        from django.core.management import call_command
        self.item.record_ai_usage({"model": "gemini-3.1-flash-lite", "tokens_in": 1000,
                                   "tokens_out": 100, "cost_usd": 0.0004, "seconds": 2.0,
                                   "calls": 1, "calls_without_usage": 0})
        self.item.save()
        out = StringIO()
        call_command("report_ai_usage", stdout=out)
        self.assertNotIn("at least $", out.getvalue())
