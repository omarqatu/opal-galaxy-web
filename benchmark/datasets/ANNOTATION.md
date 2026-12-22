# Reviewing the 40 pilot images

For the person checking the ground truth. No programming needed beyond starting
one command.

```bash
python benchmark/tools/annotate.py --images benchmark/datasets/pilot/images
```

Then open **http://127.0.0.1:8765**. It runs on this machine only — nothing is
uploaded, and nobody else can reach it. Work is saved after every single change,
so you can close the tab whenever you like and pick up where you stopped.

---

## What you are deciding

For each image, two questions:

1. **Is every sensitive region marked?** A missed face in the ground truth is
   worse than a wrong one: the benchmark would score a detector as *correct* for
   also missing it, and the error would never show up.
2. **Is each box tight and correctly labelled?**

Any annotation already on an image is **provisional** — generated, not checked.
Treat it as a suggestion. It becomes ground truth only once you have looked at
it.

---

## What counts

**Mark a `face`** when features are visible enough that someone could be
recognised: eyes, nose and mouth broadly discernible. Include faces that are
small, distant, at an angle, partly behind equipment, or **reflected in glass or
polished metal** — a reflection identifies a person exactly as well as the
original does.

**Do not mark a face** for a head seen from behind, a face fully hidden by a
helmet or mask, or a shape too blurred to recognise anybody from. Mark the
person as `person` instead.

**`person`** marks a human figure with no identifiable face. It is recorded but
never redacted: "someone was working here" is not a privacy problem.

**`licence_plate`** — any vehicle plate where characters are, or nearly are,
legible. Include angled and partly obscured plates.

**Also mark:** `id_badge`, `document` (paperwork with readable text),
`screen` (a display showing data), `phone_number`, `customer_name`,
`location_identifier` (a sign or door number identifying premises),
`qr_or_barcode`, `other_pii`.

**When unsure, mark it.** A region marked that turns out to be harmless costs
the benchmark a little precision. A region missed makes the benchmark report a
detector as safe when it is not.

---

## Drawing

| | |
|---|---|
| Next / previous image | `→` / `←` |
| Zoom | mouse wheel — **use it**, small faces are the whole point |
| Pan | right-click and drag |
| Reset view | **Fit** |
| Draw a box | drag across the region |
| Select a box | click it, or its row in the Objects list |
| Change its kind | `1`–`9`, or the dropdown |
| Delete | `Del` |
| Finished with an image | **Mark done & next** |

Box the region itself, not a margin around it — the safety margin is added
automatically later. For a face: eyebrows to chin, ear to ear.

Zoom in before judging a small or distant face. At fit-to-window a 2% face is
about twenty pixels tall and easy to miss, and those are exactly the cases the
benchmark exists to measure.

---

## Size bands

Computed automatically from box height as a fraction of image height:
**small** under 3%, **medium** 3–8%, **large** over 8%. Results are reported
separately per band, because an aggregate dominated by large faces would hide
failure on small ones. You can override a band if the automatic one looks wrong,
but normally leave it.

---

## Provenance

The right-hand panel records where each image came from: provenance, licence,
source URL, tier, split. For the synthetic pilot set these are filled in
already. **Leave the split alone** — held-out images must stay held-out.

---

## Independent second review

Eight of the forty get a second, blind pass by a different person. The sample is
drawn from the manifest's own hash, so it is fixed and reproducible, and nobody —
including me — can have chosen it:

```bash
python benchmark/tools/pilot.py --blind-subset
```

The second reviewer works from a **clean copy** with the first reviewer's boxes
removed, and must not see them beforehand:

```bash
cp -r benchmark/datasets/pilot benchmark/datasets/pilot-blind
rm benchmark/datasets/pilot-blind/annotations.json
python benchmark/tools/annotate.py --images benchmark/datasets/pilot-blind/images --port 8766
```

Afterwards the two sets are compared, disagreements reconciled, and the
agreement rate reported with the results. A detection rate quoted against ground
truth of unknown quality means very little, which is why this step exists.

---

## When all forty are done

```bash
python benchmark/tools/collect.py --root benchmark/datasets/pilot status
python benchmark/tools/collect.py --root benchmark/datasets/pilot freeze
```

`freeze` refuses to write the manifest unless every image is annotated and
verified, then prints a SHA-256. That hash is passed to the pilot, which refuses
to run against anything else — so the set that was reviewed is provably the set
that was measured.
