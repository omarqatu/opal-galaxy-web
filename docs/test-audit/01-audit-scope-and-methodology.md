# 01 — Audit scope and methodology

## 1.1 Scope

| Item | Value |
|---|---|
| Repository | `omarqatu/opal-galaxy-web` (public) |
| Audited commit | `f6ad043d0689fee9da74cea8b01e01e81e7be346` — tip of `main` on 2026-12-28 ("Fix home page: gallery photo opened the brand video dialog (#69)") |
| Audit branch | `claude/modest-knuth-q6vey1`, created from that commit |
| Phase | 0 — discovery, measurement, documentation, planning. **No optimization is implemented.** |
| In scope | Every test in the repository, the way CI executes them, and the cost and protective value of each |
| Out of scope | Changing application code, tests, settings, dependencies, migrations or workflows; production and staging systems; real data |

**Stack as verified at the audited commit:** Python (3.12 in CI and in the Docker image; 3.13.18 in the audit
session), Django 5.2.20, Wagtail 7.0.10, psycopg 3.2.13, Pillow 13.0.0, PostgreSQL 17 (`postgres:17-alpine`),
gunicorn + WhiteNoise, one GitHub Actions workflow, Docker image on GHCR deployed by Coolify. Four first-party
Django apps: `core`, `catalog`, `sitemcp` (OAuth 2.1 server and gallery/album MCP tools), `sitecontent`
(Content MCP). The only test framework in use is Django's `unittest`-based runner; `pytest` is not configured
(no `conftest.py`, `pytest.ini`, `tox.ini` or `setup.cfg`).

## 1.2 Evidence labels

Every statement in these documents carries one of these labels, explicitly or through the table it sits in.

| Label | Meaning |
|---|---|
| **VERIFIED** | Read directly from the repository at the audited commit, from the GitHub REST API, or from a job log |
| **MEASURED** | Produced by a tool in `tools/` running the unchanged suite (or a stated experiment) on PostgreSQL 17 |
| **INFERRED** | Derived by a documented rule from source text (classification, objectives, readiness classes) |
| **ESTIMATED** | A projection from measured numbers; the arithmetic is shown |
| **NOT MEASURED** | No evidence was obtainable; the reason is in `16-limitations-and-open-questions.md` |
| **NOT APPLICABLE** | The question does not apply to this repository |

## 1.3 Identifier scheme (used consistently in every file)

| Prefix | Object | Defined in |
|---|---|---|
| `T0001`–`T2090` | One executable test, numbered in alphabetical order of its fully qualified identifier at the audited commit | `data/test-inventory.csv` |
| `module.Class` | A test class (fully qualified) | `data/test-class-summary.csv` |
| `F01`–`F21` | Functional area | `tools/rubric.py`, §1.6 |
| `FND-nn` | Finding | the document that reports it; index in `00-executive-summary.md` |
| `EXP-A`…`EXP-N` | Controlled experiment | `11-optimization-experiments.md` |
| `R-nn` | Recommendation / backlog item | `13-optimization-roadmap.md` |
| `RSK-nn` | Risk | `14-risk-register.md` |
| `DGnnn` | Duplicate-candidate group | `data/duplicate-groups.csv` |
| `PC01`–`PC18` | Protected-behaviour category | `09-security-critical-tests.md` |
| `Mnn` | Mutant of the mutation sample | `08-coverage-and-quality.md` |

Test IDs are stable for the audited commit. They are positional, so a later commit that adds or renames tests
must be re-keyed by the fully qualified identifier, which is the durable key in every data file.

## 1.4 Environment of the measurements (MEASURED / VERIFIED)

| Property | Audit session | GitHub Actions (for comparison) |
|---|---|---|
| CPU | Intel Xeon Processor @ 2.10 GHz (model string as exposed by the hypervisor), 4 vCPU, 1 thread per core | Standard GitHub-hosted runner; model not logged (NOT MEASURED) |
| CPU quota | none (`cpu.max` absent) | not logged |
| Memory | 16.47 GB total, ≈15 GB available | not logged |
| Storage | ext4 on a virtual disk (`/dev/vda`), 727 MB/s sequential synchronous write (256 MB `dd`, `oflag=dsync`) | not logged |
| Operating system | Ubuntu 24.04.5 LTS, kernel 6.18.44 | `ubuntu-26.04`, image `20261214.36.1` |
| Python | 3.13.18 | 3.12.16 |
| Django / Wagtail / psycopg | 5.2.20 / 7.0.10 / 3.2.13 (resolved from the same `requirements.txt` ranges) | 5.2.20 / 7.0.10 / 3.2.13 |
| PostgreSQL | 17.12 (`postgres:17-alpine`, Docker 29.10.2, overlayfs), confirmed through Django's own connection with `SELECT version()` | `postgres:17-alpine` service container |
| Database configuration | image defaults: `shared_buffers=128MB`, `fsync=on`, `synchronous_commit=on`, `full_page_writes=on`, `work_mem=4MB`, `max_connections=100` | image defaults |
| Environment variables | `DEBUG=1`, `DATA_DIR=<empty directory per run>`, `DATABASE_URL=postgres://…@localhost:5432/opal` | identical names and meaning |
| Test command (baseline) | `python manage.py test --noinput --timing` | `python manage.py test --noinput` |
| Installed distributions | 38 relevant packages, listed in §1.9 | resolved at run time |

`--timing` only adds Django's own database set-up/tear-down report after the run; it does not change what runs.
The audit session's Python minor version differs from CI's (3.13 vs 3.12). The session was provisioned that way
and the task forbids changing the environment definition; all 2,090 tests pass on both. Absolute seconds are
therefore **not** transferable to CI; ratios and counts are (see `16-limitations-and-open-questions.md`, L-01).

## 1.5 Method by section

| Section | Method | Tool | Output |
|---|---|---|---|
| Discovery | (a) AST scan of every `.py` file, resolving base classes across files and listing inherited methods; (b) the real Django runner building its suite without running it; the two ID sets are compared | `static_inventory.py`, `audit_runner.py` (`AUDIT_LIST_ONLY=1`) | 2,090 = 2,090, zero differences |
| Baseline | The unchanged command, three times, one after another, alone on the machine, each from an empty `DATA_DIR` and a freshly created database | `timed_run.py`, `cpu_sampler.py` | `performance-summary.json` → `baseline_runs` |
| Profiling | A runner subclass selected with `--testrunner` on the command line. It times nine **exclusive** phases with a phase stack, so a second is attributed to exactly one phase, and counts SQL statements, PBKDF2 calls, image encodes, renditions, storage writes, threads and outbound connections inside each phase | `audit_runner.py` | `performance-results.csv`, inventory columns 32–39 |
| Instrumentation overhead | The same two modules run six times, alternating plain and instrumented | `timed_run.py` | `11-optimization-experiments.md` (EXP-OVH): 64.20 s plain, 64.21 s instrumented |
| Inventory and classification | One row per test, merged from the static scan, the profile, the coverage contexts and the order/parallel runs; classification by the rule set in `rubric.py` | `build_inventory.py`, `rubric.py` | `test-inventory.csv/json` |
| Coverage | `coverage.py` 7.18.1 from an isolated `pip --target` directory, branch coverage, `dynamic_context = test_function` so each executed line is tied to the test that ran it | `coverage_contexts.py` | `coverage-matrix.csv`, inventory column 22 |
| Mutation sample | 20 hand-written mutants of security-critical conditionals applied to a disposable copy; only the tests that execute the mutated line are run, on a fresh database per mutant; every kill is confirmed by a control run without the mutant; one higher-order mutant (M11+M12) | `mutation_sample.py` | `mutation-sample.csv` |
| Order independence | Full runs with `--reverse` and with `--shuffle 20261228` | Django flags | `parallel-readiness.csv`, inventory column 44 |
| Parallel readiness | `--parallel 4` without and with `tblib`, `--parallel 2`, `--parallel auto`; two further `--parallel 4` runs with a probe that logs (and optionally resets) the language each test inherits | Django flags, isolated `tblib` 3.2.2, `lang_probe_runner.py` | `10-parallel-readiness.md` |
| Experiments | One controlled variable each, through an out-of-tree settings module, a command-line flag, or a patch applied to a disposable copy | `audit_settings.py`, `exp_fixture_patch.py` | `optimization-experiments.csv` |
| CI history | REST API through `gh`: runs, jobs, step timestamps, job logs | `ci_collect.py` | `ci-history.csv` |

**Paired runs.** A full serial run takes about 33 minutes in the audit session and uses about 0.85 of one of the
four cores. To finish in bounded time, comparisons between a baseline and a variant were run as **pairs at the
same moment under the same machine load** (four full runs side by side, each with its own database and data
directory), and are compared only with their partner. The three baseline runs, the parallel runs and the overhead
runs were executed alone. Each table states which condition applies.

**Double counting.** Phase times are exclusive by construction. Sub-measurements (SQL, hashing, image work) are
*inside* phase times and are always presented as "of which", never added to them. Class-level fixture time is kept
in its own columns; the inventory's per-test durations exclude it, and one supplementary column gives an equal-share
allocation that is labelled as an allocation.

## 1.6 Classification rubric (INFERRED, rule-based; `tools/rubric.py`)

**Test level**

| Level | Rule |
|---|---|
| Unit | `SimpleTestCase` (no database) |
| Component | Database-backed `TestCase` that calls project code directly: no HTTP client, no JSON-RPC, no management command, no threads |
| Integration | Drives the stack through `django.test.Client` (URL routing, middleware, templates), the `/mcp` JSON-RPC endpoint, a management command, real threads on separate connections, or `MigrationExecutor` |
| System | Multi-step business scenarios in the `*_acceptance` and `*_multiagent` modules and `Scenario` subclasses: real OAuth consent and token exchange followed by a tool workflow |
| End-to-end | A real browser. Only `tests/browser/homepage_dialogs.js`; not part of the Django suite |

**Purpose.** Sixteen tags (Functional, Regression, Security, Authorization, Authentication, Validation, Database
integrity, Migration, Concurrency, Performance, Accessibility, Localization, Rendering, Compatibility, Error
handling, Data integrity). A test receives every tag whose keyword pattern matches its identifier, docstrings,
assertions and referenced tools, permissions, scopes and flags. The *primary* purpose is the first tag in this
order: Migration, Concurrency, Authentication, Authorization, Security, Performance, Database integrity, Data
integrity, Validation, Error handling, Compatibility, Localization, Accessibility, Rendering, Regression,
Functional. The inventory keeps all tags (`Purpose tags`).

**Business criticality — never derived from execution cost**

| Level | Definition | Rule |
|---|---|---|
| P0 — Critical | A regression would expose private or unapproved content, weaken authentication or authorization, publish or unpublish without a person's approval, lose or corrupt production data (migrations included), lose a customer lead, or let search engines index a host that must stay unindexed | Functional areas F02, F13, F14, F15, F16, F21; any test tagged Authentication, Authorization, Security, Migration, Concurrency or Database integrity outside the presentation areas; lead-form validation, security and delivery tests |
| P1 — High | A core business workflow stops working without a security or data-loss consequence | Everything else in the gallery, album, catalogue, content and contact areas |
| P2 — Medium | Presentation, wording, localisation, admin ergonomics or analytics are wrong; the workflow still completes | Areas F01, F05, F06 unless security-tagged; presentation classes inside critical modules |
| P3 — Low | Design-system hygiene, documentation consistency, measurement-only checks | `DesignSystemTests`, `DocumentationTests`, `TemplateHygieneTests`, `BreadcrumbTests`, `FooterAndMotionTests`, the two `*_performance` modules |

**Security criticality:** Critical (authentication/authorization/security tag *and* a token, scope, consent,
fingerprint, expiry, replay, privacy, SSRF, signature or permission mechanism is named), High (the tag alone),
Medium (concurrency, database integrity, migration or validation), Low (otherwise).

**Positive / negative / edge:** keyword rules on the method name and docstring (`refus`, `reject`, `cannot`,
`never`, `forbidden`, `without`, `not_` … → Negative; `empty`, `twice`, `duplicate`, `concurrent`, `expired`,
`boundary`, `thirty` … → Edge case; otherwise Positive).

These rules are deliberately simple and reproducible. Their accuracy was spot-checked, not exhaustively reviewed;
the "Confidence level" column says Medium for every rule-based field. Counts by class are in
`02-current-test-architecture.md` §2.9.

## 1.7 Functional areas

| ID | Area | Test modules |
|---|---|---|
| F01 | Public website pages, navigation and design system | `core.tests` (most classes) |
| F02 | Search-engine indexing control | `core.test_indexing` |
| F03 | Quote form and lead capture | `core.test_leads` |
| F04 | Contact settings, working hours, click log | `core.test_contact`, `core.test_contact_hours` |
| F05 | Analytics tags | `core.test_analytics` |
| F06 | Home-page brand video | `core.test_brand_video` |
| F07 | Gallery visibility rule and image immutability | `core.test_visibility`, `sitemcp.tests.test_visibility_compat`, gallery classes of `core.tests` |
| F08 | Gallery albums: models, rules, public pages | `core.test_albums` |
| F09 | Album editor and gallery roles in the admin | `core.test_album_admin` |
| F10 | Catalogue models, drafts, import | `catalog.tests.*`, `core.tests.CatalogAdminTests` |
| F11 | Photo batch pipeline, privacy confirmation, AI metadata | `sitemcp.tests.test_batches`, `test_ai_and_commands` |
| F12 | MCP transport and gallery tools | `sitemcp.tests.test_mcp` |
| F13 | OAuth 2.1 authorization server | `sitemcp.tests.test_oauth` |
| F14 | MCP permissions and role boundaries | `sitemcp.tests.test_permissions` |
| F15 | Gallery publication | `sitemcp.tests.test_publication`, `test_review_findings` |
| F16 | Gallery unpublication | `sitemcp.tests.test_unpublication` |
| F17 | MCP attachment upload | `sitemcp.tests.test_attachments` |
| F18 | Album management over MCP | `sitemcp.tests.test_album*` (6 modules) |
| F19 | Content MCP | `sitecontent.tests.*` except expansion |
| F20 | Catalogue expansion | `sitecontent.tests.test_expansion*` |
| F21 | Migrations on populated databases | every `*Migration*` class, `test_migrations` ×2, `core.test_contact_migrations` |

## 1.8 What "unchanged" means here

`git diff f6ad043 -- . ':!docs/test-audit'` is empty on the audit branch. Instrumentation is injected only by
command-line options (`--testrunner`, `--settings`) and `PYTHONPATH`; extra packages (`coverage`, `tblib`,
`matplotlib`, `markdown`) live in `pip install --target` directories outside the repository and are added to
`PYTHONPATH` only for the runs that need them. Source-changing experiments ran on `tar` copies of the checkout
that contain no `.git` directory; `exp_fixture_patch.py` and `mutation_sample.py` refuse or avoid the checkout.

## 1.9 Installed distributions in the audit session

`anyascii 0.3.3 · asgiref 3.14.0 · beautifulsoup4 4.15.0 · certifi 2026.10.19 · charset-normalizer 3.5.1 ·
defusedxml 0.7.1 · dj-database-url 2.3.0 · Django 5.2.20 · django-filter 26.2 · django-modelcluster 6.5.1 ·
django-permissionedforms 0.1 · django-stubs-ext 6.1.4 · django-taggit 6.1.0 · django-tasks 0.7.0 ·
django-treebeard 4.8.0 · djangorestframework 3.18.3 · draftjs_exporter 5.2.0 · et_xmlfile 2.0.0 · filetype 1.2.0 ·
gunicorn 26.2.0 · idna 3.20 · laces 0.1.2 · openpyxl 3.1.5 · packaging 26.3 · phonenumbers 9.0.45 · pillow 13.0.0 ·
pillow_heif 1.9.0 · psycopg 3.2.13 · psycopg-binary 3.2.13 · requests 2.34.2 · six 1.17.0 · soupsieve 4.1.3 ·
sqlparse 0.6.1 · telepath 0.3.1 · urllib3 2.8.1 · wagtail 7.0.10 · whitenoise 6.12.0 · Willow 1.12.0`

Isolated, audit-only: `coverage 7.18.1`, `tblib 3.2.2`, `matplotlib 3.11.2`, `markdown 3.11.5`, `mermaid 11` (npm).
