"""Passwords: the tests hash fast, production does not.

`opal/test_settings.py` swaps PBKDF2 for a fast hasher so that creating thousands of test accounts
does not take a third of the run. These tests are the guard on the other side of that change: the
settings a deployment actually loads must keep Django's PBKDF2 hasher at full strength, must not be
able to pick the test settings up by accident, and real PBKDF2 hashing must still work end to end.

The production settings are read in a fresh Python process, the way gunicorn and the entrypoint
read them, because this process has already loaded the test settings.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import global_settings, settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.hashers import PBKDF2PasswordHasher, check_password, get_hasher, make_password
from django.test import SimpleTestCase, TestCase, override_settings

ROOT = Path(settings.BASE_DIR)
PBKDF2 = "django.contrib.auth.hashers.PBKDF2PasswordHasher"
FAST = "django.contrib.auth.hashers.MD5PasswordHasher"

REPORT = """
import json, django
from django.conf import settings
django.setup()
from django.contrib.auth.hashers import get_hasher, make_password
hasher = get_hasher()
print(json.dumps({
    "module": settings.SETTINGS_MODULE,
    "hashers": list(settings.PASSWORD_HASHERS),
    "algorithm": hasher.algorithm,
    "iterations": hasher.iterations,
    "sample": make_password("a throwaway value").split("$")[:2],
}))
"""


def clean_env(**extra):
    """The environment of a deployment: nothing inherited from this test run names a settings module."""
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    env.update(extra)
    return env


def run(args, **env):
    return subprocess.run([sys.executable, *args], cwd=ROOT, env=clean_env(**env),
                          capture_output=True, text=True, timeout=120)


class TestRunHashingTests(SimpleTestCase):
    def test_the_test_run_itself_uses_the_test_settings_and_the_fast_hasher(self):
        self.assertEqual(settings.SETTINGS_MODULE, "opal.test_settings")
        self.assertEqual(settings.PASSWORD_HASHERS, [FAST])


class ProductionHashingTests(SimpleTestCase):
    """What a deployment loads: DEBUG off, a real SECRET_KEY, DJANGO_SETTINGS_MODULE=opal.settings."""

    def production(self, **env):
        env.setdefault("DJANGO_SETTINGS_MODULE", "opal.settings")
        result = run(["-c", REPORT], DEBUG="0", SECRET_KEY="not-a-real-key", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_production_settings_hash_with_pbkdf2_at_full_strength(self):
        report = self.production()
        self.assertEqual(report["module"], "opal.settings")
        self.assertEqual(report["hashers"][0], PBKDF2)
        self.assertEqual(report["hashers"], global_settings.PASSWORD_HASHERS)
        self.assertNotIn(FAST, report["hashers"])
        self.assertEqual(report["algorithm"], "pbkdf2_sha256")
        self.assertEqual(report["iterations"], PBKDF2PasswordHasher.iterations)
        self.assertGreaterEqual(report["iterations"], 1_000_000)
        self.assertEqual(report["sample"], ["pbkdf2_sha256", str(PBKDF2PasswordHasher.iterations)])

    def test_production_settings_do_not_name_a_hasher_at_all(self):
        # Django's default list is what production runs on. A PASSWORD_HASHERS line in
        # opal/settings.py would be the place a weaker hasher could slip in unnoticed.
        self.assertNotIn("PASSWORD_HASHERS", (ROOT / "opal" / "settings.py").read_text())

    def test_the_test_settings_refuse_to_load_outside_a_test_run(self):
        result = run(["-c", REPORT], DEBUG="0", SECRET_KEY="not-a-real-key",
                     DJANGO_SETTINGS_MODULE="opal.test_settings")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("opal.test_settings is for `manage.py test` only", result.stderr)

    def test_manage_py_uses_the_production_settings_for_every_other_command(self):
        code = "from django.conf import settings; print(settings.SETTINGS_MODULE, settings.PASSWORD_HASHERS[0])"
        result = run(["manage.py", "shell", "-c", code], DEBUG="0", SECRET_KEY="not-a-real-key")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"opal.settings {PBKDF2}")

    def test_nothing_a_deployment_runs_names_the_test_settings(self):
        for name in ("opal/wsgi.py", "entrypoint.sh", "Dockerfile", "opal/settings.py", "opal/urls.py"):
            with self.subTest(file=name):
                self.assertNotIn("test_settings", (ROOT / name).read_text())
        self.assertIn('"opal.settings"', (ROOT / "opal" / "wsgi.py").read_text())
        # manage.py is the only place that selects them, and only when the command is `test`.
        selects = re.findall(r".*test_settings.*", (ROOT / "manage.py").read_text())
        self.assertEqual(len(selects), 2, selects)   # one comment, one line of code
        self.assertIn('"opal.test_settings" if testing else "opal.settings"', selects[1])


@override_settings(PASSWORD_HASHERS=global_settings.PASSWORD_HASHERS)
class RealPasswordHashingTests(TestCase):
    """The production hasher, exercised for real: slow, and kept to the few calls that prove it works."""

    def test_an_account_created_with_the_production_hasher_is_stored_as_pbkdf2_and_can_sign_in(self):
        user = get_user_model().objects.create_user("hashing-guard", password="a long enough passphrase")
        algorithm, iterations, _salt, _digest = user.password.split("$")
        self.assertEqual(algorithm, "pbkdf2_sha256")
        self.assertEqual(int(iterations), PBKDF2PasswordHasher.iterations)
        self.assertEqual(authenticate(username="hashing-guard", password="a long enough passphrase"), user)
        self.assertIsNone(authenticate(username="hashing-guard", password="the wrong passphrase"))

    def test_a_fast_hash_is_not_accepted_by_the_production_hashers(self):
        with override_settings(PASSWORD_HASHERS=[FAST]):
            weak = make_password("a long enough passphrase")
        self.assertTrue(weak.startswith("md5$"))
        self.assertFalse(check_password("a long enough passphrase", weak))
        self.assertEqual(get_hasher().algorithm, "pbkdf2_sha256")
