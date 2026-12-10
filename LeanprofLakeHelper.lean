-- registers Lake's builtin parsers and attributes, as `lake`'s own `main` does:
-- loading a `lakefile.lean` needs them
import Lake.DSL
import Lake.Load.Workspace
import Lake.CLI.Build
import Lake.Build.Run

/-!
# `leanprof-lake-builds`: where each package of a workspace builds, and an instrumented build elsewhere

Run in the project's directory with the sysroot of the project's Lean as its
first argument, it loads the workspace with that Lean's Lake (`libLake_shared`,
the code `lake` runs):

- `leanprof-lake-builds SYSROOT` prints one JSON object per package, each path
  absolute: `{"root": true|false, "name", "dir", "build_dir", "ir_dir", "bin_dir"}`.
  `leanprof run` gives each a build directory of leanprof's own, and links
  leanprof's runtime itself unless a package is named `leanprof`.
- `leanprof-lake-builds SYSROOT --build MAP ROOT EXE` builds `EXE` as `lake exe
  EXE` would (`parseExeTargetSpec`, `LeanExe.fetch`), with every package's
  `buildDir` replaced by the one `MAP` names for it (lines
  `USER_BUILD_DIR<TAB>LEANPROF_BUILD_DIR`), each under `ROOT`: Lake then reads
  and writes only leanprof's directories, and the project's own builds are
  never touched. Every directory a package builds in (`buildDir`, `irDir`,
  `binDir`, `leanLibDir`, `staticLibDir`, `sharedLibDir`) is checked to be
  under `ROOT` before anything is built, and the executable is linked again.
  On success it prints `{"exe": PATH, "env": [[NAME, VALUE|null]...]}`: the
  executable, and the environment `lake exe` would run it with (that of the
  same workspace, its own build directories).

A package's `buildDir` is relative to its directory; the replacement is too,
from the package's real directory (`..` from a symbolic link climbs from where
it points), so leanprof's directories in `MAP` are real paths too.

leanprof builds it with the project's Lean, from this source compiled into the
command, once per Lean (`LeanprofLakeBuilds.lean`). The parts of Lake's API it
uses are the same from Lean 4.27 on, but for the workspace's representation,
which changed (a `root` field, then `Workspace.Raw` with well-formedness
proofs and each package's resolved `depPkgs`): `lake_api_if` picks the
definition for the Lake it is compiled with, by whether it has a declaration.
`--githash`: the Lean commit it is built with. Exit code 1: the workspace could
not be loaded, or the build failed (Lake's messages on stderr).
-/

open Lake System

open Lean Elab Command in
/-- `lake_api_if DECL then CMD else CMD`: the first command if the Lake compiled
against has `DECL`, else the second (both are parsed, one is elaborated). -/
elab "lake_api_if " n:ident " then " a:command " else " b:command : command => do
  if (← getEnv).contains n.getId then elabCommand a else elabCommand b

/-- `p` building in `rel`, relative to its directory. -/
def withBuildDir (rel : FilePath) (p : Package) : Package :=
  { p with config := { p.config with buildDir := rel } }

/-- The path from the directory `real` to `dir`, both absolute and without
symbolic links: `..` up to their common parent, then down. -/
def relativePath (real dir : FilePath) : FilePath :=
  let a := real.components.filter (!·.isEmpty)
  let b := dir.components.filter (!·.isEmpty)
  let k := ((a.zip b).takeWhile fun (x, y) => x == y).length
  let parts := List.replicate (a.length - k) ".." ++ b.drop k
  ⟨if parts.isEmpty then "." else "/".intercalate parts⟩

lake_api_if Lake.Workspace.Raw then
/-- The workspace with each package building in `dirOf` (absolute), its resolved
dependencies (`depPkgs`, at every depth) the same packages. -/
def overrideBuildDirs (ws : Workspace) (relOf : Package → FilePath) : Workspace :=
  let set (p : Package) : Package := withBuildDir (relOf p) p
  -- the workspace's packages are acyclic: after as many rounds as packages,
  -- each one's dependencies are the rewritten packages, theirs too, and so on
  let round (prev : Array Package) : Array Package :=
    ws.packages.map fun p => { set p with depPkgs := p.depIdxs.map fun j => (prev[j]?).getD (set p) }
  let prev := (List.range ws.packages.size).foldl (fun a _ => round a) (ws.packages.map set)
  let g (p : Package) : Package := { set p with depPkgs := p.depIdxs.map fun j => (prev[j]?).getD (set p) }
  { ws with
    packages := ws.packages.map g
    packageMap := (ws.packages.map g).foldl (fun m p => m.insert p.keyName p) {}
    size_packages_pos := by simpa using ws.size_packages_pos
    packages_wsIdx := by
      intro i h
      simp only [Array.getElem_map]
      exact ws.packages_wsIdx (by simpa using h)
    depIdxs_packages := by
      intro pkg mem i imem
      obtain ⟨p, pmem, rfl⟩ := Array.mem_map.1 mem
      simpa using ws.depIdxs_packages p pmem i imem }
else
/-- The workspace with each package building in `dirOf` (absolute). -/
def overrideBuildDirs (ws : Workspace) (relOf : Package → FilePath) : Workspace :=
  let set (p : Package) : Package := withBuildDir (relOf p) p
  let pkgs := ws.packages.map set
  { ws with
    root := set ws.root
    packages := pkgs
    packageMap := pkgs.foldl (fun m p => m.insert p.keyName p) {} }

/-- `p` (absolute) without `.` and `..` components, nor repeated separators. -/
def normalize (p : FilePath) : FilePath := Id.run do
  let mut out : Array String := #[]
  for c in p.toString.splitOn "/" do
    if c.isEmpty || c == "." then continue
    if c == ".." then out := out.pop else out := out.push c
  return ⟨"/" ++ "/".intercalate out.toList⟩

/-- Whether `p` is `dir` or inside it. -/
def isUnder (p dir : FilePath) : Bool :=
  p == dir || p.toString.startsWith (dir.toString ++ "/")

/-- The directories `p` builds in, as Lake computes them (`/proj/../x` resolved
by the kernel from the real directory, so normalized from it). -/
def buildDirs (real : FilePath) (p : Package) : Array (String × FilePath) :=
  let n (d : FilePath) : FilePath :=
    -- `d` starts with the package's directory as Lake joins it
    normalize ⟨real.toString ++ (d.toString.drop p.dir.toString.length).toString⟩
  #[("buildDir", n p.buildDir), ("irDir", n p.irDir), ("binDir", n p.binDir),
    ("leanLibDir", n p.leanLibDir), ("staticLibDir", n p.staticLibDir), ("sharedLibDir", n p.sharedLibDir)]

def build (ws : Workspace) (mapFile root : FilePath) (exe : String) : IO UInt32 := do
  let mut map : Array (FilePath × FilePath) := #[]
  for line in (← IO.FS.readFile mapFile).splitOn "\n" do
    if let [u, o] := line.splitOn "\t" then map := map.push (normalize u, normalize o)
  let mut rels : Array (Nat × FilePath) := #[]
  for p in ws.packages do
    let user := normalize p.buildDir
    let some (_, o) := map.find? (·.1 == user)
      | IO.eprintln s!"leanprof-lake-builds: no build directory of leanprof's for {user}"; return 1
    rels := rels.push (p.wsIdx, relativePath (← IO.FS.realPath p.dir) o)
  -- every package is in `rels`
  let ws := overrideBuildDirs ws fun p => ((rels.find? (·.1 == p.wsIdx)).map (·.2)).getD p.config.buildDir
  -- nothing is built unless every directory Lake would write to is leanprof's
  let root := normalize root
  for p in ws.packages do
    for (what, d) in buildDirs (← IO.FS.realPath p.dir) p do
      unless isUnder d root do
        IO.eprintln s!"leanprof-lake-builds: the package in {p.dir} would build its {what} in {d}, outside {root}"
        return 1
  let target ← match parseExeTargetSpec ws exe with
    | .ok t => pure t
    | .error e => IO.eprintln s!"leanprof-lake-builds: {e}"; return 1
  -- linked again each time: what is linked in besides the objects (leanprof's
  -- runtime, `--core`'s libraries) is not among the inputs Lake records
  for f in [target.file, target.file.addExtension "trace", target.file.addExtension "hash"] do
    if ← f.pathExists then IO.FS.removeFile f
  let file : FilePath ← match ← (ws.runBuild target.fetch {}).toBaseIO with
    | .ok f => pure f
    | .error _ => return 1  -- Lake has said why
  -- where each package's `.ilean` files are (in leanprof's directories) and
  -- its sources: relative to the root package when inside it, as reported
  let rootDir ← IO.FS.realPath ws.root.dir
  let ileans ← ws.packages.mapM fun p => do
    let dir ← IO.FS.realPath p.dir
    let src := if dir == rootDir then "" else if isUnder dir rootDir then
      (relativePath rootDir dir).toString ++ "/" else dir.toString ++ "/"
    let lib := ((buildDirs dir p).find? (·.1 == "leanLibDir")).map (·.2) |>.getD p.leanLibDir
    return Lean.Json.mkObj [("lib", Lean.Json.str lib.toString), ("src", Lean.Json.str src),
      ("package", Lean.Json.str p.prettyName)]
  IO.println <| Lean.Json.compress <| Lean.Json.mkObj [
    ("exe", Lean.Json.str file.toString), ("ileans", Lean.Json.arr ileans),
    ("env", Lean.Json.arr <| ws.augmentedEnvVars.map fun (k, v) =>
      Lean.Json.arr #[Lean.Json.str k, match v with | some s => Lean.Json.str s | none => Lean.Json.null])]
  return 0

def main (args : List String) : IO UInt32 := do
  match args with
  | ["--githash"] => IO.println Lean.githash; return 0
  | sysroot :: rest =>
    let lean ← LeanInstall.get sysroot (collocated := true)
    let lakeEnv ← match ← (Env.compute (LakeInstall.ofLean lean) lean (← findElanInstall?)).toBaseIO with
      | .ok e => pure e
      | .error e => IO.eprintln s!"leanprof-lake-builds: {e}"; return 1
    let (ws?, log) ← (loadWorkspace { lakeEnv, wsDir := ← IO.currentDir }).captureLog
    let some ws := ws?
      | for e in log.entries do IO.eprintln e.message
        return 1
    match rest with
    | [] =>
      for p in ws.packages do
        IO.println <| Lean.Json.compress <| Lean.Json.mkObj [
          ("root", Lean.Json.bool (p.dir == ws.root.dir)), ("name", Lean.Json.str p.prettyName),
          ("dir", Lean.Json.str p.dir.toString), ("build_dir", Lean.Json.str p.buildDir.toString),
          ("ir_dir", Lean.Json.str p.irDir.toString), ("bin_dir", Lean.Json.str p.binDir.toString)]
      return 0
    | ["--build", map, root, exe] => build ws map root exe
    | _ => IO.eprintln "usage: leanprof-lake-builds SYSROOT [--build MAP ROOT EXE] | --githash"; return 2
  | _ => IO.eprintln "usage: leanprof-lake-builds SYSROOT [--build MAP ROOT EXE] | --githash"; return 2
