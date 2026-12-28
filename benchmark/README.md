# Phase 1 benchmark

Measurement tooling for the AI-assisted field gallery. **Not production code.**

- Nothing here is imported by the Django project.
- `requirements-benchmark.txt` is separate from the project's `requirements.txt`
  on purpose; none of it ships in the container image.
- Evaluation images and run outputs are git-ignored and never committed.

Read `PROTOCOL.md` first: it defines what is measured and why.

## Quick start

```bash
python -m benchmark.tests.run_all
```

```bash
python benchmark/tools/make_fixtures.py --out benchmark/datasets/fixtures
python -m benchmark.harness.cli --manifest benchmark/datasets/fixtures/manifest.json --provider fake
```

```bash
python -m benchmark.harness.cli --estimate-only --images 200
```

## Two guards you cannot switch off from a flag

1. **No client photograph leaves this machine.** Any path inside the repository
   is refused (`seed/images/gal-*.jpg` are Opal's real gallery), and every
   manifest entry must declare a licence or consent and `client_photograph:
   false`. This stands until Opal Galaxy's written approval arrives.
2. **No paid call without an approved budget.** A billing provider refuses to
   construct unless `OPAL_BENCHMARK_BUDGET_APPROVAL=YYYY-MM-DD:<approver>` is
   set or `--budget-approved` is passed — and refuses to run at all without
   `--max-usd`, because a token authorises spending but does not bound it.

Both fail closed.

A third separation is structural rather than a guard: the deciding pipeline
cannot reach ground truth, so the benchmark cannot use the answer key to rescue
a detector. See `PROTOCOL.md` §4a.

## Layout

| Path | What |
|---|---|
| `harness/guards.py` | Authorisation. Refuses client material and unapproved spend |
| `harness/dataset.py` | Loads and validates ground truth against EXIF-corrected dimensions |
| `harness/strategies.py` | `edge1536`, `edge3072`, `tiles4`, and Google's token model |
| `harness/redact.py` | Pillow redaction; pixel preservation measured before lossy encoding |
| `harness/metrics.py` | Coverage, leaks per object and per image, Wilson intervals |
| `harness/pipeline.py` | The production-like pipeline. **No access to ground truth** |
| `harness/runner.py` | The evaluation layer: scores the pipeline against ground truth |
| `harness/ledger.py` | Persistent spend tracking; stops the run at the ceiling |
| `harness/budget.py` | Prices (dated) and the pre-run estimate |
| `harness/report.py` | Markdown and JSON output |
| `harness/providers/` | `fake` (offline), `gemini` (written, never yet executed), `local_yunet` (optional) |
| `tools/make_fixtures.py` | Synthetic fixtures that test the harness, not any model |
| `tools/annotate.py` | Local ground-truth annotation tool (loopback only, stdlib only) |
| `tools/pilot.py` | The pilot run, with its approved scope enforced |
| `tools/collect.py` | Register licensed non-client images into the evaluation set |
| `tools/make_pilot_set.py` | 40 synthetic scenario fixtures (plumbing only, not photographs) |
| `harness/store.py` | Incremental results; resume without re-billing |
| `harness/providers/schema.py` | Strict response validation: unknown is never false |
| `tools/measure_memory.py` | Peak memory at 12, 24 and 48 MP |
| `tests/check_harness.py` | Geometry, redaction, metrics, leak reporting |
| `tests/check_isolation.py` | Ground-truth isolation, verification safety, budget enforcement, build-context isolation |
| `tests/check_pilot.py` | Strict validation, pilot scope, resume, dataset splits |
| `tests/check_annotator.py` | The annotation tool, driven over HTTP end to end |

## Self-tests

200 assertions across four suites, offline, in a few seconds. Most force a
failure and assert that it is reported — a benchmark that can only show green is
worthless. Among them: a detector that sees nothing must produce leaks; changing
the answer key must not change a single routing decision; a second pass that
says "uncertain" must not clear an image; a stray pixel outside the mask must be
caught; an EXIF-rotated image must land its boxes in the right place; a
perfectly correlated second pass must report 0% recovery; a run must stop at its
spending ceiling; no benchmark file may enter the Docker build context; `{"detections": []}` with
no `people_present` or `uncertain` must be rejected rather than read as a clean
result; and a resumed run must not pay again for work already done.
