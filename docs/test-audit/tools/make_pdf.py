#!/usr/bin/env python3
"""Assemble Test-Suite-Engineering-Audit.pdf.

Usage: make_pdf.py <docs/test-audit dir> <charts dir> <mermaid.min.js> <out.html> <out.pdf>

Converts the Markdown deliverables to one HTML document (python-markdown), embeds the charts,
lets Mermaid render the diagrams in headless Chromium, and prints to PDF with Playwright.
The detailed inventory stays in the workbook and CSV files; the PDF carries the narrative.
"""
import base64, json, os, re, subprocess, sys
import markdown

root, charts, mermaid_js, out_html, out_pdf = sys.argv[1:6]
X = json.load(open(os.path.join(root, "data", "audit-summary.json")))
DOCS = ["00-executive-summary.md", "01-audit-scope-and-methodology.md", "02-current-test-architecture.md", "04-dependency-and-traceability.md",
        "05-performance-baseline.md", "06-ci-cd-analysis.md", "07-duplication-and-redundancy.md", "08-coverage-and-quality.md",
        "09-security-critical-tests.md", "10-parallel-readiness.md", "11-optimization-experiments.md", "12-target-architecture.md",
        "13-optimization-roadmap.md", "14-risk-register.md", "15-acceptance-and-rollback.md", "16-limitations-and-open-questions.md", "03-test-inventory.md"]


def img(name):
    b = base64.b64encode(open(os.path.join(charts, name), "rb").read()).decode()
    return f'<img class="chart" src="data:image/png;base64,{b}"/>'


parts, toc = [], []
for n, name in enumerate(DOCS):
    text = open(os.path.join(root, name), encoding="utf-8").read()
    text = re.sub(r"!\[[^\]]*\]\(charts/([\w.-]+)\)", lambda m: img(m.group(1)), text)
    blocks = []
    def stash(m):
        blocks.append(m.group(1)); return f"\n\nMERMAIDBLOCK{len(blocks) - 1}\n\n"
    text = re.sub(r"```mermaid\n(.*?)```", stash, text, flags=re.S)
    html = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
    html = re.sub(r"<p>MERMAIDBLOCK(\d+)</p>", lambda m: '<pre class="mermaid">' + blocks[int(m.group(1))].replace("<", "&lt;") + "</pre>", html)
    title = re.search(r"<h1>(.*?)</h1>", html).group(1)
    anchor = "sec%d" % n
    html = html.replace("<h1>", f'<h1 id="{anchor}">', 1)
    html = re.sub(r'href="(?!https?:|#)([^"]+)"', r'href="#"', html)
    toc.append((anchor, re.sub(r"<.*?>", "", title)))
    html = re.sub(r"<td>((?:[A-Z]{1,4}-?[A-Z0-9+]{1,6}|EXP-[A-Z+]+|\d{1,3}))</td>", r'<td class="id">\1</td>', html)
    parts.append(f'<section class="doc">{html}</section>')

css = """
@page { size: A4; margin: 18mm 15mm 18mm 15mm; }
body { font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 9.2pt; line-height: 1.42; color: #1b1f2a; }
h1 { color: #1F2A44; font-size: 18pt; border-bottom: 2px solid #C9A227; padding-bottom: 4px; page-break-before: always; }
h2 { color: #1F2A44; font-size: 13pt; margin-top: 18px; } h3 { color: #1F2A44; font-size: 10.5pt; margin-top: 14px; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 7.6pt; page-break-inside: auto; }
th { background: #1F2A44; color: #fff; text-align: left; padding: 4px 5px; } td { border: 1px solid #d5d9e0; padding: 3px 5px; vertical-align: top; word-break: break-word; }
td.id { white-space: nowrap; word-break: normal; } tr { page-break-inside: avoid; } tr:nth-child(even) td { background: #f6f7fa; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 7.8pt; background: #eef1f6; padding: 0 2px; border-radius: 2px; word-break: break-all; }
pre { background: #eef1f6; padding: 8px; font-size: 7.6pt; white-space: pre-wrap; } pre.mermaid { background: none; text-align: center; page-break-inside: avoid; }
img.chart { max-width: 100%; display: block; margin: 8px auto; page-break-inside: avoid; }
.cover { height: 250mm; display: flex; flex-direction: column; justify-content: center; }
.cover h1 { border: none; font-size: 30pt; page-break-before: avoid; margin-bottom: 0; } .cover .sub { font-size: 14pt; color: #C9A227; margin: 6px 0 40px; }
.cover table { width: 70%; font-size: 10pt; } .cover td { border: none; border-bottom: 1px solid #d5d9e0; padding: 6px 4px; background: none !important; }
.toc h1 { page-break-before: always; } .toc li { margin: 4px 0; } a { color: #1F2A44; text-decoration: none; }
"""
cover = f"""<div class="cover"><h1>Test-Suite Engineering Audit</h1><div class="sub">Opal Galaxy website — Phase 0: discovery, assessment and optimization strategy</div>
<table><tr><td>Repository</td><td>omarqatu/opal-galaxy-web</td></tr><tr><td>Audited commit</td><td><code>{X['audited_commit']}</code></td></tr>
<tr><td>Audit date</td><td>{X['audit_date']}</td></tr><tr><td>Document version</td><td>{X['version']}</td></tr>
<tr><td>Test database</td><td>{X['postgres']}</td></tr><tr><td>Scope</td><td>Read-only audit; no application, test, settings, dependency or workflow change</td></tr></table></div>"""
toc_html = '<div class="toc"><h1>Table of contents</h1><ol>' + "".join(f'<li><a href="#{a}">{t}</a></li>' for a, t in toc) + "</ol></div>"
html = f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body>{cover}{toc_html}{''.join(parts)}
<script>{open(mermaid_js, encoding='utf-8').read()}</script>
<script>mermaid.initialize({{startOnLoad:false, theme:'neutral', flowchart:{{useMaxWidth:true}}}}); mermaid.run().then(()=>{{document.body.setAttribute('data-ready','1')}}).catch(e=>{{document.body.setAttribute('data-ready','err:'+e)}});</script>
</body></html>"""
open(out_html, "w", encoding="utf-8").write(html)
js = f"""
const {{ chromium }} = require('playwright');
(async () => {{
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto('file://{os.path.abspath(out_html)}'); await p.waitForFunction(() => document.body.getAttribute('data-ready'), null, {{timeout: 120000}});
  console.log('mermaid:', await p.evaluate(() => document.body.getAttribute('data-ready')), 'diagrams:', await p.evaluate(() => document.querySelectorAll('pre.mermaid svg').length));
  await p.pdf({{ path: '{os.path.abspath(out_pdf)}', format: 'A4', printBackground: true, displayHeaderFooter: true,
    headerTemplate: '<div style="font-size:7px;width:100%;padding:0 15mm;color:#667;">Opal Galaxy — Test-Suite Engineering Audit · v{X['version']} · commit {X['audited_commit'][:7]}</div>',
    footerTemplate: '<div style="font-size:7px;width:100%;padding:0 15mm;color:#667;text-align:right;">Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>',
    margin: {{ top: '18mm', bottom: '18mm', left: '15mm', right: '15mm' }} }});
  await b.close();
}})();
"""
subprocess.run(["node", "-e", js], check=True)
print("pdf written", out_pdf)
