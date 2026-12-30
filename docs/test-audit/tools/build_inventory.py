#!/usr/bin/env python3
"""Merge static discovery, runtime discovery, profiling runs, coverage contexts and isolation runs
into the machine-readable audit data set.

Usage:
  build_inventory.py --static static.json --discovery discovery.json --profile p1.json [p2.json ...]
                     [--coverage-contexts ctx.json] [--isolation isolation.json] --sha <commit> --out <data dir>

Every value is labelled by origin in the "Measurement status" / "Confidence level" columns:
durations, query counts, hashing, media and table usage are MEASURED by audit_runner.py;
classification, objectives and recommendations are INFERRED by rubric.py from the test source.
"""
import argparse, collections, csv, hashlib, json, os, re, statistics, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rubric

ap = argparse.ArgumentParser()
ap.add_argument("--static", required=True); ap.add_argument("--discovery", required=True)
ap.add_argument("--profile", nargs="+", required=True); ap.add_argument("--coverage-contexts")
ap.add_argument("--isolation"); ap.add_argument("--sha", required=True); ap.add_argument("--out", required=True)
args = ap.parse_args()

static = json.load(open(args.static))
disc = json.load(open(args.discovery))
profiles = [json.load(open(p)) for p in args.profile]
P = profiles[0]
cov = json.load(open(args.coverage_contexts)) if args.coverage_contexts else {}
iso = json.load(open(args.isolation)) if args.isolation else {}
SHA = args.sha
os.makedirs(args.out, exist_ok=True)

S = {t["id"]: t for t in static["tests"]}
def truthy(v): return str(v).lower() in ("true", "yes", "1")
C = {c["class_id"]: c for c in static["classes"]}
ids = sorted(t["id"] for t in disc["tests"])
assert set(ids) == set(S), "static and runtime discovery disagree"
TID = {i: "T%04d" % (n + 1) for n, i in enumerate(ids)}
D = {t["id"]: t for t in disc["tests"]}

TEST_PHASES = ["django_pre", "setUp", "body", "tearDown", "cleanups", "django_post"]
CLASS_PHASES = ["class_setup", "setUpTestData", "class_teardown"]
METRICS = ["sql_n", "sql_t", "hash_n", "hash_t", "pil_new_n", "pil_save_n", "pil_save_t", "pil_open_n", "rend_n",
           "rend_t", "fs_save_n", "fs_save_t", "fs_del_n", "thread_n", "net_n"]


def ph(prof, key, phase, metric="t"):
    return prof["phases"].get(key, {}).get(phase, {}).get(metric, 0.0)


def tsum(prof, key, phases, metric):
    return sum(ph(prof, key, p, metric) for p in phases)


def r3(x):
    return round(x, 4)


def humanize(name):
    words = re.sub(r"^test_?", "", name).replace("_", " ").strip()
    return (words[:1].upper() + words[1:]) if words else name


def first_sentence(text, limit=220):
    text = text.strip()
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    out = m.group(1) if m else text
    return out[:limit]


def join(items, limit=400, sep="; "):
    out = sep.join(dict.fromkeys(str(i) for i in items if i))
    return out if len(out) <= limit else out[:limit - 1] + "…"


# ------------------------------------------------------------------ duplicates (static, body text)
def norm_body(src):
    return re.sub(r"\s+", " ", src).strip()


def shape(src):
    s = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "S", src)
    s = re.sub(r"\b\d+(\.\d+)?\b", "N", s)
    return re.sub(r"\s+", " ", s).strip()


by_owner = collections.defaultdict(list)       # inherited re-execution: same function, several classes
by_exact = collections.defaultdict(list)
by_shape = collections.defaultdict(list)
for i in ids:
    t = S[i]
    by_owner[(t["owner_class"], t["method"])].append(i)
    if len(t["body_norm"]) > 60:
        by_exact[hashlib.sha1(norm_body(t["body_norm"]).encode()).hexdigest()].append(i)
        by_shape[(t["module"], hashlib.sha1(shape(t["body_norm"]).encode()).hexdigest())].append(i)

groups = []     # (kind, [ids])
seen_pairs = set()
for key, members in by_owner.items():
    if len(members) > 1:
        groups.append(("Inherited re-execution", members))
        seen_pairs.add(frozenset(members))
for key, members in by_exact.items():
    owners = {(S[m]["owner_class"], S[m]["method"]) for m in members}
    if len(owners) > 1:
        groups.append(("Exact body duplicate", members))
        seen_pairs.add(frozenset(members))
for key, members in by_shape.items():
    owners = {(S[m]["owner_class"], S[m]["method"]) for m in members}
    if len(owners) > 1 and frozenset(members) not in seen_pairs:
        exact = {hashlib.sha1(norm_body(S[m]["body_norm"]).encode()).hexdigest() for m in members}
        if len(exact) > 1:
            groups.append(("Same shape, different literals (parameterisation candidate)", members))
groups.sort(key=lambda g: (g[0], g[1][0]))
GROUP_OF = collections.defaultdict(list)
GROUPS = []
for n, (kind, members) in enumerate(groups):
    gid = "DG%03d" % (n + 1)
    GROUPS.append((gid, kind, members))
    for m in members:
        GROUP_OF[m].append((gid, kind))

# ------------------------------------------------------------------ isolation evidence
def isolation_status(i):
    if not iso:
        return "Not Measured", ""
    runs_ = {k: v for k, v in iso.items() if not k.startswith("_")}
    bad = [label for label, run in runs_.items() if i in run.get("failed", [])]
    ran = [label for label, run in runs_.items() if run.get("ran")]
    if bad:
        cause = iso.get("_root_causes", {}).get(i)
        return "Failed in: " + ", ".join(bad) + ((" — root cause confirmed: " + cause) if cause else ""), ", ".join(bad)
    return "Passed in every order tried (%s)" % ", ".join(ran), ""


# ------------------------------------------------------------------ inventory rows
rows, classes_seen = [], collections.OrderedDict()
n_in_class = collections.Counter(D[i]["module"] + "." + D[i]["class"] for i in ids)
for i in ids:
    t, d = S[i], D[i]
    ckey = d["module"] + "." + d["class"]
    cinfo = C[ckey]
    area = rubric.area_of(t["module"], t["class"])
    f, c = t["facts"], t["counts"]
    setup_f = cinfo.get("setup_facts", {})
    text = " ".join([i, t["doc"], t["class_doc"], t["pre_comment"], " ".join(f["asserts"]), " ".join(f["tools"]),
                     " ".join(f["perms"]), " ".join(f["scopes"]), " ".join(f["flags"]), " ".join(f["raises"]),
                     "thread" if c["thread"] else "", "assertnumqueries" if c["assert_num_queries"] else "",
                     "migrationexecutor" if c["migration_executor"] or "Migration" in t["class"] else ""])
    tags = rubric.purposes(text)
    prim = rubric.primary(tags)
    http = c["client_get"] + c["client_post"]
    setup_threads = sum(v["counts"]["thread"] for v in setup_f.values())
    is_migration = bool(c["migration_executor"]) or "Migration" in t["class"] and t["kind"] == "TransactionTestCase"
    if t["kind"] == "SimpleTestCase":
        level = "Unit"
    elif re.search(r"acceptance|multiagent", t["module"]) or "Scenario" in " ".join(cinfo["mro"]):
        level = "System"
    elif is_migration or c["thread"] or http or c["rpc"] or c["call_command"]:
        level = "Integration"
    else:
        level = "Component"
    pol = rubric.polarity(t["method"], t["doc"])
    pcrit = rubric.business_criticality(area, tags, ckey + " " + t["module"])
    scrit = rubric.security_criticality(tags, text)

    # --- measured
    m = {p: ph(P, i, p) for p in TEST_PHASES}
    setup_t = m["django_pre"] + m["setUp"]
    body_t = m["body"]
    teardown_t = m["tearDown"] + m["cleanups"] + m["django_post"]
    total_t = setup_t + body_t + teardown_t
    met = {k: tsum(P, i, TEST_PHASES, k) for k in METRICS}
    ck = "class:" + ckey
    class_cost = sum(ph(P, ck, p) for p in CLASS_PHASES)
    class_share = class_cost / n_in_class[ckey]
    all_totals = [sum(ph(pr, i, p) for p in TEST_PHASES) for pr in profiles]
    outcome = P["outcome"].get(i, ("not run", ""))[0]
    tables = sorted(set(P.get("tables", {}).get(i, [])) | set(P.get("tables", {}).get(ck, [])))
    own_tables = [x for x in tables if x.split("_")[0] in ("core", "catalog", "sitemcp", "sitecontent")]
    covfiles = cov.get(i, [])

    # --- narrative (derived from source)
    own_asserts = [a for a in f["asserts"] if not a.startswith("[via")]
    via_asserts = [a for a in f["asserts"] if a.startswith("[via")]
    desc = t["doc"] or humanize(t["method"]) + "."
    if t["pre_comment"]:
        desc += " [comment] " + re.sub(r"[-=#*]{3,}", "", t["pre_comment"]).strip()[:200]
    elif t["inline_comments"] and not t["doc"]:
        desc += " [comment] " + t["inline_comments"][0][:160]
    if t["inherited"]:
        desc += " (inherited from %s; runs here against this class's fixture)" % t["owner_class"].split(".")[-1]
    if f["tools"]:
        interface = "MCP tool(s) %s through POST /mcp (JSON-RPC)" % ", ".join(f["tools"][:4])
    elif http:
        target = join(f["reverse"][:3] + f["urls"][:3], 120, ", ") or "site URLs"
        interface = "HTTP %s on %s via django.test.Client" % ("/".join(x for x, n in (("GET", c["client_get"]), ("POST", c["client_post"])) if n), target)
    elif is_migration:
        interface = "MigrationExecutor forwards/backwards on a populated schema"
    elif c["call_command"]:
        interface = "management command via call_command"
    elif f["symbols"]:
        interface = "direct calls into " + ", ".join(f["symbols"][:3])
    else:
        interface = "direct Python calls"
    kinds = collections.Counter(re.match(r"(?:\[via \w+\] )?self\.(\w+)", a).group(1) for a in f["asserts"] if re.match(r"(?:\[via \w+\] )?self\.(\w+)", a))
    tech = "Exercise %s; %d assertion call(s)%s%s" % (
        interface, len(own_asserts), (" (" + ", ".join("%s×%d" % kv for kv in kinds.most_common(4)) + ")") if kinds else "",
        "; expects " + "/".join(f["raises"][:3]) if f["raises"] else "")
    given = []
    if cinfo["setup_chain"]["setUpTestData"]:
        given.append("class fixture " + ", ".join(x.split(".")[-1] + ".setUpTestData" for x in cinfo["setup_chain"]["setUpTestData"]))
    if cinfo["setup_chain"]["setUp"]:
        given.append("per-test setUp of " + ", ".join(x.split(".")[-1] for x in cinfo["setup_chain"]["setUp"]))
    ovr = sorted(set(t["class_overrides"]) | set(f["overrides"]))
    if ovr:
        given.append("settings " + ", ".join(ovr[:6]))
    when = []
    if c["rpc"]: when.append("%d MCP/JSON-RPC helper call(s)" % c["rpc"])
    if c["client_get"]: when.append("%d GET" % c["client_get"])
    if c["client_post"]: when.append("%d POST" % c["client_post"])
    if c["thread"]: when.append("concurrent threads")
    if c["call_command"]: when.append("management command")
    if is_migration: when.append("migrate to target state")
    if c["subtest"]: when.append("subTest loop")
    if not when: when.append("direct call" + (" of " + f["symbols"][0] if f["symbols"] else ""))
    then = join([re.sub(r"^self\.", "", a) for a in own_asserts[:2]] or [re.sub(r"^\[via \w+\] self\.", "", a) for a in via_asserts[:2]], 260)
    scenario = "GIVEN %s; WHEN %s; THEN %s" % (join(given, 260) or "framework defaults", ", ".join(when), then or "no explicit assertion (see Actual assertions)")
    pre = "%s; %s%s" % (
        {"TestCase": "PostgreSQL test DB inside a rolled-back transaction", "TransactionTestCase": "PostgreSQL test DB in autocommit, flushed after the test",
         "SimpleTestCase": "no database"}[t["kind"]],
        join(given, 240) or "no shared fixture", "; fixtures attr: " + join(cinfo["class_attrs"], 100) if cinfo["class_attrs"] else "")
    inputs = []
    if met["hash_n"] or c["create_user"] or any(v["counts"]["create_user"] for v in setup_f.values()): inputs.append("synthetic user accounts")
    if c["image_new"] or c["image_helper"] or met["pil_new_n"]: inputs.append("generated in-memory images")
    if f["tools"]: inputs.append("JSON-RPC arguments for " + f["tools"][0])
    if c["client_post"]: inputs.append("form/JSON POST bodies")
    if is_migration: inputs.append("rows created at the pre-migration schema state")
    if c["seed_site"] or any(v["counts"]["seed_site"] for v in setup_f.values()): inputs.append("seed_site content (seed/opal.json)")
    if "Fixture" in " ".join(setup_f.get("setUpTestData", {}).get("facts", {}).get("helpers", [])) or "sitecontent.tests" in ckey: inputs.append("fictional TST catalogue fixture")
    expected = join([re.sub(r"^(\[via \w+\] )?self\.", "", a) for a in (own_asserts or via_asserts)[:3]], 420) or "Completes without raising"
    flaky = []
    if c["thread"] or met["thread_n"] or setup_threads: flaky.append("real threads (%d started)" % met["thread_n"])
    if c["sleep"]: flaky.append("time.sleep")
    if re.search(r"timezone\.now|datetime\.now|time\.time|timedelta", t["body_norm"]): flaky.append("wall-clock dependent values")
    if len(all_totals) > 1 and statistics.mean(all_totals) > 0.5:
        cvv = statistics.pstdev(all_totals) / statistics.mean(all_totals)
        if cvv > 0.25: flaky.append("duration CV %.0f%% across %d profiled runs" % (cvv * 100, len(all_totals)))
    outcomes = {pr["outcome"].get(i, ("not run",))[0] for pr in profiles}
    if len(outcomes) > 1: flaky.append("outcome differed between runs: " + ",".join(sorted(outcomes)))
    iso_status, iso_bad = isolation_status(i)
    if iso_bad: flaky.append("order/parallel sensitive (" + iso_bad + ")")

    # --- parallel class
    if is_migration:
        par = "Requires serialization (migrates the shared schema)"
    elif t["kind"] == "TransactionTestCase":
        par = "Parallel safe with isolation changes (own worker database; flush is per database)"
    elif met["fs_save_n"] or met["pil_save_n"] or c["fs"] or c["tempfile"]:
        par = "Parallel safe with isolation changes (shared MEDIA_ROOT/DATA_DIR on disk)"
    else:
        par = "Parallel safe"
    if iso_bad:
        par = ("Parallel safe with isolation changes (order-dependent: %s)" % iso["_root_causes"][i]) if i in iso.get("_root_causes", {}) else "Requires further investigation (failed in %s)" % iso_bad

    # --- optimisation
    opp, act, save, risk = [], [], 0.0, "Low"
    if met["hash_n"]:
        opp.append("PBKDF2 hashing inside the test: %d call(s), %.2fs" % (met["hash_n"], met["hash_t"]))
        act.append("R-01 test-only fast password hasher")
        save += met["hash_t"]
    setup_hash = tsum(P, i, ["django_pre", "setUp"], "hash_n")
    if setup_hash and cinfo["setup_chain"]["setUp"]:
        act.append("R-03 create accounts once in setUpTestData")
    if m["setUp"] - tsum(P, i, ["setUp"], "hash_t") > 0.15:
        opp.append("setUp costs %.2fs beyond hashing" % (m["setUp"] - tsum(P, i, ["setUp"], "hash_t")))
        act.append("R-04 move immutable setUp rows to setUpTestData")
        save += 0.7 * (m["setUp"] - tsum(P, i, ["setUp"], "hash_t"))
        risk = "Medium"
    if t["kind"] == "TransactionTestCase" and m["django_post"] > 0.15:
        opp.append("TransactionTestCase flush %.2fs" % m["django_post"])
        if not (c["thread"] or met["thread_n"] or is_migration):
            act.append("R-07 review whether TransactionTestCase is required")
            risk = "High"
        else:
            act.append("R-08 keep; run in a serial or dedicated shard")
    if met["pil_save_n"] + met["rend_n"] >= 3:
        opp.append("image work: %d encodes, %d renditions" % (met["pil_save_n"], met["rend_n"]))
        act.append("R-05 reuse immutable image bytes / in-memory media storage")
        save += 0.5 * (met["pil_save_t"] + met["rend_t"])
    if pcrit == "P0" or scrit == "Critical":
        risk = "High" if risk != "Low" else "Medium"
    if not opp:
        opp, act = ["None identified at test level"], ["Keep as is"]

    dup = GROUP_OF.get(i, [])
    related = []
    for gid, kind in dup:
        related += [TID[x] for x in next(g[2] for g in GROUPS if g[0] == gid) if x != i]
    src_ref = "%s:%d@%s" % (t["file"], t["line"], SHA[:7])
    reg_value = "High" if (pcrit in ("P0", "P1") and (own_asserts or via_asserts)) else ("Low" if not (own_asserts or via_asserts) else "Medium")
    if pcrit == "P1" and pol == "Positive" and len(own_asserts) <= 1 and not via_asserts:
        reg_value = "Medium"

    row = collections.OrderedDict([
        ("Test ID", TID[i]), ("Fully qualified test identifier", i), ("Application", t["module"].split(".")[0]),
        ("Module", t["module"]), ("File path", t["file"]), ("Source line", t["line"]), ("Test class", t["class"]),
        ("Test method", t["method"]), ("Parent test class", join([p for p in t["parent"] if p], 200)),
        ("Test description", desc), ("Business or functional objective", "%s — %s" % (area, rubric.AREAS[area]) + ((": " + first_sentence(t["class_doc"])) if t["class_doc"] else "")),
        ("Technical objective", tech), ("Scenario", scenario), ("Preconditions", pre),
        ("Input data summary", join(inputs, 300) or "literals in the test body only"),
        ("Expected result", expected),
        ("Actual assertions", "%d own + %d via helpers: %s" % (len(own_asserts), len(via_asserts), join(own_asserts + via_asserts, 900, " | "))),
        ("Test category", prim + ((" [" + ", ".join(x for x in tags if x != prim) + "]") if len(tags) > 1 else "")),
        ("Test level", level), ("Positive/negative/edge-case classification", pol),
        ("Related application functionality", "%s %s" % (area, rubric.AREAS[area])),
        ("Related source files and symbols", join([("%s (%d lines)" % (a, b)) for a, b in covfiles[:6]], 420) + (" || symbols: " + join(f["symbols"][:8], 300) if f["symbols"] else "")),
        ("Related models and database tables", join(f["models"][:8], 200) + (" || tables(measured): " + join(own_tables, 420, ", ") if own_tables else "")),
        ("Related endpoints, views or MCP tools", join(f["tools"] + f["reverse"] + f["urls"], 420) or "None referenced directly"),
        ("Related permissions and security controls", join(f["perms"] + f["scopes"] + f["flags"] + ovr, 420) or "None referenced directly"),
        ("Shared fixtures", join([x + ".setUpTestData" for x in cinfo["setup_chain"]["setUpTestData"]] + [h for h in setup_f.get("setUpTestData", {}).get("facts", {}).get("helpers", [])][:4], 300) or "None"),
        ("Setup dependencies", join([x + ".setUp" for x in cinfo["setup_chain"]["setUp"]] + [x + ".setUpClass" for x in cinfo["setup_chain"]["setUpClass"]] + f["helpers"][:6], 420) or "None"),
        ("External dependencies", ("PostgreSQL 17 test database" if t["kind"] != "SimpleTestCase" else "None") + ("; outbound network connects: %d" % met["net_n"] if met["net_n"] else "; no network (measured)") + ("; mocks: " + join(f["mocks"][:4], 160) if f["mocks"] else "")),
        ("Filesystem dependencies", ("FileSystemStorage saves: %d, deletes: %d" % (met["fs_save_n"], met["fs_del_n"]) if met["fs_save_n"] or met["fs_del_n"] else "No storage writes (measured)") + ("; direct path/tempfile calls in source: %d" % (c["fs"] + c["tempfile"]) if c["fs"] + c["tempfile"] else "")),
        ("Database usage", "%s; %d statements in test phases" % (t["kind"], met["sql_n"])),
        ("Transaction requirements", {"TestCase": "Wrapped in class+test atomic blocks (savepoint rollback); on_commit hooks do not fire", "TransactionTestCase": "Real commits; database flushed (TRUNCATE) after each test" + ("; uses separate connections per thread" if c["thread"] or met["thread_n"] else ""), "SimpleTestCase": "None (database access forbidden)"}[t["kind"]]),
        ("Password hashing operations", "%d PBKDF2 call(s) in test phases (%.3fs); class fixture: %d" % (met["hash_n"], met["hash_t"], sum(ph(P, ck, p, "hash_n") for p in CLASS_PHASES))),
        ("Media processing operations", "Image.new %d, encode %d (%.3fs), open %d, renditions %d (%.3fs)" % (met["pil_new_n"], met["pil_save_n"], met["pil_save_t"], met["pil_open_n"], met["rend_n"], met["rend_t"])),
        ("Setup duration", r3(setup_t)), ("Test body duration", r3(body_t)), ("Teardown duration", r3(teardown_t)),
        ("Total duration", r3(total_t)), ("Database query count", int(met["sql_n"])), ("Database query duration", r3(met["sql_t"])),
        ("Execution frequency", "Once per CI test job: every pull_request event and every workflow_dispatch run"),
        ("Business criticality", pcrit), ("Security criticality", scrit), ("Regression protection value", reg_value),
        ("Isolation status", iso_status), ("Parallel execution compatibility", par),
        ("Flakiness indicators", join(flaky, 300) or "None observed"),
        ("Related test IDs", join(related[:12], 120, ", ")), ("Duplication classification", join(["%s: %s" % d_ for d_ in dup], 240) or "None detected"),
        ("Optimization opportunity", join(opp, 300)), ("Recommended engineering action", join(act, 300)),
        ("Modification risk", risk), ("Estimated potential time saving", r3(save)),
        ("Evidence reference", "profile run P1 (audit_runner.py); static AST; " + src_ref),
        ("Confidence level", "High for measured columns; Medium for rule-based classification"),
        ("Measurement status", "MEASURED" if outcome != "not run" else "NOT MEASURED"),
        # ---- supplementary columns (beyond the 55 required)
        ("Outcome (profile run)", outcome), ("TestCase kind", t["kind"]), ("Functional area ID", area),
        ("Purpose tags", ", ".join(tags)), ("Inherited", "yes" if t["inherited"] else "no"), ("Defined in class", t["owner_class"]),
        ("django_pre s", r3(m["django_pre"])), ("setUp s", r3(m["setUp"])), ("tearDown s", r3(m["tearDown"] + m["cleanups"])),
        ("django_post s", r3(m["django_post"])), ("Hash calls", int(met["hash_n"])), ("Hash s", r3(met["hash_t"])),
        ("setUp hash calls", int(tsum(P, i, ["django_pre", "setUp"], "hash_n"))),
        ("Image encodes", int(met["pil_save_n"])), ("Renditions", int(met["rend_n"])), ("Storage saves", int(met["fs_save_n"])),
        ("Threads started", int(met["thread_n"])), ("Network connects", int(met["net_n"])),
        ("Class fixture cost (class total s)", r3(class_cost)), ("Class fixture cost (equal share s, allocation)", r3(class_share)),
        ("Own assertion calls", len(own_asserts)), ("Helper assertion calls", len(via_asserts)),
        ("subTest blocks executed", int(ph(P, i, "subtests", "n"))), ("Body source lines", t["body_lines"]),
        ("Total duration per profiled run", "|".join("%.3f" % x for x in all_totals)),
        ("Source reference", src_ref),
    ])
    rows.append(row)

COLS = list(rows[0].keys())
with open(os.path.join(args.out, "test-inventory.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, COLS); w.writeheader(); w.writerows(rows)
json.dump({"audited_commit": SHA, "columns": COLS, "tests": rows}, open(os.path.join(args.out, "test-inventory.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)

# ------------------------------------------------------------------ class summary
by_class = collections.defaultdict(list)
for r in rows:
    by_class[r["Module"] + "." + r["Test class"]].append(r)
crow = []
for ckey, rs in by_class.items():
    ck = "class:" + ckey
    cinfo = C[ckey]
    cs = {p: ph(P, ck, p) for p in CLASS_PHASES}
    tests_total = sum(r["Total duration"] for r in rs)
    crow.append(collections.OrderedDict([
        ("Class ID", ckey), ("Module", rs[0]["Module"]), ("File path", cinfo["file"]), ("Source line", cinfo["line"]), ("Kind", cinfo["kind"]),
        ("Base classes", join(cinfo["bases"], 200)), ("Tests", len(rs)), ("Functional area", rs[0]["Functional area ID"]),
        ("class_setup s", r3(cs["class_setup"])), ("setUpTestData s", r3(cs["setUpTestData"])), ("class_teardown s", r3(cs["class_teardown"])),
        ("Sum test setup s", r3(sum(r["Setup duration"] for r in rs))), ("Sum test body s", r3(sum(r["Test body duration"] for r in rs))),
        ("Sum test teardown s", r3(sum(r["Teardown duration"] for r in rs))),
        ("Class total s (class phases + tests)", r3(sum(cs.values()) + tests_total)),
        ("Mean test s", r3(tests_total / len(rs))), ("Max test s", r3(max(r["Total duration"] for r in rs))),
        ("SQL statements (tests)", sum(r["Database query count"] for r in rs)), ("SQL statements (class fixture)", int(sum(ph(P, ck, p, "sql_n") for p in CLASS_PHASES))),
        ("Hash calls (tests)", sum(r["Hash calls"] for r in rs)), ("Hash s (tests)", r3(sum(r["Hash s"] for r in rs))),
        ("Hash calls (class fixture)", int(sum(ph(P, ck, p, "hash_n") for p in CLASS_PHASES))), ("Hash s (class fixture)", r3(sum(ph(P, ck, p, "hash_t") for p in CLASS_PHASES))),
        ("Image encodes", sum(r["Image encodes"] for r in rs)), ("Renditions", sum(r["Renditions"] for r in rs)), ("Threads", sum(r["Threads started"] for r in rs)),
        ("setUp defined in", join(cinfo["setup_chain"]["setUp"], 200)), ("setUpTestData defined in", join(cinfo["setup_chain"]["setUpTestData"], 200)),
        ("Class settings overrides", join(cinfo["class_overrides"], 200)),
        ("P0 tests", sum(r["Business criticality"] == "P0" for r in rs)),
    ]))
crow.sort(key=lambda r: -r["Class total s (class phases + tests)"])
with open(os.path.join(args.out, "test-class-summary.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, list(crow[0].keys())); w.writeheader(); w.writerows(crow)

# ------------------------------------------------------------------ module summary
by_mod = collections.defaultdict(list)
for r in crow:
    by_mod[r["Module"]].append(r)
mrow = []
for mod, cs in by_mod.items():
    rs = [r for r in rows if r["Module"] == mod]
    tot = sum(c["Class total s (class phases + tests)"] for c in cs)
    durs = sorted(r["Total duration"] for r in rs)
    mrow.append(collections.OrderedDict([
        ("Module", mod), ("File path", cs[0]["File path"]), ("Application", mod.split(".")[0]), ("Classes", len(cs)), ("Tests", len(rs)),
        ("TestCase", sum(r["TestCase kind"] == "TestCase" for r in rs)), ("TransactionTestCase", sum(r["TestCase kind"] == "TransactionTestCase" for r in rs)),
        ("SimpleTestCase", sum(r["TestCase kind"] == "SimpleTestCase" for r in rs)),
        ("Total s", r3(tot)), ("Class fixture s", r3(sum(c["class_setup s"] + c["setUpTestData s"] + c["class_teardown s"] for c in cs))),
        ("Test setup s", r3(sum(r["Setup duration"] for r in rs))), ("Test body s", r3(sum(r["Test body duration"] for r in rs))),
        ("Test teardown s", r3(sum(r["Teardown duration"] for r in rs))), ("Mean test s", r3(statistics.mean(durs))), ("Median test s", r3(statistics.median(durs))),
        ("Max test s", r3(durs[-1])), ("SQL statements", sum(r["Database query count"] for r in rs)), ("SQL s", r3(sum(r["Database query duration"] for r in rs))),
        ("Hash calls", sum(r["Hash calls"] for r in rs) + sum(c["Hash calls (class fixture)"] for c in cs)),
        ("Hash s", r3(sum(r["Hash s"] for r in rs) + sum(c["Hash s (class fixture)"] for c in cs))),
        ("Image encodes", sum(r["Image encodes"] for r in rs)), ("Renditions", sum(r["Renditions"] for r in rs)),
        ("P0", sum(r["Business criticality"] == "P0" for r in rs)), ("P1", sum(r["Business criticality"] == "P1" for r in rs)),
        ("P2", sum(r["Business criticality"] == "P2" for r in rs)), ("P3", sum(r["Business criticality"] == "P3" for r in rs)),
    ]))
mrow.sort(key=lambda r: -r["Total s"])
with open(os.path.join(args.out, "module-summary.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, list(mrow[0].keys())); w.writeheader(); w.writerows(mrow)

# ------------------------------------------------------------------ dependencies (edges)
edges = []
for i in ids:
    t = S[i]; ckey = D[i]["module"] + "." + D[i]["class"]
    edges.append((TID[i], "member_of_class", ckey))
    for h in t["facts"]["helpers"]:
        edges.append((TID[i], "calls_helper", h))
    for tool in t["facts"]["tools"]:
        edges.append((TID[i], "calls_mcp_tool", tool))
    for o in sorted(set(t["facts"]["overrides"])):
        edges.append((TID[i], "overrides_setting", o))
    for g, kind in GROUP_OF.get(i, []):
        edges.append((TID[i], "in_duplicate_group", g))
for ckey, cinfo in C.items():
    for b in cinfo["bases"]:
        edges.append((ckey, "inherits", b or "?"))
    for hook in ("setUp", "setUpTestData", "setUpClass"):
        for owner in cinfo["setup_chain"][hook]:
            edges.append((ckey, "runs_" + hook + "_of", owner))
    for o in cinfo["class_overrides"]:
        edges.append((ckey, "class_overrides_setting", o))
    for hook, v in cinfo.get("setup_facts", {}).items():
        for h in v["facts"]["helpers"]:
            edges.append((ckey, hook + "_calls_helper", h))
with open(os.path.join(args.out, "test-dependencies.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh); w.writerow(["Source", "Relationship", "Target"]); w.writerows(edges)

# ------------------------------------------------------------------ traceability
with open(os.path.join(args.out, "test-traceability.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["Functional area ID", "Business functionality", "Application module (test)", "Source files (measured by coverage contexts)",
                "Database tables (measured from SQL)", "Permissions / scopes / flags (static)", "Endpoints (static)", "MCP tools (static)", "Test ID", "Fully qualified test identifier", "Business criticality"])
    for r in rows:
        i = r["Fully qualified test identifier"]; t = S[i]; f = t["facts"]
        ckey = "class:" + D[i]["module"] + "." + D[i]["class"]
        tables = sorted(set(P.get("tables", {}).get(i, [])) | set(P.get("tables", {}).get(ckey, [])))
        w.writerow([r["Functional area ID"], rubric.AREAS[r["Functional area ID"]], r["Module"], join([a for a, b in cov.get(i, [])[:8]], 500, ", "),
                    join([x for x in tables if x.split("_")[0] in ("core", "catalog", "sitemcp", "sitecontent", "auth", "wagtailcore", "wagtailimages")], 600, ", "),
                    join(f["perms"] + f["scopes"] + f["flags"], 400, ", "), join(f["reverse"] + f["urls"], 300, ", "), join(f["tools"], 300, ", "),
                    r["Test ID"], i, r["Business criticality"]])

# ------------------------------------------------------------------ duplicate groups
with open(os.path.join(args.out, "duplicate-groups.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["Group ID", "Classification", "Members", "Related test IDs", "Related test identifiers", "Compared assertions", "Shared behavior", "Unique behavior",
                "Historical purpose", "Current execution cost s (sum of member totals)", "Potential consolidation", "Coverage impact", "Risk assessment", "Recommendation", "Confidence level"])
    R = {r["Fully qualified test identifier"]: r for r in rows}
    for gid, kind, members in GROUPS:
        cost = sum(R[m]["Total duration"] for m in members)
        classes = sorted({S[m]["class"] for m in members})
        asserts = join([a for a in S[members[0]]["facts"]["asserts"]][:4], 400, " | ")
        if kind.startswith("Inherited"):
            shared = "One test function (%s.%s) executed once per subclass" % (S[members[0]]["owner_class"].split(".")[-1], S[members[0]]["method"])
            # A subclass changes what an inherited method observes only if it changes the fixture chain,
            # the class-level settings overrides, or a class attribute the method reads.
            CL = {c["class_id"]: c for c in static["classes"]}
            base = next((m for m in members if not truthy(S[m]["inherited"])), members[0])
            sig = lambda m: (str(S[m]["setup_chain"]), str(S[m]["class_overrides"]))
            body = S[base]["body_norm"]
            differing = []
            for m in members:
                cid = S[m]["module"] + "." + S[m]["class"]
                attrs = [a for a in CL.get(cid, {}).get("class_attrs", []) if ("self." + str(a)) in body or ("cls." + str(a)) in body]
                if m != base and (sig(m) != sig(base) or attrs):
                    differing.append(S[m]["class"])
            if not differing:
                unique = ("None found: every subclass (%s) runs the method with the same setUp/setUpTestData chain and the same class-level "
                          "settings overrides as the defining class, and defines no class attribute the method reads" % ", ".join(classes)[:300])
                cons, cov_imp, risk, rec, conf = ("Move the shared helpers/fixture into a test-less base or mixin so the method runs once (R-23)",
                                                 "None expected: same code, same fixture, same settings; the defining class keeps the execution",
                                                 "Low", "Consolidate: keep the test in its defining class, stop re-running it through subclasses. Executed-test count drops by the number of inherited members; distinct test functions unchanged",
                                                 "High (structural fact; fixture chain and overrides compared)")
            else:
                unique = "Fixture chain or settings differ in: " + ", ".join(differing)[:300]
                cons, cov_imp, risk, rec, conf = ("None unless the differing fixture is proven irrelevant to this method", "Removing an execution removes that fixture variant's coverage",
                                                 "Medium", "Keep. Fixture matrix; review individually", "High (structural fact)")
        elif kind.startswith("Exact"):
            shared = "Byte-identical test bodies in different classes/methods"
            unique = "Differs only by class fixture or settings: " + ", ".join(classes)[:300]
            cons, cov_imp, risk, rec, conf = ("Share one implementation through a mixin or subTest over the fixtures", "None if every fixture variant is still executed",
                                             "Low", "Consolidate the source, keep every execution", "High (text identity)")
        else:
            shared = "Same statement structure; only string/number literals differ"
            unique = "Different inputs or expected literals per member"
            cons, cov_imp, risk, rec, conf = ("Parameterise with subTest or a table of cases", "None if every case is retained as a sub-case",
                                             "Low", "Candidate for parameterisation; confirm each literal is a distinct boundary before merging", "Medium (structural similarity only)")
        hist = first_sentence(S[members[0]]["class_doc"]) or "Not discoverable from source"
        w.writerow([gid, kind, len(members), ", ".join(TID[m] for m in members), "; ".join(members)[:1500], asserts, shared, unique, hist, r3(cost), cons, cov_imp, risk, rec, conf])

# ------------------------------------------------------------------ per-run performance
with open(os.path.join(args.out, "performance-results.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["Record type", "Key", "Run", "Phase", "Seconds", "SQL statements", "SQL seconds", "Hash calls", "Hash seconds", "Image encodes", "Renditions", "Storage saves"])
    for n, pr in enumerate(profiles):
        run = "P%d" % (n + 1)
        for stage, secs in pr["stages"].items():
            w.writerow(["runner_stage", stage, run, stage, r3(secs), "", "", "", "", "", "", ""])
        w.writerow(["runner_stage", "total_wall", run, "total", r3(pr["total_wall"]), "", "", "", "", "", "", ""])
        for i in ids:
            for p in TEST_PHASES:
                e = pr["phases"].get(i, {}).get(p)
                if e:
                    w.writerow(["test", TID[i], run, p, r3(e.get("t", 0)), int(e.get("sql_n", 0)), r3(e.get("sql_t", 0)), int(e.get("hash_n", 0)), r3(e.get("hash_t", 0)), int(e.get("pil_save_n", 0)), int(e.get("rend_n", 0)), int(e.get("fs_save_n", 0))])
        for ckey in by_class:
            for p in CLASS_PHASES:
                e = pr["phases"].get("class:" + ckey, {}).get(p)
                if e:
                    w.writerow(["class", ckey, run, p, r3(e.get("t", 0)), int(e.get("sql_n", 0)), r3(e.get("sql_t", 0)), int(e.get("hash_n", 0)), r3(e.get("hash_t", 0)), int(e.get("pil_save_n", 0)), int(e.get("rend_n", 0)), int(e.get("fs_save_n", 0))])

print("inventory rows", len(rows), "classes", len(crow), "modules", len(mrow), "dup groups", len(GROUPS), "edges", len(edges))
