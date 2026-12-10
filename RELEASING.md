# Releasing

A release is a version tag. Pushing it runs
[`.github/workflows/release.yml`](.github/workflows/release.yml), which
builds the `leanprof` command on macOS arm64 and x86-64 and Linux x86-64 and
arm64, installs each
archive with [`scripts/install.sh`](scripts/install.sh) and profiles a
project outside this repository with it (`run`, `--allocs --counters
--frees`, `explain --why`, `elab`, and `sample` on macOS), packages the VS
Code extension, and creates a GitHub release with both archives, the
`.vsix`, `SHA256SUMS`, and the version's section of
[CHANGELOG.md](CHANGELOG.md) as notes. Reservoir picks up version tags
(`v` followed by a digit) on its own.

## The next release (0.2.0)

v0.1.0 is the only release, and it predates `leanprof build-memory`: the
README documents the command, but the binary `scripts/install.sh` fetches by
default does not have it (only `install.sh --source` does; issue #6). Cut
0.2.0 soon; until then the latest release lags the documented commands, and
`install.sh` says so when it installs it (it compares the release's
`leanprof help` with the commands it lists as documented, `documented=` in
the script, which `scripts/install-check.py` keeps equal to this revision's).
It must include:

- `build-memory` (`leanprof build-memory`, and the driver's `--memory` mode
  it runs), checked on the installed archive: `leanprof build-memory --help`
  prints its usage (v0.1.0 says "`build-memory` is neither a command nor an
  executable of this project");
- the fixes in the Unreleased section of [CHANGELOG.md](CHANGELOG.md) from
  profiling a large Lean 4.34.1 project (#3, #4, #5, #7, #8, #9), with the
  driver built from this source (`--sequential`, the counting options), and
  `c/instrumented.h` in the archive's `c/` (`scripts/leanprof-cc` includes
  it in every object it compiles);
- the schema changes those fixes made, called out in the release notes:
  `elab.json` version 4 (schema `leanprof.elab` version 2: costs named
  `total`, `elab`, `kernel`, `compile`, `lint`, in the report's `unit`;
  version 3 is still read) and `static.json` schema version 2 (a caller's
  `runtime.copies` no longer includes its callee's; those are
  `runtime.inherited`). Time reports (`elab` without `--heartbeats`) of
  0.1.0 measured declarations in parallel and are not comparable with
  0.2.0's: `compare` refuses them (exit code 2, `comparable: false` in
  `compare --json`) and so does `elab --since-last`. `elab.json` also has
  `times_missing` (and `sequential`, `times_missing` per file), and
  `doctor --json`'s `removed_instrumented_objects` name a `build_dir`.

The version is 0.2.0, not 0.1.1: there are new commands and schema
versions. Remove this section when the release is out.

## Dry run

The same workflow runs without publishing anything on every push that
changes what a release is made of (the workflow, the install, packaging and
smoke-test scripts, the extension, `lakefile.lean`, `CHANGELOG.md`), and by
hand from the Actions tab (**Release > Run workflow**, optionally with a
version). It builds, installs, tests and packages exactly as for a tag,
checks that `CHANGELOG.md` has a section for the version, and lists the
would-be release (archives, `.vsix`, `SHA256SUMS`) and its notes in the
run's summary. It keeps no artifacts: about 700 MB a run would fill the
account's artifact storage. Look at a green dry run of the commit
you are about to tag.

## Steps

1. Make sure CI, the Lean version matrix and a release dry run pass on
   `main`.
2. Set the version in `lakefile.lean` (`version := v!"0.2.0"`) and in
   `editors/vscode/package.json` (`"version": "0.2.0"`); the workflow
   refuses a tag that disagrees with either.
3. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [0.2.0] - YYYY-MM-DD`
   and start a new, empty `## [Unreleased]` above it.
4. Commit, then tag and push:

   ```
   git commit -am "Release 0.2.0"
   git tag -a v0.2.0 -m "leanprof 0.2.0"
   git push origin main v0.2.0
   ```

5. Watch the workflow (`gh run watch`) and check the release page. Then
   check the one-command install on a clean machine or account:

   ```
   curl -sSfL https://raw.githubusercontent.com/unbalancedparentheses/leanprof/main/scripts/install.sh | sh
   leanprof help
   ```

Users of the GitHub Action can then pin it: `uses: unbalancedparentheses/leanprof@v0.2.0`.

If the workflow fails, fix it on `main`, delete the tag
(`git push origin :refs/tags/v0.2.0 && git tag -d v0.2.0`) and the release
if one was created (`gh release delete v0.2.0`), and tag again.

## Assets

`leanprof-vX.Y.Z-macos-arm64.tar.gz` and `leanprof-vX.Y.Z-linux-x86_64.tar.gz`
(built on Ubuntu 22.04, so glibc 2.35 or newer), made by
[`scripts/package-release.sh`](scripts/package-release.sh), contain:

```
leanprof-vX.Y.Z-PLATFORM/
  bin/leanprof              launcher: put this directory on PATH or symlink it
  .lake/build/bin/leanprof  the command itself
  c/                        runtime source (leanprof.c, selfcheck.c, *.inc.c, headers),
                            compiled for each project's Lean version
  scripts/leanprof-cc       compiler wrapper used by `leanprof run`
```

The command finds `c/` and `scripts/` relative to its real location, so
keep the directory together. It still needs Lean (through elan) and a C
compiler to profile a project, as when built from source. The install
script unpacks it to `~/.local/share/leanprof/releases/` and puts a
`leanprof` launcher in `~/.local/bin`.

`leanprof-X.Y.Z.vsix` is the VS Code extension
([docs/guide/vscode.md](docs/guide/vscode.md)); it is not published to the
Marketplace. `SHA256SUMS` covers all three.

## Reservoir

[Reservoir](https://reservoir.lean-lang.org) indexes public, non-fork
GitHub repositories with a root `lake-manifest.json`, a license GitHub
recognizes as OSI-approved, and at least two stars. It reads the package's
`description`, `keywords`, `homepage`, `license` (an SPDX identifier),
`licenseFiles` and `readmeFile` from `lakefile.lean`, and treats tags that
start with `v` and a digit as versions.
