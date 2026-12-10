# How it works, and limits

## Probes without changing Lean

Compiled Lean code is C that calls the runtime through `lean.h`. Copies of
non-exclusive values, `Array.push`, task spawns, blocking waits and
allocations all reach out-of-line runtime functions from that C. Compiling it
with `-Dlean_array_push=leanprof_array_push` (and similar) sends those calls
to leanprof's shims in [`c/leanprof.c`](../../c/leanprof.c), which record what
happened and forward to the real function. The rest of the runtime is
untouched. The compiler wrapper `scripts/leanprof-cc` adds the flags to every
package when set as `LEAN_CC`, and `leanprof run` compiles the shims against
the project's own `lean.h`, so the project needs no dependency. On Linux the
wrapper hands the compile and the link to Lean's own `leanc` (its bundled
clang, sysroot and linker), so the profiled program is built like the one
Lake builds: built by the system's clang and linker instead, the copy
benchmark ran 18% faster without any probes, and that difference showed up
in the report as if leanprof had subtracted too much. (A probe still moves
code: Lean's precompiled runtime lands at other addresses, and on a Ryzen
7950X3D the alignment of its copy and free loops alone changes that
benchmark by up to 18%. No build setting removes that.)

## The clock

Each scope reads the clock twice. On Apple Silicon leanprof reads the
counter `CNTVCT_EL0` directly (not `mach_absolute_time`, which waits for
every earlier instruction). On Linux it reads the TSC on x86-64 and
`CNTVCT_EL0` on arm64, but only when the kernel keeps time with the same
counter (clocksource `tsc` or `arch_sys_counter`: the kernel checks that
the TSC is invariant and in step across cores) and, on x86-64, the CPU
reports an invariant TSC. The TSC's rate is measured against
`CLOCK_MONOTONIC`: over 50 µs at startup for intervals and thresholds, and
over at least 5 ms from startup for every reported time. Otherwise, or with
`LEANPROF_CLOCK=monotonic`, it calls `clock_gettime(CLOCK_MONOTONIC)`, about
18 ns a read through the vDSO on a 7950X3D against 4.5 ns for `RDTSC`.
None of these reads wait for earlier instructions; both ends of a scope
read the same way, and calibration measures the probes with the same
reads.

## Dependencies are rebuilt, in leanprof's own build tree

Lake does not notice a new `LEAN_CC`: objects compiled without it are up to
date as far as Lake knows. So `run`, `stat`, `measure` and `top` build in a
tree of leanprof's own, `.lake/leanprof/build`, and leave the project's
build directories, the dependencies' included, as they are: leanprof never
moves, deletes or writes anything in them. `leanprof-lake-builds`, built
with the project's Lean the first time it is needed (about a second; kept in
`~/.cache/leanprof/lake-builds`), loads the workspace with that Lean's Lake,
replaces each package's `buildDir` with a directory of that tree, checks
that every directory Lake would write to (`buildDir`, `irDir`, `binDir`, the
library directories) is in it, and builds the executable as `lake exe`
would. `lake env` runs first, so dependencies a fresh clone has not
downloaded yet are downloaded before anything is built.

Each of leanprof's build directories starts as a copy of the package's own
build: its `.olean`, `.ilean`, `.c` and Lake's records, so nothing Lake has
elaborated is elaborated again, but not its C objects, libraries and
executables, which Lake then compiles through the wrapper. The copies keep
their times and are clones where the filesystem makes them (copy-on-write,
`cp --reflink=auto`, `cp -c` on macOS: no space taken until one of them
changes); elsewhere they take the space of the build they copy. The tree
stays between runs: the next run copies only the files that changed, and
recompiles only the objects whose code changed, unless the flags did
(`--auto`, `--allocs`, `--no-deps`...) or leanprof's wrapper and headers,
which remove every object built with the earlier ones. The executable is
linked again each time. `leanprof doctor` says how large the tree is;
deleting it is always safe.

With `--no-deps`, a dependency's normal objects are copied too, and Lake
compiles only those it never built, or that are out of date, through the
wrapper, which compiles them as Lake would (no probes): only the root
package is instrumented. A dependency that builds in the root's own build
directory (`buildDir = ".."` at `bld/dep` of a root building in `bld`)
shares it in leanprof's tree too, and is instrumented with the root.

Interrupting a run needs nothing undone. While a program or build runs,
`leanprof` catches SIGINT, SIGTERM and SIGHUP, passes TERM and HUP (and an
INT another process sent; a terminal's Ctrl-C reaches the program already)
on to it, and exits with 128 + the signal. After SIGKILL, or a failure at
any step, the project's build is as it was; leanprof's tree is completed by
the next run (a file copied partway has another time than the original, and
is copied again). `scripts/interrupt-check.py` (CI) checks every file of
the project's builds by hash, and runs with them read-only, after a run
that works, one whose program or link fails, each signal and SIGKILL, a
fresh clone, a dependency never built, build directories nested in or
shared with the root's, a dependency on another filesystem (also when
copying it fails), and Lake's artifact cache.

Lake's artifact cache (Lean 4.2x and later; read by default, written when
`LAKE_ARTIFACT_CACHE` or `enableArtifactCache` is on) keys a C object by
inputs that do not include `LEAN_CC`. With the user's cache, an instrumented
build would take the normal objects from it (and count nothing), and the
instrumented ones it wrote would come back in a later plain build, in this
project or any other copy of it. So the instrumented build gets a cache of
its own, `.lake/leanprof/build/lake-cache`, emptied with the objects when the
flags change.

Versions of leanprof before 0.2.0 built in the project's own build
directories, setting each package's normal objects aside and putting them
back afterwards; an interrupted run could leave them aside (in
`.lake/leanprof/normal-objects`, `.lake/leanprof/builds/` and
`.lake/leanprof/saved`). `leanprof run` says so and leaves them;
`leanprof doctor` moves each object set aside back to its place, replacing
the instrumented one there, and removes nothing else from a build but
instrumented objects, found by their marker: putting back again after an
interruption, or two records of one shared build directory, lose nothing.

Every object the wrapper compiles carries the text `leanprof: instrumented
object` ([`c/instrumented.h`](../../c/instrumented.h)). `leanprof doctor`
looks for it in the build of every package, dependencies included (in a
project that does not depend on leanprof, also for any reference to
leanprof's runtime, which objects of older versions have), and removes what
it finds with Lake's records, so the next `lake build` compiles normal
objects: the state an older leanprof could leave, or a build with
`LEAN_CC` set to the wrapper by hand.

## Self-check: is copy detection working?

A Lean release can move a copy out of reach of the `-D` flags: Lean 4.36
made `lean_string_push` a `static inline` function in `lean.h` whose slow
path calls `lean_string_push_cold`, and String copies went silently
uncounted until the wrapper also renamed `lean_string_push_cold`. So every
profiled run checks itself. [`c/selfcheck.c`](../../c/selfcheck.c) is
compiled with the copy flags exactly as the program's C is (`leanc` with
`LEAN_CC` set to the wrapper for `leanprof run`, `copyFlags` in projects that
depend on leanprof), and calls `lean_array_push`, `lean_array_set`,
`lean_string_push`, `lean_string_append`, `lean_byte_array_push` and (4.35
and later) `lean_byte_array_set` the way generated code does. At exit, the
runtime runs each once on a shared one-element value: each must reach a shim
as one copy. While it runs, the thread's copies go to separate counters, so
the check adds no rows and changes no counts. It costs six copies of
one-element values and a few allocations, about 20 µs once, after the wall
time is taken.

If a copy is not seen, the report ends with, and the JSON's `self_check`
object carries, a warning such as

```
leanprof: warning: copies of String may be undercounted with Lean 4.36.0: a known copy through String.push (lean_string_push_cold) was not counted (...)
```

`stat` and `measure` print it too, and `leanprof doctor` builds and runs the
same check (`copy detection works with Lean 4.35.0 (Array.push, ...)`). The
check covers `lean.h` and the wrapper's flags for the installed Lean; it
does not cover a Lean version whose compiler emits calls to different
runtime functions, which the test suite and the Lean version matrix in CI
catch instead.

## Lean's own libraries (`--core`)

Lean's precompiled libraries (`libInit.a`, `libStd.a`, `libLean.a`, ...)
call the same runtime functions directly, and the `-D` flags never reach
them. `leanprof run --core` makes copies of these archives with
`llvm-objcopy --redefine-sym lean_array_push=leanprof_array_push` (and so on
for every redirected function, read from the wrapper's `-D` list), caches
them in `.lake/leanprof/core/<toolchain>-<hash>/`, and passes that directory
to the wrapper as `LEANPROF_CORE_LIB`. The wrapper puts it first among the
link's `-L` directories, so leanc's `-lInit -lStd -lLean` find the copies.
This is the static-archive version of GNU ld's `--wrap`.

`--redefine-sym` renames a symbol in every object of the archive, whether
it is referenced or defined there. That is safe here because none of the
rewritten archives defines a redirected function (checked with `nm` on
4.34.1 and 4.35.0: all are defined in `libleanrt.a`, which is never
rewritten). leanprof's own runtime object is not rewritten either, so a
shim's call to `lean_array_push` still links to the real function. Had a
rewritten archive defined one, the link would fail with a duplicate
`leanprof_*` symbol rather than miscall. CI checks that the copies have no
reference left to the old names and define no `leanprof_*` symbol.

## Scopes

Each thread keeps its own tables (no locks on the hot path), a stack of open
scopes, and log-scale histograms. leanprof measures what one enter/exit pair
costs (after a warm-up, fastest of many batches, the first time something is
profiled and again at exit) and subtracts it from every enclosing scope.
Automatic mode uses clang's `-finstrument-functions-after-inlining` hooks.
A function of a nanosecond or two costs several times its work in
probes, so before compiling, the wrapper marks such functions in the C that
Lean emits `no_instrument_function` (`scripts/leanprof-tiny.awk`:
straight-line code that calls only O(1) `lean.h` operations and other such
functions, and frees nothing but boxed scalars; `lean_ctor_release`, which
can free a whole structure, and `Nat` arithmetic, which falls back to
big-number code, do not count, and a `Nat` comparison counts only against
a constant small number) and lists their addresses
in a section the report reads (`--time-tiny` turns this off). A scope that
turns out to cost about as much as its probes (checked every 1,024
outermost calls; not recursive ones) goes light: about one call in 64 is
timed, the rest only counted, without reading the clock. Its time is that of
the calls timed before it went light, which were all timed, plus the
sample's scaled up to the calls it was drawn from (scaling every timed call
alike weighed a cheap first phase like the sample of a costlier later one).
Each light call adds the sample's mean, kept in 1/1024 ticks, to its
caller's children, so the caller's self time leaves it out; that self time
is a signed sum, since a light call can take less than the mean. These
times are estimates; the report gives such rows' `timed_calls`. A light
scope also keeps the scope it was first sampled under, and the report
marks that caller's row (`holds_tiny`) when the light calls' probes cost at
least 0.3 of its time: the calls around a nanosecond of work change the
caller's own code (they break up its loop, and the work and the probe hide
parts of each other), by an amount that depends on that code and that no
calibration loop sees, so no amount subtracted is right for every caller.

## Names and positions

Function names come from the binary's symbols (`-rdynamic`), demangled with
the inverse of Lean's name mangling (a port of `Name.demangle`) and printed
like `Name.toString` (`Foo.«weird name»`), which is also how `.ilean` files
key declarations. The project's package names (lakefile and `.lake/packages`)
are used to split `lp_<package>_` prefixes, longest first: the split is
ambiguous when a package name has escapes (`lean-compiler-backend` is
`lean_x2dcompiler_x2dbackend`). Compiler-generated parts (`_lam_0`,
`_closed_3`, `_redArg`, `_boxed`, macro scopes `_@.M._hyg.4`, the C
compiler's `.cold.1`) are dropped, so they count as their declaration;
other components starting with `_` are user names and kept.
Specializations (`Std.Legacy.Range.forIn'.loop._at_.foo.spec_0`) are
reported under the function that caused them, as
`foo (in Std.Legacy.Range.forIn'.loop)`; a specialization made inside
another one (`g._at_.(h._at_.foo.spec_1).spec_2`) is reported under the user
code at the end of the chain, `foo (in g)`. The compiler reuses a
specialization for every caller with the same arguments, so `foo (in g)` can
also run for other callers (`leanprof sample` shows the main one). Positions
come from the `.ilean` files Lake writes, restricted to modules that are
linked into the program; a module's source is looked up in its package and
one directory down, for libraries and executables with a `srcDir`
(`scripts/Bench.lean`).

### Checking the demangler against Lean's

`demangle-check` compares leanprof's demangler with Lean's own
(`Lean.Name.Demangle.demangleSymbol` in `Lean/Compiler/NameDemangling.lean`)
on every `l_`/`lp_` symbol of a binary:

```
lake build demangle-check
cd PROJECT && /path/to/leanprof/.lake/build/bin/demangle-check [--show N] BINARY...
```

Run it from the binary's project directory: both demanglers then know the
project's packages (Lean's takes the shortest valid split otherwise, which
is wrong for package names with escapes). Lean prints compiler details that
leanprof leaves out on purpose, so its output is mapped first:

| Lean prints | leanprof prints |
|---|---|
| `f [boxed]`, `f [arity↓, λ]`, `f [private]` | `f` |
| `f (pkg)` | `f` |
| `f [flags] spec at g[flags]` (more ` spec at` for nested ones) | `g (in f)`, the first caller |
| `f._lam_0.g`, `f._closed_3.value` (compiler parts inside the name) | `f` |
| `f .cold.1` (also `.isra.0`, `.llvm.N`) | `f` |
| `f` for `f._@.M._hyg.2._at_.g.spec_4` (all from `_@` on dropped) | `g (in f)` (only the macro scope dropped) |
| `_regBuiltin._private.M.0.f` (`_private` inside a name) | `_regBuiltin.f` |

Compiler parts are components starting with `_lam`, `_elam`, `_closed`,
`_boxed`, `_redArg`, `_impl`, `_jp`, `_override`, `_spec`, `_unsafe_rec`,
`_regBuiltin`, `_auto`, `_private` or `_@`. Any other difference is reported
as a mismatch and the command exits 1. CI runs it on leanprof's binaries, on
[`Tests/OddNames`](../../Tests/OddNames) (a package named `odd-names_v2` with
declarations such as `«weird name»`, `«1st»`, `ℕsum`, `x₁`, `«emoji🎉»`,
`Odd._under`, `«a.b»`, private and hygienic names and specializations) and
on [leanprover-community/repl](https://github.com/leanprover-community/repl)
(about 400,000 symbols, most of them Lean's own compiler), and then profiles
both with `run`, `sample` and `elab` from outside, checking that reported
names are demangled and resolve to positions (`scripts/check-report.py`).

## Sampling and compile time

`sample` runs samply and reads its profile and symbol files, so it needs no
probes. On Linux samply unwinds a copy of the top 64 KiB of the stack
(perf's limit), so samples deep in recursion lose their outer frames.
A stack is whole when its outermost frame is one that is never anything
but outermost on that thread (`_start`, the thread's start routine); a cut
one is completed with the outer frames of the thread's last whole stack,
from the outermost call of the cut stack's outermost function. Frame
pointers would not help: the limit is on the bytes copied, not on how
they are unwound, and Lean's bundled clang already keeps frame pointers. `elab` runs `lean` with `trace.profiler` and parses the trace trees
from its JSON messages.

## Limits

- **Copies and allocations inside Lean's precompiled standard library are not
  seen** by default, unless the code was specialized into your module.
  `leanprof run --core` sees them by linking against copies of the
  libraries whose references to the runtime are renamed to the shims (see
  below). Calls that the runtime makes to itself inside `libleanrt.a` stay
  invisible, for example the allocations of `String` and `Nat` primitives
  implemented in C++: renaming a symbol in the archive that defines it would
  rename the definition too. Seeing those needs a hook in Lean's runtime,
  such as an event callback or calls through exported function pointers.
- **No live memory per object.** Memory over time is mimalloc's committed
  memory and the process's resident memory, read about every millisecond
  at scope exits ([memory](memory.md)); frees are seen where compiled code
  drops a last reference (`--frees`), and the objects a cascade frees are
  counted by walking it first, not observed.
- **Positions are per declaration** for copies and functions, because Lean's
  C output carries no line information.
- **The compiler may move pure work**: closed terms run at startup, and pure
  work in `do` blocks can run before the action (use `IO.lazyPure`).
- **Apple Silicon's counter** runs at 1 GHz on an M5 but ticks every 41.7 ns
  on earlier chips, where percentiles of very short scopes are coarse.
- Lean 4.27 and later: tested with 4.27.0, 4.31.0, 4.34.1 and 4.35.0 on macOS
  arm64 and Linux x86-64, with the other minor versions since 4.27 on Linux,
  and daily with the newest Lean release candidate and nightly; not on Windows
  ([supported platforms](getting-started.md#supported-platforms)).
