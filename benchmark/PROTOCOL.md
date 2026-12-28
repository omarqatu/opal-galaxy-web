# Phase 1 benchmark protocol

Measurement only. Nothing in `benchmark/` is imported by the Django project, and
nothing here ships in the production image. `requirements-benchmark.txt` is
deliberately separate from the project's `requirements.txt`.

The question this benchmark answers is narrow and it is the one the whole
architecture rests on:

> **Can an automated detector find the faces and licence plates in Opal's kind of
> photograph reliably enough that the rest of the design is worth building?**

A result that says "no" is a success for this phase. It is far cheaper to learn
it here than after seven pull requests.

---

## 1. What is measured

| Measure | Definition | Target (Phase 0 §17.4) |
|---|---|---|
| **Object leak** | An annotated sensitive object whose coverage by the applied redaction mask is below 98%, in an image the pipeline did **not** route to manual review | **0** |
| **Image leak** | An image containing at least one object leak | **0** |
| Saved by flag | An uncovered object in an image that *was* routed to manual review | reported separately, never counted as a pass |
| **Pixel preservation** | Pixels differing outside the painted mask, on decoded arrays, before any lossy save | **0** |
| **Clean controls untouched** | Images with no sensitive object must come back byte-identical | **100%** |
| False positives | Redacted regions with no annotated object beneath them | ≤15% |
| Manual review rate | Fraction of images the pipeline refuses to clear | ≤20% |
| Second-pass recovery | Of objects **missed by pass 1**, the fraction pass 2 found | reported; see §5 |
| Cost and latency | Tokens from the response's own usage metadata; wall time per image | reported |

Coverage, not IoU, decides pass or fail. A box that overlaps a face by 60% is a
leak: the remaining 40% is on the page. IoU is reported only to explain *why*
coverage failed.

Every proportion is reported as **raw counts plus a Wilson 95% interval**.
"0 leaks in 40 objects" is not a 0% leak rate; its upper bound is about 8.8%,
and the report says so.

---

## 2. Evaluation set

**Target: 200 images, with human-verified ground truth, none of them a client
photograph** until Opal Galaxy's written approval arrives (decision 2).

Ground-truth boxes are drawn **on the EXIF-corrected image**, in pixels. The
loader re-derives the oriented dimensions and refuses any box that falls outside
them, because an annotator working in a viewer that honours the orientation tag
and a harness reading the raw buffer will silently disagree by 90 degrees.

### Tiers

| Tier | What | Count | Purpose |
|---|---|---:|---|
| **A** | Real photographs under a licence that permits this use (Wikimedia Commons, Openverse, Flickr CC-BY/CC0), showing HVAC, rooftop plant, mechanical rooms and site work, with real faces and plates in situ | 90 | The honest difficulty: real lighting, motion blur, compression, occlusion |
| **B** | Controlled composites: Tier A clean plates with **synthetically generated** faces (people who do not exist) and rendered plates placed at measured scales | 60 | Exact ground truth at exact sizes. The only way to populate the small-face band densely without using real people |
| **C** | Clean controls: equipment only, no person, no plate, no document | 40 | The false-positive and pixel-preservation test. A detector that redacts these is unusable |
| **D** | Hard cases: reflections in glass and polished metal, screens, badges, paperwork, dense groups | 10 | Where detection is expected to fail; measured so the failure is known, not discovered later |
| **F** | Synthetic fixtures from `tools/make_fixtures.py` | 12 | **Not evaluation.** They test the harness, not any model |

Tier B is where the small/medium/large comparison gets its statistical power.
Faces are placed at heights of 1.8%, 5% and 13% of frame height, matching the
size bands in `harness/metrics.py`.

### Size bands

| Band | Object height as a fraction of image height |
|---|---|
| small | < 3% |
| medium | 3–8% |
| large | > 8% |

Detection is reported **separately per band per kind**. One aggregate recall
number would hide exactly the failure mode that matters: Phase 0 flagged small
and distant faces as the riskiest case, and an aggregate dominated by large
faces would report success while small faces leak.

### Provenance

Every image carries `provenance` (`open_licence` / `synthetic` /
`operator_owned`), a licence or consent reference, and `client_photograph:
false`. `harness/guards.py` refuses the manifest otherwise, and refuses any path
inside the repository — `seed/images/gal-*.jpg` are Opal's real field gallery and
must never be sent anywhere.

**The evaluation images themselves are never committed.** `benchmark/.gitignore`
excludes `datasets/` and `runs/`.

---

## 3. Arms of the comparison

**Models** (identifiers are configuration, never constants — two identifiers in
this family were retired or rerouted during 2026 alone):

| Arm | Identifier | Why |
|---|---|---|
| Cheap | `gemini-3.1-flash-lite` | The Phase 0 default proposal |
| Strong | `gemini-3.8-flash` | A supported step up |
| Detection reference | `gemini-helium` | Google's own detection examples use it |
| Local / hybrid | OpenCV YuNet | Faces only, on this machine, no API cost, nothing transmitted |

The local arm matters beyond cost: if it finds the faces that count, the
privacy question changes shape. Redact locally *before* anything leaves the
server, and the external model never receives an unredacted face at all. That
would make decision 2 very much easier to answer.

**Resolution strategies:** `edge1536`, `edge3072`, `tiles4` (four quadrants with
15% overlap, merged by union rather than suppression, so two partial boxes of one
face become one box covering both).

### A finding that the token model already produces

Google's tiling rule derives the crop unit from the image's own shorter side, so
**the tile count is close to scale-invariant**: a 1536×1152 image and a 3072×2304
image both come to four tiles, 1032 tokens. If that holds in practice, analysing
at higher resolution costs nothing extra and only `tiles4` costs real money.

This is a prediction, not a result. The harness reads `tokens_in` back from each
response's usage metadata and the report prints it beside the estimate; a large
divergence means the cost model is wrong and the estimate must be redone before
any further spend.

---

## 4. Procedure per image

1. Open, apply EXIF orientation, strip all metadata.
2. Prepare tiles for the strategy under test.
3. Pass 1: detection with a closed JSON schema, temperature 0.
4. Map boxes back to full resolution; merge duplicates across tiles.
5. Redact **at native resolution**, Pillow, 18% margin, opaque fill.
6. Measure pixels changed outside the mask, on decoded arrays, before encoding.
7. Pass 2: detection on the redacted image.
8. Score coverage per object; apply the production manual-review rules.

Lossy recompression is measured and reported **separately**, so encoder noise is
never mistaken for a redaction defect. That is the reason step 6 comes before any
save.

---

## 4a. What decides, and what only measures

The pipeline that decides (`harness/pipeline.py`) sees pixels, detector output
and the redaction it actually applied. **It has no access to ground truth**, and
no parameter through which any could arrive; the self-tests assert this by
parsing its imports and attribute accesses.

The evaluation layer (`harness/runner.py`) is the only module that opens
annotations, and only after the decision has been made and recorded.

This is not tidiness. An earlier version routed an image to manual review when
the *annotated* smallest face was small, so a detector that saw nothing was
rescued by the answer key and the run came back clean. Any measurement taken
that way overstates safety. The regression test that guards it runs the same
pixels and the same detector output under two different answer keys and requires
byte-identical routing decisions.

Manual review is therefore driven by runtime signals only: the detector
reporting uncertainty, a failed or unparseable call, a malformed detection, a
*detected* face near the resolution limit, a low-confidence detection, a person
visible with no face found, a crowd above the detection limit, an image too
small to judge, a detection the mask did not fully cover, and any residual the
verification pass finds.

## 5. The second pass is not assumed to help

Two successful responses from one model on one image are not independent
evidence. So the reported figure is **conditional**: of the objects pass 1 left
undetected, what fraction did pass 2 find?

A rate near zero means the second pass is confirming the first pass's blind spots
and must not be counted as a safeguard in the production design.

Separately from that measurement, **every unresolved outcome of the second pass
forces manual review**: a failed call, an unparseable response, a malformed
detection, any residual found — and `uncertain`, even with no detections. An
earlier version ignored `uncertain`, so a model answering "I am not sure" was
read as "nothing found" and the image was cleared. The safety decision is made
in the pipeline and never depends on how the recovery statistics come out. The measurement
has its own known-answer test: `providers/fake.Pass2Provider` takes a
`correlation` parameter, and the self-tests assert that correlation 1.0 reports
0% recovery and correlation 0.0 reports 100%.

If the conditional recovery rate is low, the honest conclusion is that two passes
of the same model are **one** safeguard, and the design needs a genuinely
different second opinion — a local detector, a different vendor, or a human.

---

## 6. Running it

```bash
python -m benchmark.tests.run_all
```

```bash
python -m benchmark.harness.cli --manifest benchmark/datasets/fixtures/manifest.json --provider fake
```

```bash
python -m benchmark.harness.cli --estimate-only --images 200
```

A billing provider needs both an approval token **and** a spending ceiling. The
token says spending is allowed; `--max-usd` is what actually stops the run.

```bash
OPAL_BENCHMARK_BUDGET_APPROVAL=YYYY-MM-DD:omar python -m benchmark.harness.cli --manifest benchmark/datasets/evaluation/manifest.json --provider gemini --model gemini-3.1-flash-lite --max-usd 2.00 --ledger benchmark/runs/pilot/ledger.json
```

The ledger is persistent: re-running with the same file resumes with the spend
already incurred, rather than starting again from zero. Every attempt is charged
— failures and retries included — a response with no usage metadata is charged
at the estimate rather than at nothing, and an unpriced model raises instead of
billing zero. Because a call's true cost is only known once it returns, the
ceiling bounds the run rather than each call: no new call starts after the
ceiling is reached, so the overshoot is at most one call, and it is reported as
`overshoot_usd` rather than hidden.

### Prices

Prices are a dated schedule, not constants: **`gemini-3.6-flash` and
`gemini-3.8-flash` double on 2027-01-01** (input $0.75 → $1.50, output $3.75 →
$7.50). An estimate is always made as of a date, so a January run is not
quietly priced in December. Verified against Google's pricing page on
2026-12-22; output prices include thinking tokens, which are therefore added to
the output count rather than priced separately.

---

## 7. What no result here authorises

Whatever the numbers say, the production architecture must not assume perfect
detection (decision, restated here because it is easy to forget once a column of
zeros appears):

- the human confirmation page stays;
- `needs_manual_review` stays excluded from bulk approval;
- the existing wording of the approval confirmation stays;
- publication through MCP stays gated on Option A until a separate, explicit
  decision moves it.

A benchmark measures a model on 200 images. It does not measure the 201st.
