import Lean.Data.Json
import Leanprof.Contract

/-!
# Ecosystem interoperability: `leanprover/radar` JSONL & `LeanBench` JSON

1. **`leanprof export-radar`**: converts any leanprof report (`run`, `sample`,
   `measure`, `elab`, `build-memory`) or `LeanBench` JSON into `leanprover/radar`
   `measurements.jsonl` lines (`{"metric": "<category>//<name>", "value": v, "unit": u}`),
   so projects can feed exact leanprof metrics (copies, allocations, heartbeats,
   build critical path, peak RSS, Linux instructions) into continuous Radar tracking.
2. **`LeanBench` JSON comparison**: reads `alok/LeanBench` JSON files (both
   `{"results": [...]}` and top-level benchmark arrays) so `leanprof compare` and
   `leanprof report-md` can combine LeanBench's named benchmark timings with
   leanprof's exact copy and allocation checks.
-/

namespace Leanprof.Interop

open Lean System

private def str (j : Json) (k : String) : String :=
  (j.getObjVal? k >>= Json.getStr?).toOption.getD ""

private def arr (j : Json) (k : String) : Array Json :=
  (j.getObjVal? k >>= Json.getArr?).toOption.getD #[]

private def flag (j : Json) (k : String) : Bool :=
  (j.getObjVal? k >>= Json.getBool?).toOption.getD false

private def num? (j : Json) (k : String) : Option Float :=
  match j.getObjVal? k with
  | .ok (.num n) => some n.toFloat
  | _ => none

private def num (j : Json) (k : String) : Float := (num? j k).getD 0

/-- Sanitize a category or metric segment for Radar (`//` is Radar's separator). -/
def sanitizeMetric (s : String) : String :=
  (((s.replace "//" "/").replace "\n" " ").replace "\t" " ").trimAscii.toString

/-- One Radar measurement record (`measurements.jsonl`). -/
structure RadarEntry where
  metric : String
  value : Float
  unit : String := ""
  deriving Inhabited

def RadarEntry.toJson (e : RadarEntry) : Json :=
  let base : List (String × Json) := [("metric", Json.str e.metric), ("value", Lean.toJson e.value)]
  Json.mkObj (if e.unit.isEmpty then base else base ++ [("unit", Json.str e.unit)])

/-- Is `j` a `LeanBench` JSON output (`{"results": [{"name": ..., "mean_ns": ...}]}` or
a top-level array of benchmark records with `name` and `mean_ns`)? -/
def isLeanBenchJson (j : Json) : Bool :=
  let xs := match j with
    | .arr a => a
    | .obj _ => arr j "results"
    | _ => #[]
  !xs.isEmpty && xs.all fun e =>
    !(str e "name").isEmpty && (num? e "mean_ns").isSome

/-- One benchmark record parsed from a `LeanBench` JSON file. -/
structure BenchRow where
  name : String
  suite : String := ""
  meanNs : Float := 0
  medianNs : Option Float := none
  minNs : Option Float := none
  maxNs : Option Float := none
  stddevNs : Option Float := none
  samples : Nat := 0
  deriving Inhabited

def BenchRow.fullName (b : BenchRow) : String :=
  if b.suite.isEmpty || b.name.startsWith (b.suite ++ "/") || b.name.startsWith (b.suite ++ ".") then b.name
  else s!"{b.suite}/{b.name}"

def parseLeanBench (j : Json) : Array BenchRow :=
  let xs := match j with
    | .arr a => a
    | .obj _ => arr j "results"
    | _ => #[]
  xs.filterMap fun e => do
    let name := str e "name"
    guard (!name.isEmpty)
    let meanNs ← num? e "mean_ns"
    return {
      name, suite := str e "suite", meanNs,
      medianNs := num? e "median_ns",
      minNs := num? e "min_ns",
      maxNs := num? e "max_ns",
      stddevNs := num? e "stddev_ns",
      samples := (e.getObjValAs? Nat "samples").toOption.getD 0 }

/-- Detect report kind (`build-memory`, `measure`, `elab`, `leanbench`, `sample`, `run`). -/
def reportKind (j : Json) : String :=
  if isLeanBenchJson j then "leanbench"
  else if str j "kind" == "build-memory" then "build-memory"
  else if str j "leanprof" == "measure" then "measure"
  else if flag j "elab" then "elab"
  else if flag j "sampled" then "sample"
  else "run"

/-- Convert any supported leanprof or LeanBench JSON document into Radar JSONL entries. -/
def toRadarEntries (prefix_ : String) (j : Json) (topScopes : Nat := 20) : Array RadarEntry := Id.run do
  let pfx := if prefix_.isEmpty then "" else sanitizeMetric prefix_ ++ "/"
  let mk (cat sub : String) (v : Float) (unit : String := "") : RadarEntry :=
    { metric := s!"{pfx}{sanitizeMetric cat}//{sanitizeMetric sub}", value := v, unit }
  let mut out : Array RadarEntry := #[]
  match reportKind j with
  | "leanbench" =>
    for b in parseLeanBench j do
      let cat := s!"bench/{b.fullName}"
      out := out.push (mk cat "wall-clock" (b.meanNs / 1e9) "s")
      if let some med := b.medianNs then
        out := out.push (mk cat "median" (med / 1e9) "s")
  | "measure" =>
    let cmd := (arr j "command").map (fun x => x.getStr?.toOption.getD "")
    let cat := if cmd.isEmpty then "measure" else s!"measure/{cmd[0]!}"
    let timeJ := j.getObjValD "time_ns"
    out := out.push (mk cat "wall-clock" (num timeJ "median" / 1e9) "s")
    if let some mn := num? timeJ "mean" then
      out := out.push (mk cat "wall-clock-mean" (mn / 1e9) "s")
    out := out.push (mk cat "copies" (num j "copies_total") "count")
    if let some a := num? j "allocs_total" then
      out := out.push (mk cat "allocations" a "count")
    if let some ab := num? j "alloc_bytes_total" then
      out := out.push (mk cat "alloc-bytes" ab "B")
    if let some hb := num? j "heartbeats_total" then
      out := out.push (mk cat "heartbeats" hb "hb")
    let hw := j.getObjValD "hardware"
    if let some ins := num? hw "instructions_median" then
      out := out.push (mk cat "instructions" ins "instructions")
    if let some cyc := num? hw "cycles_median" then
      out := out.push (mk cat "cycles" cyc "cycles")
  | "elab" =>
    let hb := str j "unit" == "heartbeats"
    let u := if hb then "hb" else "s"
    let scale := if hb then 1.0 else 1e-9
    -- `total`: the files' costs added up (not a wall-clock time), in the report's `unit`
    out := out.push (mk "compile" (if hb then "heartbeats" else "total") (num j "total" * scale) u)
    for f in (arr j "files").toList.take topScopes do
      let mod := str f "module"
      let cat := s!"compile/{if mod.isEmpty then str f "file" else mod}"
      out := out.push (mk cat (if hb then "heartbeats" else "total") (num f "total" * scale) u)
      if let some w := num? f "wall_ns" then
        if w > 0 then out := out.push (mk cat "wall-clock" (w / 1e9) "s")
  | "build-memory" =>
    let bt := j.getObjValD "build_timing"
    if let some w := num? bt "wall_ms" then
      out := out.push (mk "build" "wall-clock" (w / 1000.0) "s")
    if let some w := num? bt "total_work_ms" then
      out := out.push (mk "build" "total-work" (w / 1000.0) "s")
    if let some c := num? bt "critical_path_ms" then
      out := out.push (mk "build" "critical-path" (c / 1000.0) "s")
    let cp := j.getObjValD "concurrent_peak"
    if let some s := num? cp "sum_of_peaks" then
      out := out.push (mk "build" "concurrent-peak-rss" s "B")
    out := out.push (mk "build" "max-concurrent" (num j "max_concurrent") "count")
    for m in (arr j "modules").toList.take topScopes do
      let cat := s!"build/{str m "module"}"
      out := out.push (mk cat "maxrss" (num m "peak_rss") "B")
      if let some pv := num? m "private_peak" then
        out := out.push (mk cat "private-peak" pv "B")
      out := out.push (mk cat "wall-clock" (num m "wall_ms" / 1000.0) "s")
  | _ => -- "run" or "sample"
    out := out.push (mk "run" "wall-clock" (num j "wall_ns" / 1e9) "s")
    let copies := arr j "copies"
    let totalCopies := copies.foldl (fun a c => a + num c "copies") 0
    let totalCopyBytes := copies.foldl (fun a c => a + num c "bytes") 0
    out := out.push (mk "run" "copies" totalCopies "count")
    if totalCopyBytes > 0 then
      out := out.push (mk "run" "copy-bytes" totalCopyBytes "B")
    let allocs := arr j "allocations"
    if !allocs.isEmpty then
      out := out.push (mk "run" "allocations" (allocs.foldl (fun a x => a + num x "allocs") 0) "count")
      out := out.push (mk "run" "alloc-bytes" (allocs.foldl (fun a x => a + num x "bytes") 0) "B")
    let mem := j.getObjValD "memory"
    if let some rss := num? mem "peak_rss" then
      if rss > 0 then out := out.push (mk "run" "maxrss" rss "B")
    let reuse := arr j "reuse"
    if !reuse.isEmpty then
      out := out.push (mk "run" "reuse-failures" (reuse.foldl (fun a x => a + num x "failures") 0) "count")
    let closures := arr j "closures"
    if !closures.isEmpty then
      out := out.push (mk "run" "closure-applies" (closures.foldl (fun a x => a + num x "applications") 0) "count")
    for sc in (arr j "scopes").toList.take topScopes do
      let nm := str sc "name"
      if !nm.isEmpty then
        out := out.push (mk s!"scope/{nm}" "wall-clock" (num sc "total_ns" / 1e9) "s")
  return out

def formatRadarJsonl (entries : Array RadarEntry) : String :=
  "\n".intercalate (entries.toList.map fun e => e.toJson.compress) ++ (if entries.isEmpty then "" else "\n")

/-- Per-benchmark comparison row between two `LeanBench` JSON files. -/
structure BenchDiff where
  name : String
  baseNs : Float
  newNs : Float
  pct : Float
  status : String  -- "regression", "faster", "same", "new", "gone"
  deriving Inhabited

/-- Compare two `LeanBench` JSON outputs at `thresholdPct` (default 5%) and `minNs` (default 1000 ns). -/
def compareLeanBench (base new_ : Json) (thresholdPct : Float := 5.0) (minNs : Float := 1000.0) :
    Array BenchDiff × Bool := Id.run do
  let bs := parseLeanBench base
  let ns := parseLeanBench new_
  let bMap := bs.foldl (fun m r => m.insert r.fullName r) ({} : Std.HashMap String BenchRow)
  let nMap := ns.foldl (fun m r => m.insert r.fullName r) ({} : Std.HashMap String BenchRow)
  let mut keys : Array String := #[]
  for r in bs do if !keys.contains r.fullName then keys := keys.push r.fullName
  for r in ns do if !keys.contains r.fullName then keys := keys.push r.fullName
  let mut diffs : Array BenchDiff := #[]
  let mut regressed := false
  for k in keys do
    match bMap.get? k, nMap.get? k with
    | some b, some n =>
      let bv := b.medianNs.getD b.meanNs
      let nv := n.medianNs.getD n.meanNs
      let delta := nv - bv
      let pct := if bv > 0 then (delta / bv) * 100.0 else 0.0
      let st :=
        if delta ≥ minNs && pct ≥ thresholdPct then "regression"
        else if delta ≤ -minNs && pct ≤ -thresholdPct then "faster"
        else "same"
      if st == "regression" then regressed := true
      diffs := diffs.push { name := k, baseNs := bv, newNs := nv, pct, status := st }
    | none, some n =>
      diffs := diffs.push { name := k, baseNs := 0, newNs := n.medianNs.getD n.meanNs, pct := 0, status := "new" }
    | some b, none =>
      diffs := diffs.push { name := k, baseNs := b.medianNs.getD b.meanNs, newNs := 0, pct := 0, status := "gone" }
    | none, none => pure ()
  let rank (s : String) : Nat := match s with
    | "regression" => 0 | "faster" => 1 | "new" => 2 | "gone" => 3 | _ => 4
  let sorted := diffs.qsort fun a b =>
    rank a.status < rank b.status || (rank a.status == rank b.status && a.pct.abs > b.pct.abs)
  return (sorted, regressed)

def fmtNsShort (ns : Float) : String :=
  let f2 (x : Float) : String :=
    let v := (x.abs * 100).round.toUInt64.toNat
    let frac := v % 100
    s!"{if x < 0 && v > 0 then "-" else ""}{v / 100}.{if frac < 10 then "0" else ""}{frac}"
  if ns ≥ 1e9 then s!"{f2 (ns / 1e9)} s"
  else if ns ≥ 1e6 then s!"{f2 (ns / 1e6)} ms"
  else if ns ≥ 1e3 then s!"{f2 (ns / 1e3)} µs"
  else s!"{f2 ns} ns"

def formatLeanBenchCompare (diffs : Array BenchDiff) (thresholdPct : Float) : String := Id.run do
  let f2 (x : Float) : String :=
    let v := (x.abs * 100).round.toUInt64.toNat
    let frac := v % 100
    s!"{if x < 0 && v > 0 then "-" else ""}{v / 100}.{if frac < 10 then "0" else ""}{frac}"
  let mut lines := #[s!"leanprof compare (LeanBench): {diffs.size} benchmarks (threshold {f2 thresholdPct}%)"]
  for d in diffs do
    let sign := if d.pct > 0 then "+" else ""
    let chg := if d.status == "new" then "new" else if d.status == "gone" then "gone" else s!"{sign}{f2 d.pct}%"
    lines := lines.push s!"  [{d.status}] {d.name}: {fmtNsShort d.baseNs} -> {fmtNsShort d.newNs} ({chg})"
  return "\n".intercalate lines.toList

def leanBenchMarkdown (diffs : Array BenchDiff) (thresholdPct : Float) : String := Id.run do
  let f2 (x : Float) : String :=
    let v := (x.abs * 100).round.toUInt64.toNat
    let frac := v % 100
    s!"{if x < 0 && v > 0 then "-" else ""}{v / 100}.{if frac < 10 then "0" else ""}{frac}"
  let regs := diffs.filter (·.status == "regression")
  let mut lines := #[
    s!"### LeanBench benchmarks ({diffs.size} total, {regs.size} regressions at ≥{f2 thresholdPct}%)",
    "",
    "| benchmark | base | new | change | status |",
    "|---|---:|---:|---:|---|"]
  for d in diffs do
    let sign := if d.pct > 0 then "+" else ""
    let chg := if d.status == "new" then "new" else if d.status == "gone" then "gone" else s!"{sign}{f2 d.pct}%"
    lines := lines.push s!"| `{d.name}` | {fmtNsShort d.baseNs} | {fmtNsShort d.newNs} | {chg} | {d.status} |"
  return "\n".intercalate lines.toList

/-- `leanprof export-radar [--prefix NAME] [--top N] [--out FILE] [REPORT.json...]` -/
def exportRadarCmd (argv : List String) : IO UInt32 := do
  let mut prefix_ := ""
  let mut outPath : Option String := none
  let mut top := 20
  let mut files : Array String := #[]
  let mut args := argv
  while !args.isEmpty do
    match args with
    | [] => break
    | "--prefix" :: v :: rest => prefix_ := v; args := rest
    | "--out" :: f :: rest | "-o" :: f :: rest => outPath := some f; args := rest
    | "--top" :: v :: rest =>
      match v.toNat? with
      | some n => top := n; args := rest
      | none => throw <| IO.userError s!"--top needs a number, not {v}"
    | a :: rest =>
      if a.startsWith "-" then
        throw <| IO.userError s!"unknown option {a}\nusage: leanprof export-radar [--prefix NAME] [--top N] [--out FILE] [REPORT.json...]"
      files := files.push a
      args := rest
  let dir : FilePath := ".lake" / "leanprof"
  let targets ← if !files.isEmpty then pure files else
    (#["report.json", "elab.json", "measure.json", "build-memory.json"] : Array String).filterMapM fun (f : String) => do
      return if ← (dir / f).pathExists then some (dir / f).toString else none
  if targets.isEmpty then
    throw <| IO.userError s!"no reports found in {dir}; pass REPORT.json files or run leanprof first"
  let mut all : Array RadarEntry := #[]
  for f in targets do
    let j ← match Json.parse (← IO.FS.readFile f) with
      | .ok j => pure j
      | .error e => throw <| IO.userError s!"{f}: not JSON ({e})"
    -- an elab report of an earlier version, in the current one's fields
    let j ← IO.ofExcept (Leanprof.Contract.upgradeReport j |>.mapError (s!"{f}: " ++ ·))
    all := all ++ toRadarEntries prefix_ j top
  let text := formatRadarJsonl all
  match outPath with
  | some p =>
    if let some d := (p : FilePath).parent then
      if !d.toString.isEmpty then IO.FS.createDirAll d
    IO.FS.writeFile p text
    IO.eprintln s!"leanprof export-radar: wrote {all.size} measurements to {p}"
  | none =>
    IO.print text
  return 0

end Leanprof.Interop
