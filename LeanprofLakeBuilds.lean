import Lean.Data.Json
import LeanprofElabRange

/-!
# Where each package of a workspace builds, as Lake says; and instrumented builds elsewhere

A package's `buildDir` is configured, and so are the directories under it
(`leanLibDir`, `binDir`, `irDir`, ...): nothing `lake env` prints names it.
`leanprof-lake-builds` (LeanprofLakeHelper.lean) loads the workspace with the
project's Lake and prints each package's directories (`query`), or builds an
executable with every package building in leanprof's own directories
(`--build`, `parseBuilt`); leanprof builds it with the project's Lean, from the
source compiled in here, the first time it is needed for that Lean (in about
a second), and keeps it in `cacheDir`.
-/

open System Lean

namespace Leanprof.LakeBuilds

/-- `leanprof-lake-builds`'s source (the lakefile's `needs` rebuilds this module when it changes). -/
def helperSource : String := include_str "LeanprofLakeHelper.lean"

def helper : Leanprof.Elab.Helper :=
  { exe := "leanprof-lake-builds" ++ (if System.Platform.isWindows then ".exe" else ""),
    source := helperSource, sourceFile := "LeanprofLakeHelper.lean", libs := #["Lake_shared"],
    cacheSubdir := "lake-builds" }

/-- A package's build directory (its `buildDir`, absolute), where Lake puts
its compiled objects; `root`: the root package's. -/
structure PackageBuild where
  dir : FilePath
  /-- Its binary directory (absolute), where Lake puts its executables. -/
  bin : FilePath
  root : Bool
  /-- The package's name (`leanprof` for leanprof, wherever it comes from). -/
  name : String := ""
  deriving Inhabited, BEq, Repr

/-- `p` (absolute) without `.` and `..` components, nor repeated separators:
Lake joins a path dependency's directory as written (`/proj/../dep`). -/
def normalize (p : FilePath) : FilePath := Id.run do
  let mut out : Array String := #[]
  for c in p.toString.splitOn "/" do
    if c.isEmpty || c == "." then continue
    if c == ".." then out := out.pop else out := out.push c
  return ⟨"/" ++ "/".intercalate out.toList⟩

/-- The packages in what `leanprof-lake-builds` prints (one JSON object per
line), root first. A package whose objects (`ir_dir`) are outside its
`buildDir` is refused: leanprof copies and scans a package's `buildDir`; so is
one building in its own directory (whose copy would be the whole package). -/
def parse (out : String) : Except String (Array PackageBuild) := do
  let mut pkgs : Array PackageBuild := #[]
  for line in out.splitOn "\n" do
    if line.trimAscii.isEmpty then continue
    let j ← Json.parse line
    let path (k : String) : Except String FilePath := do
      let p : FilePath := ← j.getObjValAs? String k
      unless p.isAbsolute do throw s!"leanprof-lake-builds: {k} {p} is not absolute"
      return normalize p
    let dir ← path "build_dir"
    let ir ← path "ir_dir"
    let pkg ← path "dir"
    unless ir == dir || ir.toString.startsWith (dir.toString ++ "/") do
      throw s!"the package in {pkg} compiles its objects in {ir}, outside its build directory {dir}: leanprof copies and scans a package's build directory only"
    if dir == pkg || (dir.components.length ≤ 2) then
      throw s!"the package in {pkg} builds in {dir}: leanprof does not copy or scan a whole package directory"
    let root ← j.getObjValAs? Bool "root"
    let name ← j.getObjValAs? String "name"
    pkgs := pkgs.push { dir, bin := ← path "bin_dir", root, name }
  unless pkgs.any (·.root) do throw "leanprof-lake-builds names no root package"
  return pkgs.filter (·.root) ++ pkgs.filter (!·.root)

/-- `leanprof-lake-builds` for the Lean at `sysroot`: built the first time it is
needed for that Lean (`Helper.build`), kept in `cacheDir`. -/
def findHelper (sysroot : FilePath) : IO FilePath := do
  let lean := sysroot / "bin" / ("lean" ++ (if System.Platform.isWindows then ".exe" else ""))
  let some commit ← Leanprof.Elab.githashOf lean.toString
    | throw <| IO.userError s!"{lean} does not run: leanprof asks the project's Lake where each package builds"
  let dir ← helper.cachedDir sysroot commit
  let cached := dir / helper.exe
  if ← cached.pathExists then return cached
  if (← IO.getEnv "LEANPROF_QUIET").isNone then
    IO.eprintln s!"leanprof: building leanprof-lake-builds for the project's Lean (once; kept in {dir})"
  match ← helper.build sysroot commit dir with
  | .ok p => return p
  | .error e =>
    throw <| IO.userError <| "leanprof asks the project's Lake where each package builds, with a program " ++
      s!"it builds for the project's Lean, and building it failed: {e}"

/-- What `leanprof-lake-builds --build` built: the executable, and the
environment `lake exe` would run it with (that of the workspace building in
leanprof's directories). -/
structure Built where
  exe : FilePath
  env : Array (String × Option String)
  /-- Each package's `.ilean` directory (leanprof's), its sources' directory
  (relative to the root package's when inside it, `""` for the root package's
  own, else absolute, ending in `/`), and its name. -/
  ileans : Array (FilePath × String × String) := #[]

/-- `leanprof-lake-builds --build`'s output: one JSON object, on its last line. -/
def parseBuilt (out : String) : Except String Built := do
  let line := ((out.splitOn "\n").filter (!·.trimAscii.isEmpty)).getLastD ""
  let j ← Json.parse line
  let exe : String ← j.getObjValAs? String "exe"
  let env ← (← j.getObjValAs? (Array Json) "env").mapM fun e => do
    let k : String ← (← e.getArrVal? 0).getStr?
    let v := ((e.getArrVal? 1).toOption.bind (·.getStr?.toOption))
    pure (k, v)
  let ileans ← (← j.getObjValAs? (Array Json) "ileans").mapM fun e => do
    let lib : String ← e.getObjValAs? String "lib"
    let src : String ← e.getObjValAs? String "src"
    let pkg : String ← e.getObjValAs? String "package"
    pure ((lib : FilePath), src, pkg)
  return { exe, env, ileans }

/-- Each package of the workspace in the current directory and where it builds,
root first, as the project's Lake (Lean at `sysroot`) reports it. -/
def query (sysroot : FilePath) : IO (Array PackageBuild) := do
  let helper ← findHelper sysroot
  let out ← IO.Process.output {
    cmd := helper.toString, args := #[sysroot.toString], stdin := .null,
    env := #[("LEAN_PATH", none), ("LEAN_SYSROOT", some sysroot.toString)] }
  if out.exitCode != 0 then
    throw <| IO.userError s!"Lake could not load the workspace (leanprof-lake-builds, exit code {out.exitCode}): {out.stderr.trimAscii}"
  match parse out.stdout with
  | .ok bs => return bs
  | .error e => throw <| IO.userError e

end Leanprof.LakeBuilds
