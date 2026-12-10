-- registers Lake's builtin parsers and attributes, as `lake`'s own `main` does:
-- loading a `lakefile.lean` needs them
import Lake.DSL
import Lake.Load.Workspace

/-!
# `leanprof-lake-builds`: where each package of a workspace builds, as Lake says

`leanprof run` sets aside the compiled objects of each package before an
instrumented build and puts them back afterwards, and `leanprof doctor` scans
each package's build for instrumented objects: both need each package's build
directory. A package configures it (`buildDir`), and the directories under it
too (`leanLibDir`, `binDir`, `irDir`...), so no directory `lake env` prints
tells where its `buildDir` is. This program asks Lake: run in the project's
directory with the sysroot of the project's Lean as its argument, it loads the
workspace with that Lean's Lake (`libLake_shared`, the code `lake` runs) and
prints one JSON object per package, each path absolute:
`{"root": true|false, "dir", "build_dir", "ir_dir", "bin_dir"}`.

leanprof builds it with the project's Lean, from this source compiled into the
command, once per Lean (`LeanprofLakeBuilds.lean`); the parts of Lake's API it
uses are the same from Lean 4.27 on. `--githash`: the Lean commit it is built
with. Exit code 1: the workspace could not be loaded (Lake's messages on stderr).
-/

open Lake

def main (args : List String) : IO UInt32 := do
  match args with
  | ["--githash"] => IO.println Lean.githash; return 0
  | [sysroot] =>
    let lean ← LeanInstall.get sysroot (collocated := true)
    let lakeEnv ← match ← (Env.compute (LakeInstall.ofLean lean) lean (← findElanInstall?)).toBaseIO with
      | .ok e => pure e
      | .error e => IO.eprintln s!"leanprof-lake-builds: {e}"; return 1
    let (ws?, log) ← (loadWorkspace { lakeEnv, wsDir := ← IO.currentDir }).captureLog
    let some ws := ws?
      | for e in log.entries do IO.eprintln e.message
        return 1
    for p in ws.packages do
      IO.println <| Lean.Json.compress <| Lean.Json.mkObj [
        ("root", Lean.Json.bool (p.dir == ws.root.dir)),
        ("dir", Lean.Json.str p.dir.toString), ("build_dir", Lean.Json.str p.buildDir.toString),
        ("ir_dir", Lean.Json.str p.irDir.toString), ("bin_dir", Lean.Json.str p.binDir.toString)]
    return 0
  | _ => IO.eprintln "usage: leanprof-lake-builds SYSROOT | --githash"; return 2
