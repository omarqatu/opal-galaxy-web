"""Measure peak memory while loading and redacting representative photographs.

Run after any change to ``redact.load_oriented``:

    python benchmark/tools/measure_memory.py

The old implementation built the destination image with
``putdata(list(oriented.getdata()))``, which materialises one Python tuple per
pixel. Both implementations are measured here side by side so the difference is
a number rather than an assertion.

``tracemalloc`` sees Python allocations; Pillow's own buffers are allocated in C
and show up in RSS, so both are reported. RSS is the figure that decides whether
a container survives.
"""
from __future__ import annotations

import argparse
import gc
import sys
import tracemalloc
from pathlib import Path

from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness.redact import RedactionSettings, apply, load_oriented  # noqa: E402

#: 4:3 sensors at the sizes the brief names.
SIZES = {"12MP": (4000, 3000), "24MP": (5664, 4248), "48MP": (8000, 6000)}


def rss_mb() -> float:
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports kilobytes; macOS reports bytes.
        return peak / 1024.0 if sys.platform != "darwin" else peak / (1024.0 * 1024.0)
    except ImportError:                                   # pragma: no cover
        return float("nan")


def _old_strip(path: Path) -> Image.Image:
    """The previous implementation, kept only to measure what it cost."""
    with Image.open(path) as handle:
        handle.load()
        oriented = ImageOps.exif_transpose(handle)
        if oriented.mode not in ("RGB", "L"):
            oriented = oriented.convert("RGB")
        clean = Image.new(oriented.mode, oriented.size)
        clean.putdata(list(oriented.getdata()))
        return clean


def measure(function, path: Path) -> tuple[float, float, float]:
    gc.collect()
    before_rss = rss_mb()
    tracemalloc.start()
    image = function(path)
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    after_rss = rss_mb()
    del image
    gc.collect()
    return peak / (1024 * 1024), current / (1024 * 1024), max(0.0, after_rss - before_rss)


def _child(label: str, impl: str, workdir: Path) -> int:
    """Measure one case in a fresh process and print one JSON line.

    A separate process per case is not fussiness: ``ru_maxrss`` is a high-water
    mark that never falls, so measuring several implementations in one process
    reports the largest so far for every case after the first. The first run of
    an earlier version of this tool read 0.0 MB for 24 MP and 48 MP purely
    because a 2 GB peak had already been set.
    """
    import json
    width, height = SIZES[label]
    path = _ensure_image(label, workdir)
    function = load_oriented if impl == "current" else _old_strip
    baseline = rss_mb()
    peak_py, held, _ = measure(function, path)
    print(json.dumps({"label": label, "impl": impl, "pixels": width * height,
                      "py_peak_mb": peak_py, "py_held_mb": held,
                      "rss_peak_mb": rss_mb(), "rss_baseline_mb": baseline}))
    return 0


def _ensure_image(label: str, workdir: Path) -> Path:
    width, height = SIZES[label]
    workdir.mkdir(parents=True, exist_ok=True)
    path = workdir / f"{label}.jpg"
    if not path.exists():
        # Noise, not flat colour: a flat image compresses to almost nothing
        # and would understate decode cost.
        import numpy as np
        rng = np.random.default_rng(1)
        block = rng.integers(0, 255, (height // 8, width // 8, 3), dtype=np.uint8)
        Image.fromarray(block, "RGB").resize((width, height), Image.BILINEAR) \
            .save(path, quality=88)
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", nargs=2, metavar=("LABEL", "IMPL"),
                        help=argparse.SUPPRESS)
    parser.add_argument("--compare-old", action="store_true",
                        help="also measure the replaced implementation (slow, memory hungry)")
    parser.add_argument("--sizes", nargs="+", default=list(SIZES))
    parser.add_argument("--workdir", type=Path,
                        default=Path("/tmp/claude-0/s/343818454036/scratchpad/memcheck"))
    arguments = parser.parse_args(argv)
    if arguments.child:
        return _child(arguments.child[0], arguments.child[1], arguments.workdir)

    import json
    import subprocess
    implementations = ["current"] + (["previous"] if arguments.compare_old else [])

    print(f"{'size':<8} {'pixels':>12} {'impl':<10} "
          f"{'py peak MB':>11} {'process peak RSS MB':>21}")
    print("-" * 68)
    rows = {}
    for label in arguments.sizes:
        _ensure_image(label, arguments.workdir)
        for impl in implementations:
            finished = subprocess.run(
                [sys.executable, __file__, "--child", label, impl,
                 "--workdir", str(arguments.workdir)],
                capture_output=True, text=True)
            if finished.returncode != 0:
                print(f"{label:<8} {'':>12} {impl:<10} failed: "
                      f"{finished.stderr.strip().splitlines()[-1:]}")
                continue
            row = json.loads(finished.stdout.strip().splitlines()[-1])
            rows[(label, impl)] = row
            print(f"{label:<8} {row['pixels']:>12,} {impl:<10} "
                  f"{row['py_peak_mb']:>11.1f} {row['rss_peak_mb']:>21.1f}")
        if ("current" in implementations and "previous" in implementations
                and (label, "previous") in rows and (label, "current") in rows):
            old, new = rows[(label, "previous")], rows[(label, "current")]
            print(f"{'':<8} {'':>12} {'saved':<10} "
                  f"{old['py_peak_mb'] - new['py_peak_mb']:>11.1f} "
                  f"{old['rss_peak_mb'] - new['rss_peak_mb']:>21.1f}")
    print("\nEach row is a separate process, because ru_maxrss is a high-water "
          "mark\nthat never falls and would otherwise report the largest peak so far.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
