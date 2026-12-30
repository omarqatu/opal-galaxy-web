"""No test inherits a language from the test that ran before it.

The confirmed failure (docs/test-audit, finding FND-18): `LocaleMiddleware` activates the request's
language for the thread and leaves it active, so after a test fetched an Arabic page the next test
in the same process started in Arabic. `WorkingHoursValidationTests
.test_every_weekday_is_offered_saturday_first` compared a lazily translated label with "Saturday"
and failed whenever it was scheduled behind such a test -- in practice only under `--parallel`.

Two things were changed and both are covered here: that test now names the language it asserts
in, and `opal.test_runner` deactivates the language before every test.
"""
import io
import unittest

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.test.runner import DebugSQLTextTestResult, RemoteTestResult
from django.utils import translation
from django.utils.translation import trans_real

from core import test_contact_hours   # the module, not the class: a class imported here would run twice
from opal.test_runner import (OpalParallelTestSuite, OpalRemoteTestResult, OpalRemoteTestRunner,
                              OpalTestRunner, StartsWithoutALanguage)


def activated():
    """The language activated for this thread, or None. `get_language()` cannot tell None from 'en'."""
    return getattr(trans_real._active, "value", None)


def text_result(resultclass):
    return resultclass(unittest.runner._WritelnDecorator(io.StringIO()), descriptions=True, verbosity=0)


class ConfirmedFailureTests(TestCase):
    def setUp(self):
        self.addCleanup(translation.deactivate)

    def test_a_request_for_an_arabic_page_leaves_arabic_active_afterwards(self):
        # The mechanism itself, so that this file fails loudly if Django ever changes it.
        self.assertIsNone(activated())
        self.client.get("/ar/")
        self.assertEqual(translation.get_language(), "ar")
        self.client.get("/")
        self.assertEqual(translation.get_language(), "en")
        self.assertIsNotNone(activated())

    def test_the_weekday_test_passes_straight_after_an_arabic_request(self):
        # The exact order that failed. Nothing resets the language between the request and the
        # assertions, so this passes only because the test names the language it asserts in.
        # Its body is called directly: running that TestCase as a nested suite would close this
        # class's database connection when the nested class is torn down.
        self.client.get("/ar/")
        self.assertEqual(translation.get_language(), "ar")
        victim = test_contact_hours.WorkingHoursValidationTests("test_every_weekday_is_offered_saturday_first")
        victim.test_every_weekday_is_offered_saturday_first()
        self.assertEqual(translation.get_language(), "ar")   # and it put back what it found

    def test_the_weekday_labels_are_still_read_in_both_languages(self):
        from core.models import WorkingHours
        choices = WorkingHours._meta.get_field("weekday").choices
        with translation.override("ar"):
            self.assertEqual([str(label) for _value, label in choices],
                             ["السبت", "الأحد", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة"])
        with translation.override("en"):
            self.assertEqual([str(label) for _value, label in choices],
                             ["Saturday", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"])


class RunnerResetsTheLanguageTests(SimpleTestCase):
    def setUp(self):
        self.addCleanup(translation.deactivate)

    def test_the_test_run_uses_the_project_runner(self):
        self.assertEqual(settings.TEST_RUNNER, "opal.test_runner.OpalTestRunner")

    def test_this_test_started_without_a_language(self):
        self.assertIsNone(activated())
        self.assertEqual(translation.get_language(), settings.LANGUAGE_CODE)

    def test_a_serial_run_deactivates_the_language_before_each_test(self):
        for options in ({}, {"debug_sql": True}):
            with self.subTest(**options):
                resultclass = OpalTestRunner(**options).get_resultclass()
                self.assertTrue(issubclass(resultclass, StartsWithoutALanguage))
                self.assertTrue(issubclass(
                    resultclass, DebugSQLTextTestResult if options else unittest.TextTestResult))
                result = text_result(resultclass)
                translation.activate("ar")
                result.startTest(self)
                self.assertIsNone(activated())
                result.stopTest(self)

    def test_a_parallel_worker_deactivates_the_language_before_each_test(self):
        # --parallel runs the tests in worker processes with Django's remote result, not the serial one.
        self.assertIs(OpalTestRunner.parallel_test_suite, OpalParallelTestSuite)
        self.assertIs(OpalParallelTestSuite.runner_class, OpalRemoteTestRunner)
        self.assertIs(OpalRemoteTestRunner.resultclass, OpalRemoteTestResult)
        self.assertTrue(issubclass(OpalRemoteTestResult, RemoteTestResult))
        result = OpalRemoteTestRunner().resultclass()
        translation.activate("ar")
        result.startTest(self)
        self.assertIsNone(activated())
        self.assertIn(("startTest", 0), result.events)

    def test_a_test_that_leaks_arabic_does_not_reach_the_next_test(self):
        seen = []

        class Leaks(SimpleTestCase):
            def runTest(self):
                translation.activate("ar")

        class Next(SimpleTestCase):
            def runTest(self):
                seen.append((activated() is not None, translation.get_language()))

        for resultclass in (OpalTestRunner().get_resultclass(), unittest.TextTestResult):
            result = text_result(resultclass)
            unittest.TestSuite([Leaks(), Next()]).run(result)
            self.assertTrue(result.wasSuccessful())
        # With the project's result the next test starts clean; with unittest's own it inherits Arabic.
        self.assertEqual(seen, [(False, "en"), (True, "ar")])

    def test_the_reset_does_not_hide_a_failing_test(self):
        class Fails(SimpleTestCase):
            def runTest(self):
                self.assertEqual(1, 2)

        class Errors(SimpleTestCase):
            def runTest(self):
                raise RuntimeError("boom")

        result = text_result(OpalTestRunner().get_resultclass())
        unittest.TestSuite([Fails(), Errors()]).run(result)
        self.assertEqual((len(result.failures), len(result.errors), result.testsRun), (1, 1, 2))
