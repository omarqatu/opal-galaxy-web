"""Harness self-tests.

The module is called ``check_harness.py``, not ``test_harness.py``, on purpose:
Django's test runner discovers ``test*.py`` from the working directory, and
importing this one under ``python manage.py test`` would pull in numpy, which is
a benchmark-only dependency and is not in the project's requirements.txt. The
name keeps CI away from it.

Run it directly:  python -m benchmark.tests.check_harness
"""
