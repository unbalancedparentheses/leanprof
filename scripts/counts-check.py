#!/usr/bin/env python3
"""End-to-end test of `leanprof elab --counts` on a package whose lakefile sets
`warningAsError = true` (issue #4).

The package has three modules:

- `Proj/W.lean`: a command that warns only when Lean's `diagnostics` is on, as
  some of Lean's own output does. With the package's `warningAsError`, that
  warning was an error, so the file was profiled again without counts;
- `Proj/A.lean`: `#guard_msgs` around an `#eval`. The counters Lean prints are
  messages of the command, so `#guard_msgs` failed and the file lost its
  counts the same way;
- `Proj/N.lean`: a nested inductive type, which Lean fails to elaborate with
  `diagnostics` on (`Unknown constant _nested...rec`): its counts are still
  missing, and the report must say why.

And three that turn Lean's counters off themselves:

- `Proj/S.lean`: `set_option diagnostics false` at the top, and
  `set_option diagnostics.threshold` in a term and `set_option diagnostics
  false in` in a tactic: the driver keeps the counters on (the file had
  `counts: true` and no counters); `lean` lets the file's options win, so the
  file has no counts there and the report says why;
- `Proj/C.lean`: a command of the file's own that turns them off: the driver
  sees it after the command and the file has no counts, with why;
- `Proj/M.lean`: `set_option diagnostics` with its value `false` on the next
  line: `lean` lets it win, and the options are read with Lean's parser, so the
  file has no counts and the report says why (a line scan missed it).

And `Proj/G.lean`: `#guard_msgs` around `set_option maxHeartbeats ... in` a
`decide +kernel` theorem. The commands `#guard_msgs` checks run without the
counters; the `set_option ... in` there must not turn them back on (the
guard would fail on them, and the file be profiled again without counts).

And `Proj/U.lean`: an imported command (`Proj/Effect.lean`) that appends to a
file, then notation the file declares and opens, then `set_option diagnostics
false`: with `--no-driver` the option is found, and the command runs exactly
once (reading the options parses commands, it does not run them); so does
the module's `initialize` (reading the options runs no initializer).

And `Proj/V.lean` and `Proj/X.lean`: notation an imported command declares when
it runs, which the options are read without running: a command using it does not
parse there. With `--no-driver`, V (whose unparsed command names no option)
keeps its counts and times; X (whose unparsed command is `set_option
diagnostics false in` ...) has none, and the reason names its line.

Checks: W and A have their counts, with the driver and (W) with `lean`; N has
none, and the text, stderr and the JSON (`counts_missing`, per file and
grouped) say why; `--compact --counts` says it records none; `--two-pass 1
--counts` says which file only its first pass profiled; S and C as above. CI runs it; run it
from anywhere: python3 scripts/counts-check.py [path/to/leanprof]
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


FILES = {
    "lakefile.lean": """import Lake
open Lake DSL
package proj where
  leanOptions := #[⟨`warningAsError, true⟩]
@[default_target] lean_lib Proj
""",
    "Proj.lean": "import Proj.A\nimport Proj.W\nimport Proj.N\nimport Proj.S\nimport Proj.C\nimport Proj.M\nimport Proj.G\nimport Proj.U\nimport Proj.V\nimport Proj.X\n",
    "Proj/Effect.lean": """import Lean
open Lean Elab Command
/-- Appends `i` to the file `LEANPROF_INIT_EFFECT` names, when a program that runs
initializers imports this module: an effect outside Lean. -/
initialize do
  if let some f ← IO.getEnv "LEANPROF_INIT_EFFECT" then
    IO.FS.withFile f .append fun h => h.putStr "i"
/-- Appends `x` to the file `LEANPROF_EFFECT` names: an effect outside Lean. -/
elab "append_x" : command => do
  if let some f ← IO.getEnv "LEANPROF_EFFECT" then
    IO.FS.withFile f .append fun h => h.putStr "x"
namespace Eff
scoped notation "⟪" a "⟫" => a + 1
end Eff
/-- Declares notation when it runs: a file using it does not parse without running it. -/
elab "add_demo_notation" : command => do
  elabCommand (← `(notation "%%demo" => (42 : Nat)))
elab "add_other_notation" : command => do
  elabCommand (← `(notation "%%other" => (43 : Nat)))
""",
    "Proj/V.lean": """import Proj.Effect
add_demo_notation
def v : Nat := %%demo
theorem v_pos : v > 0 := by decide
""",
    "Proj/X.lean": """import Proj.Effect
add_other_notation
set_option diagnostics false in
def x : Nat := %%other
theorem x_pos : x > 0 := by decide
""",
    "Proj/U.lean": """import Proj.Effect
append_x
infixl:65 " +++ " => Nat.add
syntax "seven" : term
macro_rules | `(seven) => `(7)
open Eff in
def u (n : Nat) : Nat := ⟪n +++ seven⟫
open Eff
theorem u_eq (n : Nat) : u n = ⟪n +++ 7⟫ := rfl
set_option diagnostics
  false
theorem u_pos (n : Nat) : u n > 7 := by simp [u]
""",
    "Proj/M.lean": """set_option diagnostics
  false
def m (n : Nat) : Nat := n + 6
theorem m_pos (n : Nat) : m n > 5 := by simp [m]
""",
    "Proj/G.lean": """def g (n : Nat) : Nat := n + 5
theorem g_pos (n : Nat) : g n > 4 := by simp [g]
#guard_msgs in
set_option maxHeartbeats 200000 in
theorem g_pow : 2 ^ 10 = 1024 := by decide +kernel
""",
    "Proj/S.lean": """set_option diagnostics false
def s (n : Nat) : Nat := n + 3
theorem s_pos (n : Nat) : s n > 2 := by
  set_option diagnostics false in simp [s]
theorem s_pos' (n : Nat) : s n > 1 := set_option diagnostics.threshold 100000 in by simp [s]
""",
    "Proj/C.lean": """import Lean
open Lean Elab Command in
/-- Turns Lean's counters off for what follows. -/
elab "#no_counters" : command => modifyScope fun sc => { sc with opts := sc.opts.setBool `diagnostics false }
#no_counters
def c (n : Nat) : Nat := n + 4
theorem c_pos (n : Nat) : c n > 3 := by simp [c]
""",
    "Proj/W.lean": """import Lean
open Lean Elab Command in
/-- Warns only when Lean's `diagnostics` is on. -/
elab "#warn_if_diag" : command => do
  if diagnostics.get (← getOptions) then logWarning "diagnostics are on"
def w (n : Nat) : Nat := n + 2
#warn_if_diag
theorem w_pos (n : Nat) : w n > 1 := by simp [w]
""",
    "Proj/A.lean": """def f (n : Nat) : Nat := n + 1
theorem f_pos (n : Nat) : f n > 0 := by simp [f]
/-- info: 3 -/
#guard_msgs in
#eval f 2
""",
    "Proj/N.lean": """inductive T where | node : List T → T
def T.size : T → Nat
  | .node ts => 1 + (ts.attach.map fun ⟨t, _⟩ => t.size).sum
""",
}


def elab(d, *args):
    p = subprocess.run([LP, "elab", "--heartbeats", "--out", "elab.json", *args], cwd=d,
                       capture_output=True, text=True)
    try:
        j = json.load(open(os.path.join(d, "elab.json")))
    except (OSError, ValueError):
        j = {}
    return p, j


def files(j):
    return {f["file"]: f for f in j.get("files", [])}


def counted_names(j):
    return {c["name"] for c in j.get("constants", []) if any(k in c for k in ("unfolds", "instances", "simp_used"))}


d = tempfile.mkdtemp(prefix="leanprof-counts.")
try:
    shutil.copy(os.path.join(ROOT, "lean-toolchain"), d)
    for name, text in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    b = subprocess.run(["lake", "build"], cwd=d, capture_output=True, text=True)
    check("the package builds (warningAsError on, no warning without diagnostics)", b.returncode == 0, b.stdout + b.stderr)

    p, j = elab(d, "--counts", "Proj/W.lean", "Proj/A.lean", "Proj/N.lean")
    fs = files(j)
    w, a, n = fs.get("Proj/W.lean", {}), fs.get("Proj/A.lean", {}), fs.get("Proj/N.lean", {})
    check("driver: a warning only diagnostics brings out is not an error with warningAsError, and the file keeps its counts",
          w.get("errors") == 0 and w.get("counts") is True and w.get("counts_missing") == "", w)
    check("driver: #guard_msgs does not see the counters, and the file keeps its counts",
          a.get("errors") == 0 and a.get("counts") is True and a.get("counts_missing") == "", a)
    check("driver: counts recorded (instances used)", len(counted_names(j)) > 0, j.get("constants", [])[:5])
    reason = n.get("counts_missing", "")
    check("a file Lean fails with diagnostics on: no counts, and why, in its entry",
          n.get("counts") is False and "diagnostics" in reason and "Unknown constant" in reason, n)
    check("... and grouped in counts_missing",
          j.get("counts_missing") == [{"reason": reason, "files": ["Proj/N.lean"]}], j.get("counts_missing"))
    check("... and in the text report", "no exact counts (--counts) for 1 of 3 files" in p.stdout and reason in p.stdout
          and "Proj/N.lean" in p.stdout.split("no exact counts")[1], p.stdout[-1500:])
    check("... and on stderr as it happens", "Proj/N.lean: " in p.stderr and "no exact counts for it" in p.stderr, p.stderr)

    p, j = elab(d, "--no-driver", "--counts", "Proj/W.lean")
    w = files(j).get("Proj/W.lean", {})
    check("lean: the package's warningAsError is off for counting too (a setup of its own)",
          w.get("errors") == 0 and w.get("counts") is True and j.get("counts_missing") == [], (w, p.stderr[-1500:]))
    setup = os.path.join(d, ".lake", "leanprof", "setup", "Proj.W.leanprof.setup.json")
    check("lean: the counting setup keeps the package's other settings and turns warningAsError off",
          os.path.exists(setup) and json.load(open(setup)).get("options", {}).get("warningAsError") is False
          and json.load(open(setup)).get("name") == "Proj.W", setup)

    # a file that turns the counters off (issue #4): the driver keeps them on
    p, j = elab(d, "--counts", "Proj/S.lean")
    f = files(j).get("Proj/S.lean", {})
    check("driver: a file's set_option diagnostics false (command, term, tactic) does not turn the counters off",
          f.get("counts") is True and f.get("counts_missing") == "" and "s" in counted_names(j),
          (f, sorted(counted_names(j))[:20], p.stderr[-1500:]))
    p, j = elab(d, "--no-driver", "--counts", "Proj/S.lean")
    f = files(j).get("Proj/S.lean", {})
    reason = f.get("counts_missing", "")
    check("lean: a file's set_option diagnostics false wins: no counts, and why (each option, its line)",
          f.get("counts") is False and "`diagnostics` (line 1)" in reason and "`diagnostics.threshold` (line 5)" in reason
          and j.get("counts_missing") == [{"reason": reason, "files": ["Proj/S.lean"]}] and reason in p.stdout,
          (f, p.stdout[-1000:], p.stderr[-1000:]))
    p, j = elab(d, "--counts", "Proj/C.lean")
    f = files(j).get("Proj/C.lean", {})
    reason = f.get("counts_missing", "")
    check("driver: a command of the file that turns the counters off: no counts, and why",
          f.get("counts") is False and "code other than `set_option` changed `diagnostics`" in reason
          and j.get("counts_missing") == [{"reason": reason, "files": ["Proj/C.lean"]}], (f, p.stderr[-1500:]))

    p, j = elab(d, "--no-driver", "--counts", "Proj/M.lean")
    f = files(j).get("Proj/M.lean", {})
    reason = f.get("counts_missing", "")
    check("lean: set_option diagnostics with its value on the next line wins: no counts, and why",
          f.get("counts") is False and "`diagnostics` (line 1)" in reason
          and j.get("counts_missing") == [{"reason": reason, "files": ["Proj/M.lean"]}], (f, p.stderr[-1500:]))

    # an imported command with an effect outside Lean (it appends to a file): reading the
    # file's options with `--no-driver` parses it and does not run it, so profiling the file
    # runs it once, in `lean`; notation the file declares (infix, syntax with its rules) or
    # opens (scoped, imported) is parsed as `lean` parses it, so the option after it is seen
    # (and an imported `initialize` that appends to a file: reading the options does not
    # run the imports' initializers, so it runs once, where the file is profiled)
    effect = os.path.join(d, "effect.txt")
    init_effect = os.path.join(d, "init-effect.txt")
    for what, flags in (("lean", ["--no-driver"]), ("driver", [])):
        for f in (effect, init_effect):
            if os.path.exists(f):
                os.remove(f)
        os.environ["LEANPROF_EFFECT"] = effect
        os.environ["LEANPROF_INIT_EFFECT"] = init_effect
        try:
            p, j = elab(d, *flags, "--counts", "Proj/U.lean")
        finally:
            del os.environ["LEANPROF_EFFECT"]
            del os.environ["LEANPROF_INIT_EFFECT"]
        ran = open(effect).read() if os.path.exists(effect) else ""
        check(f"{what}: an imported command that appends to a file runs exactly once", ran == "x",
              (ran, p.stderr[-1500:]))
        ran = open(init_effect).read() if os.path.exists(init_effect) else ""
        check(f"{what}: an imported initializer that appends to a file runs exactly once", ran == "i",
              (ran, p.stderr[-1500:]))
        f = files(j).get("Proj/U.lean", {})
        if flags:
            reason = f.get("counts_missing", "")
            check("lean: the options are read past notation the file declares and opens: no counts, and why",
                  f.get("counts") is False and "`diagnostics` (line 10)" in reason, (f, p.stderr[-1500:]))
        else:
            check("driver: the file keeps its counts", f.get("counts") is True and f.get("errors") == 0,
                  (f, p.stderr[-1500:]))

    # syntax an imported command declares when it runs (review 4): reading the options
    # without running it, the commands using it do not parse. One that names none of the
    # options the profile sets cannot set them: the file keeps its counts and its times.
    # One that names `diagnostics` might: no counts, and why (its line)
    p = subprocess.run([LP, "elab", "--no-driver", "--counts", "--out", "elab.json", "Proj/V.lean", "Proj/X.lean"],
                       cwd=d, capture_output=True, text=True)
    j = json.load(open(os.path.join(d, "elab.json"))) if os.path.exists(os.path.join(d, "elab.json")) else {}
    v, x = files(j).get("Proj/V.lean", {}), files(j).get("Proj/X.lean", {})
    check("lean: a command that does not parse without running an imported one, naming no option the profile sets: "
          "the file keeps its counts and its times",
          v.get("errors") == 0 and v.get("counts") is True and v.get("counts_missing") == ""
          and not any("Proj/V.lean" in t.get("files", []) for t in j.get("times_missing", [])), (v, p.stderr[-1500:]))
    reason = x.get("counts_missing", "")
    check("lean: ... one naming `diagnostics`: no counts, and why (its line)",
          x.get("counts") is False and "line 3, naming `diagnostics`" in reason, (x, p.stderr[-1500:]))

    p, j = elab(d, "--counts", "Proj/G.lean")
    f = files(j).get("Proj/G.lean", {})
    check("driver: a set_option ... in under #guard_msgs does not turn the counters on there, and the file keeps its counts",
          f.get("errors") == 0 and f.get("counts") is True and f.get("counts_missing") == "" and "g" in counted_names(j),
          (f, sorted(counted_names(j))[:20], p.stderr[-1500:]))

    p, j = elab(d, "--compact", "--counts", "Proj/A.lean")
    miss = j.get("counts_missing") or [{}]
    check("--compact --counts: says it records no counts, in the JSON",
          "--compact" in miss[0].get("reason", "") and miss[0].get("files") == ["Proj/A.lean"]
          and files(j).get("Proj/A.lean", {}).get("counts") is False, j.get("counts_missing"))
    check("--compact --counts: and in the text and on stderr",
          "no exact counts (--counts) for 1 of 1 file" in p.stdout and "--counts: `--compact`" in p.stderr,
          p.stdout[-800:] + p.stderr[-800:])

    # --two-pass profiles every file once without counts, then the costliest N again with them
    p, j = elab(d, "--two-pass", "1", "--counts", "Proj/A.lean", "Proj/W.lean")
    fs = files(j)
    again = (j.get("two_pass") or {}).get("pass2_files") or []
    once = [f for f in ("Proj/A.lean", "Proj/W.lean") if f not in again]
    miss = j.get("counts_missing") or [{}]
    check("--two-pass 1 --counts: the file pass 2 profiled has its counts, the other says pass 1 recorded none",
          len(again) == 1 and len(once) == 1 and fs.get(again[0], {}).get("counts") is True
          and fs.get(once[0], {}).get("counts") is False and "--two-pass" in fs.get(once[0], {}).get("counts_missing", "")
          and miss[0].get("files") == once, (again, j.get("counts_missing"), p.stderr[-800:]))
    ranking = (j.get("two_pass") or {}).get("pass1_ranking") or []
    check("--two-pass: pass 1's ranking names its costs `total` (in `unit`), not `total_ns`",
          ranking and all("total" in r and "total_ns" not in r for r in ranking), ranking[:3])

    p, j = elab(d, "Proj/A.lean")
    check("without --counts: nothing said about counts",
          j.get("counts_missing") == [] and "no exact counts" not in p.stdout
          and files(j).get("Proj/A.lean", {}).get("counts_missing") == "", j.get("counts_missing"))
finally:
    shutil.rmtree(d, ignore_errors=True)

print(f"counts-check: {failures} failure(s)" if failures else "counts-check: all passed")
sys.exit(1 if failures else 0)
