# Reference

## Commands

Inside a project that depends on leanprof, use `lake exe leanprof …`;
otherwise install the command (`sh scripts/install.sh`) and use
`leanprof …`. `leanprof help COMMAND` prints a command's options.

| command | does |
|---|---|
| (none) `[-- ARGS]`, or `EXE [-- ARGS]` | in a Lake project: pick the workload (the one `lean_exe`; else the test driver when it is an executable; else compile time of the libraries, as `elab --project --compact`; several executables are listed, never chosen between), profile it the cheapest way (`sample` when samply can sample, else `stat`), print the top findings and the `run`/`explain`/`fix` commands that go deeper. `EXE` names one of the project's executables. Exit 2 when it lists executables instead |
| `run [--auto \| --auto-all] [--time-tiny] [--retime] [--allocs] [--counters] [--frees] [--core] [--all-copies] [--no-deps] [--trace F] [--json F \| --out F] [--cwd DIR] EXE [-- ARGS]` | build with probes (dependencies included, unless `--no-deps`) in leanprof's own build tree, `.lake/leanprof/build` (the project's builds are only read), run, report; `--core` also probes Lean's own libraries; `--all-copies` lists copies of constants and tiny values row by row; `--cwd` runs EXE in DIR; `--retime` runs a second time with the `profile!` scopes the first run found too small to time compiled out (their calls and estimates under `compiled_out`) |
| `stat [--auto \| --auto-all] [--no-allocs] [--no-frees] [--no-deps] [--trace F] [--json F \| --out F] [--cwd DIR] EXE [-- ARGS]` | one-screen summary: time, CPU, peak memory, allocations, copies, frees, tasks, top scopes ([memory](memory.md)) |
| `sample [--rate HZ] [--top N] [--out F] [--json F] [--cwd DIR] EXE [-- ARGS]` | sample with samply (`--out`: samply's profile), report per Lean declaration (`--json`: a copy of the report); exits with the program's exit code. `EXE` is a target of the project, or a path to any program (`~/.elan/toolchains/…/bin/lean`): Lean code in Lean's shared libraries gets Lean names, and Lean's own declarations positions in the toolchain's sources |
| `elab [--heartbeats] [--compact \| --two-pass [N]] [--why] [--max-heartbeats N] [--project [--all-files] \| --module-glob G] [--jobs N] [--counts] [--threshold N] [--firefox F] [--no-defs] [--top N] [--out F] [--since-last [--keep-base]] [FILE.lean…]` | compile cost per file, declaration, tactic line and operation, type-class synthesis flame tree (`tc_tree`), and the definitions behind it ([compile time](compile-time.md)); `--two-pass [N]`: fast compact ranking pass first, then full trace on the top N files; `--all-files`: every `.lean` file in the repo; `--firefox F`: Firefox Profiler JSON export; `--why`: causes and suggestions; `--max-heartbeats N`: CI heartbeat budget |
| `build-memory [--mem-limit SIZE] [--max-memory SIZE] [--jobs N] [--clean] [--no-imports] [--decls N] [--top N] [--out F] [--trace F] [--dot F] [--no-sample] [--log F] [FILE.lean…] [-- TARGETS…]` | peak memory and build timing of each module's `lean` in a real `lake build` (resident set, private memory, imports apart), build critical path, per-module slack and rebuild impact, simulated `-j` parallel scaling, worst-case and DAG-aware safe jobs under a limit, `--trace F` (Perfetto timeline) and `--dot F` (transitively-reduced DOT graph), CI budget (`--max-memory`), and memory per command of a serial run ([memory of compilation](compile-time.md#memory-of-compilation)) |
| `compare [--threshold PCT] [--min-ms MS] [--explain F] [--json] BASE.json NEW.json` | exit 1 on regressions (supports leanprof run/elab reports and `LeanBench` JSON); `--json` prints the comparison as JSON |
| `measure [--runs N] [--scope NAME] [--heartbeats-files F…] [--check-output F] [--ignore-lines TEXT…] [--no-allocs] [--core] [--no-deps] [--out F] EXE [-- ARGS]` | repeated runs into one summary (copies, allocations, calls, Linux hardware instruction/cycle counts via `perf_event_open`, time of the process or `--scope`, output; `self_check_warning`, empty unless copies may be undercounted) |
| `measure-pair --base BIN --candidate BIN [--base-cwd DIR] [--candidate-cwd DIR] [--runs N] [--fixed] [--min-change PCT] [--scope NAME \| --scopes A,B,… [--repeat N [--repeat-stat fastest\|median]]] [--warmup N] [--check-output F] [--ignore-lines TEXT…] [--out F] [-- ARGS]` | alternating AB/BA runs of prebuilt binaries until the time verdict is settled (at most N pairs, default 30); `--scope` / `--scopes` times one or more `Leanprof.bench` regions in the same session; `--repeat N` (opt-in) repeats it N times per run and counts the fastest (`--repeat-stat median`: the median), so the region must be repeatable; `--ignore-lines TEXT` leaves stdout's lines containing TEXT out of the output hash (in `measure` too: a benchmark's own timings); no builds or added probes |
| `judge [--min-change PCT] [--allow-overloaded] [--json] BASE.json NEW.json` or `judge [--min-change PCT] [--allow-overloaded] [--json] PAIR.json` | KEEP (exit 0) or DISCARD (exit 1); paired sessions use a 95% median interval; `--json` prints the verdict with its [outcome](#verdict-outcomes) |
| `explain [--report F \| --elab] [--out F] [--top N] [--all] [--json] [--why EXE [-- ARGS]]` | on an `elab` report (`--elab`), why its costliest declarations are slow ([compile time](compile-time.md#why-a-declaration-is-slow---why)); otherwise why each copy of a shared value happened, with the fix as Lean code when the cause is recognised ([copies](copies-and-allocations.md#why-it-was-shared-leanprof-explain)) |
| `fix [--exe EXE [-- ARGS]] [--test CMD] [--check-output F] [--finding N] [--all] [--dry-run] [--report F] [--runs N] [--pairs N] [--no-deps] [--branch NAME] [--allow-overloaded] [--json]` | apply the fix `explain` prints for the costliest mechanically fixable copy. In a git worktree of HEAD, it builds, tests, compares the output, measures, times the plain binaries in pairs and judges. KEEP commits with the evidence on a new branch (exit 0); DISCARD creates no branch (exit 1). The checkout is never touched, also when interrupted; a tree with uncommitted changes is refused. The result is written to `.lake/leanprof/fix/result.json`; `--json` prints it, with the steps on stderr ([fix](fix.md)) |
| `fix --elab [FILE.lean…] [--report F] [--top N] [--rounds N] [--test CMD \| --no-test] [--dry-run] [--branch NAME]` | compile time: replace the costliest `simp` calls by Lean's `simp only` lists and add Lean's inferred `termination_by` measures, as one commit judged by `leanprof experiment` (build, proof-preservation guard, tests, heartbeats); edits that break their file or make their declaration dearer are dropped and the rest tried again. KEEP: a commit with the evidence on a new local branch ([fix](fix.md#compile-time-fix---elab)) |
| `experiment start [--exe EXE [--inputs DIR] [--cases F] [--heldout DIR] [--check-output F]… [-- ARGS]] [--test CMD \| --no-test] [--protect GLOB]… [--runs N] [--pairs N] [--min-change PCT] [--no-deps] [--base REV] [--id ID]`, `experiment try [REV \| --working-tree] [--time] [--no-commit] [--message MSG] [--allow-overloaded] [--json] [--id ID]`, `experiment finish [--keep-worktrees] [--json] [--id ID]`, `experiment status [--json] [--id ID]` | one experiment from baseline to verdict: `start` records the base in a git worktree (build, tests, behaviour on every case, held-out hashes, `measure`); `try` checks a commit or the working tree in its own worktree (build, proof-preservation guard, tests, identical behaviour on every case, then heartbeats if the generated C is unchanged, else exact counts and paired timing; without `--exe`, heartbeats of the changed modules and their dependents). Exit 0 KEEP, 1 DISCARD, 2 ERROR, 3 INCONCLUSIVE, evidence in `tries/N/evidence.json`; a KEEP becomes the base and is committed (working tree) or noted (commit). `finish` runs the held-out cases ([experiments](experiment.md)) |
| `report-md [--fail-on M,… \| none] [--max-heartbeats N] [--leanbench BASE.json NEW.json] [--title T] BASE.json NEW.json [BASE_ELAB.json NEW_ELAB.json]` | Markdown comparison for a pull-request comment (optionally appending a `LeanBench` table); exit 1 if a `--fail-on` metric regressed or a declaration of the head is above `--max-heartbeats` |
| `html [-o F \| --site DIR] [--trace F] [--profile F] [REPORT.json…]` | one self-contained HTML page (`-o F`), or a chunked lazy-loaded static site (`--site DIR`, `index.html` + `modules/*.json`) scaling to thousands of modules: summary, flame graphs (CPU, compile cost, type-class synthesis), compile timeline, build Gantt timeline & scaling sim, tables, source, comparison of two reports ([HTML report](html-report.md)); `scripts/publish-site.py` builds chunked sites in resumable batches |
| `export-radar [--prefix NAME] [--top N] [--out F] [REPORT.json…]` | export leanprof reports or `LeanBench` JSON as `leanprover/radar` JSONL (`measurements.jsonl`) |
| `top [--interval MS] [--rows N] [--frames N] [--plain] [--flight DIR] [--slow-ms MS] [run options] EXE [-- ARGS] \| --attach F \| --pid PID` | live view of a running program, refreshed like `top` ([live](live.md)) |
| `dump [--timeout S] PID` | Perfetto trace of a running program's last seconds (flight recorder) |
| `mcp` | Model Context Protocol server on stdio for AI agents ([live](live.md#mcp-server)) |
| `doctor [--json]` | check the tools and project setup leanprof needs, and that copy detection works with this Lean ([self-check](how-it-works.md#self-check-is-copy-detection-working)); put back what an interrupted run of a leanprof before 0.2.0 set aside, where that replaces and deletes nothing in a build (and report every other place), and say how large leanprof's own build tree is ([dependencies](how-it-works.md#dependencies-are-rebuilt-in-leanprofs-own-build-tree)); `--json` reports it for agents: the Lean version and whether it is supported, the project's executables, libraries and test driver, which modes work (run, stat, measure, sample, elab and whether its driver is built, `--auto`, `--core`) and why not, samply and perf, and each setup failure with its error code and fix |

Reports go to `.lake/leanprof/`: `report.json` (run, stat, sample and
measure), `elab.json`, `measure.json`, samply's profile `EXE.json`, and the
page of `leanprof html`, `report.html`.

`report.json` is always the last report: `run`, `stat` and `sample` remove
it before they start (so a failed build or a killed program leaves none,
rather than an older one) and write it at the end, also when `--json FILE`
(`--out FILE` in `run` and `stat`) saves a copy elsewhere. `explain`,
`html`, `#leanprof` and the MCP `report`, `hot` and `explain` tools read it
unless given another file.

## Environment variables

For programs that link leanprof:

| variable | effect |
|---|---|
| `LEANPROF_JSON=path` | also write the report as JSON |
| `LEANPROF_ERROR_JSON=path` | a command that fails writes its error there: `code` (`not_lake_project`, `build_failed`, `lean_not_found`, `samply_missing`, `bad_argument`, `not_found`, `failed`, ...), `retryable`, `hint` ([MCP errors](live.md#structured-results)) |
| `LEANPROF_QUIET=1` | no table on stderr |
| `LEANPROF_ALL=1` | include copies of compile-time constants and non-Lean functions |
| `LEANPROF_ALL_COPIES=1` | list copies of compile-time constants and of empty or tiny values row by row (set by `run --all-copies`) |
| `LEANPROF_TRACE=path` | also write a Perfetto timeline |
| `LEANPROF_TRACE_MAX=n` | timeline events kept per thread (default 1,048,576; with the flight recorder, the ring's size, default 262,144) |
| `LEANPROF_NO_CALIBRATION=1` | raw times, leanprof's own cost not subtracted |
| `LEANPROF_TIME_ALL=1` | time every call of scopes too small to time (by default timed on one call in about 64, and counted on all) |
| `LEANPROF_AUTO_TINY=1` | what `--time-tiny` sets: `--auto` also instruments functions too small to time |
| `LEANPROF_CLOCK=monotonic` | on Linux, time with `clock_gettime(CLOCK_MONOTONIC)` instead of the CPU's counter (TSC or `CNTVCT_EL0`) |
| `LEANPROF_ILEAN_DIR=dir` | where to find `.ilean` files for positions (default: the ones leanprof built with the program, which `run` and the commands that build pass in `LEANPROF_ILEAN_DIRS`, else `.lake/build/lib/lean` and each dependency's) |
| `LEANPROF_STAT=1` | write the report even when nothing was recorded (set by `stat`) |
| `LEANPROF_LIVE=path` / `1` | rewrite a live snapshot every 250 ms (`1`: `$TMPDIR/leanprof-<pid>.live.json`) ([live](live.md)) |
| `LEANPROF_LIVE_MS=ms` | snapshot interval (default 250, at least 10) |
| `LEANPROF_LIVE_WINDOW_MS=ms` | recent percentiles cover the last one to two windows (default 1000) |
| `LEANPROF_LIVE_ROWS=n` | rows per snapshot section (default 100) |
| `LEANPROF_FLIGHT=dir` / `1` | flight recorder: timeline in bounded per-thread rings, dumped on `SIGUSR1` into `dir` (`1`: the current directory) |
| `LEANPROF_FLIGHT_SECS=s` | seconds a dump covers (default 10) |
| `LEANPROF_SLOW_MS=ms` | also dump when a scope takes `ms` or more (turns the recorder on) |
| `LEANPROF_SLOW_SCOPE=name` | only scopes with this name trigger slow dumps |
| `LEANPROF_SLOW_MAX=n` | at most `n` slow dumps (default 10) |
| `LEANPROF_PROJECT=dir` | the project, when the program runs elsewhere (set by `--cwd`): where `.ilean` files and packages are found |
| `LEANPROF_CORE_DIR=prefix` | a Lean toolchain (`lean --print-prefix`) whose `lib/lean/*.ilean` and `src/lean` give positions of Lean's own functions (set by `run`) |
| `LEANPROF_BENCH_OUT=file` | `Leanprof.bench "NAME"` appends `NAME<TAB>NANOSECONDS` to this file after each region (set by `measure-pair --scope`; any program may write the same lines without the dependency) |
| `LEANPROF_BENCH_REPEAT=N` | `Leanprof.bench` runs its region N times, each line ending in `<TAB>K`, its repetition (set by `measure-pair --scope NAME --repeat N`) |
| `LEANPROF_UNTIMED=file` | the compiler wrapper compiles out the pure `profile!` scopes listed in the file, `name<TAB>position` per line (set by `run --retime`) |

For `leanprof run --core`:

| variable | effect |
|---|---|
| `LEANPROF_HOME=dir` | where the installer put releases, the source checkout and samply (default `~/.local/share/leanprof`; the installed launcher sets it) |
| `LEANPROF_SAMPLY=path` | samply to run (default: `samply` on `PATH`, then `$LEANPROF_HOME/samply/samply`); `none` acts as if there were none |
| `LEANPROF_OBJCOPY=path` | objcopy used to rewrite Lean's libraries (default: `llvm-objcopy` on `PATH`, then Homebrew's and Debian's LLVM directories, then GNU `objcopy` on Linux, then rustup's `rust-objcopy`) |

For builds through the compiler wrapper `scripts/leanprof-cc` (set as
`LEAN_CC`):

| variable | effect |
|---|---|
| `LEANPROF_AUTO=1` / `all` | time every function of this package / of all packages |
| `LEANPROF_ALLOCS=1` | count allocations |
| `LEANPROF_COUNTERS=1` | count failed constructor reuse and closure applications (force-includes `c/counters.h`) |
| `LEANPROF_FREES=1` | time freeing cascades, count atomic decrements ([memory](memory.md)) |
| `LEANPROF_RUNTIME=file.o` | link this leanprof runtime (set by `run` for projects without the dependency) |
| `LEANPROF_CORE_LIB=dir` | search `dir` first for `-lInit`, `-lStd`, ... (set by `run --core` to the rewritten copies) |
| `LEANPROF_REAL_CC=cc` | compiler to forward to (default: Lean's own `leanc` on Linux, so instrumented builds compile and link like Lake's; elsewhere, and for sanitizer builds, the first `clang` on `PATH` that is not Lean's own) |

## Machine-readable output

Every JSON document leanprof writes names its schema in a `schema` field,
`{"name": "leanprof.NAME", "version": N}`, and
[`schemas/NAME.schema.json`](../../schemas/) (JSON Schema 2020-12)
describes it:

| `NAME` | written by |
|---|---|
| `run` | `run --json`, `stat --json`, `sample`, `LEANPROF_JSON` (`report.json`) |
| `live` | `LEANPROF_LIVE` snapshots |
| `elab` | `elab` (`elab.json`, `--out`) |
| `build-memory` | `build-memory` (`build-memory.json`, `--out`; checked by `scripts/build-memory-check.sh`) |
| `measure` | `measure` (`measure.json`) |
| `measure-pair` | `measure-pair` (`paired.json`) |
| `judge` | `judge --json` |
| `explain` | `explain --json` |
| `static` | `explain --static --json` (`.lake/leanprof/static.json`) |
| `compare` | `compare --json` |
| `experiment-try`, `experiment-finish`, `experiment-status` | `experiment try --json` (`tries/N/evidence.json`), `experiment finish --json` (`finish.json`), `experiment status --json` (`experiment.json`) |
| `fix` | `fix --json` (`.lake/leanprof/fix/result.json`) |
| `doctor` | `doctor --json` |
| `error` | a command that fails, to the file `LEANPROF_ERROR_JSON` names (`code`, `message`, `retryable`, `hint`; the MCP server's `error`) |

A schema's version goes up only when a field is removed or changes meaning.
New fields are added without a new version, so readers should ignore fields
they do not know. The older `version` and `leanprof` fields stay as they
were. `scripts/contract-check.py` runs every command on leanprof's examples
and validates the outputs against the schemas (in CI);
`python3 scripts/contract-check.py --validate NAME FILE…` validates other
files.

`explain`'s `explain.json` (for `#leanprof` hovers) stays a plain array of
findings; `explain --json` prints the same findings in a document with its
schema, with `sites` (copy sites in the report), `shown` (those explained,
`--top`) and `tiny_sites` (left out for copying only empty or tiny values).

### Provenance

Reports and summaries made by leanprof (`run`, `stat`, `sample`, `elab`,
`measure`, `measure-pair`, and the experiment's evidence; `explain --json`
and `fix` carry the report's) record where they came from in `provenance`:

| field | holds |
|---|---|
| `leanprof_version` | leanprof's version |
| `lean` | the project's Lean: `version`, `commit` (`lean --version`) |
| `platform` | `target` (the LLVM triple), `os` |
| `git` | `rev`, `dirty`, and `dirty_fingerprint` (a hash of `git status`, `git diff HEAD` and the contents of untracked files that are not ignored) when there are uncommitted changes; null outside a repository |
| `build` | the mode and the flags that change what is measured (`--auto`, `--allocs`, `--core`, `--runs`, `--scope`, ...) |
| `workload` | `executable`, `args`, `args_hash`, the binary's `binary_hash`, and `inputs`: each argument that names a file, with its hash (FNV-1a over the whole file, at any size) |
| `created` | when (UTC) |

A program run with `LEANPROF_JSON` by itself writes no provenance (the
runtime writes the one `leanprof run` passes in `LEANPROF_PROVENANCE`).

`judge` refuses two summaries measured with another Lean version or on
another platform: the outcome is `incompatible` (`--allow-incompatible`
judges them anyway, and says so); another leanprof, other flags or another
workload are notes. `compare` warns about the same differences and goes on
(its exit code is unchanged); `judge --json` and `compare --json` include
the check as `provenance` (`compatible`, `refusals`, `warnings`).
Documents without provenance are not checked.

`explain` warns when a source file changed after the report was written,
or differs from the revision the report records: its lines may no longer be
the ones measured (`stale` on each finding and `stale_sources` in
`explain --json`). `fix` warns the same way before it edits, and the MCP
`finding` tool returns a `stale_source` warning.

### Verdict outcomes

`judge --json`, experiment evidence and `fix`'s result carry an `outcome`
next to the verdict, so that a valid DISCARD is not confused with a failed
measurement:

| `outcome` | verdict | means |
|---|---|---|
| `improved` | KEEP | something got better beyond noise, nothing got worse |
| `regression` | DISCARD | a measured cost got worse (copies, allocations, heartbeats, time) |
| `no_improvement` | DISCARD | measured; nothing worse and nothing better beyond noise |
| `correctness_failure` | DISCARD | behaviour changed: exit code, output, a test, the build, or a proof the guard rejects |
| `insufficient_evidence` | DISCARD (`judge`), INCONCLUSIVE (experiment) | the time was not settled, or not judged on an overloaded machine; measuring again or longer may settle it |
| `incompatible` | DISCARD (`judge`), INCONCLUSIVE or ERROR (experiment) | the two sides measured different things (another command, scope, `--core`, output file or build configuration): no verdict on the change |
| `measurement_failed` | DISCARD (`judge`), ERROR (experiment) | the measurement failed, or its output differed between runs of the same code: no verdict on the change |

`measurement_valid` is false for the last two; `retryable` is true for
`insufficient_evidence` and `measurement_failed`. `judge --json` also
splits `worse` into `correctness`, `incompatible` and `invalid` (the
reasons that are not a measured cost).

## JSON report

`report.json` (version 3) has `wall_ns`, `probe_ns` (the probes' calibrated
cost in it, on the busiest thread), `overhead_ns` (per scope),
`overhead_by_path_ns` (the calibrated cost of one scope entered each way:
`direct`, `auto` (the `--auto` hooks), `pure` (`profile!` on a pure term),
`closure` (`Leanprof.scope`), `monadic`), `run_ns` (the wall time without
the probes' cost, what every `pct_run` is a share of), `resolution_ns` (one
clock tick), `alloc_ns` (with allocations counted: the calibrated cost of a
small allocation and its free), `self_check` (`ok`, `lean` (the
version), `checked` (the operations run), `warning`: empty, or which kinds of
copies may be undercounted; see
[self-check](how-it-works.md#self-check-is-copy-detection-working)) and arrays:

- `scopes`: `name`, `pos`, `auto` (a function, not a `profile!` label),
  `calls`, `total_ns`, `self_ns`, `min_ns`, `max_ns`, `mean_ns`, `p50_ns`,
  `p99_ns`, `allocs`, `alloc_bytes`, `allocs_self`, `alloc_bytes_self`,
  `probes_ns` (the probes' cost in and around its outermost calls, which
  was subtracted from `total_ns`) and `near_probe_cost` (true when
  `probes_ns` is at least 0.3 of `total_ns`: take this row's time from
  `leanprof sample`, see [run time](run-time.md#overhead-and-accuracy)),
  `timed_calls` (a light scope: the calls actually timed) and `holds_tiny`
  (the light scopes it calls, when their probes cost at least 0.3 of its
  `total_ns`: those probes change its code, so its time is off whatever is
  subtracted; remove them and use `leanprof sample`);
- `copies`: `function`, `symbol`, `scope`, `where`, `kind`, `copies`,
  `bytes`, `copy_ns`, `shared`, `multi_threaded`, `persistent`, `pct_run`
  (`copy_ns` as a percentage of `run_ns`), `tiny` (true when the copies
  averaged at most 16 bytes and took under 1% of the run: grouped into one
  row of the terminal report, not hinted in the editor);
- `allocations`: `function`, `scope`, `where`, `allocs`, `bytes`, `est_ns`
  (`allocs` times `alloc_ns`, an estimate), `pct_run`;
- `tasks`: `spawned_by`, `tasks`, `run_total_ns`, `run_sum_ns`, `wait_ns`,
  `wait_max_ns`;
- `waits`: `function`, `scope`, `where`, `waits`, `blocked_ns`;

- `reuse` (with counters, else empty): per function, `function`, `where`,
  `checks`, `failures` (all failed checks), `shared`, `multi_threaded`,
  `persistent`, `fields` (total fields of the cells that failed), `sites`;
- `closures` (with counters, else empty): per call site and target,
  `function` and `where` (the call site), `target`, `target_where`,
  `target_symbol` (the closure's C function), `applications`, `exact`,
  `partial`, `over`.

and objects:

- `memory`: `peak_rss` and `peak_commit` (bytes), `start_commit`,
  `end_commit`, `wall_ns`, `user_ns`, `sys_ns` (the program from start to
  exit), `samples`, and `scopes`: `name`, `pos`, `sampled_calls`,
  `peak_commit`, `max_rise`;
- `frees` (only in builds with free tracking): totals `cascades`,
  `objects`, `free_ns`, `p50_ns`, `p99_ns`, `max_ns`, `mt_decrements`, and
  the same per site in `sites` (`function`, `scope`, `where`) and per scope
  in `scopes` (`scope`, `pos`).

`scopes`, `copies`, `tasks` and `waits` rows have `too_small` (only when it
is not empty): the names of their time fields too small to measure, written
as 0. For a scope that is what is left after subtracting the probes' cost
(shown as `< probe` in the terminal and `< probe cost` in the HTML report,
the editor, `compare` and the MCP tools); for a copy, wait or task, less
than one clock tick (`< 1 ns` on an M5, `< 42 ns` on earlier Apple chips;
`< 1 clock tick` outside the terminal). Read a field listed there as
"below what leanprof can measure", never as 0.

Sampled reports add `"sampled": true`, `exe`, `exit_code`, `runtime`
(the Lean runtime's self time by category: `category`, `self_ns`) and, for
the project's own functions, `own_ns` (their self time plus that of code
outside the project they called directly) and `own_top` (that code's three
costliest functions: `name`, `ns`). Compile reports from `elab`
(`elab.json`, version 4, schema `leanprof.elab` version 2) have
`"elab": true`, `"project"` (true with `--project`), `"unit": "ns"` or
`"heartbeats"`, `total` (the sum of the files' `total`), `sequential`
(true with times when every file's declarations were elaborated one at a
time, so each time is the declaration's own work; false with heartbeats,
and when a file was elaborated in parallel all the same: `times_missing`
lists those files by reason), `threshold`,
`timing` (`build_ns`, `profile_ns`, `report_ns`, `jobs`) and arrays. Every
cost below (`total`, `elab`, `kernel`, `compile`, `lint`, `amount`) is in
`unit`: nanoseconds, or heartbeats with `--heartbeats`. A field named `*_ns`
is always nanoseconds.

- `scopes`, per line: `name`, `pos`, `key` (`file declaration`, what
  `compare` matches), `total`, `elab`, `kernel`, `compile`, `lint`, `top`
  operations (`amount`, `op`) and `unfolded`: the definitions behind the
  line's work (`name`, `kind`: `unfold`, `whnf`, `instance` or `simp`,
  `amount`, `count`, `sites`, `where`, `path`);
- `files`: `file`, `module`, `key` (`module M`), `total`, `elab`, `kernel`,
  `compile`, `lint`, `wall_ns` (the `lean` process, imports included, in
  nanoseconds in either unit), `errors`, `counts` (with `--counts`: this
  file's counts are in the report), `counts_missing` (why not, or ""),
  `sequential` (times: its declarations were elaborated one at a time) and
  `times_missing` (why not, or "": then none of its declarations is in the
  report);
- `tactics`: `pos`, `tactic`, `amount`, `count`;
- `repeated`: `class`, `op`, `count`, `total`, `first_at`;
- `constants`: as in `unfolded`, plus `module` and the exact counts
  `unfolds`, `kernel`, `instances`, `simp_used`, `simp_tried`,
  `simp_failed` when nonzero.

Compile reports also have `kinds`: self cost per operation kind (`class`,
`total`), for `leanprof html`, `counts` (`--counts` given, in a mode that
records them) and `counts_missing`: for counts asked for and not recorded,
each reason once (`reason`) with its `files`.

Version 3 of `elab.json` named the costs `total_ns`, `elab_ns`, `kernel_ns`,
`compile_ns`, `lint_ns` and the report's total `wall_ns`, even when they
held heartbeats. leanprof still reads version 3 (every command, the HTML
report, the MCP server and `#leanprof`), renaming them as it loads; it
refuses a version below 3, saying to profile again, and a version above 4,
saying to update leanprof.

## Build memory report

`build-memory.json` has `schema` (`leanprof.build-memory`), `provenance`,
`"kind": "build-memory"`, `version` (1), `platform`,
`cpus`, `jobs` (`--jobs`, or null), `build_exit` (Lake's exit code),
`max_concurrent` (the most `lean` processes running together), and:

- `modules`, heaviest first: `module`, `file`, `peak_rss` (bytes),
  `private_peak` (macOS: the physical footprint's peak; Linux: the largest
  `RssAnon` read every 20 ms; null when unknown), `private_sampled`,
  `imports_rss` and `imports_private` (`lean` on the header alone; null with
  `--no-imports`), `own_rss` and `own_private` (the peak minus the imports'),
  `wall_ms`, `cpu_ms`, `exit`, `start_ms`, `end_ms` (wall clock);
- `concurrent_peak`: `sum_of_peaks`, the largest sum of the peaks of the
  modules running at one moment, and those `modules`;
- `sampled` (null with `--no-sample`): `rss_sum` and `private_sum_plus_shared`,
  the largest of the sums taken every 0.2 s, the files running then
  (`rss_files`, `private_files`), and `samples`;
- `mem_limit` (with `--mem-limit`): `limit`, `safe_jobs` and
  `largest_rss_sum` (the bound), `estimated_jobs`, `estimated_sum` and
  `largest_shared` (the estimate with shared pages counted once), `near`
  (modules above 75% of the limit);
- `budget` (with `--max-memory`): `limit`, `over` (`module`, `peak_rss`);
- `declarations` (with `--decls` or files): per module, `module`, `file`,
  `imports_rss`, `imports_private`, `peak_rss`, `private_peak`, `error`, and
  `commands`: `line`, `end_line`, `name`, `text`, `heartbeats`,
  `rss_before`, `rss_after`, `peak_rise`, `peak_after`, `private_before`,
  `private_after`, `private_peak_rise`.

The wrapper's own records (one JSON line per `lean` process, see
`c/leanwrap.c`) are kept in `.lake/leanprof/build-memory/lean.jsonl`;
`--log FILE` reads such a file again without building.

## Measure summary

`measure.json` (`"leanprof": "measure"`, version 1), what `judge` reads:
`command`, `runs`, `scope` (the `--scope` name, or null: `time_ns` is the
whole process), `exit_code`, `output` (`source`, `hash`, `stable`),
`time_ns` (`median`, `min`, `max`, `runs`; with `--scope`, `too_small_runs`:
runs whose scope time was too small to measure, which `judge` does not
judge on time), `copies_total`,
`copies_stable`, `copies` (`key`, `copies` per site), `calls` (`key`,
`calls` per scope), `allocs_total` (the last run's allocations by compiled
Lean code), `allocs_runs` (each run's total), `allocs_stable`,
`alloc_bytes_total`, `allocs` (`key` "function in scope", `allocs`), and
`heartbeats_total` and `heartbeats` (`key`, `heartbeats`) with
`--heartbeats-files`. The allocation fields are `null` with `--no-allocs`;
`judge` then does not compare allocations. `copies_runs` holds each run's
copy total (judged by range when they differ), and `coverage` says what
was measured and how completely: `copies` (`counted`, or `undercounted`
when the runtime's self-check warned), `allocations` and `heartbeats`
(`counted` or `not_counted`), `time` (`measured` or `too_small`). `judge`
gives no KEEP when the self-check warned or a metric was counted on one
side only (outcome `insufficient_evidence`), and reads summaries strictly:
a missing or mistyped metric is an error naming it.

## Difference file

`elab --since-last FILE.lean` writes its report to
`.lake/leanprof/onsave/FILE.lean.json` (`--out` names another file),
compares it with the base kept from the previous `--since-last` profile of
the file (`FILE.lean.base.json`), writes the difference to
`FILE.lean.delta.json` and prints a summary. The new report then becomes the
base, unless `--keep-base` or the file has errors. The format (version 1):

- `kind` (`elab`), `unit` (`heartbeats` or `ns`), `comparable` (false when
  the two reports were measured differently: in different units, or times
  made with Lean's parallel elaboration and one declaration at a time, as
  reports of v0.1.0 and of this version are), `reason` (why not, or
  `""`), `measured` (`base` and `new`: `heartbeats`, `time, one declaration
  at a time` or `time, declarations in parallel`), `first` (true when there
  was no base: nothing is compared);
- `decls`: the declarations whose cost changed by more than 1,000
  heartbeats (time: by more than 10% and 1 ms, `compare`'s default
  thresholds), largest change first: `key`, `name`, `pos` (the
  declaration's first line in the newer report), `status` (`changed`,
  `new`, `gone`; nothing is `gone` when the file has errors), `base`,
  `new`, `change`, `regression` (as `compare` counts it) and, for
  heartbeats, `why`: `headline`, `parts` (elaboration, kernel, compiler,
  linters that changed), `rows` (credited work and exact counts, each with
  `label`, `name`, `where`, `base`, `new`, `change` as `compare` prints
  them), `more` and `notes`;
- `total` (`base`, `new`), `errors` and `threshold`.

`elab --since-last` also keeps `lake env`'s paths in
`.lake/leanprof/lake-env.json`, and the setup of a module that is not built
under `.lake/leanprof/setup/`, while the package's `lakefile`, manifest and
`lean-toolchain` (and the file's imports) are unchanged: 0.2–0.45 s less a
run on the files measured ([compile time](compile-time.md#what-an-edit-changed)).

## Live snapshot

The file `LEANPROF_LIVE` names (rewritten atomically) has `leanprof_live`
(1), `pid`, `seq`, `exited` (the final snapshot, written at exit),
`interval_ms`, `ts_ns` (since start), `overhead_ns`, `threads`, objects
`memory` (`rss`, `commit`, `peak_rss`, `peak_commit`), `cpu` (`user_ns`,
`sys_ns`), `flight` (`dir`, `secs`, `slow_ms`, `dumps`, `last`, or null),
and arrays, each with `name` and `where` (file:line), cumulative since
start:

- `scopes`: `auto`, `calls`, `total_ns`, `self_ns`, `max_ns`, `p50_ns`,
  `p99_ns`, `allocs`, `alloc_bytes`, and `recent` (`calls`, `p50_ns`,
  `p99_ns` of the calls in the last one to two windows);
- `tasks` (`name` is the spawning scope): `tasks`, `run_ns`, `wait_ns`,
  `wait_max_ns`;
- `copies` (`name` is the function): `scope`, `kind`, `copies`,
  `persistent`, `bytes`, `copy_ns`, `tiny` (as in the report, against the
  time so far; `top`, MCP `live` and `hot` summarize such rows in one line,
  and `LEANPROF_ALL_COPIES=1` turns the mark off);
- `allocations`: `scope`, `allocs`, `bytes`; `waits`: `scope`, `waits`,
  `blocked_ns`;
- `stacks`: per busy thread, `thread` and `frames` (`name`, `elapsed_ns`),
  outermost first.

Rates are differences between two snapshots over their `ts_ns`.

## GitHub Action and releases

The GitHub Action (`uses: lambdaclass/leanprof@main`) is
described in [CI and regressions](ci-and-regressions.md#github-action).
Prebuilt commands for macOS arm64 and x86-64 and Linux x86-64 and arm64 are
attached to each
[release](https://github.com/lambdaclass/leanprof/releases);
[RELEASING.md](../../RELEASING.md) says how to make one and what the
archives contain.

### Paired measurement sessions

`paired.json` (`"leanprof": "measure-pair"`, version 2) stores one chronological
session. `samples` contains `pair`, `side`, `time_ns`, `exit_code`,
`stdout_hash`, `stderr_hash`, `output_hash`, and `output_present` for every run
(with `--scope`, `time_ns` is the region's time and `process_ns` the whole run's).
`design` records the sequential rule (`max_runs`, `first_look`, `look_every`,
`alpha`), `runs` the pairs measured, and `scope` and `min_change` what was
asked; `judge` also reads version 1 sessions (one look after all pairs).
The file also records resolved binary paths, before/after-checked binary
fingerprints, per-side working directories, common arguments, warmup/run counts
and per-pair machine load. No exact runtime metrics are inferred from plain
binaries. See [interleaved timing](ci-and-regressions.md#interleaved-timing-of-ordinary-binaries)
for the confidence interval, exit codes and assumptions.
