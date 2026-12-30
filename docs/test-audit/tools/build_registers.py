#!/usr/bin/env python3
"""Derive the protected-test register and the parallel-readiness table from test-inventory.json.

Usage: build_registers.py <data dir>
Reads  <data dir>/test-inventory.json
Writes <data dir>/protected-tests.csv, <data dir>/parallel-readiness.csv
"""
import collections, csv, json, os, re, sys

data = sys.argv[1]
inv = json.load(open(os.path.join(data, "test-inventory.json"), encoding="utf-8"))["tests"]

# (id, protected behaviour, impact if weakened, regex over identifier+description+assertions+controls, optional module regex)
CATEGORIES = [
    ("PC01", "Authentication", "Unauthenticated access to admin, review pages or /mcp", r"signed.?out|anonymous|not.signed.in|login|\b401\b|bearer|without.a.token|no.token|session", None),
    ("PC02", "OAuth 2.1", "Token theft, client impersonation, authorization-code interception", r"oauth|pkce|code_verifier|refresh|access.?token|redirect_uri|audience|registration|discovery", r"test_oauth"),
    ("PC03", "Authorization and scopes", "A connector acts beyond what a person consented to", r"\bscopes?\b|consent|gallery:|content:|albums?:|insufficient", None),
    ("PC04", "Privilege boundaries", "An ordinary account gains editor/publisher/superuser capability", r"superuser|\broles?\b|outsider|stranger|nobody|privilege|ordinary|has_perm|permission.*(removed|gone|revoked)|\b403\b|forbidden", r"test_permissions"),
    ("PC05", "Object-level permissions", "One user reads or changes another user's batch, album or proposal", r"another.user|other.user|someone.else|other_publisher|not.theirs|own.batch|isolation|collection|their.own|belongs", None),
    ("PC06", "Privacy acknowledgements", "Photographs accepted or published without the person's privacy confirmation", r"privacy|unticked|confirmation.box|acknowledg|privacy_confirmed", None),
    ("PC07", "Publication approval", "Content reaches the public site without a person's explicit approval", r"publish|publication|approve|approval", r"test_publication|test_album_publication|test_review_findings|test_batches"),
    ("PC08", "Unpublication", "Photographs or albums removed from (or left on) the public site incorrectly", r"unpublish|unpublication|withdraw", None),
    ("PC09", "Album visibility", "Draft or disabled albums, or unapproved photographs inside albums, become public", r"album.*(visib|public|live|draft|hidden|flag|sitemap|404)|(visib|public|draft|hidden).*album", None),
    ("PC10", "Content management permissions", "Website content changed or published by an account without the role", r"permission|\broles?\b|scope|viewer|editor|publisher|restorer|nobody|forbidden|consent", r"sitecontent"),
    ("PC11", "Audit trails", "A publication, unpublication or content change leaves no attributable record", r"audit|record|history|\blog\b|logged|trail|who.(approved|published)|attribut|publicationrecord|operation.*(row|record)", None),
    ("PC12", "Transaction integrity", "A partial write survives a failure (half-published batch, half-applied change)", r"atomic|rollback|rolled.back|transaction|all.or.nothing|partial|on_commit", None),
    ("PC13", "Request expiration", "A stale prepared decision is executed after its validity window", r"expir|too.late|minutes|lifetime|no.longer.valid|outdated|stale", None),
    ("PC14", "Fingerprint validation", "What is executed differs from what the person was shown and confirmed", r"fingerprint|changed.since|binding|bound.to|version|confirmation.reference|what.was.shown|tamper|mismatch", None),
    ("PC15", "Replay prevention", "One confirmation or code is used more than once", r"replay|twice|reus|used.once|second.time|idempoten|exactly.once|already.(used|executed|published)|single.use", None),
    ("PC16", "Concurrent modifications", "Simultaneous actors corrupt state or both succeed where one must lose", r"concurren|\brace|simultaneous|at.once|select_for_update|row.lock|two.(people|editors|agents|requests)", None),
    ("PC17", "Data loss prevention", "Production rows or files are lost or silently rewritten (migrations, restores, replacements)", r"nothing.is.lost|preserv|surviv|deletes.nothing|is.kept|migration|backwards|forwards|restor|archive|immutab|not.deleted", None),
    ("PC18", "Production configuration", "Indexing, debug, cookie, feature-flag or spam-control configuration fails open", r"indexable|noindex|robots|x-robots|secret_key|debug|secure|cookie|fails.closed|turnstile|flag.(is.)?off|with.it.off|_enabled|environment", None),
]
PERMITTED = {
    "default": "Fixture-cost changes only: faster test-only password hasher, class-level fixtures (setUpTestData), reused image bytes, parallel workers. Assertions, negative paths, HTTP/JSON-RPC route and settings overrides stay byte-identical.",
    "PC02": "Hashing and fixture reuse only. Token issuance, PKCE verification and rotation must keep running through the real endpoints; never stub sitemcp.oauth.",
    "PC12": "Keep TransactionTestCase where the test relies on real commits; may move to a dedicated shard. Do not convert to TestCase without proving on_commit/locking semantics are not what is asserted.",
    "PC16": "Keep real threads and real PostgreSQL connections. May run in a dedicated serial shard; never mock the lock.",
    "PC17": "Migration tests stay on MigrationExecutor against PostgreSQL 17. May run in their own shard; schema must be returned to the newest state (existing addCleanup).",
}
SAFEGUARD = "Before/after: identical test IDs and assertion counts (static_inventory.py diff), identical per-test outcome, per-test SQL statement count within tolerance (audit_runner.py), and the mutation sample in 08-coverage-and-quality.md still killed."

rows, per_cat = [], collections.Counter()
for t in inv:
    text = " ".join([t["Fully qualified test identifier"], t["Test description"], t["Actual assertions"],
                     t["Related permissions and security controls"], t["Related endpoints, views or MCP tools"]]).lower()
    cats = []
    for cid, name, impact, rx, modrx in CATEGORIES:
        if modrx and re.search(modrx, t["Module"]) and (cid not in ("PC07", "PC10") or re.search(rx, text)):
            cats.append(cid)
        elif not modrx and re.search(rx, text):
            cats.append(cid)
        elif modrx and cid in ("PC02",) and re.search(rx, text) and re.search(r"oauth|pkce|access.?token|refresh.?token|redirect_uri", text):
            cats.append(cid)
    if t["TestCase kind"] == "TransactionTestCase" and "PC12" not in cats and "Migration" not in t["Test class"]:
        cats.append("PC12")
    if t["Threads started"] and "PC16" not in cats:
        cats.append("PC16")
    protected = bool(cats) and (t["Business criticality"] in ("P0", "P1") or t["Security criticality"] in ("Critical", "High"))
    if not protected:
        continue
    for c in cats:
        per_cat[c] += 1
    special = next((PERMITTED[c] for c in ("PC16", "PC12", "PC17", "PC02") if c in cats), PERMITTED["default"])
    rows.append({
        "Test ID": t["Test ID"], "Fully qualified test identifier": t["Fully qualified test identifier"],
        "Protection categories": ", ".join(cats),
        "Protected behavior": "; ".join(next(n for i, n, *_ in CATEGORIES if i == c) for c in cats) + " — " + re.sub(r"\s*\[comment\]\s*-{3,}.*$", "", t["Test description"])[:220],
        "Security or business impact": "; ".join(next(im for i, n, im, *_ in CATEGORIES if i == c) for c in cats[:3]),
        "Business criticality": t["Business criticality"], "Security criticality": t["Security criticality"],
        "Permitted optimization approach": special, "Required regression safeguards": SAFEGUARD,
        "Modification risk": "High" if t["Security criticality"] == "Critical" or set(cats) & {"PC12", "PC16", "PC17"} else "Medium",
        "Total duration s": t["Total duration"], "Source reference": t["Source reference"],
        "Confidence level": "Medium (rule-based selection; categories matched on names, docstrings and assertions)",
    })
with open(os.path.join(data, "protected-tests.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, list(rows[0].keys())); w.writeheader(); w.writerows(rows)
json.dump({"categories": [{"id": c[0], "name": c[1], "impact": c[2], "tests": per_cat[c[0]]} for c in CATEGORIES],
           "protected_tests": len(rows), "total_tests": len(inv)}, open(os.path.join(data, "protected-summary.json"), "w"), indent=1)

# ---------------------------------------------------------------- parallel readiness, one row per class
by_class = collections.defaultdict(list)
for t in inv:
    by_class[t["Module"] + "." + t["Test class"]].append(t)
prow = []
for ckey, ts in sorted(by_class.items()):
    kinds = collections.Counter(t["Parallel execution compatibility"].split(" (")[0] for t in ts)
    worst = next(k for k in ("Requires serialization", "Requires further investigation", "Parallel safe with isolation changes", "Parallel safe") if k in kinds)
    failed = sorted({t["Isolation status"] for t in ts if t["Isolation status"].startswith("Failed")})
    if failed and worst != "Requires serialization" and not all("root cause confirmed" in f for f in failed):
        worst = "Requires further investigation"
    reasons = sorted({t["Parallel execution compatibility"].split(" (", 1)[1].rstrip(")") for t in ts if " (" in t["Parallel execution compatibility"]})
    prow.append({
        "Class ID": ckey, "Module": ts[0]["Module"], "Kind": ts[0]["TestCase kind"], "Tests": len(ts), "Classification": worst,
        "Reasons": "; ".join(reasons) or "No shared resource observed", "Threads started": sum(t["Threads started"] for t in ts),
        "Storage saves": sum(t["Storage saves"] for t in ts), "Image encodes": sum(t["Image encodes"] for t in ts),
        "Isolation evidence": "; ".join(failed) or ts[0]["Isolation status"],
        "Class total s": round(sum(t["Total duration"] for t in ts) + ts[0]["Class fixture cost (class total s)"], 3),
        "Test IDs": ts[0]["Test ID"] + "–" + ts[-1]["Test ID"] if len(ts) > 1 else ts[0]["Test ID"],
    })
with open(os.path.join(data, "parallel-readiness.csv"), "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, list(prow[0].keys())); w.writeheader(); w.writerows(prow)
print("protected", len(rows), dict(per_cat), "classes", len(prow), collections.Counter(r["Classification"] for r in prow))
