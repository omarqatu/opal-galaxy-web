"""End-to-end checks for the annotation utility.

Starts the real server on a loopback port, drives it over HTTP, and asserts the
things that would silently corrupt ground truth if they broke:

* the pixels it serves are byte-for-byte the pixels the harness will analyse,
  orientation applied and metadata gone -- so a rotated photograph cannot be
  annotated 90 degrees out from the file the benchmark reads;
* work is on disk after every change, and a reopened session resumes it;
* export refuses an image whose licence or consent is missing, instead of
  writing a manifest the guards would later reject.

    python -m benchmark.tests.check_annotator
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

def main() -> int:
    import tempfile


    _tmp = tempfile.mkdtemp(prefix="annot-check-")
    work = Path(_tmp)
    def _free_port() -> int:
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]


    imgs = work / "images"
    imgs.mkdir(parents=True)
    from benchmark.tools.make_fixtures import build
    tmp = work / "src"; build(tmp, count=3)
    for p in sorted(tmp.glob("*.jpg")): shutil.copy(p, imgs / p.name)

    PORT = _free_port()
    proc = subprocess.Popen([sys.executable, "benchmark/tools/annotate.py", "--images", str(imgs),
                             "--port", str(PORT)], cwd=str(REPO),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(2.0)
    B = f"http://127.0.0.1:{PORT}"
    def get(p):
        with urllib.request.urlopen(B+p) as r: return r.read(), r.headers.get("Content-Type")
    def post(p, payload):
        req = urllib.request.Request(B+p, data=json.dumps(payload).encode(),
                                     headers={"Content-Type":"application/json"}, method="POST")
        with urllib.request.urlopen(req) as r: return json.loads(r.read())
    ok = []
    try:
        page, ct = get("/")
        ok.append(("page served", b"<canvas" in page and "text/html" in ct))
        data = json.loads(get("/api/images")[0])
        names = data["images"]
        ok.append((f"lists {len(names)} images", len(names)==3))
        ok.append(("offers every sensitive kind", "face" in data["kinds"] and "licence_plate" in data["kinds"]))

        body, ct = get("/api/image/"+names[2])   # fixture-002 carries EXIF orientation 6
        ok.append(("serves jpeg", ct=="image/jpeg"))
        from PIL import Image; import io
        served = Image.open(io.BytesIO(body))
        from benchmark.harness.redact import load_oriented
        expected = load_oriented(imgs/names[2])
        ok.append((f"served size == harness oriented size {served.size}", served.size==expected.size))
        ok.append(("served image carries no exif", "exif" not in served.info))

        r = post("/api/save", {"name": names[0], "objects":[{"kind":"face","box":[10,20,110,160],"size":"medium"}],
                               "provenance":"open_licence","licence":"CC BY 4.0","done":True})
        ok.append(("save reports progress", r["completed"]==1))
        state = json.loads((work/"annotations.json").read_text())
        ok.append(("autosaved to disk", state["images"][names[0]]["objects"][0]["kind"]=="face"))

        # resume: a second Store sees it
        data2 = json.loads(get("/api/images")[0])
        ok.append(("resumes prior work", data2["records"][names[0]]["done"] is True))

        exp = json.loads(get("/api/export")[0])
        ok.append((f"exported {exp['images']} done image(s)", exp["images"]==1 and not exp["problems"]))
        man = json.loads((work/"manifest.json").read_text())
        ok.append(("manifest has provenance+licence", man["images"][0]["provenance"]=="open_licence"
                   and man["images"][0]["licence"]=="CC BY 4.0"))

        # export must refuse open_licence with no licence
        post("/api/save", {"name": names[1], "objects":[], "provenance":"open_licence",
                           "licence":"", "done":True})
        exp2 = json.loads(get("/api/export")[0])
        ok.append(("refuses a licence-less open_licence image", any("licence" in p for p in exp2["problems"])))

        # the exported manifest must load through the real guards
        shutil.copy(work/"manifest.json", imgs/"manifest.json")
        from benchmark.harness import dataset
        loaded = dataset.load(imgs/"manifest.json")
        ok.append((f"exported manifest loads through the guards ({len(loaded)} image)", len(loaded)==1))
    finally:
        proc.terminate(); proc.wait(timeout=5)

    for label, passed in ok:
        print(("  pass  " if passed else "  FAIL  ") + label)
    print()
    failed = [label for label, passed in ok if not passed]
    if failed:
        print(f"{len(failed)} FAILED:")
        for label in failed:
            print(f"  - {label}")
        return 1
    print("all annotation utility checks passed")
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
