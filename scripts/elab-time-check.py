#!/usr/bin/env python3
"""End-to-end test that `leanprof elab` times each declaration's own work (issue #5).

Lean elaborates proofs on worker threads, and a trace node's time is wall time,
so with Lean's parallel elaboration a declaration's time included the time it
waited for a thread: eight theorems doing the same `decide +kernel` work showed
0.09 s, 0.17 s, ... 0.68 s, 3 s in all for a 0.8 s process. `elab` now
elaborates one declaration at a time when it measures time (`sequential` in
elab.json): the declarations' times add up to no more than the process's wall
time, and equal work shows equal times. Heartbeats keep Lean's parallel
elaboration (waiting does not change them).

CI runs it; run it from anywhere: python3 scripts/elab-time-check.py [path/to/leanprof]
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, ".lake", "build", "bin", "leanprof")

failures = 0


def check(what, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures += 1
        print("     " + str(detail)[:3000])


# the same kernel evaluation eight times (about 0.1 s each), with different numbers
THEOREMS = "".join(f"theorem t{i} : (List.range {n}).foldl (· + ·) 0 = {n * (n - 1) // 2} := by decide +kernel\n"
                   for i, n in enumerate(range(3000, 3008)))

d = tempfile.mkdtemp(prefix="leanprof-elabtime.")
try:
    shutil.copy(os.path.join(ROOT, "lean-toolchain"), d)
    with open(os.path.join(d, "P.lean"), "w") as f:
        f.write(THEOREMS)
    for flags in ([], ["--compact"], ["--no-driver"]):
        p = subprocess.run([LP, "elab", *flags, "--out", "elab.json", "P.lean"], cwd=d, capture_output=True, text=True)
        j = json.load(open(os.path.join(d, "elab.json"))) if p.returncode == 0 else {}
        # per declaration (work after the last command is on a line of its own, named after it)
        per = {}
        for s in j.get("scopes", []):
            if s["name"].startswith("theorem t"):
                per[s["key"]] = per.get(s["key"], 0) + s["total"]
        times = list(per.values())
        wall = (j.get("files") or [{}])[0].get("wall_ns", 0)
        what = " ".join(flags) or "driver"
        check(f"{what}: declarations elaborated one at a time", j.get("sequential") is True, p.stderr[-1500:])
        check(f"{what}: the declarations' times add up to no more than the process's wall time",
              len(times) == 8 and sum(times) <= wall, f"sum {sum(times) / 1e9:.3f} s, wall {wall / 1e9:.3f} s")
        check(f"{what}: the same work shows about the same time (no wait for the ones before)",
              len(times) == 8 and max(times) <= 3 * min(times), [round(t / 1e9, 3) for t in times])
    p = subprocess.run([LP, "elab", "--heartbeats", "--out", "hb.json", "P.lean"], cwd=d, capture_output=True, text=True)
    j = json.load(open(os.path.join(d, "hb.json"))) if p.returncode == 0 else {}
    check("heartbeats: Lean's parallel elaboration", j.get("sequential") is False, p.stderr[-1500:])
finally:
    shutil.rmtree(d, ignore_errors=True)

print(f"elab-time-check: {failures} failure(s)" if failures else "elab-time-check: all passed")
sys.exit(1 if failures else 0)
