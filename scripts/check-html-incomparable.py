#!/usr/bin/env python3
"""`leanprof html` and `leanprof report-md` compare two compile-time reports
only when `leanprof compare` does: the three use one rule
(`Leanprof.Regress.elabIncomparable`).

    NODE_PATH=DIR/node_modules python3 scripts/check-html-incomparable.py [LEANPROF]

The same declaration in two time profiles, 1 s and 4 s. Measured one
declaration at a time and in parallel (Lean's parallel elaboration, where a
declaration's time includes waiting for a worker thread), `compare` refuses
the pair, and the page showed a 300% regression. Two partial profiles (some
files' times left out, `times_missing`) are refused too. The page must say
why and compare nothing (scripts/check-html-view.js --apart), and `compare`
must refuse each pair; two profiles measured alike are compared (the
regression shows), so the check is not vacuous.

`report-md` (the pull-request comment) refuses the same pairs: it said +300%
for the first, and shown a heartbeat profile against a time profile, it wrote
10,179,207 heartbeats as 10.18 ms. Now it says why it does not compare them,
writes no cost of either, and exits 2; heartbeats are never written as time,
and two profiles measured alike are compared (in heartbeats, and in time).
"""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, ".lake", "build", "bin", "leanprof")
F, G = "Demo/A.lean", "Demo/B.lean"
failures = 0


def check(what, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"\n     {str(detail)[:2000]}"))
    failures += 0 if ok else 1


def report(total, sequential, missing=False, heartbeats=False):
    scope = {"key": f"{F} slow", "name": "theorem slow : True := by decide", "pos": f"{F}:1",
             "total": total, "elab": total, "kernel": 0, "compile": 0, "lint": 0}
    files = [{"file": F, "module": "Demo.A", "key": "module Demo.A", "total": total, "elab": total, "kernel": 0,
              "compile": 0, "lint": 0, "errors": 0, "first_error": "", "wall_ns": total,
              "sequential": sequential, "times_missing": ""}]
    # a second module: left out of a partial profile, timed in the others
    other = 0 if missing else 1e8
    files.append({"file": G, "module": "Demo.B", "key": "module Demo.B", "total": other, "elab": other, "kernel": 0,
                  "compile": 0, "lint": 0, "errors": 0, "first_error": "", "wall_ns": total,
                  "sequential": not missing and sequential,
                  "times_missing": "the file sets `Elab.async` (line 1)" if missing else ""})
    return {"version": 4, "schema": {"name": "leanprof.elab", "version": 2}, "elab": True, "project": True,
            "unit": "heartbeats" if heartbeats else "ns", "exact_ranges": True, "threshold": 1, "total": total + (0 if missing else 1e8), "sequential": sequential,
            "times_missing": [{"reason": "the file sets `Elab.async` (line 1)", "files": [G]}] if missing else [],
            "files": files, "scopes": [scope], "ranges": [], "repeated": [], "constants": []}


with tempfile.TemporaryDirectory() as d:
    def page(name, base, new, *flags):
        paths = []
        for side, r in (("base", base), ("new", new)):
            paths.append(os.path.join(d, f"{name}-{side}.json"))
            with open(paths[-1], "w") as f:
                json.dump(r, f)
        out = os.path.join(d, name + ".html")
        p = subprocess.run([LP, "html", "-o", out, *paths], capture_output=True, text=True)
        html = open(out).read() if p.returncode == 0 else ""
        data = json.loads(html.split('id="leanprof-data"', 1)[1].split(">", 1)[1].split("</script>", 1)[0]) if html else {}
        c = subprocess.run([LP, "compare", "--json", *paths], capture_output=True, text=True)
        view = subprocess.run(["node", os.path.join(ROOT, "scripts", "check-html-view.js"), out, "--module", F, "--any-tab", *flags],
                              capture_output=True, text=True)
        md = subprocess.run([LP, "report-md", "--fail-on", "none", *paths], capture_output=True, text=True)
        return p, data, c, view, md

    def cost_row(md):
        """The summary table's row for compile costs."""
        return next((line for line in md.stdout.splitlines() if line.startswith("| compile")), "")

    for name, base, new, said in (
            ("parallel", report(1e9, True), report(4e9, False), "measured differently"),
            ("partial", report(1e9, False, True), report(4e9, False, True), "leave some files' times out"),
            ("units", report(1e9, True), report(10179207, True, heartbeats=True), "measured differently")):
        p, data, c, view, md = page(name, base, new, "--apart")
        why = ((data.get("incomparable") or [{}])[0]).get("reason", "")
        check(f"{name}: compare refuses the pair", c.returncode == 2 and said in c.stdout, c.stdout[-500:])
        check(f"{name}: the page records why it does not compare them, as compare does",
              said in why and "not compared" in p.stderr, (data.get("incomparable"), p.stderr[-500:]))
        check(f"{name}: the page says so and compares nothing", view.returncode == 0, view.stdout[-1500:] + view.stderr[-1500:])
        row = cost_row(md)
        check(f"{name}: report-md refuses the pair as compare does, says why, and exits 2",
              md.returncode == 2 and "not compared" in row and said in row and "compile costs not compared" in md.stdout,
              (md.returncode, md.stdout[-1500:], md.stderr[-500:]))
        check(f"{name}: report-md writes no cost of either side (no time, no change)",
              " ms" not in md.stdout and "%" not in row and "HB" not in md.stdout, md.stdout[-1500:])
    p, data, c, view, md = page("alike", report(1e9, True), report(4e9, True), "--compare")
    check("alike: compared, and the regression shows", c.returncode == 1 and not data.get("incomparable")
          and view.returncode == 0, (c.returncode, data.get("incomparable"), view.stdout[-800:]))
    check("alike: report-md compares the times (noisy, not checked)",
          md.returncode == 0 and cost_row(md).startswith("| compile time (noisy) | 1000.00 ms | 4000.00 ms") and "+300" in cost_row(md),
          (md.returncode, cost_row(md), md.stderr[-500:]))
    p, data, c, view, md = page("alike-heartbeats", report(1e7, True, heartbeats=True),
                                report(10179207, True, heartbeats=True), "--compare")
    row = cost_row(md)
    check("alike, heartbeats: report-md compares them in heartbeats, never as time",
          md.returncode == 0 and row.startswith("| compile heartbeats | 10.00 MHB | 10.18 MHB") and " ms" not in md.stdout,
          (md.returncode, md.stdout[-1500:], md.stderr[-500:]))
print("check-html-incomparable: all passed" if failures == 0 else f"check-html-incomparable: {failures} failed")
sys.exit(1 if failures else 0)
