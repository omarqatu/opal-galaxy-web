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

Under `--parallel` each worker also gets its own files. Django already gives every worker its own
database (`test_opal_1`, `test_opal_2`, ...) and the cache is per process; the one thing the workers
still shared was the directory tree under `DATA_DIR` and `MEDIA_ROOT`, where the tests write
uploaded photographs, renditions and private batches. Each worker now writes under its own
`test-worker-<n>` subdirectory of both. A serial run is unchanged.
"""
import unittest
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.test.runner import DiscoverRunner, ParallelTestSuite, RemoteTestResult, RemoteTestRunner
from django.test.runner import _init_worker as django_init_worker
from django.test.signals import setting_changed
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


def worker_directories(worker):
    """Where worker number `worker` keeps its files: a subdirectory of each configured location."""
    return {"DATA_DIR": Path(settings.DATA_DIR) / f"test-worker-{worker}",
            "MEDIA_ROOT": Path(settings.MEDIA_ROOT) / f"test-worker-{worker}"}


def worker_number():
    """The number Django gave this worker, read from the database it was switched to (`..._<n>`)."""
    return int(connection.settings_dict["NAME"].rsplit("_", 1)[1])


def init_worker(*args, **kwargs):
    """Django's worker start-up (own database), then this worker's own directories.

    The two settings are changed in place for the life of the worker process, and announced with
    `setting_changed` so that the file storage, which caches its location, follows.
    """
    django_init_worker(*args, **kwargs)
    for name, path in worker_directories(worker_number()).items():
        path.mkdir(parents=True, exist_ok=True)
        setattr(settings, name, path)
        setting_changed.send(sender=type(settings._wrapped), setting=name, value=path, enter=True)


class OpalParallelTestSuite(ParallelTestSuite):
    runner_class = OpalRemoteTestRunner
    init_worker = init_worker


class OpalTestRunner(DiscoverRunner):
    parallel_test_suite = OpalParallelTestSuite

    def get_resultclass(self):
        # None means unittest's own text result; --debug-sql and --pdb bring Django's.
        base = super().get_resultclass() or unittest.TextTestResult
        return type(f"Opal{base.__name__}", (StartsWithoutALanguage, base), {})
