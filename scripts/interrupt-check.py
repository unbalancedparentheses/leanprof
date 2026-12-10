#!/usr/bin/env python3
"""leanprof never moves, deletes or writes anything in a project's build
directories, the dependencies' included: an instrumented build happens in
leanprof's own tree (.lake/leanprof/build), so a run that works, fails, is
interrupted or killed leaves every file of those builds byte for byte (by
hash) and adds none. And `leanprof doctor` puts back what older versions of
leanprof, which built in the project's directories, left aside, only into
empty places: it never replaces or deletes a build's file.

    python3 scripts/interrupt-check.py [LEANPROF]

Every case that the earlier design (setting the project's objects aside and
putting them back) got wrong is here, run against this one:

- a project that does not depend on leanprof (Tests/Smoke's setup, a program
  that waits), `run`, `measure` and `measure-pair` stopped by SIGTERM, SIGHUP
  and SIGINT while the program runs (exit 128 + the signal, the program does
  not outlive it), by SIGKILL, and by a failure while preparing the build
  (compiling leanprof's runtime); a program that fails; and every build
  directory read-only (an error after the build, with nothing to roll back);
- a project with a git dependency: a fresh clone (no manifest; Lake downloads
  the dependency during the run) with and without `--no-deps`, also when the
  link fails; `--no-deps` with a dependency never built; Lake's artifact
  cache, written first by the instrumented build or by a normal one; and
  `doctor` leaving instrumented objects that no record names in every
  package's build (a build with LEAN_CC set by hand). Once
  with Lake's default build directories, once with each package's `buildDir`
  configured, and once with the root's `leanLibDir` and `binDir` deeper than
  its `buildDir` (only Lake knows where the `buildDir` is);
- a path dependency whose build directory is inside the root's (`bld/dep` in
  `buildDir = "bld"`), with `--no-deps`, a failing link, and every package;
- a path dependency sharing the root's build directory (`buildDir = ".."` at
  `bld/dep`);
- a path dependency on another filesystem (/dev/shm), also when copying it
  into leanprof's tree fails partway;
- what older versions left, put back by `doctor` where that replaces and
  deletes nothing in a build: leanprof 0.1.0's stash and kept executable,
  their places empty; the same with their places filled by its build (left
  as they are, reported, the copies kept), then after `lake clean` and a
  plain build (the copies that are the same dropped); two records of one
  shared build directory, one of them empty; and putting back interrupted
  by an error after one package and retried;
- leanprof's own builds after a plain `lake build`: leanprof as a path
  dependency (`../lp2`), the leanprof repository itself, and leanprof as a
  git dependency, where `doctor` changes no file of any build.

"Normal" is checked by running the program with LEANPROF_JSON set: an
instrumented build writes a report, a normal one does not.
"""
import atexit, hashlib, json, os, shutil, signal, stat, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, ".lake", "build", "bin", "leanprof")
TOOLCHAIN = os.path.join(ROOT, "Tests", "Smoke", "lean-toolchain")
MAIN = '''def main (args : List String) : IO Unit := do
  let mut xs : Array Nat := #[]
  for i in [0:100] do xs := xs.push i
  IO.println s!"{xs.size}"
  if let some f := args.head? then
    if f == "fail" then throw <| IO.userError "failing on purpose"
    IO.FS.writeFile f "started"
    IO.sleep 60000
'''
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
USES_DEP = 'import Dep\ndef main : IO Unit := IO.println s!"{(collect 100).size}"\n'
# a Lake cache of the checks' own: what the user's (~/.cache/lake) holds for packages
# named like the fixtures would otherwise come back into their builds, read-only
LAKE_CACHE = tempfile.mkdtemp(prefix="leanprof-lake-cache-")
atexit.register(shutil.rmtree, LAKE_CACHE, ignore_errors=True)
ENV = dict(os.environ, LEANPROF_QUIET="1", LAKE_CACHE_DIR=LAKE_CACHE)
failures = 0


def check(name, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))
    failures += 0 if ok else 1


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def lake_build(proj, target="proj", env=ENV):
    subprocess.run(["lake", "build", target], cwd=proj, check=True, stdout=subprocess.DEVNULL, env=env)


def snapshot(dirs, skip=()):
    """Every file under each of `dirs` (a directory that does not exist has
    none), by path, with the hash of its bytes; leanprof's own files (`skip`)
    left out."""
    out = {}
    for top in dirs:
        for d, sub, fs in os.walk(top):
            sub[:] = [s for s in sub if os.path.join(d, s) not in skip]
            for f in fs:
                p = os.path.join(d, f)
                if os.path.islink(p):
                    out[p] = "link:" + os.readlink(p)
                else:
                    out[p] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


def same_files(before, after):
    """`after` holds every file of `before`, byte for byte, and no other: (ok, what differs)."""
    missing = sorted(set(before) - set(after))
    added = sorted(set(after) - set(before))
    changed = sorted(p for p in before if p in after and before[p] != after[p])
    return not (missing or added or changed), f"missing {missing[:5]}, added {added[:5]}, changed {changed[:5]}"


class ReadOnly:
    """Every directory and file under `dirs` read-only meanwhile: leanprof can
    write nothing there (it fails if it tries)."""

    def __init__(self, dirs):
        self.dirs = [d for d in dirs if os.path.isdir(d)]
        self.modes = {}

    def __enter__(self):
        for top in self.dirs:
            for d, sub, fs in os.walk(top, topdown=False):
                for p in [os.path.join(d, f) for f in fs] + [d]:
                    if not os.path.islink(p):
                        m = os.stat(p).st_mode
                        self.modes[p] = m
                        os.chmod(p, m & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        return self

    def __exit__(self, *_):
        for p, m in sorted(self.modes.items(), key=lambda pm: len(pm[0])):
            os.chmod(p, m)


def left_aside(proj):
    """What the earlier design left in the project to put back: none of it is made now."""
    return [p for p in (os.path.join(proj, ".lake", "leanprof", n) for n in ("builds", "saved", "normal-objects"))
            if os.path.exists(p)]


def leanprof_objects(proj):
    """The objects leanprof's build tree holds, by path relative to their build directory there."""
    tree = os.path.join(proj, ".lake", "leanprof", "build")
    out = {}
    for n in os.listdir(tree) if os.path.isdir(tree) else []:
        for d, _, fs in os.walk(os.path.join(tree, n)):
            for f in fs:
                if f.endswith((".c.o", ".c.o.export", ".c.o.noexport")):
                    out.setdefault(os.path.relpath(os.path.join(d, f), os.path.join(tree, n)), os.path.join(d, f))
    return out


def instrumented(dirs):
    """Objects under `dirs` that reference leanprof's runtime."""
    out = []
    for top in dirs:
        for d, _, fs in os.walk(top):
            for f in fs:
                if f.endswith((".c.o", ".c.o.export", ".c.o.noexport")):
                    if b"leanprof_" in open(os.path.join(d, f), "rb").read():
                        out.append(os.path.join(d, f))
    return out


def dep_copies(report):
    """Copies the run counted in the dependency's `collect`."""
    if not os.path.exists(report):
        return 0
    rows = json.load(open(report)).get("copies", [])
    return sum(r.get("shared", 0) for r in rows if "collect" in r.get("function", ""))


# --- a project that does not depend on leanprof ---------------------------------

def smoke_normal(work):
    """The project's own program writes no report: it is not instrumented."""
    report = os.path.join(work, "plain.json")
    if os.path.exists(report):
        os.remove(report)
    subprocess.run([os.path.join(work, ".lake", "build", "bin", "smoke")], cwd=work, check=True,
                   env=dict(ENV, LEANPROF_JSON=report), stdout=subprocess.DEVNULL)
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
    p = subprocess.Popen(args, cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=ENV)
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
    # with SIGKILL the program outlives leanprof: only this test's program, by its unique argument
    subprocess.run(["pkill", "-KILL", "-f", started])
    return p.returncode, err, left


def smoke_checks():
    work = tempfile.mkdtemp(prefix="leanprof-interrupt-")
    try:
        for f in ("lakefile.toml", "lake-manifest.json", "lean-toolchain"):
            shutil.copy(os.path.join(ROOT, "Tests", "Smoke", f), work)
        write(os.path.join(work, "Main.lean"), MAIN)
        lake_build(work, "smoke")
        check("the plain build is normal", smoke_normal(work))
        build = os.path.join(work, ".lake", "build")
        before = snapshot([build])

        def untouched(what, detail=""):
            ok, diff = same_files(before, snapshot([build]))
            check(f"{what}: every file of the project's build is as it was, and none is added",
                  ok and not left_aside(work), f"{diff} {left_aside(work)} {detail}")

        p = subprocess.run([LP, "run", "--json", os.path.join(work, "r.json"), "smoke"], cwd=work,
                           capture_output=True, text=True, env=ENV)
        check("run works, the program instrumented", p.returncode == 0 and os.path.exists(os.path.join(work, "r.json")),
              p.stderr[-800:])
        untouched("run")
        # every build directory read-only: nothing to undo after any step, the
        # one after the build included (an error there once skipped the rollback)
        with ReadOnly([build]):
            p = subprocess.run([LP, "run", "--keep", "smoke"], cwd=work, capture_output=True, text=True, env=ENV)
        check("the project's build read-only: run works", p.returncode == 0, p.stderr[-800:])
        untouched("the project's build read-only")
        p = subprocess.run([LP, "run", "smoke", "--", "fail"], cwd=work, capture_output=True, text=True, env=ENV)
        check("a program that fails: run fails", p.returncode != 0, p.stderr[-500:])
        untouched("a program that fails")

        for cmd in (("run",), ("measure", "--runs", "1", "--warmup", "0"), ("measure-pair",)):
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                what = f"{cmd[0]}, {sig.name}"
                rc, err, left = interrupted_run(work, sig, cmd)
                check(f"{what}: leanprof exits with 128 + {int(sig)}", rc == 128 + int(sig), f"rc={rc} {err[-500:]}")
                check(f"{what}: the program is not left running", not left)
                untouched(what, err[-300:])
                check(f"{what}: the project's program is normal", smoke_normal(work))
        rc, err, _ = interrupted_run(work, signal.SIGKILL)
        untouched("SIGKILL", f"rc={rc}")
        check("SIGKILL: the project's program is normal", smoke_normal(work))
        lake_build(work, "smoke")
        check("SIGKILL: a plain lake build afterwards is normal", smoke_normal(work))
        d = subprocess.run([LP, "doctor"], cwd=work, capture_output=True, text=True)
        check("SIGKILL: doctor finds nothing to put back", "nothing set aside by an older leanprof" in d.stdout,
              d.stdout[-1500:])

        # a failure while preparing the instrumented build (compiling leanprof's runtime,
        # with a `cc` that fails)
        fake = os.path.join(work, "fake-cc")
        write(os.path.join(fake, "cc"), "#!/bin/sh\necho 'cc: refusing' >&2\nexit 1\n")
        os.chmod(os.path.join(fake, "cc"), 0o755)
        p = subprocess.run([LP, "run", "smoke"], cwd=work, capture_output=True, text=True,
                           env=dict(ENV, PATH=fake + os.pathsep + os.environ["PATH"]))
        check("a failed runtime compile is reported", p.returncode != 0 and "runtime" in p.stderr, p.stderr[-500:])
        untouched("a failed runtime compile")
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --- a git dependency ----------------------------------------------------------

def dep_checks(base, root_build, dep_build, root_bin="bin", root_lib=None):
    """A project `proj` with a git dependency `dep`, whose packages build in
    `root_build` and `dep_build` (their `buildDir`); the root's executables in
    `root_bin` under its build, its Lean libraries in `root_lib` (Lake's
    default when None)."""
    label = "" if (root_build, dep_build, root_bin, root_lib) == (".lake/build", ".lake/build", "bin", None) else \
        f"buildDir {root_build} and {dep_build}" + (f", binDir {root_bin}" if root_bin != "bin" else "") + \
        (f", leanLibDir {root_lib}" if root_lib else "") + ": "
    dep = os.path.join(base, "dep")
    write(os.path.join(dep, "lakefile.toml"), f'name = "dep"\nbuildDir = "{dep_build}"\n\n[[lean_lib]]\nname = "Dep"\n')
    write(os.path.join(dep, "Dep.lean"), DEP)
    shutil.copy(TOOLCHAIN, dep)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
    subprocess.run(git + ["init", "-q"], cwd=dep, check=True)
    subprocess.run(git + ["add", "."], cwd=dep, check=True)
    subprocess.run(git + ["commit", "-qm", "dep"], cwd=dep, check=True)
    proj = os.path.join(base, "proj")
    os.makedirs(proj)
    shutil.copy(TOOLCHAIN, proj)
    lakefile = os.path.join(proj, "lakefile.toml")
    config = (f'name = "proj"\nbuildDir = "{root_build}"\nbinDir = "{root_bin}"\n'
              + (f'leanLibDir = "{root_lib}"\n' if root_lib else "") + 'defaultTargets = ["proj"]\n\n'
              f'[[require]]\nname = "dep"\ngit = "{dep}"\nrev = "main"\n\n'
              '[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
    write(lakefile, config)
    write(os.path.join(proj, "Main.lean"), USES_DEP)
    builds = (os.path.join(proj, root_build), os.path.join(proj, ".lake", "packages", "dep", dep_build))
    state = os.path.join(proj, ".lake", "leanprof")
    dep_dir = os.path.join(".lake", "packages", "dep")

    def plain_build_normal(env=ENV):
        """A plain `lake build` afterwards succeeds (instrumented objects in the build fail to
        link without leanprof's runtime) and gives a program that writes no report."""
        if subprocess.run(["lake", "build", "proj"], cwd=proj, stdout=subprocess.DEVNULL, env=env).returncode != 0:
            return False
        report = os.path.join(proj, "plain.json")
        if os.path.exists(report):
            os.remove(report)
        subprocess.run([os.path.join(builds[0], root_bin, "proj")], cwd=proj, check=True,
                       env=dict(env, LEANPROF_JSON=report), stdout=subprocess.DEVNULL)
        return not os.path.exists(report)

    def fresh():
        """As a fresh clone: no manifest, no dependency downloaded, nothing built."""
        for d in (os.path.join(proj, ".lake"), builds[0]):
            shutil.rmtree(d, ignore_errors=True)
        if os.path.exists(os.path.join(proj, "lake-manifest.json")):
            os.remove(os.path.join(proj, "lake-manifest.json"))

    def unbuilt():
        for d in (builds[0], os.path.join(proj, dep_dir, ".lake"), builds[1], state):
            shutil.rmtree(d, ignore_errors=True)

    def run(flags, env=ENV, report=None):
        return subprocess.run([LP, "run", *(["--json", report] if report else []), *flags, "proj"], cwd=proj,
                              capture_output=True, text=True, env=env)

    def nothing_added(what):
        made = snapshot(builds, skip=[state])
        check(f"{what}: no file is added to the project's builds", not made and not left_aside(proj),
              f"{sorted(made)[:5]} {left_aside(proj)}")

    # a fresh clone (no manifest), with and without --no-deps: Lake first downloads the
    # dependency during the run; with --no-deps, it is compiled as Lake would
    for flags in ([], ["--no-deps"]):
        what = label + "a fresh clone (no manifest)" + (", --no-deps" if flags else "")
        fresh()
        report = os.path.join(base, "fresh.json")
        p = run(flags, report=report)
        check(f"{what}: run works", p.returncode == 0 and "101" in p.stdout, p.stderr[-800:])
        copies = dep_copies(report)
        check(f"{what}: the dependency " + ("is not instrumented" if flags else "is instrumented (its copies are counted)"),
              copies == 0 if flags else copies >= 99, f"{copies} copies counted in it")
        if not flags:
            # positions come from the `.ilean` files of leanprof's build: the
            # project's builds have none
            where = sorted({r.get("where", "") for r in json.load(open(report)).get("copies", [])
                            if "collect" in r.get("function", "")}) if os.path.exists(report) else []
            check(f"{what}: the dependency's copy sites have its source positions",
                  where == [".lake/packages/dep/Dep.lean:1"], where)
        nothing_added(what)
        check(f"{what}: a plain lake build afterwards is normal", plain_build_normal())

    # a fresh clone with --no-deps whose link fails
    write(lakefile, config + 'moreLinkArgs = ["-lleanprof_no_such_library"]\n')
    fresh()
    p = run(["--no-deps"])
    write(lakefile, config)
    what = label + "a fresh clone (no manifest), --no-deps, the link fails"
    check(f"{what}: run fails", p.returncode != 0, p.stderr[-800:])
    nothing_added(what)
    check(f"{what}: a plain lake build afterwards is normal", plain_build_normal())

    # --no-deps, with a dependency never built
    unbuilt()
    report = os.path.join(base, "unbuilt.json")
    p = run(["--no-deps"], report=report)
    what = f"{label}--no-deps, a dependency never built"
    check(f"{what}: run works, the dependency not instrumented", p.returncode == 0 and "101" in p.stdout
          and dep_copies(report) == 0, p.stderr[-800:])
    nothing_added(what)
    check(f"{what}: a plain lake build afterwards is normal", plain_build_normal())

    # prebuilt, every build directory read-only during the runs: byte for byte, and
    # dependencies instrumented or not as asked; again with nothing changed (nothing to
    # compile again), and after the dependency changed (copied again, compiled again)
    before = snapshot(builds, skip=[state])
    for flags in ([], ["--no-deps"], []):
        what = f"{label}prebuilt, read-only" + (", --no-deps" if flags else "")
        report = os.path.join(base, "prebuilt.json")
        with ReadOnly(builds):
            p = run(flags, report=report)
        copies = dep_copies(report)
        check(f"{what}: run works, the dependency " + ("not instrumented" if flags else "instrumented"),
              p.returncode == 0 and (copies == 0 if flags else copies >= 99), f"{copies} {p.stderr[-800:]}")
        ok, diff = same_files(before, snapshot(builds, skip=[state]))
        check(f"{what}: every file of the builds is as it was, and none is added", ok and not left_aside(proj), diff)

    # Lake's artifact cache, written by every build: the instrumented build must neither take
    # normal objects from it nor leave instrumented ones in it
    cache = os.path.join(base, "lake-cache")
    cenv = dict(ENV, LAKE_ARTIFACT_CACHE="true", LAKE_CACHE_DIR=cache)
    for first in (True, False):
        what = label + "artifact cache, " + ("first build instrumented" if first else "normal build cached first")
        unbuilt()
        shutil.rmtree(cache, ignore_errors=True)
        if not first:
            lake_build(proj, env=cenv)
        before = snapshot(builds + (cache,), skip=[state])
        report = os.path.join(base, "cache-run.json")
        p = run([], env=cenv, report=report)
        check(f"{what}: the dependency was compiled with the probes (its copies are counted)",
              p.returncode == 0 and dep_copies(report) >= 99, p.stderr[-800:])
        ok, diff = same_files(before, snapshot(builds + (cache,), skip=[state]))
        check(f"{what}: the project's builds and Lake's cache are as they were, nothing added", ok, diff)
        check(f"{what}: a plain lake build afterwards is normal", plain_build_normal(cenv))

    # instrumented objects in the project's builds, as a build with LEAN_CC set to the
    # wrapper by hand leaves them: no record says what they are, so doctor leaves them (it
    # never judges a build's file by its name or its contents)
    unbuilt()
    lake_build(proj)
    p = run([])
    ours = leanprof_objects(proj)
    for b in builds:
        for d, _, fs in os.walk(b):
            for f in fs:
                rel = os.path.relpath(os.path.join(d, f), b)
                if rel in ours and b"leanprof_" in open(ours[rel], "rb").read():
                    # replaced, not written through: the file may be read-only, or a link
                    # to an entry of Lake's cache
                    dst = os.path.join(d, f)
                    shutil.copyfile(ours[rel], dst + ".planted")
                    os.replace(dst + ".planted", dst)
    check(f"{label}doctor: the test starts with instrumented objects in both packages",
          any(".lake/packages" in o for o in instrumented(builds)) and
          any(".lake/packages" not in o for o in instrumented(builds)), str(instrumented(builds)))
    before = snapshot(builds, skip=[state])
    d = subprocess.run([LP, "doctor", "--json"], cwd=proj, capture_output=True, text=True)
    ok, diff = same_files(before, snapshot(builds, skip=[state]))
    check(f"{label}doctor: objects no record names are left as they are, in every package", ok, diff)
    check(f"{label}doctor: nothing set aside to report",
          d.stdout.strip() and json.loads(d.stdout)["project"].get("legacy_set_aside", 0) is None, d.stdout[-1500:])
    unbuilt()


# --- path dependencies with their build inside, or the same as, the root's -----

def path_dep_project(base, dep_rel, dep_build=None):
    """A project building in `bld` with a prebuilt path dependency at `dep_rel`
    (its `buildDir`: `dep_build`, Lake's default when None)."""
    proj = os.path.join(base, "proj")
    dep = os.path.join(proj, dep_rel)
    write(os.path.join(dep, "lakefile.toml"), 'name = "dep"\n' + (f'buildDir = "{dep_build}"\n' if dep_build else "")
          + '\n[[lean_lib]]\nname = "Dep"\n')
    write(os.path.join(dep, "Dep.lean"), DEP)
    for d in (dep, proj):
        shutil.copy(TOOLCHAIN, d)
    config = ('name = "proj"\nbuildDir = "bld"\ndefaultTargets = ["proj"]\n\n'
              f'[[require]]\nname = "dep"\npath = "{dep_rel}"\n\n[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
    write(os.path.join(proj, "lakefile.toml"), config)
    write(os.path.join(proj, "Main.lean"), USES_DEP)
    lake_build(proj)
    return proj, dep, config


def runs_leave_builds(what, proj, builds, config, cases, shared=False):
    """Each of `cases` (label, flags, extra lakefile text) run with every build
    read-only: every file of `builds` stays byte for byte, none is added. With
    `--no-deps` the dependency is not instrumented, unless it builds in the
    root's own build directory (`shared`): there it is the root's."""
    lakefile = os.path.join(proj, "lakefile.toml")
    before = snapshot(builds, skip=[os.path.join(proj, ".lake", "leanprof")])
    check(f"{what}: the builds have objects to begin with",
          sum(".c.o" in p for p in before) >= 4, sorted(before)[:10])
    for label, flags, extra in cases:
        write(lakefile, config + extra)
        report = os.path.join(proj, "..", "r.json")
        with ReadOnly(builds):
            p = subprocess.run([LP, "run", "--json", report, *flags, "proj"], cwd=proj, capture_output=True,
                               text=True, env=ENV)
        write(lakefile, config)
        name = f"{what}, {label}"
        if extra:
            check(f"{name}: run fails", p.returncode != 0, p.stderr[-800:])
        else:
            copies = dep_copies(report)
            plain = flags and not shared
            check(f"{name}: run works, the dependency " + ("not instrumented" if plain else "instrumented"),
                  p.returncode == 0 and "101" in p.stdout and (copies == 0 if plain else copies >= 99),
                  f"rc={p.returncode} copies={copies} {p.stderr[-800:]}")
        ok, diff = same_files(before, snapshot(builds, skip=[os.path.join(proj, ".lake", "leanprof")]))
        check(f"{name}: every file of the builds is as it was, and none is added", ok and not left_aside(proj), diff)


CASES = (("--no-deps", ["--no-deps"], ""),
         ("--no-deps, the link fails", ["--no-deps"], 'moreLinkArgs = ["-lleanprof_no_such_library"]\n'),
         ("every package", [], ""),
         ("every package, the link fails", [], 'moreLinkArgs = ["-lleanprof_no_such_library"]\n'))


def nested_dep_checks():
    """The dependency at `bld/dep`, building in `bld/dep/.lake/build`, inside the root's `bld`."""
    base = tempfile.mkdtemp(prefix="leanprof-nested-")
    try:
        proj, dep, config = path_dep_project(base, "bld/dep")
        runs_leave_builds("nested build directory", proj, [os.path.join(proj, "bld")], config, CASES)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def shared_dep_checks():
    """The dependency at `bld/dep` building in `..`: the root's `bld` itself."""
    base = tempfile.mkdtemp(prefix="leanprof-shared-")
    try:
        proj, dep, config = path_dep_project(base, "bld/dep", "..")
        runs_leave_builds("shared build directory", proj, [os.path.join(proj, "bld")], config, CASES, shared=True)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def cross_filesystem_checks():
    """A prebuilt path dependency on another filesystem than the project (/dev/shm,
    a tmpfs): copied into leanprof's tree, it is left byte for byte; when copying
    fails partway (`cp` refuses the second file it is given from there), the run
    fails and the builds are as they were, and the next run works."""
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
        write(os.path.join(dep, "lakefile.toml"), 'name = "dep"\n\n[[lean_lib]]\nname = "Dep"\n')
        write(os.path.join(dep, "Dep.lean"), DEP)
        proj = os.path.join(disk, "proj")
        for d in (dep, proj):
            os.makedirs(d, exist_ok=True)
            shutil.copy(TOOLCHAIN, d)
        write(os.path.join(proj, "lakefile.toml"), f'name = "proj"\ndefaultTargets = ["proj"]\n\n[[require]]\n'
              f'name = "dep"\npath = "{dep}"\n\n[[lean_exe]]\nname = "proj"\nroot = "Main"\n')
        write(os.path.join(proj, "Main.lean"), USES_DEP)
        lake_build(proj)
        builds = [os.path.join(proj, ".lake", "build"), os.path.join(dep, ".lake", "build")]
        state = os.path.join(proj, ".lake", "leanprof")
        before = snapshot(builds, skip=[state])

        fake = os.path.join(disk, "fake-cp")
        real = shutil.which("cp")
        write(os.path.join(fake, "cp"), f'''#!/bin/sh
for a in "$@"; do
  case "$a" in
    {tmpfs}/*)
      n=$(cat {fake}/count 2>/dev/null || echo 0); n=$((n + 1)); echo $n > {fake}/count
      if [ $n -ge 2 ]; then echo "cp: refusing $a" >&2; exit 1; fi;;
  esac
done
exec {real} "$@"
''')
        os.chmod(os.path.join(fake, "cp"), 0o755)
        with ReadOnly(builds):
            p = subprocess.run([LP, "run", "proj"], cwd=proj, capture_output=True, text=True,
                               env=dict(ENV, PATH=fake + os.pathsep + os.environ["PATH"]))
        copies = int(open(os.path.join(fake, "count")).read()) if os.path.exists(os.path.join(fake, "count")) else 0
        check("another filesystem, copying fails partway: run fails", p.returncode != 0 and copies >= 2,
              f"rc={p.returncode} copies={copies} {p.stderr[-800:]}")
        ok, diff = same_files(before, snapshot(builds, skip=[state]))
        check("another filesystem, copying fails partway: every file of both builds is as it was", ok, diff)
        report = os.path.join(disk, "xfs.json")
        with ReadOnly(builds):
            p = subprocess.run([LP, "run", "--json", report, "proj"], cwd=proj, capture_output=True, text=True, env=ENV)
        check("another filesystem: the next run works, the dependency instrumented",
              p.returncode == 0 and "101" in p.stdout and dep_copies(report) >= 99, p.stderr[-800:])
        ok, diff = same_files(before, snapshot(builds, skip=[state]))
        check("another filesystem: every file of both builds is as it was, and none is added",
              ok and not left_aside(proj), diff)
    finally:
        shutil.rmtree(disk, ignore_errors=True)
        shutil.rmtree(tmpfs, ignore_errors=True)


# --- what older versions left: put back by doctor -------------------------------

def set_aside(build, stash, proj, skip=(), package_build=None, fill=True):
    """What an older leanprof did before building: move every object (and
    Lake's records of it) of `build`, except under `skip`, to the same place
    under `stash`; with `fill`, what its build did next: put the instrumented
    one leanprof's tree holds in its place (with no records). `build` is under
    the package's build directory `package_build` (itself when None). Returns
    how many places were filled."""
    ours = leanprof_objects(proj)
    n = 0
    for d, sub, fs in os.walk(build):
        sub[:] = [s for s in sub if os.path.join(d, s) not in skip]
        for f in fs:
            if ".c.o" in f:
                src = os.path.join(d, f)
                dst = os.path.join(stash, os.path.relpath(src, build))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(src, dst)
                rel = os.path.relpath(src, package_build or build)
                if fill and rel in ours:
                    shutil.copyfile(ours[rel], src)
                    n += 1
    return n


def legacy_record(proj, n, build):
    rec = os.path.join(proj, ".lake", "leanprof", "builds", str(n))
    os.makedirs(os.path.join(rec, "objects"), exist_ok=True)
    write(os.path.join(rec, "build-dir"), build)
    write(os.path.join(rec, "incomplete" if n % 2 else "cleared"), "")
    return os.path.join(rec, "objects")


def doctor_json(proj):
    d = subprocess.run([LP, "doctor", "--json"], cwd=proj, capture_output=True, text=True)
    try:
        return d, json.loads(d.stdout)["project"].get("legacy_set_aside")
    except (ValueError, KeyError):
        return d, None


def smoke_project(work):
    os.makedirs(work)
    for f in ("lakefile.toml", "lake-manifest.json", "lean-toolchain"):
        shutil.copy(os.path.join(ROOT, "Tests", "Smoke", f), work)
    write(os.path.join(work, "Main.lean"), MAIN)
    lake_build(work, "smoke")
    subprocess.run([LP, "run", "smoke"], cwd=work, capture_output=True, env=ENV)
    return os.path.join(work, ".lake", "build")


def legacy_checks():
    base = tempfile.mkdtemp(prefix="leanprof-legacy-")
    try:
        # leanprof 0.1.0 interrupted before its build wrote anything: the root's `.lake/build/ir`
        # objects in `normal-objects`, the executable in `saved`, their places empty
        work = os.path.join(base, "smoke-empty")
        build = smoke_project(work)
        before = snapshot([build])
        set_aside(os.path.join(build, "ir"), os.path.join(work, ".lake", "leanprof", "normal-objects"), work,
                  package_build=build, fill=False)
        saved = os.path.join(work, ".lake", "leanprof", "saved")
        os.makedirs(saved, exist_ok=True)
        for f in os.listdir(os.path.join(build, "bin")):
            shutil.move(os.path.join(build, "bin", f), saved)
        left = snapshot([build])
        p = subprocess.run([LP, "run", "smoke"], cwd=work, capture_output=True, text=True, env=ENV)
        ok, diff = same_files(left, snapshot([build]))
        check("leanprof 0.1.0's leftovers: run says so, and leaves them for doctor",
              p.returncode == 0 and "leanprof doctor" in p.stderr and ok, f"{diff} {p.stderr[-500:]}")
        d, legacy = doctor_json(work)
        ok, diff = same_files(before, snapshot([build]))
        check("leanprof 0.1.0's leftovers, their places empty: doctor puts every file back byte for byte",
              ok and not left_aside(work) and smoke_normal(work) and legacy is not None
              and legacy["put_back"] > 0 and not legacy["differ"], f"{diff} {d.stdout[-800:]}")

        # ... interrupted after its build: each place holds an instrumented object (and its
        # executable the instrumented one). No record says so: doctor changes no file of the
        # build, keeps what was set aside, and reports each place
        work = os.path.join(base, "smoke-filled")
        build = smoke_project(work)
        stash = os.path.join(work, ".lake", "leanprof", "normal-objects")
        filled = set_aside(os.path.join(build, "ir"), stash, work, package_build=build)
        saved = os.path.join(work, ".lake", "leanprof", "saved")
        os.makedirs(saved, exist_ok=True)
        for f in os.listdir(os.path.join(build, "bin")):
            shutil.copy2(os.path.join(build, "bin", f), saved)
        shutil.copyfile(os.path.join(work, ".lake", "leanprof", "build", "0", "bin", "smoke"),
                        os.path.join(build, "bin", "smoke"))
        check("leanprof 0.1.0's leftovers, places filled: the test starts with an instrumented build",
              filled > 0 and not smoke_normal(work) and instrumented([build]))
        left = snapshot([build])
        stashed = snapshot([stash, saved])
        d, legacy = doctor_json(work)
        after = snapshot([build])
        # what it may do: put a file set aside (Lake's records of an object) where nothing is
        back = {os.path.join(build, "ir", os.path.relpath(p, stash)) if p.startswith(stash + "/")
                else os.path.join(build, "bin", os.path.relpath(p, saved)): h for p, h in stashed.items()}
        changed = sorted(p for p in left if after.get(p) != left[p])
        added = sorted(p for p in after if p not in left and back.get(p) != after[p])
        check("leanprof 0.1.0's leftovers, places filled: doctor replaces and deletes no file of the build, "
              "and adds only files set aside, where nothing was", not changed and not added, f"{changed[:5]} {added[:5]}")
        kept = snapshot([stash, saved])
        differ = [os.path.join(work, x["path"]) for x in (legacy or {}).get("differ", [])]
        check("... keeps the copy set aside of every place it reports, and reports each filled one (a problem, "
              "with the fix)", legacy is not None and len(differ) == filled + 1
              and all(left[p] != stashed[os.path.join(work, x["set_aside"])] and
                      stashed[os.path.join(work, x["set_aside"])] == kept.get(os.path.join(work, x["set_aside"]))
                      for p, x in zip(differ, legacy["differ"]))
              and sorted(legacy["left"]) == sorted([".lake/leanprof/normal-objects", ".lake/leanprof/saved"])
              and json.loads(d.stdout)["problems"] >= 1, d.stdout[-1500:])
        # the fix it gives: a clean plain build, which compiles the same normal objects (doctor
        # then drops the copies set aside); what still differs (the executable's records) stays
        subprocess.run(["lake", "clean"], cwd=work, check=True, stdout=subprocess.DEVNULL)
        lake_build(work, "smoke")
        rebuilt = snapshot([build])
        d, legacy = doctor_json(work)
        ok, diff = same_files(rebuilt, snapshot([build]))
        check("after `lake clean` and a plain build: doctor changes no file of the build, and drops the copies "
              "that are the same", ok and smoke_normal(work) and legacy is not None and legacy["already_there"] > 0,
              f"{diff} {d.stdout[-1500:]}")

        # two records of one build directory (a dependency building in the root's), one of them
        # empty: the empty one removes nothing
        proj, dep, _ = path_dep_project(os.path.join(base, "shared"), "bld/dep", "..")
        bld = os.path.join(proj, "bld")
        subprocess.run([LP, "run", "proj"], cwd=proj, capture_output=True, env=ENV)
        before = snapshot([bld])
        set_aside(bld, legacy_record(proj, 0, bld), proj, fill=False)
        legacy_record(proj, 1, bld)
        d = subprocess.run([LP, "doctor"], cwd=proj, capture_output=True, text=True)
        ok, diff = same_files(before, snapshot([bld]))
        check("two records of one build directory: doctor puts every object back byte for byte",
              d.returncode == 0 and ok and not left_aside(proj), f"{diff} {d.stdout[-800:]}")

        # putting back fails after the dependency's (the root's directory refuses), then is
        # retried: the dependency's objects stay
        proj, dep, _ = path_dep_project(os.path.join(base, "nested"), "bld/dep")
        bld = os.path.join(proj, "bld")
        dep_build = os.path.join(dep, ".lake", "build")
        subprocess.run([LP, "run", "proj"], cwd=proj, capture_output=True, env=ENV)
        before = snapshot([bld])
        set_aside(dep_build, legacy_record(proj, 0, dep_build), proj, fill=False)
        set_aside(bld, legacy_record(proj, 1, bld), proj, skip=[dep], fill=False)
        ir = os.path.join(bld, "ir")
        with ReadOnly([ir]):
            d1 = subprocess.run([LP, "doctor"], cwd=proj, capture_output=True, text=True)
        check("putting back interrupted by an error: doctor fails", d1.returncode != 0 or "denied" in d1.stdout + d1.stderr,
              (d1.stdout + d1.stderr)[-800:])
        d2 = subprocess.run([LP, "doctor"], cwd=proj, capture_output=True, text=True)
        ok, diff = same_files(before, snapshot([bld]))
        check("putting back interrupted by an error, retried: every object of both packages is back byte for byte",
              ok and not left_aside(proj), f"{diff} {d2.stdout[-800:]}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


# --- leanprof's own builds: doctor deletes nothing a plain build made ---------------

def leanprof_dep_checks():
    """leanprof as a path dependency (`../lp2`), as the project itself after `lake build
    leanprof`, and as a git dependency: in each, `doctor` changes no file of any build
    (its objects carry leanprof's runtime and the text of its own code)."""
    base = tempfile.mkdtemp(prefix="leanprof-ownbuild-")
    try:
        # a copy of this checkout (its tracked files as they are now, and its build, so that
        # little is compiled again), committed: a git dependency clones it
        lp2 = os.path.join(base, "lp2")
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        for rel in filter(None, tracked.decode().split("\0")):
            src = os.path.join(ROOT, rel)
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(os.path.join(lp2, rel)), exist_ok=True)
                shutil.copy2(src, os.path.join(lp2, rel))
        own = os.path.join(ROOT, ".lake", "build")
        if os.path.isdir(own):
            shutil.copytree(own, os.path.join(lp2, ".lake", "build"), symlinks=True)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
        subprocess.run(git + ["init", "-q"], cwd=lp2, check=True)
        subprocess.run(git + ["add", "-A"], cwd=lp2, check=True)
        subprocess.run(git + ["commit", "-qm", "lp2"], cwd=lp2, check=True)

        def doctor_leaves(what, proj, builds, build=("leanprof",)):
            b = subprocess.run(["lake", "build", *build], cwd=proj, capture_output=True, text=True, env=ENV)
            check(f"{what}: a plain lake build", b.returncode == 0, (b.stdout + b.stderr)[-1500:])
            before = snapshot(builds)
            d = subprocess.run([LP, "doctor", "--json"], cwd=proj, capture_output=True, text=True)
            ok, diff = same_files(before, snapshot(builds))
            j = json.loads(d.stdout) if d.stdout.strip() else {}
            check(f"{what}: doctor changes no file of any build", ok and bool(before), diff)
            check(f"{what}: doctor sees that the project depends on leanprof",
                  j.get("project", {}).get("depends_on_leanprof") is True, d.stdout[-800:])

        # the leanprof repository itself
        doctor_leaves("leanprof itself", lp2, [os.path.join(lp2, ".lake", "build")])

        def project(name, require):
            proj = os.path.join(base, name)
            write(os.path.join(proj, "lakefile.toml"),
                  f'name = "{name}"\ndefaultTargets = ["{name}"]\n\n[[require]]\nname = "leanprof"\n{require}\n\n'
                  f'[[lean_exe]]\nname = "{name}"\nroot = "Main"\n')
            write(os.path.join(proj, "Main.lean"), MAIN)
            shutil.copy(os.path.join(ROOT, "lean-toolchain"), proj)
            return proj

        # leanprof as a path dependency: its build is lp2's own
        pd = project("pd", 'path = "../lp2"')
        doctor_leaves("leanprof as a path dependency", pd,
                      [os.path.join(pd, ".lake", "build"), os.path.join(lp2, ".lake", "build")],
                      ("pd", "leanprof/leanprof"))

        # leanprof as a git dependency: cloned under .lake/packages, its build there
        gd = project("gd", f'git = "{lp2}"\nrev = "main"')
        subprocess.run(["lake", "env", "true"], cwd=gd, capture_output=True, env=ENV)
        cloned = os.path.join(gd, ".lake", "packages", "leanprof")
        if os.path.isdir(cloned) and not os.path.isdir(os.path.join(cloned, ".lake", "build")):
            shutil.copytree(os.path.join(lp2, ".lake", "build"), os.path.join(cloned, ".lake", "build"), symlinks=True)
        doctor_leaves("leanprof as a git dependency", gd,
                      [os.path.join(gd, ".lake", "build"), os.path.join(cloned, ".lake", "build")],
                      ("gd", "leanprof/leanprof"))
    finally:
        shutil.rmtree(base, ignore_errors=True)


smoke_checks()
# Lake's default directories; each package's buildDir configured; and the root's
# Lean libraries and executables in directories of their own under its buildDir,
# deeper than it (`artifacts/lib`, `artifacts/bin`): only Lake knows the buildDir
for config in ((".lake/build", ".lake/build"), ("bld", "out"), ("bld", "out", "artifacts/bin", "artifacts/lib")):
    base = tempfile.mkdtemp(prefix="leanprof-freshdep-")
    try:
        dep_checks(base, *config)
    finally:
        shutil.rmtree(base, ignore_errors=True)
nested_dep_checks()
shared_dep_checks()
cross_filesystem_checks()
legacy_checks()
leanprof_dep_checks()
print("all interrupt checks passed" if failures == 0 else f"{failures} failed")
sys.exit(1 if failures else 0)
