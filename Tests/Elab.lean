import LeanprofElab
import LeanprofLakeBuilds

/-! Tests of `leanprof elab`'s trace reading (LeanprofElab.lean), on traces in
the format `lean --json -Dtrace.profiler=true` prints. -/

open Leanprof.Elab

namespace Tests.Elab

/-- An `isDefEq` that unfolds `Foo.bar` (and inside that, `Foo.bar` again and
`Foo.baz`), an instance tried, and a simp rewrite after its unification. -/
def sample : String := "[Elab.command] [0.010000] ✅️ theorem t : x = y := by simp
  [Meta.isDefEq] [0.006000] ✅️ Foo.bar 1 =?= 2
    [Meta.isDefEq.delta.unfoldLeft] Foo.bar
    [Meta.isDefEq] [0.005000] ✅️ Foo.baz 1 =?= 2
      [Meta.isDefEq.delta.unfoldLeft] Foo.bar
      [Meta.isDefEq] [0.001000] ✅️ 1 =?= 2
      [Meta.isDefEq.delta.unfoldRight] Foo.baz
      [Meta.isDefEq] [0.002000] ✅️ 3 =?= 2
  [Meta.synthInstance.apply] [0.001500] ✅️ apply @instAddNat to Add Nat
  [Meta.isDefEq] [0.000700] ✅️ ?a + ?b =?= x + y
  [Meta.Tactic.simp.rewrite] Nat.add_comm:1000:
        x + y
      ==>
        y + x
  [Meta.whnf] [0.000300] ✅️ Non-easy whnf: ?n + ?m = ?m + ?n"

def diag : String := "[diag] Diagnostics
  [reduction] unfolded declarations (max: 5, num: 2):
    [reduction] Foo.bar ↦ 5
    [reduction] outParam ↦ 2
  [kernel] unfolded declarations (max: 9, num: 1):
    [kernel] Nat.rec ↦ 9
  use `set_option diagnostics.threshold <num>` to control threshold for reporting counters"

def simpDiag : String := "[simp] Diagnostics
  [simp] used theorems (max: 1, num: 1):
    [simp] eq_self ↦ 1
  [simp] tried theorems (max: 3, num: 2):
    [simp] Nat.add_comm ↦ 3, succeeded: 1
    [simp] Nat.add_eq_left ↦ 2 ❌️
  use `set_option diagnostics.threshold <num>` to control threshold for reporting counters"

def near (x y : Float) : Bool := (x - y).abs < 1e-9

/-- A trace of `4 * n` operations in one message, as one declaration's trace
can be: `isDefEq` checks whose descriptions need JSON escapes (quotes,
backslashes, tabs, control characters), unfolds, and steps with long
descriptions that are never reported. -/
def bigTrace (n : Nat) : String := Id.run do
  let long := String.ofList (List.replicate 300 'x')
  let mut s := "[Elab.command] [90000000] ✅️ def big : String := \"q\\\\\""
  for i in [0:n] do
    s := s ++ s!"\n  [Meta.isDefEq] [{100 + i % 7}] ✅️ f{i % 50} ?m.{i} \"x\"\t=?= g «α» \\ \x01 y"
    s := s ++ s!"\n    [Meta.isDefEq.delta.unfoldLeft] Foo.f{i % 13}"
    s := s ++ s!"\n    [Meta.isDefEq] [{40 + i % 3}] ✅️ a =?= b"
    s := s ++ s!"\n  [Elab.app] [20] ✅️ {long}"
  return s

/-- What the report is made of, to compare two accumulators. -/
def summary (a : Acc) : String :=
  let sorted (xs : Array String) := (xs.qsort (· < ·)).toList
  toString (a.grand, sorted (a.byClass.toArray.map fun (k, x) => s!"{k} {x}"),
    sorted (a.ops.toArray.map fun ((c, t), o) => s!"{c} {t} {o.count} {o.total} {o.maxOne} {o.firstAt}"),
    sorted (a.consts.toArray.map fun (k, c) => s!"{k} {c.kind} {c.cost} {c.count} {c.sites.size} {sorted (c.diag.toArray.map toString)}"),
    sorted (a.lines.toArray.map fun (k, c) => s!"{k} {c.total} {c.elaboration} {c.name} {c.top} {c.consts.size}"))

/-- A heartbeat report of version 3, whose `*_ns` fields held heartbeats (issue #7). -/
def v3 : Lean.Json := Lean.Json.parse ("{\"version\":3,\"elab\":true,\"unit\":\"heartbeats\",\"wall_ns\":5000," ++
  "\"scopes\":[{\"name\":\"theorem t\",\"pos\":\"F.lean:1\",\"total_ns\":5000,\"elab_ns\":4000," ++
  "\"kernel_ns\":1000,\"compile_ns\":0,\"lint_ns\":0,\"seq\":0,\"top\":[{\"op\":\"simp\",\"amount\":300}]}]," ++
  "\"files\":[{\"file\":\"F.lean\",\"total_ns\":5000,\"elab_ns\":4000,\"kernel_ns\":1000,\"compile_ns\":0," ++
  "\"lint_ns\":0,\"wall_ns\":2000000000}]," ++
  -- what version 3 gained late (`seq`, `tc_tree`, `--two-pass`): read the same way
  "\"tc_tree\":{\"n\":\"type-class synthesis\",\"v\":10,\"fv\":2,\"calls\":1,\"fails\":0}," ++
  "\"two_pass\":{\"enabled\":true,\"pass1_files\":1,\"pass2_files\":[\"F.lean\"],\"pass1_ns\":7,\"pass2_ns\":9," ++
  "\"pass1_ranking\":[{\"pos\":\"F.lean:1\",\"name\":\"theorem t\",\"total_ns\":5000}]}}") |>.toOption.get!

open Leanprof.Contract in
/-- Reports of other versions: version 3 read under version 4's names, version 4 as is,
anything else refused with a message that says what to do. -/
def upgrade (check : String → Bool → String → StateT Nat IO Unit) : StateT Nat IO Unit := do
  let n (j : Lean.Json) (k : String) : Option Nat := (j.getObjValAs? Nat k).toOption
  let keys (j : Lean.Json) : List String := match j with
    | .obj kvs => kvs.toArray.toList.map (·.1)
    | _ => []
  match upgradeReport v3 with
  | .error e => check "elab: a version-3 report is read" false e
  | .ok j =>
    let s := ((j.getObjValAs? (Array Lean.Json) "scopes").toOption.getD #[])[0]!
    let f := ((j.getObjValAs? (Array Lean.Json) "files").toOption.getD #[])[0]!
    let top := ((s.getObjValAs? (Array Lean.Json) "top").toOption.getD #[])[0]!
    check "elab: a version-3 report is read under version 4's names, nothing left in a *_ns field but nanoseconds"
      (n j "version" == some elabReportVersion && n j "total" == some 5000 && n s "total" == some 5000 &&
        n s "elab" == some 4000 && n s "kernel" == some 1000 && n f "total" == some 5000 && n f "elab" == some 4000 &&
        n f "wall_ns" == some 2000000000 && n top "amount" == some 300 &&
        (keys j ++ keys s ++ keys f).all (fun k => !k.endsWith "_ns" || k == "wall_ns") && !(keys j).contains "wall_ns" &&
        (j.getObjVal? "schema").toOption == some (schema "elab" elabSchemaVersion))
      j.compress
    let tp := (j.getObjVal? "two_pass").toOption.getD .null
    let rank := ((tp.getObjValAs? (Array Lean.Json) "pass1_ranking").toOption.getD #[])[0]!
    let tc := (j.getObjVal? "tc_tree").toOption.getD .null
    check "elab: a version-3 report's `seq`, `tc_tree` and `--two-pass` ranking are read, the ranking's cost as `total`"
      (n s "seq" == some 0 && n tc "v" == some 10 && n tc "fv" == some 2 && n rank "total" == some 5000 &&
        !(keys rank).contains "total_ns" && n tp "pass1_ns" == some 7 && n tp "pass2_ns" == some 9)
      j.compress
    check "elab: a version-4 report is read as it is" (match upgradeReport j with | .ok k => k == j | .error _ => false) ""
  let refused (v : Nat) (says : String) : Bool := match upgradeReport (v3.setObjVal! "version" (Lean.toJson v)) with
    | .error e => (e.splitOn says).length > 1
    | .ok _ => false
  check "elab: a report newer than this leanprof is refused, saying to update"
    (refused (elabReportVersion + 1) "update leanprof") ""
  check "elab: a report older than version 3 is refused, saying to profile again" (refused 2 "profile again") ""
  check "elab: reports of other commands are not touched"
    (let run := Lean.Json.mkObj [("version", Lean.toJson 3), ("wall_ns", Lean.toJson 7)]
     match upgradeReport run with | .ok k => k == run | .error _ => false) ""

def run (check : String → Bool → String → StateT Nat IO Unit) : StateT Nat IO Unit := do
  let nodes := parseTrace sample
  check "elab: untimed unfold and simp lines are part of the tree"
    (nodes.size == 12 && nodes[2]!.cls == "Meta.isDefEq.delta.unfoldLeft" && !nodes[2]!.timed &&
      nodes[2]!.parent == some 1) s!"nodes={nodes.size}"
  check "elab: a description that looks like a timed line is not one"
    ((traceLine "      [x] [6] ++ xs").isNone && (traceLine "  [Meta.whnf] [0.5] ✅️ e").isSome) ""
  check "elab: a simp rewrite's description is one node" (nodes[10]!.text.startsWith "Nat.add_comm:1000:") ""
  let at_ := attributions nodes
  let cost (n : String) : Float := at_.foldl (fun s (c, _, x) => if c == n then s + x.getD 0 else s) 0
  let times (n : String) : Nat := (at_.filter (·.1 == n)).size
  -- unfolding Foo.bar costs the comparison after it (5 ms); its nested unfold of
  -- Foo.bar is counted but not charged again
  check "elab: an unfold is charged the comparison after it, once per nest"
    (near (cost "Foo.bar") 0.005 && times "Foo.bar" == 2) s!"cost={cost "Foo.bar"} times={times "Foo.bar"}"
  check "elab: a nested unfold of another constant is charged too" (near (cost "Foo.baz") 0.002)
    s!"cost={cost "Foo.baz"}"
  check "elab: an instance tried is charged its attempt" (near (cost "instAddNat") 0.0015) ""
  check "elab: a simp rewrite is charged the unification before it" (near (cost "Nat.add_comm") 0.0007)
    s!"cost={cost "Nat.add_comm"}"
  check "elab: whnf of notation names no constant" ((at_.filter (·.2.1 == "whnf")).isEmpty) ""
  let d := parseDiag diag
  check "elab: diagnostics counts" (d == #[("Foo.bar", "unfolds", 5), ("outParam", "unfolds", 2), ("Nat.rec", "kernel", 9)])
    s!"{d}"
  let s := parseDiag simpDiag
  check "elab: simp diagnostics, with failures"
    (s == #[("eq_self", "simp_used", 1), ("Nat.add_comm", "simp_tried", 3), ("Nat.add_comm", "simp_failed", 2),
      ("Nat.add_eq_left", "simp_tried", 2), ("Nat.add_eq_left", "simp_failed", 2)]) s!"{s}"
  check "elab: diagnostics messages are recognized" (isDiagMessage diag && isDiagMessage simpDiag && !isDiagMessage sample) ""
  check "elab: module globs" (globMatch "Batteries.Data.*".toList "Batteries.Data.List.Lemmas".toList &&
    !globMatch "Batteries.Data.*".toList "Batteries.Tactic.Alias".toList && globMatch "*Lemmas".toList "A.Lemmas".toList) ""
  check "elab: private and numeric names" (parseName "_private.Foo.0.Foo.bar" == .str (.str (.num (.str (.str .anonymous "_private") "Foo") 0) "Foo") "bar" &&
    userName "_private.Foo.0.Foo.bar" == "Foo.bar" && parseName "«a.b».c" == .str (.str .anonymous "a.b") "c") ""
  let src := #["theorem t : True := by", "  simp [foo,  bar]", "  omega"].map squash
  check "elab: tactics are found in the source by their text"
    (findTactic src "simp [foo, bar]" 1 == some 2 && findTactic src "omega" 2 == some 3 && findTactic src "decide" 1 == none) ""
  -- never in comments (concrete: `simp` placed at a comment saying "simply"); a
  -- description `pp.oneline` cut is matched by its first line
  let src2 := (codeOnly #["theorem t : True := by", "  -- this simply works", "  /- first a doc",
    "     with simp -/", "  first", "  | simp", "  | omega"]).map squash
  check "elab: tactics are not found in comments"
    (findTactic src2 "simp" 1 == some 6 && findTactic src2 "first [...]" 1 == some 5) s!"{src2}"
  -- `theorem Foo.bar` is elaborated as `namespace Foo theorem bar end`: Lean traces the
  -- inner command, then the outer one (including the inner's time) at the same position
  let msg (data : String) (col : Nat) : Lean.Json := Lean.Json.mkObj [("data", .str data),
    ("pos", Lean.Json.mkObj [("line", (3 : Nat)), ("column", col)])]
  let a := ({} : Acc).addMessage "F.lean" 1 (msg "[Elab.command] [100] ✅️ theorem bar : True := trivial" 0)
  let a := a.addMessage "F.lean" 1 (msg "[Elab.command] [104] ✅️ theorem Foo.bar : True := trivial" 0)
  let a := a.addMessage "F.lean" 1 (msg "[Elab.command] [7] ✅️ def c := 1" 30)
  check "elab: a command and the command it expands into are not counted twice"
    (near a.grand 111 && near ((a.lines.get? "F.lean:3").map (·.total) |>.getD 0) 111) s!"grand={a.grand}"
  -- issue #8: kernel work inside elaboration (`decide +kernel`) is kernel work in the
  -- columns, as in the kinds view; the compiler's column has what runs under it; an
  -- `Elab.async` task's own time is elaboration in both
  let k := ({ files := #[("F.lean", {})] } : Acc).addMessage "F.lean" 1
    (msg "[Elab.command] [1000] ✅️ theorem big : 2 + 2 = 4 := by decide +kernel\n  [Elab.step] [900] ✅️ decide +kernel\n    [Meta.whnf] [100] ✅️ x\n    [Kernel] [700] ✅️ typechecking declarations [_proof_1]" 0)
  let k := k.addMessage "F.lean" 1 (msg "[Elab.async] [60] ✅️ big\n  [Kernel] [50] ✅️ typechecking declarations [big]" 0)
  let k := k.addMessage "F.lean" 1 (msg "[Elab.async] [300] ✅️ compiling\n  [Compiler] [250] ✅️ compiler\n    [Compiler.simp] [100] ✅️ simp\n    [Meta.whnf] [40] ✅️ y\n  [Meta.isDefEq] [20] ✅️ z" 0)
  let line := (k.lines.get? "F.lean:3").getD {}
  let file := (k.files[0]?.map (·.2)).getD {}
  check "elab: the kernel column is the Kernel kind, kernel work inside a tactic included"
    (near line.kernel 750 && near file.kernel 750 && near (k.byClass.getD "Kernel" 0) 750) s!"line={line.kernel} file={file.kernel}"
  check "elab: the compiler column is its passes and what they run"
    (near line.compile 250 && near file.compile 250 && near ((k.byClass.getD "Compiler" 0) + (k.byClass.getD "Compiler.simp" 0)) 210)
    s!"compile={line.compile}"
  check "elab: the phases add up to the total"
    (near (line.elaboration + line.kernel + line.compile + line.lint) line.total && near line.total 1360 &&
      near (file.elaboration + file.kernel + file.compile + file.lint) file.total && near line.elaboration 360)
    s!"{line.elaboration} {line.kernel} {line.compile} {line.lint} {line.total}"
  -- exact source ranges: the driver's source nodes (a tactic sequence, a tactic whose
  -- macro expansion has its range, a term nested on the same line)
  check "elab: a source node's description"
    (parseSrcRange "@12:3-12:40 Lean.Parser.Tactic.simp | simp [a | b]" ==
      some { range := "12:3-12:40", line := 12, kind := "Lean.Parser.Tactic.simp", text := "simp [a | b]" } &&
     parseSrcRange "omega" == none && shortKind "Lean.Parser.Tactic.omega" == "omega") ""
  -- the driver for another Lean is built from the source compiled into the command,
  -- linked against that Lean's core shared libraries, kept by commit, source and Lean directory
  if let some disk ← (try some <$> IO.FS.readFile "LeanprofElabDriver.lean" catch _ => pure none) then
    check "elab: the driver source compiled into the command is LeanprofElabDriver.lean" (driverSource == disk) ""
  let flags ← sharedLibFlags ((← Lean.findSysroot) / "lib" / "lean")
  check "elab: a driver is linked against Lean's core shared libraries"
    (flags.contains "-lleanshared" && flags.contains "-lInit_shared" && !flags.contains "-lLake_shared") s!"{flags}"
  let d1 ← driverHelper.cachedDir "/a/lean" "0123456789abcdef"
  let d2 ← driverHelper.cachedDir "/b/lean" "0123456789abcdef"
  let d3 ← driverHelper.cachedDir "/a/lean" "0123456789abcdef"
  check "elab: drivers are cached by Lean commit and directory"
    (d1 == d3 && d1 != d2 && (d1.fileName.getD "").startsWith "0123456789ab-" && d1.parent.bind (·.fileName) == some "drivers")
    s!"{d1} {d2}"
  -- where each package builds: the project's Lake says, through `leanprof-lake-builds`
  if let some disk ← (try some <$> IO.FS.readFile "LeanprofLakeHelper.lean" catch _ => pure none) then
    check "lake builds: the helper source compiled into the command is LeanprofLakeHelper.lean"
      (Leanprof.LakeBuilds.helperSource == disk) ""
  let lb ← Leanprof.LakeBuilds.helper.cachedDir "/a/lean" "0123456789abcdef"
  check "lake builds: the helper is cached apart from the drivers, linked against Lake"
    (lb.parent.bind (·.fileName) == some "lake-builds" && Leanprof.LakeBuilds.helper.libs == #["Lake_shared"]) s!"{lb}"
  let line (root : Bool) (dir build ir bin : String) (name := "p") : String :=
    s!"\{\"root\":{root},\"name\":\"{name}\",\"dir\":\"{dir}\",\"build_dir\":\"{build}\",\"ir_dir\":\"{ir}\",\"bin_dir\":\"{bin}\"}"
  let out := line false "/p/../dep" "/p/../dep/out" "/p/../dep/out/ir" "/p/../dep/out/bin" "leanprof" ++ "\n" ++
    line true "/p" "/p/bld" "/p/bld/ir" "/p/bld/artifacts/bin" ++ "\n"
  check "lake builds: each package's buildDir and name as Lake says, root first, paths without `..`"
    ((Leanprof.LakeBuilds.parse out).toOption == some #[{ dir := "/p/bld", bin := "/p/bld/artifacts/bin", root := true, name := "p" },
      { dir := "/dep/out", bin := "/dep/out/bin", root := false, name := "leanprof" }])
    s!"{repr (Leanprof.LakeBuilds.parse out |>.toOption)}"
  check "lake builds: objects outside the buildDir, a buildDir that is the package, no root: refused"
    ((Leanprof.LakeBuilds.parse (line true "/p" "/p/bld" "/p/ir" "/p/bld/bin")).toOption.isNone &&
     (Leanprof.LakeBuilds.parse (line true "/p" "/p" "/p/ir" "/p/bin")).toOption.isNone &&
     (Leanprof.LakeBuilds.parse (line false "/p" "/p/bld" "/p/bld/ir" "/p/bld/bin")).toOption.isNone) ""
  check "elab: a command named without the `set_option … in` and `open … in` before it"
    (dropInPrefix "set_option maxHeartbeats 400000 in open Foo Bar in theorem t : True := trivial" ==
      "theorem t : True := trivial" && dropInPrefix "open Foo" == "open Foo" &&
     dropInPrefix "variable (W' : C R) in\ndef f := 1" == "def f := 1" &&
     dropInPrefix "variable (W' : C R)" == "variable (W' : C R)") ""
  -- with the driver, `variable (W') in /-- long doc -/ def f` is one command: named after `f`
  let src := #["", "", "variable (W') in", "/-- A doc comment longer than the description that is kept of the", "command. -/",
    "noncomputable def negDblY (P : Fin 3 → R) : R :="]
  let w := ({ src } : Acc).addMessage "F.lean" 1 (msg "[Elab.command] [5] ✅️ variable (W') in\n  /-- A doc comment longer than" 0)
  check "elab: a declaration under `variable … in` and a long doc comment is named after the declaration"
    ((((w.lines.get? "F.lean:3").map (·.name)).getD "").startsWith "noncomputable def negDblY")
    (((w.lines.get? "F.lean:3").map (·.name)).getD "")
  -- `pp.oneline` (concrete's Check.lean: a 1.74 GB message without it): a command cut
  -- to `mutual [...]` is named from the source, and different terms cut to the same
  -- first line (`term do [...]`) are not counted as repeated work
  let src := #["", "", "mutual", "def f : Nat := 1"]
  let cut := "[Elab.command] [100] ✅️ mutual [...]
  [Elab.step] [40] ✅️ expected type: Nat, term do [...]
  [Elab.step] [40] ✅️ expected type: Nat, term do [...]
  [Meta.synthInstance] [5] ✅️ OfNat Nat 1
  [Meta.synthInstance] [5] ✅️ OfNat Nat 1"
  let o := ({ src } : Acc).addMessage "F.lean" 1 (msg cut 0)
  check "elab: a command pp.oneline cut is named from the source"
    ((((o.lines.get? "F.lean:3").map (·.name)).getD "") == "mutual def f : Nat := 1")
    (((o.lines.get? "F.lean:3").map (·.name)).getD "")
  check "elab: cut descriptions are not repeated work, whole ones are"
    ((o.ops.toList.map (·.1.1)) == ["Meta.synthInstance"]) s!"{o.ops.toList.map (·.1)}"
  let drv := "[Elab.command] [100] ✅️ theorem t : True := by skip; trivial
  [Leanprof.tactic] [60] ✅️ @2:3-3:10 Lean.Parser.Tactic.tacticSeq | skip; trivial
    [Leanprof.tactic] [10] ✅️ @2:3-2:7 Lean.Parser.Tactic.skip | skip
    [Leanprof.tactic] [45] ✅️ @3:3-3:10 Lean.Parser.Tactic.trivial | trivial
      [Leanprof.tactic] [40] ✅️ @3:3-3:10 Lean.Parser.Tactic.exact | trivial
        [Meta.isDefEq] [30] ✅️ True =?= True
        [Leanprof.term] [2] ✅️ @3:5-3:10 Lean.Parser.Term.app | ivial"
  let e := ({ exact := true } : Acc).addMessage "F.lean" 1 (msg drv 0)
  let rc (k : String) : Float := ((e.ranges.get? s!"F.lean:{k}").map (·.total)).getD (-1)
  check "elab: exact ranges, once per range, without tactic sequences"
    (near (rc "2:3-2:7") 10 && near (rc "3:3-3:10") 45 && near (rc "3:5-3:10") 2 && rc "2:3-3:10" == -1 &&
      e.ranges.size == 3) s!"{e.ranges.toList.map fun (k, c) => (k, c.total)}"
  check "elab: tactics by line from exact ranges, the outermost on each line"
    ((e.tactics.get? "F.lean:2").map (·.1) == some 10 && (e.tactics.get? "F.lean:3").map (·.1) == some 45 &&
      e.tacticRanges.get? "F.lean:3" == some "F.lean:3:3-3:10") s!"{e.tactics.toList}"
  check "elab: source nodes are transparent in self time per kind"
    (near (e.byClass.getD "Elab.command" 0) 70 && near (e.byClass.getD "Meta.isDefEq" 0) 30 &&
      !e.byClass.contains "Leanprof.tactic") s!"{e.byClass.toList}"
  -- `variable (k) in theorem t ...` (lines 3-4) is elaborated as `section variable (k)
  -- theorem t ... end`: the inner commands are at their own positions, the outer one spans them
  let pos (l c : Nat) : Lean.Json := Lean.Json.mkObj [("line", l), ("column", c)]
  let msg2 (data : String) (l c l' c' : Nat) : Lean.Json := Lean.Json.mkObj [("data", .str data),
    ("pos", pos l c), ("endPos", pos l' c')]
  let b := ({} : Acc).addMessage "F.lean" 1 (msg2 "[Elab.command] [1] ✅️ section" 3 19 3 21)
  let b := b.addMessage "F.lean" 1 (msg2 "[Elab.command] [2] ✅️ variable (k : Nat)" 3 0 3 18)
  let b := b.addMessage "F.lean" 1 (msg2 "[Elab.command] [100] ✅️ theorem t : True := trivial" 4 0 4 30)
  let b := b.addMessage "F.lean" 1 (msg2 "[Elab.command] [1] ✅️ end" 3 19 3 21)
  let b := b.addMessage "F.lean" 1 (msg2 "[Elab.command] [110] ✅️ variable (k : Nat) in theorem t : True := trivial" 3 0 4 30)
  let b := b.addMessage "F.lean" 1 (msg2 "[Elab.command] [5] ✅️ def c := 1" 6 0 6 10)
  check "elab: a command wrapped in `variable ... in` is not counted twice, and keeps its cost on its line"
    (near b.grand 115 && near ((b.lines.get? "F.lean:4").map (·.total) |>.getD 0) 100 &&
      near ((b.lines.get? "F.lean:3").map (·.total) |>.getD 0) 10) s!"grand={b.grand}"
  let c := ({} : Acc).addMessage "F.lean" 1 (msg2 "[Elab.command] [1] ✅️ variable (W')" 8 0 8 3)
  let c := c.addMessage "F.lean" 1 (msg2 "[Elab.command] [50] ✅️ def dblX (P : Nat) : Nat := P" 8 0 9 10)
  check "elab: a line is named after the command on it that declares something"
    (((c.lines.get? "F.lean:8").map (·.name)).getD "" == "def dblX (P : Nat) : Nat := P") ""
  -- a declaration whose doc comment is longer than the description kept: named from the source
  let src := #["variable (k) in", "/-- A long doc", "comment. -/", "def foo (n : Nat) : Nat := n"]
  let d := ({ src } : Acc).addMessage "F.lean" 1 (msg2 "[Elab.command] [1] ✅️ section" 2 0 2 3)
  let d := d.addMessage "F.lean" 1 (msg2 "[Elab.command] [50] ✅️ /--\n    A long doc" 2 0 4 30)
  check "elab: a declaration with a long doc comment is named after the declaration"
    (((d.lines.get? "F.lean:2").map (·.name)).getD "" == "def foo (n : Nat) : Nat := n")
    (((d.lines.get? "F.lean:2").map (·.name)).getD "")
  let src := #["variable {k : Nat}", "", "variable (k) in", "/-- A long documentation comment that goes on for a while, longer than the text leanprof keeps of", "a description, so that its end is not in it.", "", "More text here. -/", "def foo (n : Nat) : Nat := (List.range (n + k)).foldl (· + ·) 0"]
  let e := ({ src } : Acc).addMessage "F.lean" 1 (msg2 "[Elab.command] [0.000027] ✅️ section" 3 13 3 15)
  let e := e.addMessage "F.lean" 1 (msg2 "[Elab.command] [0.000080] ✅️ variable (k)\n  [Elab.step] [0.000046] ✅️ expected type: Type, term\n      Nat" 3 0 3 12)
  let e := e.addMessage "F.lean" 1 (msg2 "[Elab.command] [0.000016] ✅️ failed to pretty print term (use 'set_option pp.rawOnError true' for raw representation)" 3 13 3 15)
  let e := e.addMessage "F.lean" 1 (msg2 "[Elab.command] [0.001639] ✅️ /--\n    A long documentation comment that goes on for a while, longer than the text leanprof keeps of\n    a description, so that its end is not in it.\n    \n    More text here. -/\n  def foo (n : Nat) : Nat :=\n    (List.range (n + k)).foldl (fun x1 x2 => x1 + x2) 0" 4 0 8 63)
  check "elab: a declaration whose kept text ends with its doc comment is named from the source"
    ((((e.lines.get? "F.lean:4").map (·.name)).getD "").startsWith "def foo (n : Nat)")
    (((e.lines.get? "F.lean:4").map (·.name)).getD "")
  check "elab: digit groups" (groupDigits 10000 == "10,000" && groupDigits 1234567 == "1,234,567" && groupDigits 999 == "999") ""
  check "elab: leading constants" (leadingConst "@instFoo to X" == some "instFoo" && leadingConst "inst✝ to X" == none &&
    leadingConst "?m.1 x" == none && leadingConst "Size α" == some "Size") ""
  -- declarations in the source are qualified with their namespace: a bare `def run`
  -- or `private def operation` elsewhere is not `Id.run` or `Other.operation`
  let ns := namespacesOf "import X\nnamespace A.B\ndef run := 1\nnoncomputable section\nprivate def op := 2\nend\nend A.B\ndef top := 3"
  check "elab: namespaces by line" (ns == #["", "A.B", "A.B", "A.B", "A.B", "A.B", "", ""]) s!"{ns}"
  let decls : Std.HashMap String Nat := ({} : Std.HashMap String Nat) |>.insert "A.B.run" 3 |>.insert "A.B.op" 5 |>.insert "top" 8
  check "elab: declarations found by qualified name, not by their last component"
    (findDecl? decls "A.B.run" == some 3 && findDecl? decls "Root.A.B.op" == some 5 && findDecl? decls "top" == some 8 &&
      findDecl? decls "Id.run" == none && findDecl? decls "Other.op" == none && findDecl? decls "B.run" == none) ""
  -- Lean's `--json` output with a multi-megabyte message (one line), a diagnostics
  -- message, an error, a line that is not JSON and a last message without a newline:
  -- read as it streams in, the report is the one from parsing each line whole
  let big := bigTrace 20000
  let msgs : Array Lean.Json := #[
    Lean.Json.mkObj [("data", .str big), ("pos", Lean.Json.mkObj [("line", (3 : Nat)), ("column", (0 : Nat))]),
      ("severity", "information")],
    Lean.Json.mkObj [("data", .str diag), ("pos", Lean.Json.mkObj [("line", (9 : Nat)), ("column", (0 : Nat))]),
      ("severity", "information")],
    Lean.Json.mkObj [("data", .str "unknown identifier 'x'"), ("severity", "error")],
    msg "[Elab.command] [7] ✅️ def c := 1" 30]
  let lines := msgs.map (·.compress)
  let out := "\n".intercalate (lines.toList.take 3) ++ "\nnot json {\"data\":\"x\n" ++ lines[3]!
  let whole := lines.foldl (fun a l => match Lean.Json.parse l with
    | .ok m => a.addMessage "F.lean" 1 m
    | .error _ => a) ({} : Acc)
  for chunk in [7, 1048576] do
    let buf ← IO.mkRef ({ data := out.toUTF8 } : IO.FS.Stream.Buffer)
    let acc ← IO.mkRef ({} : Acc)
    let errors ← IO.mkRef 0
    let kept ← IO.mkRef 0  -- bytes of descriptions kept from the big message
    readMessages (IO.FS.Stream.ofBuffer buf) (chunk := chunk) fun m p => do
      if str m "severity" == "error" then errors.modify (· + 1)
      if let .trace nodes := p then
        if nodes.size > 1000 then kept.set (nodes.foldl (· + ·.text.utf8ByteSize) 0)
      acc.modify (·.addParsed "F.lean" 1 m p)
    let a ← acc.get
    check s!"elab: a {big.utf8ByteSize / 1000000} MB message read as it streams in ({chunk}-byte reads) gives the same report"
      (summary a == summary whole && (← errors.get) == 1 && near a.grand (90000000 + 7) &&
        (a.consts.get? "Foo.bar").any (·.diag.contains "unfolds"))
      s!"grand={a.grand} errors={← errors.get}"
    check s!"elab: descriptions that are never reported are not kept ({chunk}-byte reads)"
      ((← kept.get) * 4 < big.utf8ByteSize) s!"kept={← kept.get} of {big.utf8ByteSize}"
  upgrade check
  -- type-class synthesis flame tree (`tc_tree`): nested subgoals and failed backtracking cost
  let tcTrace := "[Elab.command] [0.020000] ✅️ def x := a + b
  [Meta.synthInstance] [0.012000] ✅️ HAdd Nat Nat Nat ↦ instHAdd
    [Meta.synthInstance.apply] [0.004000] ❌️ apply @instBad to HAdd Nat Nat Nat
      [Meta.synthInstance] [0.003000] ❌️ BadSub Nat
    [Meta.synthInstance.apply] [0.005000] ✅️ apply @instHAdd to HAdd Nat Nat Nat
      [Meta.synthInstance] [0.002000] ✅️ Add Nat ↦ instAddNat"
  let tcNodes := parseTrace tcTrace
  let tcT := ({} : TcTree).addNodes 1000 tcNodes
  let tcTotals := tcT.totals
  check "elab: type-class synthesis flame tree captures hierarchy and failed backtracking"
    (near tcTotals[0]!.1 12.0 && near tcTotals[0]!.2 4.0 && tcT.nodes.size == 6 && tcT.toJson.isSome)
    s!"total={tcTotals[0]!.1} failed={tcTotals[0]!.2} nodes={tcT.nodes.size}"
  -- option parsing for --two-pass, --all-files, --firefox
  let o1 := parseOpts {} ["--project", "--all-files", "--two-pass", "3", "--firefox", "ff.json"]
  let o2 := parseOpts {} ["--two-pass", "Examples/ElabHeavy.lean"]
  check "elab: parse --two-pass, --all-files, --firefox"
    (match o1, o2 with
     | .ok a, .ok b => a.project && a.allFiles && a.twoPass == some 3 && a.firefox == some "ff.json" &&
         b.twoPass == some 5 && b.files == #["Examples/ElabHeavy.lean"]
     | _, _ => false) ""
  -- Firefox Profiler JSON export
  let ff := firefoxProfileJson true #[("F.lean:1", { total := 50000, elaboration := 40000, kernel := 10000, name := "def f", seq := 0 })]
  let ffThreads := (ff.getObjValAs? (Array Lean.Json) "threads").toOption.getD #[]
  check "elab: Firefox Profiler JSON exports valid thread and samples"
    (ffThreads.size == 1 && ((ff.getObjVal? "meta" >>= (·.getObjValAs? Nat "version")).toOption == some 29)) ""

end Tests.Elab
