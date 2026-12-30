#!/usr/bin/env python3
"""Static (AST) discovery of every test in the repository, independent of the Django runner.

Usage: static_inventory.py <repo root> <out.json>

For every test class it resolves base classes across files, linearises the hierarchy and lists
every executable test method (own and inherited).  For every test it extracts, from the source of
the test method AND of the ``self.<helper>()`` methods / module-level helper functions it calls
(two levels deep): assertions, URLs, reverse() names, MCP tool names, models, project symbols,
permission and scope strings, settings overrides, mocks, user creation, image work, threads, etc.
Nothing is executed; nothing is imported from the project.
"""
import ast, json, os, re, sys

ROOT = os.path.abspath(sys.argv[1])
SKIP_DIRS = {".git", "node_modules", "__pycache__", "staticfiles", "test-audit", ".venv", "venv"}
FRAMEWORK_BASES = {
    "django.test.TestCase": "TestCase", "django.test.TransactionTestCase": "TransactionTestCase",
    "django.test.SimpleTestCase": "SimpleTestCase", "django.test.LiveServerTestCase": "LiveServerTestCase",
    "django.test.testcases.TestCase": "TestCase", "unittest.TestCase": "unittest.TestCase",
    "wagtail.test.utils.WagtailPageTestCase": "TestCase", "wagtail.test.utils.WagtailTestUtils": None,
}
PROJECT_APPS = ("core", "catalog", "sitemcp", "sitecontent", "opal")

modules = {}   # dotted -> dict(file, tree, imports{name: dotted}, classes{name: ClassDef}, funcs{name: FunctionDef})
for dirpath, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for f in files:
        if f.endswith(".py"):
            path = os.path.join(dirpath, f)
            rel = os.path.relpath(path, ROOT)
            dotted = rel[:-3].replace(os.sep, ".")
            if dotted.endswith(".__init__"):
                dotted = dotted[:-9]
            try:
                src = open(path, encoding="utf-8").read()
                tree = ast.parse(src)
            except SyntaxError:
                continue
            imports = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        imports[(a.asname or a.name).split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                elif isinstance(node, ast.ImportFrom):
                    base = node.module or ""
                    if node.level:
                        pkg = dotted.split(".")
                        pkg = pkg[:len(pkg) - node.level] if not rel.endswith("__init__.py") else pkg[:len(pkg) - node.level + 1]
                        base = ".".join(pkg + ([node.module] if node.module else []))
                    for a in node.names:
                        imports[a.asname or a.name] = base + "." + a.name
            modules[dotted] = {
                "file": rel, "tree": tree, "imports": imports, "src": src.splitlines(),
                "classes": {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)},
                "funcs": {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))},
            }


def dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = dotted_name(node.value)
        return inner + "." + node.attr if inner else None
    return None


def resolve(mod, name):
    """Resolve a (possibly dotted) name used in module `mod` to a fully dotted path."""
    if name is None:
        return None
    head, _, rest = name.partition(".")
    m = modules[mod]
    if head in m["classes"]:
        return mod + "." + name
    if head in m["imports"]:
        return m["imports"][head] + ("." + rest if rest else "")
    return name


def class_at(dotted):
    if not dotted:
        return None
    mod, _, cls = dotted.rpartition(".")
    if mod in modules and cls in modules[mod]["classes"]:
        return mod, modules[mod]["classes"][cls]
    return None


_mro_cache = {}
def mro(dotted):
    """Depth-first, left-to-right, last-occurrence-wins linearisation (matches C3 for this code base)."""
    if dotted in _mro_cache:
        return _mro_cache[dotted]
    out = [dotted]
    found = class_at(dotted)
    if found:
        mod, node = found
        for base in node.bases:
            for item in mro(resolve(mod, dotted_name(base))):
                if item in out:
                    out.remove(item)
                out.append(item)
    _mro_cache[dotted] = out
    return out


def framework_kind(dotted):
    kinds = [FRAMEWORK_BASES[c] for c in mro(dotted) if FRAMEWORK_BASES.get(c)]
    if not kinds:
        return None
    for k in ("TestCase", "LiveServerTestCase", "TransactionTestCase", "SimpleTestCase", "unittest.TestCase"):
        if k in kinds:
            # django.test.TestCase derives from TransactionTestCase; the most specific listed base wins
            return kinds[0] if kinds[0] in ("TestCase", "TransactionTestCase", "SimpleTestCase") else k
    return kinds[0]


def methods_of(node):
    return {n.name: n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def override_keys(decorators_or_call):
    keys = []
    for d in decorators_or_call:
        if isinstance(d, ast.Call) and (dotted_name(d.func) or "").endswith(("override_settings", "settings", "modify_settings")):
            for kw in d.keywords:
                if kw.arg:
                    keys.append(kw.arg)
                elif isinstance(kw.value, ast.Name):      # **CONSTANT
                    keys.append("**" + kw.value.id)
    return keys


RX_TOOL = re.compile(r"\bopal_[a-z]+_[a-z_]+\b")
RX_PERM = re.compile(r"^(core|catalog|sitemcp|sitecontent|wagtailadmin|wagtailimages|wagtailcore|auth)\.[a-z_]+$")
RX_SCOPE = re.compile(r"\b(?:gallery|content|albums?|photos?):[a-z_]+\b")
RX_FLAG = re.compile(r"\bOPAL_[A-Z_]+\b|\bINDEXABLE_HOSTS\b|\bTURNSTILE_[A-Z_]+\b")


def analyse(mod, fn, cls_mro, depth=0, seen=None, own=True):
    """Collect facts from a function body, following self.helper() and module helper calls."""
    seen = seen if seen is not None else set()
    f = {k: [] for k in ("asserts", "urls", "reverse", "tools", "models", "symbols", "perms", "scopes", "flags",
                         "overrides", "mocks", "helpers", "raises")}
    c = {k: 0 for k in ("create_user", "create_superuser", "set_password", "make_password", "check_password",
                        "client_login", "force_login", "authenticate", "image_new", "image_helper", "rendition",
                        "thread", "sleep", "subtest", "client_get", "client_post", "rpc", "call_command",
                        "assert_num_queries", "tempfile", "fs", "migration_executor", "loops", "connection_sql",
                        "requests_net", "timezone_patch", "revisions", "seed_site")}
    m = modules[mod]
    f["overrides"] += override_keys(fn.decorator_list)
    for node in ast.walk(fn):
        if isinstance(node, (ast.For, ast.While)):
            c["loops"] += 1
        if isinstance(node, ast.With):
            f["overrides"] += override_keys([i.context_expr for i in node.items])
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            f["tools"] += RX_TOOL.findall(s)
            f["scopes"] += RX_SCOPE.findall(s)
            f["flags"] += RX_FLAG.findall(s)
            if RX_PERM.match(s):
                f["perms"].append(s)
            if s.startswith("/") and len(s) < 120 and " " not in s and not s.startswith("//"):
                f["urls"].append(s)
        if isinstance(node, ast.JoinedStr):
            try:
                s = ast.unparse(node)[2:-1] if ast.unparse(node).startswith("f") else ""
            except Exception:
                s = ""
            if s.startswith("/") and len(s) < 120 and " " not in s:
                f["urls"].append(s)
        if isinstance(node, ast.Name):
            target = m["imports"].get(node.id)
            if target and target.split(".")[0] in PROJECT_APPS:
                parts = target.split(".")
                if "tests" in parts or parts[-2:-1] == ["tests"] or any(p.startswith("test") for p in parts[:-1]):
                    pass
                elif len(parts) >= 3 and parts[1] == "models" or (len(parts) >= 2 and parts[-2] == "models"):
                    f["models"].append(parts[0] + "." + parts[-1])
                    f["symbols"].append(target)
                else:
                    f["symbols"].append(target)
            elif target and target.startswith(("wagtail.models.", "wagtail.images.models.", "django.contrib.auth.models.")):
                f["models"].append(target.split(".")[-3 if target.startswith("django") else 0] + "." + target.split(".")[-1]
                                   if not target.startswith("wagtail") else "wagtail." + target.split(".")[-1])
        if isinstance(node, ast.Attribute):
            base = dotted_name(node)
            if base:
                head = base.split(".")[0]
                target = m["imports"].get(head)
                if target and target.split(".")[0] in PROJECT_APPS and "tests" not in target.split("."):
                    f["symbols"].append(target + "." + ".".join(base.split(".")[1:2]))
        if isinstance(node, ast.Call):
            name = dotted_name(node.func) or ""
            last = name.split(".")[-1]
            if name.startswith("self.assert") or last in ("fail",) and name.startswith("self."):
                try:
                    f["asserts"].append(re.sub(r"\s+", " ", ast.unparse(node))[:170])
                except Exception:
                    f["asserts"].append(last)
                if last in ("assertRaises", "assertRaisesMessage", "assertRaisesRegex") and node.args:
                    f["raises"].append(dotted_name(node.args[0]) or "?")
                if last == "assertNumQueries":
                    c["assert_num_queries"] += 1
            if last == "reverse" and node.args and isinstance(node.args[0], ast.Constant):
                f["reverse"].append(str(node.args[0].value))
            if last in ("patch", "object", "dict") and ("patch" in name):
                if node.args:
                    try:
                        f["mocks"].append(re.sub(r"\s+", " ", ast.unparse(node.args[0]))[:80].strip("'\""))
                    except Exception:
                        pass
            for key, names in (("create_user", ("create_user",)), ("create_superuser", ("create_superuser",)),
                               ("set_password", ("set_password",)), ("make_password", ("make_password",)),
                               ("check_password", ("check_password",)), ("force_login", ("force_login",)),
                               ("authenticate", ("authenticate",)), ("sleep", ("sleep",)), ("subtest", ("subTest",)),
                               ("call_command", ("call_command",)), ("migration_executor", ("MigrationExecutor",)),
                               ("rendition", ("get_rendition", "get_renditions", "create_rendition")),
                               ("revisions", ("save_revision",)), ("thread", ("Thread", "ThreadPoolExecutor", "Barrier"))):
                if last in names:
                    c[key] += 1
            if name.endswith("client.login"):
                c["client_login"] += 1
            if name in ("Image.new", "PIL.Image.new"):
                c["image_new"] += 1
            if last in ("photo_bytes", "upload_file", "image_file", "png_bytes", "jpeg_bytes", "make_image", "get_test_image_file", "tiny_png", "jpeg", "png"):
                c["image_helper"] += 1
            if re.search(r"client\.(get|head|options)$", name):
                c["client_get"] += 1
            if re.search(r"client\.(post|put|patch|delete)$", name):
                c["client_post"] += 1
            if last in ("rpc", "call", "ok", "fails", "tool", "mcp") and name.startswith("self."):
                c["rpc"] += 1
            if name.startswith(("tempfile.", "shutil.")) or last in ("TemporaryDirectory", "mkdtemp", "NamedTemporaryFile"):
                c["tempfile"] += 1
            if last in ("read_bytes", "write_bytes", "read_text", "write_text", "exists", "unlink", "open", "rmtree", "mkdir") and not name.startswith("Image"):
                c["fs"] += 1
            if last in ("cursor",) or name.endswith("cursor.execute"):
                c["connection_sql"] += 1
            if name.startswith("requests.") or last in ("urlopen",):
                c["requests_net"] += 1
            if last == "seed_site" or (last == "call_command" and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "seed_site"):
                c["seed_site"] += 1
            # follow helpers
            if depth < 2:
                target = None
                if name.startswith("self.") and name.count(".") == 1 or name.startswith("cls.") and name.count(".") == 1:
                    for klass in cls_mro:
                        found = class_at(klass)
                        if found and last in methods_of(found[1]):
                            target = (found[0], methods_of(found[1])[last], klass + "." + last)
                            break
                elif "." not in name and name in m["funcs"]:
                    target = (mod, m["funcs"][name], mod + "." + name)
                elif "." not in name and name in m["imports"]:
                    tmod, _, tfn = m["imports"][name].rpartition(".")
                    if tmod in modules and tfn in modules[tmod]["funcs"] and ("test" in tmod):
                        target = (tmod, modules[tmod]["funcs"][tfn], tmod + "." + tfn)
                if target and target[2] not in seen and not last.startswith("assert"):
                    seen.add(target[2])
                    f["helpers"].append(target[2])
                    sub_f, sub_c = analyse(target[0], target[1], cls_mro, depth + 1, seen, own=False)
                    for k in f:
                        if k == "asserts":
                            f[k] += ["[via %s] %s" % (last, a) for a in sub_f[k] if not a.startswith("[via")][:6]
                        else:
                            f[k] += sub_f[k]
                    for k in c:
                        c[k] += sub_c[k]
    return f, c


def doc_and_comments(mod, fn):
    doc = ast.get_docstring(fn) or ""
    lines = modules[mod]["src"]
    comments = []
    i = fn.lineno - 2
    while i >= 0 and lines[i].strip().startswith(("#", "@")):
        if lines[i].strip().startswith("#"):
            comments.insert(0, lines[i].strip().lstrip("# "))
        i -= 1
    end = getattr(fn, "end_lineno", fn.lineno)
    inline = [l.split("#", 1)[1].strip() for l in lines[fn.lineno:end] if "#" in l and not l.strip().startswith(("'", '"'))
              and re.search(r"(^|\s)#\s", l)]
    return re.sub(r"\s+", " ", doc).strip(), " ".join(comments), inline[:4]


out = {"classes": [], "tests": [], "non_django": []}
for mod, m in sorted(modules.items()):
    for cname, node in m["classes"].items():
        dotted = mod + "." + cname
        kind = framework_kind(dotted)
        if not kind:
            continue
        chain = mro(dotted)
        cls_overrides = []
        setup_chain = {"setUp": [], "setUpTestData": [], "setUpClass": [], "tearDown": [], "tearDownClass": []}
        all_methods = {}
        for klass in chain:
            found = class_at(klass)
            if not found:
                continue
            kmod, knode = found
            cls_overrides += override_keys(knode.decorator_list)
            for name, fn in methods_of(knode).items():
                if name in setup_chain:
                    setup_chain[name].append(klass)
                all_methods.setdefault(name, (kmod, fn, klass))
        fixtures_attr = [n for n in node.body if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in ("fixtures", "databases", "serialized_rollback", "available_apps", "reset_sequences")
            for t in n.targets)]
        tests = sorted(n for n in all_methods if n.startswith("test"))
        setup_facts = {}
        for hook in ("setUpClass", "setUpTestData", "setUp", "tearDown", "tearDownClass"):
            agg_f, agg_c = None, None
            for klass in setup_chain[hook]:
                kmod, knode = class_at(klass)
                sf, sc = analyse(kmod, methods_of(knode)[hook], chain)
                if agg_f is None:
                    agg_f, agg_c = sf, sc
                else:
                    for k in agg_f: agg_f[k] += sf[k]
                    for k in agg_c: agg_c[k] += sc[k]
            if agg_f is not None:
                setup_facts[hook] = {"facts": {k: sorted(set(v)) for k, v in agg_f.items()}, "counts": agg_c}
        out["classes"].append({
            "class_id": dotted, "module": mod, "file": m["file"], "line": node.lineno, "kind": kind,
            "bases": [resolve(mod, dotted_name(b)) for b in node.bases], "mro": chain,
            "doc": re.sub(r"\s+", " ", ast.get_docstring(node) or "").strip(),
            "class_overrides": sorted(set(cls_overrides)), "setup_chain": setup_chain,
            "class_attrs": [ast.unparse(n)[:120] for n in fixtures_attr], "n_tests": len(tests),
            "abstract_base": len(tests) == 0, "setup_facts": setup_facts,
        })
        for name in tests:
            kmod, fn, owner = all_methods[name]
            facts, counts = analyse(kmod, fn, chain)
            doc, pre, inline = doc_and_comments(kmod, fn)
            decos = [re.sub(r"\s+", " ", ast.unparse(d))[:120] for d in fn.decorator_list]
            out["tests"].append({
                "id": dotted + "." + name, "module": mod, "class": cname, "method": name,
                "file": modules[kmod]["file"], "line": fn.lineno, "end_line": getattr(fn, "end_lineno", fn.lineno),
                "owner_class": owner, "inherited": owner != dotted, "kind": kind,
                "parent": [resolve(mod, dotted_name(b)) for b in node.bases],
                "doc": doc, "pre_comment": pre, "inline_comments": inline, "decorators": decos,
                "class_doc": re.sub(r"\s+", " ", ast.get_docstring(node) or "").strip(),
                "facts": {k: (v if k == "asserts" else sorted(set(v))) for k, v in facts.items()},
                "counts": counts, "class_overrides": sorted(set(cls_overrides)),
                "setup_chain": setup_chain, "body_lines": getattr(fn, "end_lineno", fn.lineno) - fn.lineno + 1,
                "body_norm": "\n".join(ast.unparse(st) for st in fn.body
                                       if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str))),
                "skip": any("skip" in d for d in decos), "expected_failure": any("expectedFailure" in d for d in decos),
            })
    # pytest-style module-level test functions (not collected by the Django runner)
    if os.path.basename(m["file"]).startswith("test") or m["file"].endswith("_test.py"):
        for fname in m["funcs"]:
            if fname.startswith("test_"):
                out["non_django"].append({"kind": "module-level function", "id": mod + "." + fname, "file": m["file"]})

# Non-Python test assets
for dirpath, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for f in files:
        rel = os.path.relpath(os.path.join(dirpath, f), ROOT)
        if re.search(r"(\.spec\.|\.test\.)(js|ts)$", f) or (rel.startswith("tests" + os.sep) and not f.endswith(".pyc")):
            out["non_django"].append({"kind": "non-Django test asset", "id": rel, "file": rel})

json.dump(out, open(sys.argv[2], "w"), indent=0)
print("classes", len(out["classes"]), "tests", len(out["tests"]), "non_django", len(out["non_django"]))
