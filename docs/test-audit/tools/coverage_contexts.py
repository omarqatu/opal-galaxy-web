#!/usr/bin/env python3
"""Read a coverage.py SQLite data file recorded with ``dynamic_context = test_function`` and
``branch = True`` and answer two questions without importing the project:

  coverage_contexts.py map  <coverage.sqlite> <repo root> <out.json>
        {test id: [[project source file, executed lines], ...]}  (test files and migrations excluded)

  coverage_contexts.py line <coverage.sqlite> <repo root> <relative file> <line number>
        the test ids that executed that line (one per output line)

Limitation (documented in 08-coverage-and-quality.md): coverage switches context when a test
function starts, so code run by setUp/setUpTestData is attributed to the previous context.
"""
import collections, json, os, sqlite3, sys

mode, dbfile, root = sys.argv[1:4]
root = os.path.abspath(root) + os.sep
db = sqlite3.connect(dbfile)
files = {fid: path[len(root):] for fid, path in db.execute("select id, path from file") if path.startswith(root)}
contexts = dict(db.execute("select id, context from context"))


def is_app_source(rel):
    return not ("/tests/" in rel or os.path.basename(rel).startswith("test") or "/migrations/" in rel or rel.startswith("docs/"))


if mode == "map":
    lines = collections.defaultdict(lambda: collections.defaultdict(set))
    for file_id, context_id, fromno, tono in db.execute("select file_id, context_id, fromno, tono from arc"):
        rel = files.get(file_id)
        ctx = contexts.get(context_id)
        if not rel or not ctx or not is_app_source(rel):
            continue
        if tono > 0:
            lines[ctx][rel].add(tono)
        if fromno > 0:
            lines[ctx][rel].add(fromno)
    out = {ctx: sorted(((f, len(s)) for f, s in per.items()), key=lambda kv: -kv[1]) for ctx, per in lines.items()}
    json.dump(out, open(sys.argv[4], "w"))
    print(len(out), "contexts with application coverage")
else:
    rel, lineno = sys.argv[4], int(sys.argv[5])
    fid = next(k for k, v in files.items() if v == rel)
    hit = {contexts[c] for (c,) in db.execute(
        "select distinct context_id from arc where file_id=? and (fromno=? or tono=?)", (fid, lineno, lineno))}
    print("\n".join(sorted(h for h in hit if h)))
