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
the dependency's build too; and a fresh clone with `--no-deps` whose link
fails. Once with Lake's default build directories, once with each package's
`buildDir` configured, and once with the root's `leanLibDir` and `binDir`
deeper than its `buildDir` (`artifacts/lib`, `artifacts/bin`: only Lake
knows where the `buildDir` is).

And a prebuilt path dependency on another filesystem than the project
(/dev/shm): its objects are set aside by copying (a rename fails, EXDEV) and
come back byte for byte; when setting them aside fails partway, no normal
object of any package is removed. And a prebuilt path dependency whose build
directory is inside the root's (`bld/dep` in `buildDir = "bld"`): `--no-deps`
keeps its objects byte for byte, even when the link fails.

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


def dep_checks(base, root_build, dep_build, root_bin="bin", root_lib=None):
    """The checks on a project `proj` with a git dependency `dep`, whose
    packages build in `root_build` and `dep_build` (their `buildDir`); the
    root's executables in `root_bin` under its build, its Lean libraries in
    `root_lib` (Lake's default when None)."""
    label = "" if (root_build, dep_build, root_bin, root_lib) == (".lake/build", ".lake/build", "bin", None) else \
        f"buildDir {root_build} and {dep_build}" + (f", binDir {root_bin}" if root_bin != "bin" else "") + \
        (f", leanLibDir {root_lib}" if root_lib else "") + ": "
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
        f.write(f'name = "proj"\nbuildDir = "{root_build}"\nbinDir = "{root_bin}"\n'
                + (f'leanLibDir = "{root_lib}"\n' if root_lib else "") + 'defaultTargets = ["proj"]\n\n'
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
        subprocess.run([os.path.join(builds[0], root_bin, "proj")], cwd=proj, check=True,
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

    # a fresh clone with --no-deps whose link fails: the dependency Lake downloaded and
    # compiled through the wrapper during the failed build is cleaned up all the same
    lakefile = os.path.join(proj, "lakefile.toml")
    config = open(lakefile).read()
    with open(lakefile, "w") as f:
        f.write(config + 'moreLinkArgs = ["-lleanprof_no_such_library"]\n')
    fresh()
    p = subprocess.run([LP, "run", "--no-deps", "proj"], cwd=proj, capture_output=True, text=True, env=env)
    left = instrumented_left()
    with open(lakefile, "w") as f:
        f.write(config)
    what = label + "a fresh clone (no manifest), --no-deps, the link fails"
    check(f"{what}: run fails", p.returncode != 0, p.stderr[-800:])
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


# Lake's default directories; each package's buildDir configured; and the root's
# Lean libraries and executables in directories of their own under its buildDir,
# deeper than it (`artifacts/lib`, `artifacts/bin`): only Lake knows the buildDir
for config in ((".lake/build", ".lake/build"), ("bld", "out"), ("bld", "out", "artifacts/bin", "artifacts/lib")):
    base = tempfile.mkdtemp(prefix="leanprof-freshdep-")
    try:
        dep_checks(base, *config)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def objects(build, skip=None):
    """Each compiled object (and Lake's record of it) under `build`, except under `skip`, with its bytes."""
    out = {}
    for d, _, fs in os.walk(build):
        if skip and (d == skip or d.startswith(skip + os.sep)):
            continue
        for f in fs:
            if ".c.o" in f:
                out[os.path.relpath(os.path.join(d, f), build)] = open(os.path.join(d, f), "rb").read()
    return out


def nested_dep_checks():
    """A prebuilt path dependency whose build directory is inside the root's
    (`buildDir = "bld"`, the dependency at `bld/dep`): with `--no-deps`, its
    objects and Lake's records of them stay byte for byte, after a run that
    works and after one whose link fails; without it, they come back byte for
    byte. Setting aside or putting back the root's build must leave alone the
    dependency's build inside it."""
    base = tempfile.mkdtemp(prefix="leanprof-nested-")
    try:
        proj = os.path.join(base, "proj")
        dep = os.path.join(proj, "bld", "dep")
        os.makedirs(dep)
        with open(os.path.join(dep, "lakefile.toml"), "w") as f:
            f.write('name = "dep"\n\n[[lean_lib]]\nname = "Dep"\n')
        with open(os.path.join(dep, "Dep.lean"), "w") as f:
            f.write(DEP)
        for d in (dep, proj):
            shutil.copy(os.path.join(ROOT, "Tests", "Smoke", "lean-toolchain"), d)
        lakefile = os.path.join(proj, "lakefile.toml")
        config = ('name = "proj"\nbuildDir = "bld"\ndefaultTargets = ["proj"]\n\n'
                  '[[require]]\nname = "dep"\npath = "bld/dep"\n\n[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
        with open(lakefile, "w") as f:
            f.write(config)
        with open(os.path.join(proj, "Main.lean"), "w") as f:
            f.write('import Dep\ndef main : IO Unit := IO.println s!"{(collect 100).size}"\n')
        env = dict(os.environ, LEANPROF_QUIET="1")
        subprocess.run(["lake", "build", "proj"], cwd=proj, check=True, stdout=subprocess.DEVNULL, env=env)
        root_build, dep_build = os.path.join(proj, "bld"), os.path.join(dep, ".lake", "build")
        records = os.path.join(proj, ".lake", "leanprof", "builds")
        before = objects(dep_build)
        root_before = objects(root_build, skip=dep)
        check("nested build directory: the dependency's normal objects are there to begin with",
              any(k.endswith(".c.o.export") for k in before), sorted(before))

        def instrumented():
            return [k for k, v in objects(root_build).items() if b"leanprof_" in v and not k.endswith((".trace", ".hash"))]

        for what, flags, extra in (("--no-deps", ["--no-deps"], ""),
                                   ("--no-deps, the link fails", ["--no-deps"],
                                    'moreLinkArgs = ["-lleanprof_no_such_library"]\n'),
                                   ("every package", [], "")):
            with open(lakefile, "w") as f:
                f.write(config + extra)
            p = subprocess.run([LP, "run", *flags, "proj"], cwd=proj, capture_output=True, text=True, env=env)
            with open(lakefile, "w") as f:
                f.write(config)
            label = f"nested build directory, {what}"
            if extra:
                check(f"{label}: run fails", p.returncode != 0, p.stderr[-800:])
            else:
                check(f"{label}: run works", p.returncode == 0 and "101" in p.stdout,
                      f"rc={p.returncode} {p.stdout[-400:]} {p.stderr[-800:]}")
            after = objects(dep_build)
            check(f"{label}: the dependency's normal objects and records are there, byte for byte",
                  after == before, f"missing {sorted(set(before) - set(after))}, "
                  f"changed {sorted(k for k in after if k in before and after[k] != before[k])}")
            check(f"{label}: the root's normal objects are back, byte for byte",
                  objects(root_build, skip=dep) == root_before, sorted(objects(root_build, skip=dep)))
            check(f"{label}: no instrumented object is left, nothing left set aside",
                  not instrumented() and not os.path.exists(records), instrumented())
    finally:
        shutil.rmtree(base, ignore_errors=True)


def cross_filesystem_checks():
    """A prebuilt path dependency on another filesystem than the project (here
    /dev/shm, a tmpfs, and the disk leanprof's checkout is on): its objects are
    set aside in the project, which a rename cannot do (EXDEV). `leanprof run`
    copies them instead, and puts them back byte for byte. And when setting
    them aside fails partway (`cp` refuses the second object), what was set
    aside goes back and no normal object of any package is removed."""
    shm = "/dev/shm"
    if not os.path.isdir(shm):
        print(f"skip cross-filesystem checks: no {shm}")
        return
    disk = tempfile.mkdtemp(prefix="leanprof-xfs-", dir=os.path.join(ROOT, ".lake"))
    tmpfs = tempfile.mkdtemp(prefix="leanprof-xfs-", dir=shm)
    try:
        if os.stat(disk).st_dev == os.stat(tmpfs).st_dev:
            print(f"skip cross-filesystem checks: {shm} and {disk} are on the same filesystem")
            return
        dep = os.path.join(tmpfs, "dep")
        os.makedirs(dep)
        with open(os.path.join(dep, "lakefile.toml"), "w") as f:
            f.write('name = "dep"\n\n[[lean_lib]]\nname = "Dep"\n')
        with open(os.path.join(dep, "Dep.lean"), "w") as f:
            f.write(DEP)
        proj = os.path.join(disk, "proj")
        os.makedirs(proj)
        for d in (dep, proj):
            shutil.copy(os.path.join(ROOT, "Tests", "Smoke", "lean-toolchain"), d)
        with open(os.path.join(proj, "lakefile.toml"), "w") as f:
            f.write(f'name = "proj"\ndefaultTargets = ["proj"]\n\n[[require]]\nname = "dep"\npath = "{dep}"\n\n'
                    '[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
        with open(os.path.join(proj, "Main.lean"), "w") as f:
            f.write('import Dep\ndef main : IO Unit := IO.println s!"{(collect 100).size}"\n')
        env = dict(os.environ, LEANPROF_QUIET="1")
        subprocess.run(["lake", "build", "proj"], cwd=proj, check=True, stdout=subprocess.DEVNULL, env=env)

        builds = (os.path.join(proj, ".lake", "build"), os.path.join(dep, ".lake", "build"))
        before = [objects(b) for b in builds]
        records = os.path.join(proj, ".lake", "leanprof", "builds")
        check("another filesystem: the dependency's normal objects are there to begin with",
              any(k.endswith(".c.o.export") for k in before[1]), sorted(before[1]))

        def instrumented():
            return [k for b in builds for k, v in objects(b).items() if b"leanprof_" in v]

        p = subprocess.run([LP, "run", "proj"], cwd=proj, capture_output=True, text=True, env=env)
        check("another filesystem: run works", p.returncode == 0 and "101" in p.stdout, p.stderr[-800:])
        check("another filesystem: the dependency's normal objects are back, byte for byte",
              objects(builds[1]) == before[1], sorted(objects(builds[1])))
        check("another filesystem: no instrumented object is left, nothing left set aside",
              not instrumented() and not os.path.exists(records), instrumented())

        # `cp` refuses the second object of the dependency it is asked to copy
        fake = os.path.join(disk, "fake-cp")
        os.makedirs(fake)
        real = shutil.which("cp")
        with open(os.path.join(fake, "cp"), "w") as f:
            f.write(f'''#!/bin/sh
src=""; prev=""
for a in "$@"; do src="$prev"; prev="$a"; done
case "$src" in
  {tmpfs}/*)
    n=$(cat {fake}/count 2>/dev/null || echo 0); n=$((n + 1)); echo $n > {fake}/count
    if [ $n -ge 2 ]; then echo "cp: refusing $src" >&2; exit 1; fi;;
esac
exec {real} "$@"
''')
        os.chmod(os.path.join(fake, "cp"), 0o755)
        before = [objects(b) for b in builds]
        p = subprocess.run([LP, "run", "proj"], cwd=proj, capture_output=True, text=True,
                           env=dict(env, PATH=fake + os.pathsep + os.environ["PATH"]))
        copies = int(open(os.path.join(fake, "count")).read()) if os.path.exists(os.path.join(fake, "count")) else 0
        check("another filesystem, setting aside fails partway: run fails, after one object was set aside",
              p.returncode != 0 and copies == 2, f"rc={p.returncode} copies={copies} {p.stderr[-800:]}")
        check("another filesystem, setting aside fails partway: every normal object of the dependency is there",
              objects(builds[1]) == before[1], sorted(objects(builds[1])))
        check("another filesystem, setting aside fails partway: every normal object of the project is there",
              objects(builds[0]) == before[0], sorted(objects(builds[0])))
        check("another filesystem, setting aside fails partway: nothing left set aside", not os.path.exists(records))
    finally:
        shutil.rmtree(disk, ignore_errors=True)
        shutil.rmtree(tmpfs, ignore_errors=True)


nested_dep_checks()
cross_filesystem_checks()
print("all interrupt checks passed" if failures == 0 else f"{failures} failed")
sys.exit(1 if failures else 0)
