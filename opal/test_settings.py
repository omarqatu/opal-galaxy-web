"""Settings for the automated test run, and for nothing else.

`manage.py` selects this module only for the `test` command. Gunicorn (`opal/wsgi.py`), the
container's entrypoint and every other management command use `opal.settings`.

The one difference from `opal.settings` is the password hasher. Production hashes passwords with
Django's default, PBKDF2-SHA256 at 1,000,000 iterations, which is slow on purpose. The tests create
several thousand accounts, and the audit in docs/test-audit measured that hashing at 30 % of the
whole run. No test asserts on the stored format, so the tests use a fast hasher instead.

A fast hasher must never reach a real deployment, so this module refuses to load outside a test
run, and `core/test_password_hashing.py` proves that the production settings still hash with
PBKDF2.
"""
import sys

from django.core.exceptions import ImproperlyConfigured

if "test" not in sys.argv:
    raise ImproperlyConfigured(
        "opal.test_settings is for `manage.py test` only. Use opal.settings everywhere else.")

from .settings import *  # noqa: E402,F401,F403

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Every test starts with no language activated, whatever ran before it. See opal/test_runner.py.
TEST_RUNNER = "opal.test_runner.OpalTestRunner"
