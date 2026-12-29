#!/usr/bin/env python3
"""Small, isolated mutation-testing sample on security- and business-critical logic.

Usage: mutation_sample.py <audited checkout> <disposable copy dir> <coverage.sqlite> <out.csv> [combine:M11+M12]

The audited checkout is never modified.  It is copied once to <disposable copy dir>; each mutant
is one textual edit applied to the COPY, tested there, and reverted.  For every mutant the tests
that executed the mutated line (from the coverage contexts) are run with --failfast on a freshly
created PostgreSQL 17 test database; a mutant is KILLED when at least one of them fails and SURVIVED
when all pass. Every kill is confirmed by a control run of the failing test without the mutant; if the
control fails too the verdict is INVALID.
A mutant whose line no test executes is reported as NOT COVERED.
Environment: DATABASE_URL must point at a disposable PostgreSQL 17 database.
"""
import re, csv, os, shutil, subprocess, sys, time

src, copy, covdb, out = sys.argv[1:5]
HERE = os.path.dirname(os.path.abspath(__file__))

# (id, file, exact original text, replacement, which occurrence (0-based), what the mutant removes)
MUTANTS = [
    ("M01", "sitemcp/oauth.py", "return timezone.now() >= self.expires", "return False", 0, "authorization code never expires"),
    ("M02", "sitemcp/oauth.py", "return timezone.now() >= self.expires", "return False", 1, "access token never expires"),
    ("M03", "sitemcp/oauth.py", "return self.used_at is not None", "return False", 0, "authorization code can be redeemed twice"),
    ("M04", "sitemcp/oauth.py", "return self.revoked_at is None and not self.expired", "return not self.expired", 0, "revoked token stays active"),
    ("M05", "sitemcp/oauth.py", "if not resource_matches(token.audience):", "if False:", 0, "audience binding not checked on use"),
    ("M06", "sitemcp/oauth.py", "if not token.user.is_active:", "if False:", 0, "deactivated account's token accepted"),
    ("M07", "sitemcp/oauth.py", "return secrets.compare_digest(expected, challenge)", "return True", 0, "PKCE verifier not compared"),
    ("M08", "sitemcp/oauth.py", 'return " ".join(s for s in wanted if s in permitted)', 'return " ".join(wanted)', 0, "scopes not limited to what the client may have"),
    ("M09", "sitemcp/oauth.py", "and wanted.netloc.lower() == given.netloc.lower()", "and True", 0, "audience host not compared"),
    ("M10", "sitemcp/oauth.py", "return scope in self.scope.split()", "return True", 0, "every token has every scope"),
    ("M11", "sitemcp/publication.py", "if record.user_id != user.pk:", "if False:", 0, "another user's prepared publication can be claimed"),
    ("M12", "sitemcp/publication.py", "if existing.user_id != user.pk:", "if False:", 0, "another user's prepared publication can be executed"),
    ("M13", "sitemcp/publication.py", 'if confirmation_reference(existing) != (confirmation_reference_given or "").strip():', "if False:", 0, "confirmation reference not checked"),
    ("M14", "sitemcp/publication.py", "    if not usable:\n        raise PublicationError(reason)", "    if False:\n        raise PublicationError(reason)", 0, "expired or consumed request still usable"),
    ("M15", "core/indexing.py", "return bool(host) and host in settings.INDEXABLE_HOSTS", "return bool(host)", 0, "every host is indexable"),
    ("M16", "core/visibility.py", "return bool(photo.approved_for_publication) and bool(photo.show_in_feed) and not is_archived(photo)",
     "return bool(photo.approved_for_publication) and bool(photo.show_in_feed)", 0, "archived photograph still in the public feed (predicate)"),
    ("M17", "core/visibility.py", "    if album.get_view_restrictions():\n        return False", "    if False:\n        return False", 0, "privately restricted album counted as public"),
    ("M18", "core/visibility.py", "    return bool(photo.approved_for_publication)\n", "    return True\n", 0, "unapproved photograph counted as approved (predicate)"),
    ("M19", "sitecontent/permissions.py", "return bool(user and user.is_active and user.has_perm(perm))", "return bool(user and user.is_active)", 0, "content permission not required"),
    ("M20", "sitemcp/oauth.py", 'if len(parts) != 2 or parts[0].lower() != "bearer":', "if len(parts) != 2:", 0, "non-Bearer authorization scheme accepted"),
]

if os.path.exists(copy):
    shutil.rmtree(copy)
shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", "staticfiles", "test-audit"))
env = dict(os.environ, DEBUG="1", DATA_DIR=copy + "-data")
rows = []
# Optional 5th argument "combine:M11+M12": apply those mutants TOGETHER (a higher-order mutant) instead of
# running the twenty singly. Used when single survivors turn out to be redundant checks that cover each other.
COMBINE = sys.argv[5].split(":", 1)[1].split("+") if len(sys.argv) > 5 and sys.argv[5].startswith("combine:") else None
if COMBINE:
    chosen = [m for m in MUTANTS if m[0] in COMBINE]; originals = {}; tests = set(); where = []
    for mid, rel, old, new, occurrence, meaning in chosen:
        path = os.path.join(copy, rel); text = originals.setdefault(path, open(path).read())
        pos = -1
        for _ in range(occurrence + 1):
            pos = text.find(old, pos + 1)
        line = text.count("\n", 0, pos) + 1; where.append(f"{rel}:{line}")
        tests |= set(subprocess.run([sys.executable, os.path.join(HERE, "coverage_contexts.py"), "line", covdb, src, rel, str(line)], capture_output=True, text=True).stdout.split())
    try:
        for path in originals:
            text = originals[path]
            for mid, rel, old, new, occurrence, meaning in chosen:      # same-file edits applied on the current text
                if os.path.join(copy, rel) == path:
                    assert text.count(old) >= 1, mid
                    text = text.replace(old, new, 1)
            open(path, "w").write(text)
        t0 = time.time()
        run = subprocess.run([sys.executable, "manage.py", "test", "--noinput", "--failfast", *sorted(tests)], cwd=copy, env=env, capture_output=True, text=True)
    finally:
        for path, text in originals.items():
            open(path, "w").write(text)
    first = next((l for l in (run.stdout + run.stderr).splitlines() if l.startswith(("FAIL:", "ERROR:"))), "")
    verdict = "KILLED" if run.returncode != 0 and first else ("SURVIVED" if run.returncode == 0 else "RUN ERROR")
    control = ""
    if verdict == "KILLED":
        target = re.search(r"\(([\w.]+)\)", first).group(1)
        ctl = subprocess.run([sys.executable, "manage.py", "test", "--noinput", "--failfast", target], cwd=copy, env=env, capture_output=True, text=True)
        control = "passes without the mutant" if ctl.returncode == 0 else "FAILS without the mutant"
        verdict = verdict if ctl.returncode == 0 else "INVALID (control failed)"
    rows.append(["+".join(COMBINE), "; ".join(where), "both edits applied together", " AND ".join(m[5] for m in chosen), verdict, len(tests), first[:160], control, round(time.time() - t0, 1)])
    print(rows[-1], flush=True)

for mid, rel, old, new, occurrence, meaning in ([] if COMBINE else MUTANTS):
    path = os.path.join(copy, rel)
    original = open(path).read()
    pos = -1
    for _ in range(occurrence + 1):
        pos = original.find(old, pos + 1)
    if pos < 0:
        rows.append([mid, rel, "", meaning, "NOT APPLIED (text not found)", 0, "", "", ""])
        continue
    line = original.count("\n", 0, pos) + 1
    tests = subprocess.run([sys.executable, os.path.join(HERE, "coverage_contexts.py"), "line", covdb, src, rel, str(line)],
                           capture_output=True, text=True).stdout.split()
    if not tests:
        rows.append([mid, f"{rel}:{line}", old.strip()[:80] + "  →  " + new.strip()[:40], meaning, "NOT COVERED", 0, "", "", ""])
        continue
    open(path, "w").write(original[:pos] + new + original[pos + len(old):])
    t0 = time.time()
    # A fresh test database for every run (no --keepdb): a TransactionTestCase flush leaves a kept
    # database without the rows migrations created, and the next run would then fail in setUpClass
    # for reasons unrelated to the mutant.
    try:
        run = subprocess.run([sys.executable, "manage.py", "test", "--noinput", "--failfast", *tests],
                             cwd=copy, env=env, capture_output=True, text=True)
    finally:
        open(path, "w").write(original)
    tail = run.stdout + run.stderr
    first = next((l for l in tail.splitlines() if l.startswith(("FAIL:", "ERROR:"))), "")
    verdict = "KILLED" if run.returncode != 0 and first else ("SURVIVED" if run.returncode == 0 else "RUN ERROR")
    control = ""
    if verdict == "KILLED":
        # Control: the same test (or class, for a class-level error) must pass on the unmutated copy.
        m = re.search(r"\(([\w.]+)\)", first)
        target = m.group(1) if m else ""
        ctl = subprocess.run([sys.executable, "manage.py", "test", "--noinput", "--failfast", target], cwd=copy, env=env, capture_output=True, text=True)
        control = "passes without the mutant" if ctl.returncode == 0 else "FAILS without the mutant"
        if ctl.returncode != 0:
            verdict = "INVALID (control failed)"
    rows.append([mid, f"{rel}:{line}", old.strip()[:80] + "  →  " + new.strip()[:40], meaning, verdict, len(tests), first[:160], control, round(time.time() - t0, 1)])
    print(rows[-1], flush=True)

with open(out, "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["Mutant ID", "Location (audited commit)", "Mutation", "Guarantee removed", "Verdict", "Tests that execute the line", "First failing test", "Control run", "Seconds"])
    w.writerows(rows)
