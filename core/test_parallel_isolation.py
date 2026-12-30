"""`manage.py test --parallel`: what keeps the worker processes out of each other's way.

Each worker has its own database (Django clones it), its own cache (per process) and, through
`opal.test_runner`, its own directories for the files the tests write. `tblib` is what lets a
worker hand a failure back to the parent; it is a test-only dependency and must stay one.
"""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.runner import ParallelTestSuite
from django.test.signals import setting_changed

from opal import test_runner
from sitemcp import storage as batch_storage

ROOT = Path(settings.BASE_DIR)


class WorkerDirectoryTests(SimpleTestCase):
    def test_each_worker_gets_its_own_subdirectory_of_both_locations(self):
        one, two = test_runner.worker_directories(1), test_runner.worker_directories(2)
        self.assertEqual(set(one), {"DATA_DIR", "MEDIA_ROOT"})
        for name in one:
            with self.subTest(setting=name):
                self.assertEqual(one[name].parent, Path(getattr(settings, name)))
                self.assertEqual(one[name].name, "test-worker-1")
                self.assertNotEqual(one[name], two[name])

    def test_the_worker_number_is_the_suffix_of_the_database_django_gave_it(self):
        with mock.patch.dict(connection.settings_dict, {"NAME": "test_opal_3"}):
            self.assertEqual(test_runner.worker_number(), 3)

    def test_uploads_and_private_batches_follow_the_worker_directories(self):
        directories = test_runner.worker_directories(7)
        with override_settings(**directories):
            self.assertEqual(Path(default_storage.location), directories["MEDIA_ROOT"])
            self.assertEqual(batch_storage.batch_dir("x").parent.parent.parent, directories["DATA_DIR"])
        self.assertEqual(Path(default_storage.location), Path(settings.MEDIA_ROOT))

    def test_the_parallel_suite_starts_its_workers_through_the_project_initialiser(self):
        suite = test_runner.OpalParallelTestSuite
        self.assertTrue(issubclass(suite, ParallelTestSuite))
        # Django reads `self.init_worker.__func__`, so the attribute must be a plain function.
        self.assertIs(suite([], 1).init_worker.__func__, test_runner.init_worker)

    def test_the_initialiser_runs_djangos_own_first_then_switches_directories(self):
        before = {name: getattr(settings, name) for name in ("DATA_DIR", "MEDIA_ROOT")}
        self.addCleanup(lambda: [self.put_back(name, value) for name, value in before.items()])
        expected = test_runner.worker_directories(5)
        calls = []
        with mock.patch.object(test_runner, "django_init_worker", lambda *a, **k: calls.append((a, k))), \
                mock.patch.object(test_runner, "worker_number", lambda: 5), \
                mock.patch.object(Path, "mkdir") as mkdir:
            test_runner.init_worker("counter", debug_mode=False)
        self.assertEqual(calls, [(("counter",), {"debug_mode": False})])
        self.assertEqual(mkdir.call_count, 2)
        self.assertEqual({name: getattr(settings, name) for name in before}, expected)
        self.assertEqual(Path(default_storage.location), expected["MEDIA_ROOT"])
        self.assertEqual(batch_storage.batch_dir("x").parent.parent.parent, expected["DATA_DIR"])
        # The settings object itself is still the one the run started with, not a wrapper around it.
        self.assertEqual(settings.SETTINGS_MODULE, "opal.test_settings")

    @staticmethod
    def put_back(name, value):
        setattr(settings, name, value)
        setting_changed.send(sender=type(settings._wrapped), setting=name, value=value, enter=False)

    def test_the_cache_is_private_to_the_process(self):
        self.assertEqual(settings.CACHES["default"]["BACKEND"], "django.core.cache.backends.locmem.LocMemCache")
        self.assertEqual(type(cache._connections["default"]).__name__, "LocMemCache")


class TestOnlyDependencyTests(SimpleTestCase):
    def test_tblib_is_installed_for_the_test_run(self):
        import tblib.pickling_support  # noqa: F401  (what django.test.runner imports)

    def test_tblib_is_pinned_in_the_test_requirements_and_absent_from_the_application_ones(self):
        test_requirements = (ROOT / "requirements-test.txt").read_text()
        self.assertRegex(test_requirements, r"(?m)^-r requirements\.txt$")
        self.assertRegex(test_requirements, r"(?m)^tblib==\d+\.\d+\.\d+$")
        application = [line for line in (ROOT / "requirements.txt").read_text().splitlines()
                       if line and not line.startswith("#")]
        self.assertFalse([line for line in application if "tblib" in line.lower()])

    def test_the_image_installs_the_application_requirements_only(self):
        installs = re.findall(r"(?m)^RUN pip install.*$", (ROOT / "Dockerfile").read_text())
        self.assertEqual(installs, ["RUN pip install -r requirements.txt"])
