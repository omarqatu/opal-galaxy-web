"""Two records of one day may draw the same short reference; neither may fail because of it.

A reference is ``<prefix>-<date>-<four hex digits>``: 65,536 values a day on a unique column. The
confirmed failure was a test that recorded 33 sources in one transaction and, once in about 120
runs, drew the same four digits twice (``UniqueViolation ... (reference)=(SRC-20261230-E7D4)``).
In production the same collision would have failed a person's action.

The draws are fixed here, so the collision happens every time instead of once in a while.
"""
import re
from unittest import mock

from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from sitecontent import models
from sitecontent.models import ContentBatch, ContentOperation, TechnicalSource

FORMAT = re.compile(r"^(CB|SRC|PUB|RST)-\d{8}-[0-9A-F]{4}$")


def draws(*suffixes):
    """Make `_reference` hand out these suffixes in order (the prefix and date stay real)."""
    queue = list(suffixes)
    return mock.patch.object(models, "_reference",
                             side_effect=lambda prefix: f"{prefix}-20261230-{queue.pop(0)}")


MAKERS = {
    "batch": lambda: ContentBatch.objects.create(title="A batch"),
    "source": lambda: TechnicalSource.objects.create(title="A source"),
    "publication": lambda: ContentOperation.objects.create(operation=ContentOperation.PUBLISH, expires=timezone.now()),
    "restoration": lambda: ContentOperation.objects.create(operation=ContentOperation.RESTORE, expires=timezone.now()),
}
PREFIX = {"batch": "CB", "source": "SRC", "publication": "PUB", "restoration": "RST"}


class ReferenceCollisionTests(TestCase):
    def test_a_reference_already_taken_is_drawn_again(self):
        for name, make in MAKERS.items():
            with self.subTest(record=name), draws("E7D4", "E7D4", "0A1B") as drawn:
                first, second = make(), make()
                self.assertEqual(first.reference, f"{PREFIX[name]}-20261230-E7D4")
                self.assertEqual(second.reference, f"{PREFIX[name]}-20261230-0A1B")
                self.assertEqual(drawn.call_count, 3)
                self.assertEqual(type(first).objects.get(pk=second.pk).reference, second.reference)

    def test_the_confirmed_failure_many_sources_in_one_transaction(self):
        # 33 sources, as in EvidenceAccessQueryCountTests, with every second draw a repeat.
        suffixes = []
        for n in range(33):
            suffixes += [f"{n:04X}"] if n == 0 else [f"{n - 1:04X}", f"{n:04X}"]
        with draws(*suffixes), transaction.atomic():
            sources = [TechnicalSource.objects.create(title=f"Source {n}") for n in range(33)]
        self.assertEqual(len({s.reference for s in sources}), 33)
        self.assertEqual(TechnicalSource.objects.count(), 33)

    def test_a_collision_leaves_the_surrounding_transaction_usable(self):
        with draws("AAAA", "AAAA", "BBBB"):
            with transaction.atomic():
                ContentBatch.objects.create(title="First")
                ContentBatch.objects.create(title="Second")
                # The refused insert was rolled back to its own savepoint: this still runs.
                self.assertEqual(ContentBatch.objects.count(), 2)
        self.assertFalse(connection.needs_rollback)

    def test_it_gives_up_after_a_fixed_number_of_draws_and_says_why(self):
        ContentBatch.objects.create(title="Taken", reference="CB-20261230-FFFF")
        with draws(*["FFFF"] * models.REFERENCE_ATTEMPTS) as drawn:
            with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                ContentBatch.objects.create(title="Unlucky")
        self.assertEqual(drawn.call_count, models.REFERENCE_ATTEMPTS)
        self.assertIn("reference", str(caught.exception))
        self.assertEqual(ContentBatch.objects.count(), 1)

    def test_another_integrity_error_is_raised_at_once_and_unchanged(self):
        existing = ContentBatch.objects.create(title="Existing")
        with draws("1111", "2222") as drawn:
            with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                ContentBatch.objects.create(title="Same uuid", uuid=existing.uuid)
        self.assertEqual(drawn.call_count, 1)          # not retried: the reference was not the problem
        self.assertIn("uuid", str(caught.exception))
        self.assertFalse(models._is_reference_collision(caught.exception))

    def test_a_record_that_has_a_reference_keeps_it(self):
        batch = ContentBatch.objects.create(title="Kept")
        reference = batch.reference
        with draws() as drawn:
            batch.title = "Renamed"
            batch.save()
        self.assertEqual(drawn.call_count, 0)
        self.assertEqual(ContentBatch.objects.get(pk=batch.pk).reference, reference)

    def test_the_format_people_read_is_unchanged(self):
        for name, make in MAKERS.items():
            with self.subTest(record=name):
                reference = make().reference
                self.assertRegex(reference, FORMAT)
                self.assertTrue(reference.startswith(PREFIX[name] + "-"))
