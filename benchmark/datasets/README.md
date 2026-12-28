# Building the 200-image evaluation set

**No Opal client photograph is used.** Opal Galaxy's written approval for
external processing is still pending, and until it arrives the only authorised
material is non-client data: openly licensed photographs, composites built from
them, and images the operator owns with recorded consent.

`benchmark/harness/guards.py` enforces this and cannot be switched off from a
flag. It refuses any path inside the repository — `seed/images/gal-*.jpg` are
Opal's real field gallery — and refuses any manifest entry without a provenance,
a licence or consent, and `client_photograph: false`.

**Nothing in this directory is committed.** `benchmark/.gitignore` excludes
`datasets/` and `runs/` entirely. Only this file and the fixture generator are
in git.

---

## Target composition

| Tier | What | Count | Why |
|---|---|---:|---|
| **A** | Real licensed photographs: HVAC and rooftop plant, mechanical rooms, site work, with faces and plates in situ | 90 | Real lighting, motion blur, compression, occlusion — the honest difficulty |
| **B** | Composites: Tier A clean plates with **synthetic** faces (people who do not exist) and rendered plates at measured scales | 60 | Exact ground truth at exact sizes; the only way to fill the small-face band densely without using real people |
| **C** | Clean controls: equipment only, no person, no plate, no document | 40 | False positives and pixel preservation. A detector that touches these is unusable |
| **D** | Hard cases: reflections in glass and polished metal, screens, badges, paperwork, dense groups | 10 | Where detection is expected to fail, measured rather than discovered later |

Split **dev / held-out ≈ 140 / 60**, assigned before any result is looked at.
Thresholds — the small-face fraction, the confidence floor, the coverage bar —
are tuned on dev only. Held-out images are analysed once, at the end. A
threshold tuned and validated on the same images reports a number that cannot
be reproduced on the 201st photograph.

The loader enforces the separation: `dataset.load(manifest, split="heldout")`.
An entry with no `split` counts as **dev**, so a manifest written without
thinking about splits never silently contributes to a held-out result.

---

## Sources

| Source | Licence | Notes |
|---|---|---|
| Wikimedia Commons | CC BY / CC BY-SA / public domain | Record the file page URL and the exact licence per image |
| Openverse | varies, filter to CC BY / CC0 | Verify the licence on the source page, not the aggregator |
| Flickr | filter to CC BY / CC0 | Same |
| Operator-owned | consent recorded | Omar's own photographs, with a written consent reference |
| Synthetic faces | generated | For Tier B only; must depict no real person |

Each image carries, in the manifest: `provenance`, `licence`, `source_url`,
`tier`, `split`, and `client_photograph: false`. Attribution for CC BY material
is kept in the manifest, which is the record for any later reuse.

Fetching these needs an outbound allowance for the source hosts — see the
blockers in the Phase 1 report.

---

## Ground truth

Annotation is human work: roughly 400 boxes across 200 images.

```bash
python benchmark/tools/annotate.py --images benchmark/datasets/evaluation/images
```

Then open `http://127.0.0.1:8765`. The tool binds to loopback only, uses no
third-party package, and needs no Django.

| | |
|---|---|
| Navigate | `←` `→`, or the Prev/Next buttons |
| Zoom / pan | mouse wheel / right-drag; **Fit** resets |
| Draw a box | drag on the image |
| Select | click a box, or a row in the Objects list |
| Change kind | `1`–`9`, or the dropdown before drawing |
| Delete | `Del` or `Backspace` |
| Save | automatic, after every change |
| Finish an image | **Mark done & next** |
| Export | **Export manifest** → `manifest.json` |

**It serves the pixels the harness will read**, through the harness's own
`load_oriented`: EXIF orientation applied, metadata stripped. Annotating a
browser's rendering of the raw file instead would put every box on a rotated
photograph 90 degrees out while the dimensions still looked right — a silent
error that would corrupt every detection number downstream. Serving the same
pixels removes the possibility instead of warning about it.

Size bands are computed from box height as a fraction of image height
(`<3%` small, `3–8%` medium, `>8%` large) and can be overridden per object.

Export refuses an image whose provenance needs a licence or a consent reference
and has none, rather than writing a manifest the guards would reject later.

### Independent verification

The brief requires independently human-verified ground truth. One person
annotating and the same person judging the results is not independent, and
nothing in this tooling can supply that — it is a staffing decision, recorded in
the Phase 1 report as an open blocker.

The practical shape: a second annotator reviews a random 20% sample blind,
disagreements are reconciled, and the inter-annotator agreement is reported
alongside the results. A detection rate quoted against ground truth of unknown
quality means very little.

---

## Verify before running

```bash
python -m benchmark.harness.cli --manifest benchmark/datasets/evaluation/manifest.json --provider fake
```

The offline provider exercises loading, guards, geometry, redaction and scoring
over the real dataset without a single paid call. Run it after every change to
the manifest.
