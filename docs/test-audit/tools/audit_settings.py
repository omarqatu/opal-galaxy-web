"""Experimental, out-of-tree settings for the audit's controlled experiments.

Never imported by the project. Selected on the command line only:

    PYTHONPATH=docs/test-audit/tools AUDIT_FAST_HASH=1 python manage.py test --settings=audit_settings

Each switch is one controlled variable; with none set this module equals opal.settings.
    AUDIT_FAST_HASH=1    experiment A: MD5PasswordHasher for tests instead of PBKDF2 (1,000,000 iterations)
    AUDIT_MEM_MEDIA=1    experiment E: default file storage in memory instead of DATA_DIR/media on disk
"""
import os

from opal.settings import *  # noqa: F401,F403

if os.environ.get("AUDIT_FAST_HASH") == "1":
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

if os.environ.get("AUDIT_MEM_MEDIA") == "1":
    STORAGES = dict(STORAGES)  # noqa: F405
    STORAGES["default"] = {"BACKEND": "django.core.files.storage.InMemoryStorage"}
