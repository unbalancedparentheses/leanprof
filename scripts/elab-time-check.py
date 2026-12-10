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

A file can turn `Elab.async` back on. With `set_option Elab.async true` (at
the top, or `... in` before each theorem) the driver keeps it off: the report
said `sequential: true` with times 3.9 times the process's wall time. `lean`
(`--no-driver`) lets the file win: then no declaration's time is reported, the
file and the report say `sequential: false`, and why. A command of the file's
own that turns it on is seen by the driver after the command, with the same
outcome. None of that file's times stays in the report (its total, the
report's, the operation kinds'), and such a partial report is compared with
none. And a time profile made in parallel (as all were before) is not
compared with one made a declaration at a time, by `elab --since-last` or
`compare`: their difference is how they were measured.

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


def profile(name, flags):
    """`leanprof elab FLAGS NAME` in `d`: the report, each theorem's time, the process's wall time."""
    p = subprocess.run([LP, "elab", *flags, "--out", "elab.json", name], cwd=d, capture_output=True, text=True)
    j = json.load(open(os.path.join(d, "elab.json"))) if p.returncode == 0 else {}
    # per declaration (work after the last command is on a line of its own, named after it)
    per = {}
    for s in j.get("scopes", []):
        if "theorem t" in s["name"]:
            per[s["key"]] = per.get(s["key"], 0) + s["total"]
    return j, list(per.values()), (j.get("files") or [{}])[0].get("wall_ns", 0)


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
    with open(os.path.join(d, "Top.lean"), "w") as f:
        f.write("set_option Elab.async true\n" + THEOREMS)
    with open(os.path.join(d, "In.lean"), "w") as f:
        f.write("".join("set_option Elab.async true in\n" + t + "\n" for t in THEOREMS.splitlines()))
    with open(os.path.join(d, "Cmd.lean"), "w") as f:
        f.write("import Lean\nopen Lean Elab Command in\n"
                "elab \"#async_on\" : command => modifyScope fun sc => { sc with opts := Elab.async.set sc.opts true }\n"
                "#async_on\n" + THEOREMS)
    for name in ("Top", "In"):
        for flags in ([], ["--compact"]):
            j, times, wall = profile(name + ".lean", flags)
            what = f"{name}.lean ({'set_option Elab.async true' + (' in' if name == 'In' else '')}), {' '.join(flags) or 'driver'}"
            check(f"{what}: the driver keeps declarations one at a time",
                  j.get("sequential") is True and len(times) == 8 and sum(times) <= wall,
                  f"sequential {j.get('sequential')}, sum {sum(times) / 1e9:.3f} s, wall {wall / 1e9:.3f} s")
    for name, flags, said in (("Top", ["--no-driver"], "the file sets `Elab.async` (line 1)"),
                              ("Cmd", [], "code other than `set_option` changed `Elab.async`")):
        j, times, _ = profile(name + ".lean", flags)
        f = (j.get("files") or [{}])[0]
        why = f.get("times_missing", "")
        what = f"{name}.lean, {' '.join(flags) or 'driver'}"
        check(f"{what}: Elab.async turned on by the file: the report does not say sequential",
              j.get("sequential") is False and f.get("sequential") is False, (j.get("sequential"), f))
        check(f"{what}: ... no declaration's time is reported, and why",
              not times and said in why and j.get("times_missing") == [{"reason": why, "files": [name + ".lean"]}],
              (times, why, j.get("times_missing")))
    # the times of a file whose declarations were elaborated in parallel are all left out: its
    # declarations', its own, the report's and the operation kinds' (they included the waits:
    # 5.1 s for a 1.3 s process); with a file timed one declaration at a time, the report's
    # costs are that file's, and the report is partial: not compared, not even with itself
    p = subprocess.run([LP, "elab", "--no-driver", "--out", "mixed.json", "P.lean", "Top.lean"], cwd=d,
                       capture_output=True, text=True)
    mj = json.load(open(os.path.join(d, "mixed.json"))) if p.returncode == 0 else {}
    fm = {f["file"]: f for f in mj.get("files", [])}
    top, pf = fm.get("Top.lean", {}), fm.get("P.lean", {})
    kinds = sum(k["total"] for k in mj.get("kinds", []))
    check("a file elaborated in parallel: its own times are left out (file total, elab, kernel)",
          top.get("times_missing") and all(top.get(k) == 0 for k in ("total", "elab", "kernel", "compile", "lint")), top)
    check("... and the report's total and operation kinds are the other file's, within its process's wall time",
          pf.get("total", 0) > 0 and mj.get("total") == pf.get("total") and 0 < kinds <= pf.get("wall_ns", 0)
          and mj.get("total", 0) <= pf.get("wall_ns", 0),
          (mj.get("total"), kinds, pf.get("total"), pf.get("wall_ns")))
    c = subprocess.run([LP, "compare", "--json", "mixed.json", "mixed.json"], cwd=d, capture_output=True, text=True)
    cj = json.loads(c.stdout) if c.stdout.strip() else {}
    check("compare: two reports that leave files' times out are not compared (exit code 2), and why",
          c.returncode == 2 and cj.get("comparable") is False and "leave some files' times out" in cj.get("reason", ""),
          (c.returncode, c.stdout[-800:]))
    # a time profile made in parallel (as every one before `sequential` was recorded) is not
    # compared with one made a declaration at a time: `elab --since-last` and `compare`
    p = subprocess.run([LP, "elab", "--since-last", "P.lean"], cwd=d, capture_output=True, text=True)
    onsave = os.path.join(d, ".lake", "leanprof", "onsave")
    base = os.path.join(onsave, "P.lean.base.json")
    old = json.load(open(base)) if os.path.exists(base) else {}
    old["sequential"] = False
    for k in ("total",):
        old[k] = old.get(k, 0) * 4
    for sc in old.get("scopes", []):
        sc["total"] = sc["total"] * 4
    with open(base, "w") as f:
        json.dump(old, f)
    with open(os.path.join(d, "parallel.json"), "w") as f:
        json.dump(old, f)
    p = subprocess.run([LP, "elab", "--since-last", "P.lean"], cwd=d, capture_output=True, text=True)
    delta = os.path.join(onsave, "P.lean.delta.json")
    dj = json.load(open(delta)) if os.path.exists(delta) else {}
    check("--since-last: a parallel time profile is not compared with a sequential one, and says why",
          dj.get("comparable") is False and not dj.get("decls") and "measured differently" in dj.get("reason", "")
          and dj.get("measured") == {"base": "time, declarations in parallel", "new": "time, one declaration at a time"}
          and "measured differently" in p.stdout, (dj, p.stdout[-800:]))
    c = subprocess.run([LP, "compare", "--json", "parallel.json", os.path.join(onsave, "P.lean.json")], cwd=d,
                       capture_output=True, text=True)
    cj = json.loads(c.stdout) if c.stdout.strip() else {}
    check("compare: a parallel time profile and a sequential one are not compared (exit code 2), and why",
          c.returncode == 2 and cj.get("comparable") is False and "measured differently" in cj.get("reason", "")
          and cj.get("scopes") == [], (c.returncode, c.stdout[-800:], c.stderr[-800:]))
    p = subprocess.run([LP, "elab", "--heartbeats", "--out", "hb.json", "P.lean"], cwd=d, capture_output=True, text=True)
    j = json.load(open(os.path.join(d, "hb.json"))) if p.returncode == 0 else {}
    check("heartbeats: Lean's parallel elaboration", j.get("sequential") is False, p.stderr[-1500:])
finally:
    shutil.rmtree(d, ignore_errors=True)

print(f"elab-time-check: {failures} failure(s)" if failures else "elab-time-check: all passed")
sys.exit(1 if failures else 0)
