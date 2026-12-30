#!/usr/bin/env python3
"""Extrapolate shard wall time from a measured serial profile (audit_runner.py output).

  shard_model.py <profile.json> <out.csv> [label]

Each test class (its class fixture plus its tests) is the indivisible unit, which is how Django's
own --parallel distributes work. Classes are packed with the longest-processing-time-first rule
into N shards. Classes that migrate the schema can be forced into a dedicated shard ("serial
shard") because they must not share a database with anything else running at the same moment.

The result is an EXTRAPOLATION: it assumes every shard gets a core as fast as the one the profile
was taken on and adds a fixed per-shard overhead (database creation + migrations, measured).
"""
import collections, csv, json, sys

prof = json.load(open(sys.argv[1])); out = sys.argv[2]; label = sys.argv[3] if len(sys.argv) > 3 else "profile"
PER_SHARD_OVERHEAD = prof["stages"]["setup_databases"] + prof["stages"]["teardown_databases"]
cls = collections.Counter(); serial = set()
meta = {t["id"]: t for t in prof["tests"]}
for key, ph in prof["phases"].items():
    if key.startswith("<"):
        continue
    t = sum(v.get("t", 0) for v in ph.values() if isinstance(v, dict))
    if key.startswith("class:"):
        cid = key[6:]
    else:
        m = meta.get(key)
        cid = key.rsplit(".", 1)[0]
        if m and m["kind"] == "TransactionTestCase" and "Migration" in cid:
            serial.add(cid)
    cls[cid] += t
total = sum(cls.values())
rows = []
for n in (1, 2, 3, 4, 6, 8):
    for dedicated in (False, True):
        if dedicated and n < 3:
            continue
        loads = [0.0] * n
        items = sorted(cls.items(), key=lambda kv: -kv[1])
        if dedicated:
            loads[0] = sum(v for k, v in items if k in serial)
            pool = [(k, v) for k, v in items if k not in serial]; free = list(range(1, n))
        else:
            pool = items; free = list(range(n))
        for k, v in pool:
            i = min(free, key=lambda j: loads[j]); loads[i] += v
        longest = max(loads)
        rows.append({"Profile": label, "Shards": n, "Migration classes in a dedicated shard": "yes" if dedicated else "no",
                     "Serial test work s": round(total, 1), "Longest shard test work s": round(longest, 1),
                     "Shortest shard test work s": round(min(loads), 1),
                     "Per-shard fixed overhead s (DB create+migrate, measured)": round(PER_SHARD_OVERHEAD, 1),
                     "Extrapolated longest shard wall s": round(longest + PER_SHARD_OVERHEAD, 1),
                     "Extrapolated total runner s": round(total + n * PER_SHARD_OVERHEAD, 1),
                     "Largest single class s": round(max(cls.values()), 1), "Evidence": "ESTIMATED (LPT packing of MEASURED class totals)"})
with open(out, "w", newline="") as fh:
    w = csv.DictWriter(fh, list(rows[0])); w.writeheader(); w.writerows(rows)
for r in rows:
    print(r["Shards"], r["Migration classes in a dedicated shard"], r["Longest shard test work s"], r["Extrapolated longest shard wall s"], r["Largest single class s"])
print("serial classes", len(serial), "sum", round(sum(cls[k] for k in serial), 1), "total", round(total, 1))
