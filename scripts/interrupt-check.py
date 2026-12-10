#!/usr/bin/env python3
"""An interrupted `leanprof run` or `measure` must not leave instrumented
objects, or the program, behind.

    python3 scripts/interrupt-check.py [LEANPROF]

In a fresh project that does not depend on leanprof (Tests/Smoke's setup, a
program that waits), `leanprof run` is stopped while the program runs:

- by SIGTERM, SIGHUP and SIGINT: leanprof passes the signal on, puts the
  normal build back itself and exits with 128 + the signal; so does
  `leanprof measure` (and `measure-pair`, which builds nothing, passes the
  signal on too);
- by SIGKILL (nothing can be caught): a plain `lake build` afterwards must
  compile normal objects (leanprof forgot Lake's records of the instrumented
  ones), and `leanprof doctor` puts the stashed normal build back;
- by a failure while preparing the instrumented build (compiling leanprof's
  runtime): the executable and objects are as they were.

And in a project with a git dependency, `leanprof run` leaves no
instrumented object in that dependency: when Lake first downloads it during
the run (a fresh clone, no manifest; with and without `--no-deps`), with
`--no-deps` when it was never built, and with Lake's artifact cache on;
`leanprof doctor` removes instrumented objects that no run set aside, from
the dependency's build too. Once with Lake's default build directories, once
with each package's `buildDir` configured.

"Normal" is checked by running the program with LEANPROF_JSON set: an
instrumented build writes a report, a normal one does not.
"""
import json, os, shutil, signal, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, ".lake", "build", "bin", "leanprof")
MAIN = '''def main (args : List String) : IO Unit := do
  let mut xs : Array Nat := #[]
  for i in [0:100] do xs := xs.push i
  IO.println s!"{xs.size}"
  if let some f := args.head? then
    IO.FS.writeFile f "started"
    IO.sleep 60000
'''
failures = 0


def check(name, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))
    failures += 0 if ok else 1


def normal(work):
    """The program as built now writes no report: it is not instrumented."""
    report = os.path.join(work, "plain.json")
    if os.path.exists(report):
        os.remove(report)
    subprocess.run([os.path.join(work, ".lake", "build", "bin", "smoke")], cwd=work, check=True,
                   env=dict(os.environ, LEANPROF_JSON=report, LEANPROF_QUIET="1"), stdout=subprocess.DEVNULL)
    return not os.path.exists(report)


def running(started):
    """The program started with this argument is still running."""
    return subprocess.run(["pgrep", "-f", started], stdout=subprocess.DEVNULL).returncode == 0


def interrupted_run(work, sig, cmd=("run",)):
    """`leanprof CMD` stopped by `sig` once the program has started; its exit
    code, its stderr, and whether the program was still running afterwards."""
    started = os.path.join(work, "started")
    if os.path.exists(started):
        os.remove(started)
    if cmd[0] == "measure-pair":
        bin = os.path.join(work, ".lake", "build", "bin", "smoke")
        args = [LP, "measure-pair", "--base", bin, "--candidate", bin, "--warmup", "0", "--", started]
    else:
        args = [LP, *cmd, "smoke", "--", started]
    p = subprocess.Popen(args, cwd=work, stdout=subprocess.DEVNULL,
                         stderr=subprocess.PIPE, text=True, env=dict(os.environ, LEANPROF_QUIET="1"))
    deadline = time.time() + 600
    while not os.path.exists(started) and p.poll() is None and time.time() < deadline:
        time.sleep(0.1)
    p.send_signal(sig)
    try:
        _, err = p.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        _, err = p.communicate()
    left = running(started)
    # with SIGKILL the program outlives leanprof
    subprocess.run(["pkill", "-KILL", "-f", started])
    return p.returncode, err, left


work = tempfile.mkdtemp(prefix="leanprof-interrupt-")
try:
    for f in ("lakefile.toml", "lake-manifest.json", "lean-toolchain"):
        shutil.copy(os.path.join(ROOT, "Tests", "Smoke", f), work)
    with open(os.path.join(work, "Main.lean"), "w") as f:
        f.write(MAIN)
    subprocess.run(["lake", "build", "smoke"], cwd=work, check=True, stdout=subprocess.DEVNULL)
    check("the plain build is normal", normal(work))
    stash = os.path.join(work, ".lake", "leanprof", "builds")
    for cmd in (("run",), ("measure", "--runs", "1", "--warmup", "0"), ("measure-pair",)):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            what = f"{cmd[0]}, {sig.name}"
            rc, err, left = interrupted_run(work, sig, cmd)
            check(f"{what}: leanprof exits with 128 + {int(sig)}", rc == 128 + int(sig), f"rc={rc} {err[-500:]}")
            check(f"{what}: the program is not left running", not left)
            check(f"{what}: the normal build is back", not os.path.exists(stash) and normal(work), err[-500:])
    rc, err, _ = interrupted_run(work, signal.SIGKILL)
    check("SIGKILL: the normal objects are still set aside", os.path.exists(stash), f"rc={rc}")
    subprocess.run(["lake", "build", "smoke"], cwd=work, check=True, stdout=subprocess.DEVNULL)
    check("SIGKILL: a plain lake build afterwards is normal", normal(work))
    d = subprocess.run([LP, "doctor"], cwd=work, capture_output=True, text=True)
    check("SIGKILL: doctor puts the normal build back", "the normal build is back" in d.stdout
          and not os.path.exists(stash) and normal(work), d.stdout[-1500:])
    d = subprocess.run([LP, "doctor"], cwd=work, capture_output=True, text=True)
    check("doctor afterwards: nothing left", "no instrumented build left" in d.stdout, d.stdout[-1500:])
    # a failure while preparing the instrumented build (here compiling
    # leanprof's runtime, with a `cc` that fails) leaves the normal build as it was
    fake = os.path.join(work, "fake-cc")
    os.makedirs(fake)
    with open(os.path.join(fake, "cc"), "w") as f:
        f.write("#!/bin/sh\necho 'cc: refusing' >&2\nexit 1\n")
    os.chmod(os.path.join(fake, "cc"), 0o755)
    p = subprocess.run([LP, "run", "smoke"], cwd=work, capture_output=True, text=True,
                       env=dict(os.environ, PATH=fake + os.pathsep + os.environ["PATH"], LEANPROF_QUIET="1"))
    exe = os.path.join(work, ".lake", "build", "bin", "smoke")
    check("a failed runtime compile is reported", p.returncode != 0 and "runtime" in p.stderr, p.stderr[-500:])
    check("a failed runtime compile leaves the executable and objects in place",
          os.path.exists(exe) and not os.path.exists(stash) and normal(work), p.stderr[-500:])
finally:
    shutil.rmtree(work, ignore_errors=True)

# A dependency Lake first downloads during `leanprof run` (a fresh clone of a
# project, no manifest) is set aside and put back like the others, or, with
# `--no-deps`, removed once compiled through the wrapper: no instrumented
# object of it is left (they reference leanprof's shims). The same with
# `--no-deps` and a dependency never built, and with Lake's artifact cache on
# (Lake keys a C object by inputs that do not include LEAN_CC). And `leanprof
# doctor` finds instrumented objects that no run set aside, in the dependency
# too. All of it with Lake's default build directories, and with each
# package's `buildDir` configured (`bld`, `out`).
# `collect` copies `xs` at each push (`hist` still holds it): a run counts
# copies in it only when the dependency's objects are instrumented
DEP = '''def collect (n : Nat) : Array Nat := Id.run do
  let mut xs : Array Nat := #[]
  let mut hist : Array (Array Nat) := #[]
  for i in [0:n] do
    hist := hist.push xs
    xs := xs.push i
  return xs.push hist.size
'''


def dep_copies(report):
    """Copies the run counted in the dependency's `collect`."""
    if not os.path.exists(report):
        return 0
    rows = json.load(open(report)).get("copies", [])
    return sum(r.get("shared", 0) for r in rows if "collect" in r.get("function", ""))


def dep_checks(base, root_build, dep_build):
    """The checks on a project `proj` with a git dependency `dep`, whose
    packages build in `root_build` and `dep_build` (their `buildDir`)."""
    label = "" if (root_build, dep_build) == (".lake/build", ".lake/build") else \
        f"buildDir {root_build} and {dep_build}: "
    dep = os.path.join(base, "dep")
    os.makedirs(dep)
    with open(os.path.join(dep, "lakefile.toml"), "w") as f:
        f.write(f'name = "dep"\nbuildDir = "{dep_build}"\n\n[[lean_lib]]\nname = "Dep"\n')
    with open(os.path.join(dep, "Dep.lean"), "w") as f:
        f.write(DEP)
    shutil.copy(os.path.join(ROOT, "Tests", "Smoke", "lean-toolchain"), dep)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
    subprocess.run(git + ["init", "-q"], cwd=dep, check=True)
    subprocess.run(git + ["add", "."], cwd=dep, check=True)
    subprocess.run(git + ["commit", "-qm", "dep"], cwd=dep, check=True)
    proj = os.path.join(base, "proj")
    os.makedirs(proj)
    shutil.copy(os.path.join(ROOT, "Tests", "Smoke", "lean-toolchain"), proj)
    with open(os.path.join(proj, "lakefile.toml"), "w") as f:
        f.write(f'name = "proj"\nbuildDir = "{root_build}"\ndefaultTargets = ["proj"]\n\n'
                f'[[require]]\nname = "dep"\ngit = "{dep}"\nrev = "main"\n\n'
                '[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
    with open(os.path.join(proj, "Main.lean"), "w") as f:
        f.write('import Dep\ndef main : IO Unit := IO.println s!"{(collect 100).size}"\n')
    env = dict(os.environ, LEANPROF_QUIET="1")
    builds = (os.path.join(proj, root_build), os.path.join(proj, ".lake", "packages", "dep", dep_build))
    dep_dir = os.path.join(".lake", "packages", "dep")

    def instrumented_left():
        """Objects of the builds (root and dependency) that reference leanprof's runtime."""
        out = []
        for b in builds:
            for d, _, fs in os.walk(b):
                for f in fs:
                    if (f.endswith(".c.o") or ".c.o." in f) and not f.endswith((".trace", ".hash")):
                        o = os.path.join(d, f)
                        if "leanprof_" in subprocess.run(["nm", "-u", o], capture_output=True, text=True).stdout:
                            out.append(os.path.relpath(o, proj))
        return out

    def plain_build_normal(env):
        """A plain `lake build` afterwards succeeds (instrumented objects left behind fail to link
        without leanprof's runtime) and gives a program that writes no report."""
        if subprocess.run(["lake", "build", "proj"], cwd=proj, stdout=subprocess.DEVNULL, env=env).returncode != 0:
            return False
        report = os.path.join(proj, "plain.json")
        if os.path.exists(report):
            os.remove(report)
        subprocess.run([os.path.join(builds[0], "bin", "proj")], cwd=proj, check=True,
                       env=dict(env, LEANPROF_JSON=report, LEANPROF_QUIET="1"), stdout=subprocess.DEVNULL)
        return not os.path.exists(report)

    def fresh():
        """As a fresh clone: no manifest, no dependency downloaded, nothing built."""
        for d in (os.path.join(proj, ".lake"), builds[0]):
            shutil.rmtree(d, ignore_errors=True)
        manifest = os.path.join(proj, "lake-manifest.json")
        if os.path.exists(manifest):
            os.remove(manifest)

    def unbuilt():
        for d in (builds[0], os.path.join(proj, dep_dir, ".lake"), builds[1]):
            shutil.rmtree(d, ignore_errors=True)

    # a fresh clone (no manifest), with and without --no-deps: Lake first downloads the
    # dependency during the run, and compiles it through the wrapper either way
    for flags in ([], ["--no-deps"]):
        what = label + "a fresh clone (no manifest)" + (", --no-deps" if flags else "")
        fresh()
        p = subprocess.run([LP, "run", *flags, "proj"], cwd=proj, capture_output=True, text=True, env=env)
        left = instrumented_left()
        check(f"{what}: run works", p.returncode == 0 and "101" in p.stdout, p.stderr[-800:])
        check(f"{what}: no instrumented object is left",
              not left and not os.path.exists(os.path.join(proj, ".lake", "leanprof", "builds")), left)
        check(f"{what}: a plain lake build afterwards is normal", plain_build_normal(env))

    # --no-deps, with a dependency that was never built: Lake compiles it through the wrapper
    unbuilt()
    p = subprocess.run([LP, "run", "--no-deps", "proj"], cwd=proj, capture_output=True, text=True, env=env)
    left = instrumented_left()
    check(f"{label}--no-deps, a dependency never built: run works", p.returncode == 0 and "101" in p.stdout,
          p.stderr[-800:])
    check(f"{label}--no-deps, a dependency never built: no instrumented object of it is left", not left, left)
    check(f"{label}--no-deps, a dependency never built: a plain lake build afterwards is normal", plain_build_normal(env))

    # Lake's artifact cache, written by every build: the instrumented build must neither take
    # normal objects from it nor leave instrumented ones in it
    cache = os.path.join(base, "lake-cache")
    cenv = dict(env, LAKE_ARTIFACT_CACHE="true", LAKE_CACHE_DIR=cache)
    for first in (True, False):
        what = label + "artifact cache, " + ("first build instrumented" if first else "normal build cached first")
        unbuilt()
        shutil.rmtree(cache, ignore_errors=True)
        if not first:
            subprocess.run(["lake", "build", "proj"], cwd=proj, check=True, stdout=subprocess.DEVNULL, env=cenv)
        report = os.path.join(base, "cache-run.json")
        p = subprocess.run([LP, "run", "--json", report, "proj"], cwd=proj, capture_output=True, text=True, env=cenv)
        check(f"{what}: the dependency was compiled with the probes (its copies are counted)",
              p.returncode == 0 and dep_copies(report) >= 99, p.stderr[-800:])
        cached = subprocess.run(["grep", "-rlF", "leanprof_", cache], capture_output=True, text=True).stdout.split()
        check(f"{what}: no instrumented object in Lake's cache", not cached, cached)
        check(f"{what}: a plain lake build afterwards is normal", plain_build_normal(cenv))
        check(f"{what}: no instrumented object is left", not instrumented_left(), instrumented_left())

    # instrumented objects no run set aside (here: a --keep run whose records are gone, as an
    # older leanprof left them): doctor scans every package's build, the dependency's too
    p = subprocess.run([LP, "run", "--keep", "proj"], cwd=proj, capture_output=True, text=True, env=env)
    shutil.rmtree(os.path.join(proj, ".lake", "leanprof"), ignore_errors=True)
    check(f"{label}doctor: the test starts with instrumented objects in the dependency",
          any("packages" in o for o in instrumented_left()), instrumented_left())
    d = subprocess.run([LP, "doctor", "--json"], cwd=proj, capture_output=True, text=True)
    removed = json.loads(d.stdout)["project"].get("removed_instrumented_objects", []) if d.stdout.strip() else []
    check(f"{label}doctor: instrumented objects of the root package and the dependency are removed",
          sorted(r["build_dir"] for r in removed) == sorted([os.path.normpath(os.path.join(dep_dir, dep_build)),
                                                              os.path.normpath(root_build)])
          and not instrumented_left(), d.stdout[-1500:])
    check(f"{label}doctor: a plain lake build afterwards is normal", plain_build_normal(env))
    d = subprocess.run([LP, "doctor"], cwd=proj, capture_output=True, text=True)
    check(f"{label}doctor afterwards: nothing left in any package",
          "no instrumented build left in the builds of 2 packages" in d.stdout, d.stdout[-1500:])


for root_build, dep_build in ((".lake/build", ".lake/build"), ("bld", "out")):
    base = tempfile.mkdtemp(prefix="leanprof-freshdep-")
    try:
        dep_checks(base, root_build, dep_build)
    finally:
        shutil.rmtree(base, ignore_errors=True)
print("all interrupt checks passed" if failures == 0 else f"{failures} failed")
sys.exit(1 if failures else 0)
