"""The project's test runner: every test starts with no language activated.

Django keeps the active language per thread. `LocaleMiddleware` activates one for each request and
nothing deactivates it afterwards, which is right for a web worker (the next request activates its
own) and wrong for a test process: a test that fetches `/ar/...` through the test client leaves
Arabic active for whichever test the runner happens to schedule next. More than half of the suite
makes a request, so the language a test inherited depended on execution order, and under
`--parallel` on which worker a test landed (docs/test-audit, finding FND-18).

A test may rely on one thing only: when it starts, no language is activated, so translations fall
back to `LANGUAGE_CODE`, exactly as in a fresh process. This runner guarantees it by deactivating
the language in `startTest`, which the result object receives before every test, after the class
fixtures. Outcomes are not touched: nothing is caught, retried or reordered.

It is done in the result classes, not in a base `TestCase`, so that it also holds for test classes
written later, and it is done for both result classes Django uses: the one of a serial run and the
one inside each `--parallel` worker.
"""
import unittest

from django.test.runner import DiscoverRunner, ParallelTestSuite, RemoteTestResult, RemoteTestRunner
from django.utils import translation


class StartsWithoutALanguage:
    """Result mixin: forget the language the previous test, or a class fixture, left active."""

    def startTest(self, test):
        translation.deactivate()
        super().startTest(test)


class OpalRemoteTestResult(StartsWithoutALanguage, RemoteTestResult):
    pass


class OpalRemoteTestRunner(RemoteTestRunner):
    resultclass = OpalRemoteTestResult


class OpalParallelTestSuite(ParallelTestSuite):
    runner_class = OpalRemoteTestRunner


class OpalTestRunner(DiscoverRunner):
    parallel_test_suite = OpalParallelTestSuite

    def get_resultclass(self):
        # None means unittest's own text result; --debug-sql and --pdb bring Django's.
        base = super().get_resultclass() or unittest.TextTestResult
        return type(f"Opal{base.__name__}", (StartsWithoutALanguage, base), {})
