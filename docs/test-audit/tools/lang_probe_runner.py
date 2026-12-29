"""Out-of-tree probe for order dependence on the active language (finding FND-18).

Usage (nothing in the project imports this module):

    PYTHONPATH=docs/test-audit/tools AUDIT_LANG_LOG=/tmp/lang AUDIT_LANG_RESET=1 \
        python manage.py test --noinput --parallel 4 --testrunner=lang_probe_runner.LangProbeRunner

Before every test it appends "<pid>\t<language active when the test starts>\t<test id>" to
$AUDIT_LANG_LOG.<pid>, i.e. the language the PREVIOUS test in the same process left behind.
With AUDIT_LANG_RESET=1 it then deactivates the leaked language, which simulates the fix
(recommendation R-26) without touching any test file. Worker processes are forked from the
parent, so the patch applied at import time is active in every worker.
"""
import os
import unittest

from django.test.runner import DiscoverRunner
from django.utils import translation

_LOG = os.environ.get("AUDIT_LANG_LOG")
_RESET = os.environ.get("AUDIT_LANG_RESET") == "1"
_original_run = unittest.TestCase.run


def _run(self, result=None):
    if _LOG:
        with open(f"{_LOG}.{os.getpid()}", "a") as fh:
            fh.write(f"{os.getpid()}\t{translation.get_language()}\t{self.id()}\n")
    if _RESET:
        translation.deactivate()
    return _original_run(self, result)


unittest.TestCase.run = _run


class LangProbeRunner(DiscoverRunner):
    pass
