"""Instrumented Django test runner for the test-suite audit.

Nothing in the repository refers to this module. It is selected on the command line only:

    PYTHONPATH=docs/test-audit/tools AUDIT_OUT=/tmp/profile.json \
        python manage.py test --noinput --testrunner=audit_runner.AuditRunner

Environment variables
    AUDIT_OUT        path of the JSON result file (required)
    AUDIT_LIST_ONLY  "1": discover and list every test, run nothing (runtime discovery)

What is measured
    Wall-clock time is attributed EXCLUSIVELY to the innermost active phase, so phase times add
    up to the total without double counting:

      class phases (once per class, keyed by class):
        class_setup       unittest setUpClass (for django TestCase: opens the class atomic block)
        setUpTestData     the class's setUpTestData, split out of class_setup
        class_teardown    tearDownClass (rollback of the class atomic block)
      test phases (once per test, keyed by test id):
        django_pre        SimpleTestCase._setup_and_call overhead before setUp (_pre_setup, fixtures)
        setUp, body, tearDown, cleanups
        django_post       _post_teardown (savepoint rollback, or the TransactionTestCase flush)

    Inside each phase, sub-measurements are counted (they are part of the phase time, not extra):
      sql_n/sql_t   statements through django.db.backends.utils.CursorWrapper (all threads)
      hash_n/hash_t PBKDF2PasswordHasher.encode calls (make_password, set_password, check_password)
      pil_new_n, pil_save_n/pil_save_t, pil_open_n   Pillow image creation / encode / open
      rend_n/rend_t Wagtail AbstractImage.generate_rendition_file
      fs_save_n/fs_save_t, fs_del_n                  FileSystemStorage._save / delete
      thread_n      threading.Thread.start
      net_n         socket connects to a non-loopback address (external network activity)

    Also recorded: the tables named by each test's SQL, statement totals by verb, and the 300
    most expensive statement shapes (parameter placeholders only -- no data values are stored).
"""
import collections
import json
import os
import resource
import socket
import sys
import threading
import time
import unittest
import unittest.suite

from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.test.runner import DiscoverRunner

import re
PC = time.perf_counter
RX_TABLE = re.compile(r'(?:FROM|INTO|UPDATE|JOIN|TRUNCATE)\s+"([a-z0-9_]+)"')


class Recorder:
    def __init__(self):
        self.stack = []          # [key, phase, started]
        self.data = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(float)))
        self.sql = collections.defaultdict(lambda: [0, 0.0])
        self.order = []
        self.outcome = {}
        self.meta = {}
        self.net_hosts = collections.Counter()
        self.tables = collections.defaultdict(set)   # test or class key -> tables its SQL named
        self.verbs = collections.defaultdict(lambda: [0, 0.0])
        self.lock = threading.Lock()

    def cur(self):
        if self.stack:
            top = self.stack[-1]
            return self.data[top[0]][top[1]]
        return self.data["<outside>"]["outside"]

    def push(self, key, phase):
        now = PC()
        if self.stack:
            top = self.stack[-1]
            self.data[top[0]][top[1]]["t"] += now - top[2]
        self.stack.append([key, phase, now])

    def pop(self):
        now = PC()
        key, phase, started = self.stack.pop()
        self.data[key][phase]["t"] += now - started
        if self.stack:
            self.stack[-1][2] = now

    def add(self, name_n, name_t=None, dt=0.0):
        with self.lock:
            c = self.cur()
            c[name_n] += 1
            if name_t:
                c[name_t] += dt


R = Recorder()


def timed(name_n, name_t):
    def deco(fn):
        def wrapper(*a, **k):
            t0 = PC()
            try:
                return fn(*a, **k)
            finally:
                R.add(name_n, name_t, PC() - t0)
        wrapper.__wrapped__ = fn
        return wrapper
    return deco


def counted(name_n):
    def deco(fn):
        def wrapper(*a, **k):
            R.add(name_n)
            return fn(*a, **k)
        wrapper.__wrapped__ = fn
        return wrapper
    return deco


def phase_method(phase, key_of):
    def deco(fn):
        def wrapper(self, *a, **k):
            R.push(key_of(self), phase)
            try:
                return fn(self, *a, **k)
            finally:
                R.pop()
        wrapper.__wrapped__ = fn
        return wrapper
    return deco


def class_key(cls):
    return "class:%s.%s" % (cls.__module__, cls.__qualname__)


def install():
    tid = lambda self: self.id()
    T = unittest.TestCase
    T._callSetUp = phase_method("setUp", tid)(T._callSetUp)
    T._callTestMethod = phase_method("body", lambda self: self.id())(T._callTestMethod)
    T._callTearDown = phase_method("tearDown", tid)(T._callTearDown)
    T.doCleanups = phase_method("cleanups", tid)(T.doCleanups)
    SimpleTestCase._setup_and_call = phase_method("django_pre", tid)(SimpleTestCase._setup_and_call)
    SimpleTestCase._post_teardown = phase_method("django_post", tid)(SimpleTestCase._post_teardown)
    TransactionTestCase._post_teardown = phase_method("django_post", tid)(TransactionTestCase._post_teardown)

    S = unittest.suite.TestSuite
    orig_setup, orig_teardown = S._handleClassSetUp, S._tearDownPreviousClass

    def handle_setup(self, test, result):
        R.push(class_key(test.__class__), "class_setup")
        try:
            return orig_setup(self, test, result)
        finally:
            R.pop()

    def handle_teardown(self, test, result):
        prev = getattr(result, "_previousTestClass", None)
        R.push(class_key(prev) if prev else "<none>", "class_teardown")
        try:
            return orig_teardown(self, test, result)
        finally:
            R.pop()
    S._handleClassSetUp, S._tearDownPreviousClass = handle_setup, handle_teardown

    # SQL
    from django.db.backends import utils as dbutils

    def wrap_sql(fn):
        def wrapper(self, sql, *a, **k):
            t0 = PC()
            try:
                return fn(self, sql, *a, **k)
            finally:
                dt = PC() - t0
                R.add("sql_n", "sql_t", dt)
                s = sql if isinstance(sql, str) else str(sql)
                with R.lock:
                    e = R.sql[s[:300]]
                    e[0] += 1
                    e[1] += dt
                    v = R.verbs[s.lstrip()[:12].split(" ")[0].upper()]
                    v[0] += 1
                    v[1] += dt
                    if R.stack:
                        R.tables[R.stack[-1][0]].update(RX_TABLE.findall(s))
        return wrapper
    dbutils.CursorWrapper.execute = wrap_sql(dbutils.CursorWrapper.execute)
    dbutils.CursorWrapper.executemany = wrap_sql(dbutils.CursorWrapper.executemany)

    from django.contrib.auth import hashers
    hashers.PBKDF2PasswordHasher.encode = timed("hash_n", "hash_t")(hashers.PBKDF2PasswordHasher.encode)

    from PIL import Image
    Image.new = counted("pil_new_n")(Image.new)
    Image.open = counted("pil_open_n")(Image.open)
    Image.Image.save = timed("pil_save_n", "pil_save_t")(Image.Image.save)

    from wagtail.images.models import AbstractImage
    AbstractImage.generate_rendition_file = timed("rend_n", "rend_t")(AbstractImage.generate_rendition_file)

    from django.core.files.storage import FileSystemStorage
    FileSystemStorage._save = timed("fs_save_n", "fs_save_t")(FileSystemStorage._save)
    FileSystemStorage.delete = counted("fs_del_n")(FileSystemStorage.delete)

    threading.Thread.start = counted("thread_n")(threading.Thread.start)

    orig_connect = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if not (str(host).startswith("127.") or host in ("localhost", "::1") or str(host).startswith("/")):
            R.add("net_n")
            R.net_hosts[str(host)] += 1
        return orig_connect(self, address)
    socket.socket.connect = connect


def wrap_setuptestdata(suite_tests):
    seen = set()
    for test in suite_tests:
        cls = test.__class__
        if cls in seen or not issubclass(cls, TestCase):
            continue
        seen.add(cls)
        fn = cls.setUpTestData.__func__
        if fn is TestCase.setUpTestData.__func__:
            continue

        def make(fn, cls):
            def wrapper(c):
                R.push(class_key(cls), "setUpTestData")
                try:
                    return fn(c)
                finally:
                    R.pop()
            return classmethod(wrapper)
        cls.setUpTestData = make(fn, cls)


def iter_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from iter_tests(item)
        else:
            yield item


def kind(cls):
    if issubclass(cls, TestCase):
        return "TestCase"
    if issubclass(cls, TransactionTestCase):
        return "TransactionTestCase"
    if issubclass(cls, SimpleTestCase):
        return "SimpleTestCase"
    return "unittest.TestCase"


def describe(test):
    import inspect
    cls = test.__class__
    name = test._testMethodName
    owner = next((k for k in cls.__mro__ if name in vars(k)), cls)
    fn = vars(owner)[name]
    fn = getattr(fn, "__wrapped__", fn)
    try:
        src_file = os.path.relpath(inspect.getsourcefile(fn))
        line = fn.__code__.co_firstlineno
    except Exception:
        src_file, line = "", 0
    return {
        "id": test.id(), "module": cls.__module__, "class": cls.__qualname__, "method": name,
        "kind": kind(cls), "defined_in_class": "%s.%s" % (owner.__module__, owner.__qualname__),
        "inherited": owner is not cls, "file": src_file, "line": line,
        "mro": ["%s.%s" % (k.__module__, k.__qualname__) for k in cls.__mro__
                if k.__module__.split(".")[0] not in ("unittest", "builtins", "django")],
        "skip": bool(getattr(cls, "__unittest_skip__", False) or getattr(fn, "__unittest_skip__", False)),
        "expecting_failure": bool(getattr(fn, "__unittest_expecting_failure__", False)),
    }


class AuditResult(unittest.TextTestResult):
    def _note(self, test, what, detail=""):
        tid = getattr(test, "test_case", test).id() if hasattr(test, "id") else str(test)
        prev = R.outcome.get(tid)
        if prev and prev[0] in ("error", "failure") and what == "success":
            return
        R.outcome[tid] = (what, detail[:500])

    def startTest(self, test):
        R.order.append(test.id())
        super().startTest(test)

    def addSuccess(self, test):
        self._note(test, "success"); super().addSuccess(test)

    def addError(self, test, err):
        self._note(test, "error", repr(err[1])); super().addError(test, err)

    def addFailure(self, test, err):
        self._note(test, "failure", repr(err[1])); super().addFailure(test, err)

    def addSkip(self, test, reason):
        self._note(test, "skipped", reason); super().addSkip(test, reason)

    def addExpectedFailure(self, test, err):
        self._note(test, "expected_failure"); super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test):
        self._note(test, "unexpected_success"); super().addUnexpectedSuccess(test)

    def addSubTest(self, test, subtest, err):
        tid = test.id()
        c = R.data[tid]["subtests"]
        c["n"] += 1
        if err is not None:
            c["failed"] += 1
            self._note(test, "failure", repr(err[1]))
        super().addSubTest(test, subtest, err)

    def stopTest(self, test):
        R.data[test.id()]["mem"]["maxrss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        super().stopTest(test)


class AuditRunner(DiscoverRunner):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.stages = {}
        self.t_start = PC()
        install()

    def _stage(self, name, fn, *a, **k):
        R.push("<runner>", name)
        t0 = PC()
        try:
            return fn(*a, **k)
        finally:
            self.stages[name] = PC() - t0
            R.pop()

    def build_suite(self, *a, **k):
        suite = self._stage("discovery", super().build_suite, *a, **k)
        tests = list(iter_tests(suite))
        R.meta["tests"] = [describe(t) for t in tests]
        wrap_setuptestdata(tests)
        return suite

    def setup_databases(self, **k):
        if os.environ.get("AUDIT_LIST_ONLY") == "1":
            return []
        return self._stage("setup_databases", super().setup_databases, **k)

    def run_checks(self, databases):
        if os.environ.get("AUDIT_LIST_ONLY") == "1":
            return
        return self._stage("system_checks", super().run_checks, databases)

    def get_resultclass(self):
        return AuditResult

    def run_suite(self, suite, **k):
        if os.environ.get("AUDIT_LIST_ONLY") == "1":
            return unittest.TestResult()
        return self._stage("run_suite", super().run_suite, suite, **k)

    def teardown_databases(self, old_config, **k):
        if os.environ.get("AUDIT_LIST_ONLY") == "1":
            return
        return self._stage("teardown_databases", super().teardown_databases, old_config, **k)

    def suite_result(self, suite, result, **k):
        self.dump()
        return super().suite_result(suite, result, **k)

    def dump(self):
        ru = resource.getrusage(resource.RUSAGE_SELF)
        top_sql = sorted(R.sql.items(), key=lambda kv: -kv[1][1])[:300]
        out = {
            "argv": sys.argv, "stages": self.stages, "total_wall": PC() - self.t_start,
            "self_user_cpu": ru.ru_utime, "self_sys_cpu": ru.ru_stime, "peak_rss_mb": ru.ru_maxrss / 1024,
            "tests": R.meta.get("tests", []), "order": R.order, "outcome": R.outcome,
            "phases": {k: {p: dict(v) for p, v in ph.items()} for k, ph in R.data.items()},
            "sql_statements_distinct": len(R.sql),
            "sql_top": [{"sql": s, "n": v[0], "t": v[1]} for s, v in top_sql],
            "net_hosts": dict(R.net_hosts),
            "tables": {k: sorted(v) for k, v in R.tables.items()},
            "sql_verbs": {k: {"n": v[0], "t": v[1]} for k, v in R.verbs.items()},
        }
        with open(os.environ["AUDIT_OUT"], "w") as fh:
            json.dump(out, fh)
