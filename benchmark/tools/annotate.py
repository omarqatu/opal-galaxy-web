"""A local annotation tool for building the evaluation set's ground truth.

    python benchmark/tools/annotate.py --images benchmark/datasets/evaluation/images

Then open http://127.0.0.1:8765 in a browser.

Standard library only, and it binds to the loopback interface: no Django, no
network dependency, nothing to deploy, no way for it to be reached from
outside the machine it runs on.

**It serves EXIF-corrected, metadata-stripped pixels**, produced by the very
function the harness uses to load images. That is deliberate. If the annotator
drew boxes on a browser's rendering of the raw file while the harness analysed
the oriented buffer, every coordinate on a rotated photograph would be wrong by
90 degrees, the dimensions would still look plausible, and the resulting ground
truth would be quietly, catastrophically incorrect. Serving the same pixels the
harness will read removes the possibility rather than warning about it.

Work is saved after every change, so closing the tab loses nothing and reopening
resumes exactly where it stopped.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmark.harness.providers.base import SENSITIVE_KINDS  # noqa: E402
from benchmark.harness.redact import load_oriented  # noqa: E402

KINDS = list(SENSITIVE_KINDS) + ["person"]
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff"}
_LOCK = threading.Lock()


class Store:
    """Annotations on disk, written atomically after every change."""

    def __init__(self, path: Path, images_dir: Path):
        self.path = path
        self.images_dir = images_dir
        self.data = {"images": {}, "version": 1}
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
        self.data.setdefault("images", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.path.parent,
            prefix=self.path.name + ".", suffix=".tmp", delete=False)
        try:
            json.dump(self.data, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        os.replace(handle.name, self.path)

    def record(self, name: str) -> dict:
        return self.data["images"].setdefault(name, {
            "objects": [], "provenance": "open_licence", "licence": "",
            "source_url": "", "tier": "A", "split": "dev", "done": False,
            "notes": "",
        })


def list_images(images_dir: Path) -> list[str]:
    return sorted(p.name for p in images_dir.iterdir()
                  if p.is_file() and p.suffix.lower() in SUFFIXES)


def export_manifest(store: Store, images_dir: Path, out_path: Path) -> dict:
    """Write a benchmark manifest, refusing anything the guards would reject."""
    from benchmark.harness.metrics import size_class

    entries, problems = [], []
    for index, name in enumerate(list_images(images_dir)):
        record = store.data["images"].get(name)
        if not record or not record.get("done"):
            continue
        provenance = record.get("provenance", "")
        if provenance == "open_licence" and not record.get("licence"):
            problems.append(f"{name}: open_licence with no licence named")
            continue
        if provenance == "operator_owned" and not record.get("consent_reference"):
            problems.append(f"{name}: operator_owned with no consent reference")
            continue
        with load_oriented(images_dir / name) as oriented:
            _, height = oriented.size
        objects = []
        for obj in record.get("objects", []):
            box = [float(v) for v in obj["box"]]
            objects.append({"kind": obj["kind"],
                            "box": [round(v, 2) for v in box],
                            "size": obj.get("size") or size_class(box, height)})
        entries.append({
            "image_id": record.get("image_id") or f"ev-{index:04d}",
            "file": name, "tier": record.get("tier", "A"),
            "provenance": provenance, "client_photograph": False,
            "licence": record.get("licence", ""),
            "source_url": record.get("source_url", ""),
            "split": record.get("split", "dev"),
            "consent_reference": record.get("consent_reference", ""),
            "note": record.get("notes", ""),
            "objects": objects,
        })
    manifest = {"dataset": "opal-field-gallery-evaluation",
                "created_by": "benchmark/tools/annotate.py",
                "images": entries}
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"written": str(out_path), "images": len(entries), "problems": problems}


class Handler(BaseHTTPRequestHandler):
    store: Store
    images_dir: Path
    manifest_path: Path

    def log_message(self, *args):          # quiet; this is a local tool
        pass

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, code: int = 200) -> None:
        self._send(code, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self):                                             # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path

        if route == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")

        if route == "/api/images":
            names = list_images(self.images_dir)
            with _LOCK:
                records = {n: self.store.record(n) for n in names}
            return self._json({"images": names, "records": records, "kinds": KINDS})

        if route.startswith("/api/image/"):
            name = unquote(route[len("/api/image/"):])
            if name not in list_images(self.images_dir):
                return self._json({"error": "unknown image"}, 404)
            # Served through the harness's own loader: the annotator sees
            # exactly the pixels the benchmark will analyse, orientation applied
            # and metadata gone.
            with load_oriented(self.images_dir / name) as oriented:
                buffer = io.BytesIO()
                oriented.convert("RGB").save(buffer, format="JPEG", quality=92)
            return self._send(200, buffer.getvalue(), "image/jpeg")

        if route == "/api/export":
            with _LOCK:
                result = export_manifest(self.store, self.images_dir, self.manifest_path)
            return self._json(result)

        return self._json({"error": "not found"}, 404)

    def do_POST(self):                                            # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/save":
            return self._json({"error": "not found"}, 404)
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        name = payload.get("name")
        if not name:
            return self._json({"error": "no image named"}, 400)
        with _LOCK:
            record = self.store.record(name)
            for key in ("objects", "provenance", "licence", "source_url", "tier",
                        "split", "done", "notes", "image_id", "consent_reference"):
                if key in payload:
                    record[key] = payload[key]
            self.store.save()
            total = sum(1 for r in self.store.data["images"].values() if r.get("done"))
        return self._json({"ok": True, "completed": total})


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Ground truth annotation</title>
<style>
 :root { color-scheme: dark; }
 body { margin:0; font:14px/1.45 system-ui,sans-serif; background:#15171a; color:#e6e8ea;
        display:grid; grid-template-columns:1fr 320px; height:100vh; overflow:hidden; }
 #stage { position:relative; overflow:hidden; background:#0d0f11; }
 canvas { position:absolute; top:0; left:0; cursor:crosshair; }
 aside { border-left:1px solid #2a2e33; padding:14px; overflow:auto; }
 h2 { font-size:13px; text-transform:uppercase; letter-spacing:.08em; color:#8b949e;
      margin:18px 0 8px; }
 h2:first-child { margin-top:0; }
 button { background:#22262b; color:#e6e8ea; border:1px solid #333a42; border-radius:6px;
          padding:6px 10px; cursor:pointer; font:inherit; }
 button:hover { background:#2b3037; }
 button.primary { background:#2f6f4f; border-color:#3d8a63; }
 select, input, textarea { width:100%; background:#1b1e22; color:#e6e8ea;
          border:1px solid #333a42; border-radius:6px; padding:6px; font:inherit; }
 .row { display:flex; gap:6px; align-items:center; margin-bottom:8px; }
 .row > * { flex:1; }
 ul { list-style:none; margin:0; padding:0; }
 li { padding:6px 8px; border:1px solid #2a2e33; border-radius:6px; margin-bottom:5px;
      display:flex; justify-content:space-between; align-items:center; cursor:pointer; }
 li.sel { border-color:#6aa6ff; background:#1b2430; }
 li small { color:#8b949e; }
 .pill { font-size:11px; padding:1px 6px; border-radius:99px; background:#2a2e33; }
 #status { position:absolute; left:10px; bottom:10px; background:#000a; padding:6px 10px;
           border-radius:6px; font-size:12px; }
 kbd { background:#22262b; border:1px solid #333a42; border-radius:4px; padding:0 4px;
       font-size:11px; }
 .hint { color:#8b949e; font-size:12px; }
</style></head><body>
<div id="stage"><canvas id="c"></canvas><div id="status">loading…</div></div>
<aside>
  <h2>Image</h2>
  <div class="row"><button id="prev">← Prev</button><button id="next">Next →</button></div>
  <div class="row"><span id="counter" class="hint"></span></div>
  <div class="row"><button id="fit">Fit</button><button id="zin">+</button>
    <button id="zout">−</button></div>

  <h2>New box kind</h2>
  <select id="kind"></select>
  <p class="hint">Drag on the image to draw. Click a box to select.
     <kbd>Del</kbd> removes it. <kbd>1</kbd>–<kbd>9</kbd> set its kind.
     <kbd>←</kbd>/<kbd>→</kbd> change image. Wheel zooms, right-drag pans.</p>

  <h2>Objects</h2>
  <ul id="objects"></ul>

  <h2>Provenance</h2>
  <div class="row"><select id="provenance">
    <option value="open_licence">open_licence</option>
    <option value="synthetic">synthetic</option>
    <option value="operator_owned">operator_owned</option></select></div>
  <div class="row"><input id="licence" placeholder="licence, e.g. CC BY 4.0"></div>
  <div class="row"><input id="source_url" placeholder="source URL"></div>
  <div class="row"><select id="tier">
    <option value="A">A — real licensed</option><option value="B">B — composite</option>
    <option value="C">C — clean control</option><option value="D">D — hard case</option>
    </select>
    <select id="split"><option value="dev">dev</option>
    <option value="heldout">held-out</option></select></div>
  <div class="row"><textarea id="notes" rows="2" placeholder="notes"></textarea></div>

  <h2>Progress</h2>
  <div class="row"><button id="done" class="primary">Mark done & next</button></div>
  <div class="row"><button id="export">Export manifest</button></div>
  <pre id="exportout" class="hint" style="white-space:pre-wrap"></pre>
</aside>
<script>
const api = (p,o) => fetch(p,o).then(r=>r.json());
let names=[], records={}, kinds=[], idx=0, img=new Image(), objects=[], sel=-1;
let scale=1, ox=0, oy=0, drawing=null, panning=null;
const c=document.getElementById('c'), ctx=c.getContext('2d');
const $ = id => document.getElementById(id);

function resize(){ c.width=stage.clientWidth; c.height=stage.clientHeight; draw(); }
const stage=document.getElementById('stage');
addEventListener('resize', resize);

function fit(){ if(!img.width) return;
  scale=Math.min(c.width/img.width, c.height/img.height)*0.95;
  ox=(c.width-img.width*scale)/2; oy=(c.height-img.height*scale)/2; draw(); }

function toImg(x,y){ return [(x-ox)/scale, (y-oy)/scale]; }
function toCanvas(x,y){ return [x*scale+ox, y*scale+oy]; }

function draw(){
  ctx.fillStyle='#0d0f11'; ctx.fillRect(0,0,c.width,c.height);
  if(img.width) ctx.drawImage(img, ox, oy, img.width*scale, img.height*scale);
  objects.forEach((o,i)=>{
    const [x1,y1]=toCanvas(o.box[0],o.box[1]), [x2,y2]=toCanvas(o.box[2],o.box[3]);
    ctx.lineWidth = i===sel ? 3 : 2;
    ctx.strokeStyle = i===sel ? '#6aa6ff' : (o.kind==='person' ? '#9aa0a6' : '#ff6b6b');
    ctx.strokeRect(x1,y1,x2-x1,y2-y1);
    ctx.fillStyle = ctx.strokeStyle; ctx.font='12px system-ui';
    ctx.fillText(o.kind, x1+3, Math.max(12,y1-4));
  });
  if(drawing){ ctx.setLineDash([5,4]); ctx.strokeStyle='#ffd166'; ctx.lineWidth=2;
    ctx.strokeRect(drawing.x, drawing.y, drawing.w, drawing.h); ctx.setLineDash([]); }
  $('status').textContent = names.length ?
    `${names[idx]} — ${img.width}×${img.height} — ${objects.length} object(s) — ${Math.round(scale*100)}%`
    : 'no images found';
}

function sizeBand(o){ const h=(o.box[3]-o.box[1])/img.height;
  return h<0.03?'small':(h<0.08?'medium':'large'); }

function renderList(){
  const ul=$('objects'); ul.innerHTML='';
  objects.forEach((o,i)=>{
    const li=document.createElement('li'); if(i===sel) li.className='sel';
    li.innerHTML=`<span>${o.kind}<br><small>${Math.round(o.box[2]-o.box[0])}×${Math.round(o.box[3]-o.box[1])} px</small></span>
                  <span class="pill">${o.size||sizeBand(o)}</span>`;
    li.onclick=()=>{ sel=i; renderList(); draw(); };
    ul.appendChild(li);
  });
}

function save(extra){
  const r=records[names[idx]]||{};
  const payload=Object.assign({name:names[idx], objects:objects,
    provenance:$('provenance').value, licence:$('licence').value,
    source_url:$('source_url').value, tier:$('tier').value, split:$('split').value,
    notes:$('notes').value, done:r.done||false}, extra||{});
  Object.assign(r, payload); records[names[idx]]=r;
  return api('/api/save',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload)}).then(x=>{
      $('counter').textContent=`${idx+1} / ${names.length} — ${x.completed} done`; });
}

function load(i){
  if(!names.length) return;
  idx=(i+names.length)%names.length; sel=-1;
  const r=records[names[idx]]||{};
  objects=JSON.parse(JSON.stringify(r.objects||[]));
  $('provenance').value=r.provenance||'open_licence';
  $('licence').value=r.licence||''; $('source_url').value=r.source_url||'';
  $('tier').value=r.tier||'A'; $('split').value=r.split||'dev';
  $('notes').value=r.notes||'';
  $('counter').textContent=`${idx+1} / ${names.length}`;
  img=new Image();
  img.onload=()=>{ fit(); renderList(); draw(); };
  img.src='/api/image/'+encodeURIComponent(names[idx]);
}

c.addEventListener('contextmenu', e=>e.preventDefault());
c.addEventListener('mousedown', e=>{
  const x=e.offsetX, y=e.offsetY;
  if(e.button===2){ panning={x,y,ox,oy}; return; }
  const [ix,iy]=toImg(x,y);
  const hit=objects.findIndex(o=>ix>=o.box[0]&&ix<=o.box[2]&&iy>=o.box[1]&&iy<=o.box[3]);
  if(hit>=0){ sel=hit; renderList(); draw(); return; }
  drawing={x,y,w:0,h:0,sx:x,sy:y};
});
c.addEventListener('mousemove', e=>{
  if(panning){ ox=panning.ox+(e.offsetX-panning.x); oy=panning.oy+(e.offsetY-panning.y);
    draw(); return; }
  if(drawing){ drawing.w=e.offsetX-drawing.sx; drawing.h=e.offsetY-drawing.sy;
    drawing.x=Math.min(drawing.sx,e.offsetX); drawing.y=Math.min(drawing.sy,e.offsetY);
    drawing.w=Math.abs(drawing.w); drawing.h=Math.abs(drawing.h); draw(); }
});
addEventListener('mouseup', e=>{
  panning=null;
  if(!drawing) return;
  const d=drawing; drawing=null;
  if(d.w<4||d.h<4){ draw(); return; }
  const [x1,y1]=toImg(d.x,d.y), [x2,y2]=toImg(d.x+d.w,d.y+d.h);
  const box=[Math.max(0,x1),Math.max(0,y1),Math.min(img.width,x2),Math.min(img.height,y2)];
  const o={kind:$('kind').value, box:box}; o.size=sizeBand(o);
  objects.push(o); sel=objects.length-1; renderList(); draw(); save();
});
c.addEventListener('wheel', e=>{
  e.preventDefault();
  const [ix,iy]=toImg(e.offsetX,e.offsetY);
  scale *= e.deltaY<0 ? 1.15 : 1/1.15;
  scale = Math.min(20, Math.max(0.02, scale));
  ox=e.offsetX-ix*scale; oy=e.offsetY-iy*scale; draw();
}, {passive:false});

addEventListener('keydown', e=>{
  if(['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName)) return;
  if(e.key==='ArrowRight'){ save().then(()=>load(idx+1)); }
  else if(e.key==='ArrowLeft'){ save().then(()=>load(idx-1)); }
  else if((e.key==='Delete'||e.key==='Backspace') && sel>=0){
    objects.splice(sel,1); sel=-1; renderList(); draw(); save(); }
  else if(/^[1-9]$/.test(e.key) && sel>=0){
    const k=kinds[parseInt(e.key,10)-1]; if(k){ objects[sel].kind=k;
      objects[sel].size=sizeBand(objects[sel]); renderList(); draw(); save(); } }
});

$('prev').onclick=()=>save().then(()=>load(idx-1));
$('next').onclick=()=>save().then(()=>load(idx+1));
$('fit').onclick=fit;
$('zin').onclick=()=>{scale*=1.25;draw();};
$('zout').onclick=()=>{scale/=1.25;draw();};
$('done').onclick=()=>save({done:true}).then(()=>load(idx+1));
['provenance','licence','source_url','tier','split','notes']
  .forEach(id=>$(id).addEventListener('change',()=>save()));
$('export').onclick=()=>api('/api/export').then(r=>{
  $('exportout').textContent = `wrote ${r.images} image(s) to ${r.written}` +
    (r.problems.length ? `\nproblems:\n- ${r.problems.join('\n- ')}` : '\nno problems');
});

api('/api/images').then(d=>{
  names=d.images; records=d.records; kinds=d.kinds;
  $('kind').innerHTML=kinds.map((k,i)=>`<option value="${k}">${i<9?(i+1)+'. ':''}${k}</option>`).join('');
  resize(); load(0);
});
</script></body></html>
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--state", type=Path, default=None,
                        help="annotations file (default: <images>/../annotations.json)")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="manifest written on export (default: <images>/../manifest.json)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--export-only", action="store_true")
    arguments = parser.parse_args(argv)

    images_dir = arguments.images.resolve()
    if not images_dir.is_dir():
        print(f"{images_dir} is not a directory")
        return 2
    state = arguments.state or images_dir.parent / "annotations.json"
    manifest = arguments.manifest or images_dir.parent / "manifest.json"
    store = Store(state, images_dir)

    if arguments.export_only:
        result = export_manifest(store, images_dir, manifest)
        print(json.dumps(result, indent=2))
        return 1 if result["problems"] else 0

    Handler.store = store
    Handler.images_dir = images_dir
    Handler.manifest_path = manifest
    server = ThreadingHTTPServer(("127.0.0.1", arguments.port), Handler)
    print(f"{len(list_images(images_dir))} image(s) in {images_dir}")
    print(f"annotations: {state}")
    print(f"manifest on export: {manifest}")
    print(f"\nopen http://127.0.0.1:{arguments.port}  (loopback only; Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped; everything was saved as you went")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
