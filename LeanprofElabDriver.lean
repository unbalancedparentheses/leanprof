import Lean

/-!
# `leanprof-elab-driver`: Lean's frontend in-process, with exact source ranges

`leanprof elab` runs this instead of `lean --json` when the project's Lean is the
one leanprof was built with. It elaborates one file as `lean` (and `lake`)
would: the module's setup file (options, imports, plugins, shared libraries),
`LEAN_PATH` for imports, asynchronous elaboration, the kernel. Two things differ:

* every term and tactic elaborator (and every macro) is wrapped, in this process
  only, so that each elaboration is timed against the exact source range of the
  syntax it elaborates: a trace node `[Leanprof.term]` or `[Leanprof.tactic]`
  whose text is `@line:col-line:col kind | source`. Lean's own `trace.profiler`
  keeps only the positions of whole commands;
* the traces are kept in memory (`trace.profiler.output`) and printed afterwards
  in the format `lean --json` uses, one message per trace, formatting only the
  descriptions `leanprof elab` reads (and those with `pp` limits).

`--compact` keeps `trace.profiler` on outside the wrapped elaborators (commands,
kernel, compiler, linters) and turns it off inside them: per command, term and
tactic timings, without the internal operations under them (`isDefEq`, `whnf`,
instances), which are what make a full profile slow.

The approach (wrapping the elaborator tables of the environment, retaining the
traces) is the one lean-source-profiler takes (MIT); the code here is written
for leanprof's report format.

Output: Lean's messages as `lean --json` prints them, then the traces. Exit code
3: the imports could not be loaded (leanprof then falls back to `lean`).
-/

open Lean Elab

/-! ## Lean versions

The driver is built by the project's Lean (4.27 or later), so the parts of Lean's
API that changed are written once per version range:
`#lean_since 29 COMMANDS #lean_else COMMANDS #lean_end` elaborates the first
commands with Lean 4.29 or later, the others before (both must parse on every
version). -/

syntax "#lean_since " num ppLine command* "#lean_else" ppLine command* "#lean_end" : command

macro_rules
  | `(#lean_since $n $newer* #lean_else $older* #lean_end) =>
    let since := Lean.version.major > 4 || (Lean.version.major == 4 && Lean.version.minor >= n.getNat)
    return mkNullNode (if since then newer else older)

namespace Leanprof.ElabDriver

#lean_since 29
/-- How an operation ended, kept in its trace node. -/
def nodeData (cls : Name) (start stop : Float) (r : TraceResult) (tag : String) : TraceData :=
  { cls, startTime := start, stopTime := stop, result? := some r, tag }
def nodeBody (_ : TraceResult) : MessageData := .nil
/-- The status mark of a timed node, when the node keeps it. -/
def storedMark (d : TraceData) : Option String := some (d.result?.getD .success).toEmoji
def toResult [ExceptToTraceResult ε α] (r : Except ε α) : TraceResult := r.toTraceResult
#lean_else
/-! Before Lean 4.29 a trace node kept no result: its status mark (when it has one)
starts its message, as written by the operation. -/
inductive TraceResult where
  | success | failure | error
def TraceResult.toEmoji : TraceResult → String
  | .success => checkEmoji
  | .failure => crossEmoji
  | .error => bombEmoji
class ExceptToTraceResult (ε α : Type) where
  toTraceResult : Except ε α → TraceResult
instance (priority := low) : ExceptToTraceResult ε α where
  toTraceResult | .error _ => .error | .ok _ => .success
def nodeData (cls : Name) (start stop : Float) (_ : TraceResult) (tag : String) : TraceData :=
  { cls, startTime := start, stopTime := stop, tag }
/-- The mark in the message, where `render` finds it. -/
def nodeBody (r : TraceResult) : MessageData := .ofFormat (format r.toEmoji)
def storedMark (_ : TraceData) : Option String := none
def toResult [ExceptToTraceResult ε α] (r : Except ε α) : TraceResult := ExceptToTraceResult.toTraceResult r
#lean_end

#lean_since 31
def loadHeader (header : HeaderSyntax) (imports : Array Import) (isModule : Bool) (opts : Options)
    (msgs : MessageLog) (inputCtx : Parser.InputContext) (trustLevel : UInt32) (setup? : Option ModuleSetup)
    (mainModule : Name) : IO (Environment × MessageLog) :=
  processHeaderCore header.startPos imports isModule opts msgs inputCtx (trustLevel := trustLevel)
    (plugins := setup?.map (·.plugins) |>.getD #[]) (leakEnv := true) (mainModule := mainModule)
    (package? := setup?.bind (·.package?)) (arts := setup?.map (·.importArts) |>.getD {})
    (headerStx? := some header)
#lean_else
/-- Before Lean 4.31 the header's syntax was not passed on. -/
def loadHeader (header : HeaderSyntax) (imports : Array Import) (isModule : Bool) (opts : Options)
    (msgs : MessageLog) (inputCtx : Parser.InputContext) (trustLevel : UInt32) (setup? : Option ModuleSetup)
    (mainModule : Name) : IO (Environment × MessageLog) :=
  processHeaderCore header.startPos imports isModule opts msgs inputCtx (trustLevel := trustLevel)
    (plugins := setup?.map (·.plugins) |>.getD #[]) (leakEnv := true) (mainModule := mainModule)
    (package? := setup?.bind (·.package?)) (arts := setup?.map (·.importArts) |>.getD {})
#lean_end

/-- Set (in compact mode) where `trace.profiler` is off but source nodes are still recorded. -/
def compactOpt : Name := `leanprof.compact

/-- The trace classes of the source nodes. -/
def tacticCls : Name := `Leanprof.tactic
def termCls : Name := `Leanprof.term

@[extern "lean_internal_get_believer_trust_level"]
opaque believerTrustLevel (_ : Unit) : UInt32

/-- Run `k` and record it as a trace node of class `cls` carrying `stx`'s range (in its
`tag`: start and end byte, and the syntax kind), when it takes longer than
`trace.profiler.threshold`. In compact mode `k` runs with `trace.profiler` off.
Generated syntax without a source range is not recorded: its time stays in the
node around it. -/
@[inline] def withSource {m : Type → Type} {α : Type} [Monad m] [MonadTrace m] [MonadOptions m]
    [MonadWithOptions m] [MonadRef m] [MonadLiftT BaseIO m] [always : MonadAlwaysExcept Exception m]
    [ExceptToTraceResult Exception α] (cls : Name) (stx : Syntax) (k : m α) : m α := do
  let opts ← getOptions
  let compact := opts.getBool compactOpt
  unless compact || trace.profiler.get opts do return ← k
  let some s := stx.getPos? (canonicalOnly := true) | return ← k
  let some e := stx.getTailPos? (canonicalOnly := true) | return ← k
  let hb := trace.profiler.useHeartbeats.get opts
  let _ := always.except
  let old ← getTraces
  modifyTraces fun _ => {}
  let start ← if hb then pure (← IO.getNumHeartbeats).toFloat else pure ((← IO.monoNanosNow).toFloat / 1e9)
  let res ← observing (if compact && trace.profiler.get opts then
    withOptions (·.setBool `trace.profiler false) k else k)
  let stop ← if hb then pure (← IO.getNumHeartbeats).toFloat else pure ((← IO.monoNanosNow).toFloat / 1e9)
  if stop - start > trace.profiler.threshold.unitAdjusted opts then
    let r := toResult res
    let data := nodeData cls start stop r s!"{s.byteIdx}:{e.byteIdx}:{stx.getKind}"
    let children := (← getTraces).toArray.map (·.msg)
    modifyTraces fun _ => old.push { ref := stx, msg := .trace data (nodeBody r) children }
  else
    modifyTraces (old ++ ·)
  MonadExcept.ofExcept res

/-- The tactics whose `Try this: … only […]` suggestion (`tactic.simp.trace`) `leanprof elab
--why` reads: their whole source range is recorded, since the suggestion's message
covers only the first word. -/
def simpKinds : List Name :=
  [`Lean.Parser.Tactic.simp, `Lean.Parser.Tactic.simpAll, `Lean.Parser.Tactic.simpa, `Lean.Parser.Tactic.dsimp]

/-- Set (with `--why`) where the source ranges of `simpKinds` tactics are recorded. -/
def whyOpt : Name := `leanprof.why

/-- The source ranges recorded for `--why`: start and end byte, syntax kind. -/
abbrev Ranges := IO.Ref (Array (Nat × Nat × Name))

/-- Whether `stx` contains an antiquotation (`$h`, as in Mathlib's `congr($h + 1)`). -/
partial def hasAntiquot (stx : Syntax) : Bool :=
  stx.isAntiquot || stx.getArgs.any hasAntiquot

def wrapTactic (ranges : Ranges) (t : Tactic.Tactic) : Tactic.Tactic := fun stx => do
  if simpKinds.contains stx.getKind && (← getOptions).getBool whyOpt then
    if let (some s, some e) := (stx.getPos? (canonicalOnly := true), stx.getTailPos? (canonicalOnly := true)) then
      ranges.modify (·.push (s.byteIdx, e.byteIdx, stx.getKind))
    -- `tactic.simp.trace` per call, not for the whole file: on a call with an antiquotation
    -- (`simpa using congr($h + 1)`) Lean 4.35 fails with "Unknown constant
    -- `term.pseudo.antiquot`", which would stop the profile there
    return ← withOptions (·.setBool `tactic.simp.trace (!hasAntiquot stx)) <|
      withSource tacticCls stx (t stx)
  withSource tacticCls stx (t stx)

def wrapTerm (t : Term.TermElab) : Term.TermElab := fun stx ty => withSource termCls stx (t stx ty)

/-- A macro's expansion, when it has no source range of its own, gets the range of the
syntax it expands: the elaboration of `decreasing_tactic` is then timed where it is written. -/
def wrapMacro (mac : Macro) : Macro := fun stx => do
  let out ← mac stx
  match stx.getPos? (canonicalOnly := true), stx.getTailPos? (canonicalOnly := true) with
  | some s, some e =>
    if (out.getPos? (canonicalOnly := true)).isNone then return out.setInfo (.synthetic s e (canonical := true))
    return out
  | _, _ => return out

/-- The environment with every term and tactic elaborator and every macro wrapped. -/
def instrument (ranges : Ranges) (env : Environment) : Environment :=
  let env := Tactic.tacticElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es => t.insert k (es.map fun e => { e with value := wrapTactic ranges e.value }) }
  let env := Term.termElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es => t.insert k (es.map fun e => { e with value := wrapTerm e.value }) }
  macroAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es => t.insert k (es.map fun e => { e with value := wrapMacro e.value }) }

/-- Set (not a registered option) in the commands `#guard_msgs` checks, which run without
`diagnostics` on purpose (`quietGuardMsgs`). -/
def guardedOpt : Name := `leanprof.guarded

/-- `#guard_msgs` with the command it checks run without `diagnostics` (`--counts`): Lean's
counters are messages of that command, which `#guard_msgs` compares with the expected ones,
so every `#guard_msgs` would fail and the file would be profiled again without counts. The
commands it checks are tests; their counts are not reported. -/
def quietGuardMsgs (env : Environment) : Environment :=
  let quiet (sc : Command.Scope) : Command.Scope :=
    { sc with opts := (sc.opts.setBool `diagnostics false).setBool guardedOpt true }
  Command.commandElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es =>
        t.insert k (if k != `Lean.guardMsgsCmd then es else es.map fun e =>
          { e with value := fun stx =>
              Command.withScope quiet (e.value stx) }) }

/-! ## Printing traces as `lean --json` does -/

/-- Classes whose descriptions `leanprof elab` reads (see `keepsText` there). -/
def keepsText (cls : Name) : Bool :=
  let c := cls.toString
  c == "Meta.synthInstance" || c == "Meta.isDefEq" || c == "Meta.whnf" || c == "Meta.isDefEq.delta" ||
    c == "Elab.step" || c.startsWith "Meta.Tactic" || c == "Tactic.simp" || c == "Meta.synthInstance.apply" ||
    c.startsWith "Meta.isDefEq.delta.unfold" || c.startsWith "Elab.async"

/-- Untimed messages that are part of the report (they name a constant). -/
def leafClass (cls : Name) : Bool :=
  cls.toString.startsWith "Meta.isDefEq.delta.unfold" || cls == `Meta.Tactic.simp.rewrite

/-- `msg` with its contexts' pretty-printing bounded: a description is cut to 200
characters anyway, and printing large terms in full is what made traces slow. -/
partial def bounded (fullNames : Bool) : MessageData → MessageData
  | .withContext ctx m =>
    let opts := ctx.opts.set `pp.maxSteps (400 : Nat) |>.set `pp.deepTerms.threshold (8 : Nat)
      |>.setBool `pp.deepTerms false |>.setBool `pp.proofs false |>.setBool `pp.fullNames fullNames
    .withContext { ctx with opts } (bounded fullNames m)
  | .withNamingContext n m => .withNamingContext n (bounded fullNames m)
  | .compose a b => .compose (bounded fullNames a) (bounded fullNames b)
  | .nest n m => .nest n (bounded fullNames m)
  | .group m => .group (bounded fullNames m)
  | .tagged t m => .tagged t (bounded fullNames m)
  | m => m

/-- A description on one line: its lines without their indentation, joined, at most 200 characters. -/
def oneLine (s : String) : String :=
  let parts := (s.splitOn "\n").filterMap fun l =>
    let t := l.trimAscii.toString
    if t.isEmpty then none else some t
  String.ofList ((" ".intercalate parts).toList.take 200)

def describe (fullNames : Bool) (m : MessageData) : IO String := do
  try return oneLine ((← (bounded fullNames m).format).pretty 200)
  catch _ => return ""

/-- Seconds with nine decimals, or heartbeats. -/
def fmtAmount (hb : Bool) (x : Float) : String :=
  let x := if x < 0 then 0 else x
  if hb then toString x.round.toUInt64.toNat
  else
    let ns := (x * 1e9).round.toUInt64.toNat
    let f := toString (ns % 1000000000)
    s!"{ns / 1000000000}.{String.ofList (List.replicate (9 - f.length) '0')}{f}"

structure Ctx where
  fm : FileMap
  src : String
  hb : Bool
  fullNames : Bool
  /-- Describe only commands and source nodes: a compact profile reads nothing else. -/
  compact : Bool
  /-- `--why`: commands' end positions too. -/
  why : Bool := false

/-- The source between two byte positions on one line, at most 100 characters. -/
def excerpt (src : String) (s e : Nat) : String :=
  let t := String.Pos.Raw.extract src ⟨s⟩ ⟨e⟩
  let ws := (t.split Char.isWhitespace).filter (!·.isEmpty) |>.map (·.toString)
  String.ofList ((" ".intercalate ws.toList).toList.take 100)

/-- A source node's description: `@line:col-line:col kind | source` (columns from 1). -/
def rangeText (c : Ctx) (tag : String) : String :=
  match tag.splitOn ":" with
  | s :: e :: kind =>
    let s := s.toNat!
    let e := e.toNat!
    let p := c.fm.toPosition ⟨s⟩
    let q := c.fm.toPosition ⟨e⟩
    s!"@{p.line}:{p.column + 1}-{q.line}:{q.column + 1} {":".intercalate kind} | {excerpt c.src s e}"
  | _ => ""

/-- One trace tree as the lines `lean --json` prints: `[Class] [amount] mark text`,
indented by depth. Untimed nodes other than those that name a constant are left
out, their children kept at their depth. `wrap` puts a description back in the
contexts (environment, local context, names) around it, which it is printed in. -/
partial def render (c : Ctx) (root : Option String) (depth : Nat) (wrap : MessageData → MessageData)
    (out : Array String) : MessageData → IO (Array String)
  | .withContext ctx m => render c root depth (fun x => wrap (.withContext ctx x)) out m
  | .withNamingContext n m => render c root depth (fun x => wrap (.withNamingContext n x)) out m
  | .nest _ m | .group m | .tagged _ m => render c root depth wrap out m
  | .compose a b => do render c root depth wrap (← render c root depth wrap out a) b
  | .trace data body children => do
    let mut out := out
    let indent := String.ofList (List.replicate (2 * depth) ' ')
    let timed := data.startTime != 0 || data.stopTime != 0
    if !timed then
      if leafClass data.cls then
        out := out.push s!"{indent}[{data.cls}] {← describe c.fullNames (wrap body)}"
      for ch in children do out ← render c none depth wrap out ch
      return out
    let source := data.cls == tacticCls || data.cls == termCls
    let text ←
      if source then pure (rangeText c data.tag)
      else if let some r := root then pure r
      else if depth == 0 || (!c.compact && keepsText data.cls) then describe c.fullNames (wrap body)
      else pure ""
    -- before Lean 4.29: the mark that starts the message, if it has one (`leanprof elab`
    -- reads a node only with a mark)
    let (mark, text) ← match storedMark data with
      | some m => pure (m, text)
      | none => do
        let fromMsg (s : String) : Option (String × String) := match s.toList with
          | m :: '️' :: ' ' :: t => some (String.ofList [m, '️'], String.ofList t)
          | [m, '️'] => some (String.ofList [m, '️'], "")
          | _ => none
        if source then pure ((fromMsg (← describe false body)).map (·.1) |>.getD checkEmoji, text)
        else pure ((fromMsg text).getD (checkEmoji, text))
    out := out.push s!"{indent}[{data.cls}] [{fmtAmount c.hb (data.stopTime - data.startTime)}] {mark} {text}"
    for ch in children do out ← render c none (depth + 1) wrap out ch
    return out
  | _ => return out

/-- Print `lines` as a `lean --json` message at `pos`. -/
def emit (c : Ctx) (pos : String.Pos.Raw) (lines : Array String) (endPos : Option String.Pos.Raw := none) :
    IO Unit := do
  let p := c.fm.toPosition pos
  let q := endPos.map c.fm.toPosition
  IO.println (Json.mkObj (([("severity", Json.str "information"),
    ("pos", Json.mkObj [("line", p.line), ("column", p.column)])] : List (String × Json)) ++
    (match q with | some q => [("endPos", Json.mkObj [("line", q.line), ("column", q.column)])] | none => []) ++ [
    ("data", Json.str ("\n".intercalate lines.toList))])).compress

/-- Print one retained trace as a `lean --json` message at `pos`. -/
def emitTrace (c : Ctx) (pos : String.Pos.Raw) (t : TraceElem) : IO Unit := do
  -- a command is described by its source text (what `lean` prints is its syntax, formatted)
  let root := match t.ref.getPos?, t.ref.getTailPos? with
    | some s, some e => if s < e then some (oneLine (String.Pos.Raw.extract c.src s e)) else none
    | _, _ => none
  let isCommand := match t.msg with
    | .withContext _ (.trace d _ _) | .trace d _ _ => d.cls == `Elab.command
    | _ => false
  let lines ← render c (if isCommand then root else none) 0 id #[] t.msg
  -- with `--why`, where the command ends (`lean --json` gives it too): `elab --why` inserts
  -- a `termination_by` after it
  unless lines.isEmpty do emit c pos lines (if isCommand && c.why then t.ref.getTailPos? else none)

/-! ## Running the frontend -/

structure Args where
  compact : Bool := false
  heartbeats : Bool := false
  threshold : Nat := 1
  defs : Bool := false
  counts : Bool := false
  why : Bool := false
  /-- `--sequential`: elaborate one declaration at a time (`Elab.async` off), so that each
  one's wall time is its own work, not the time it waited for a worker thread or shared
  one with others (`leanprof elab` without `--heartbeats`) -/
  sequential : Bool := false
  setup : Option String := none
  file : String := ""

partial def parseArgs (a : Args) : List String → Except String Args
  | [] => if a.file.isEmpty then .error "no file" else .ok a
  | "--compact" :: r => parseArgs { a with compact := true } r
  | "--heartbeats" :: r => parseArgs { a with heartbeats := true } r
  | "--defs" :: r => parseArgs { a with defs := true } r
  | "--counts" :: r => parseArgs { a with counts := true } r
  | "--why" :: r => parseArgs { a with why := true } r
  | "--sequential" :: r => parseArgs { a with sequential := true } r
  | "--threshold" :: v :: r => parseArgs { a with threshold := v.toNat! } r
  | "--setup" :: f :: r => parseArgs { a with setup := some f } r
  | f :: r => if f.startsWith "--" then .error s!"unknown option {f}" else parseArgs { a with file := f } r

def printMessages (log : MessageLog) : IO Unit := do
  for m in log.unreported do
    unless m.isSilent do IO.println (← m.toJson).compress

partial def lastCmd (s : Language.Lean.CommandParsedSnapshot) : Language.Lean.CommandParsedSnapshot :=
  match s.nextCmdSnap? with
  | some n => lastCmd n.get
  | none => s

/-! ## Thin wrappers (`--why`)

A proof can be slow because the goal's head is hidden behind a definition of the
package itself, a thin wrapper (`def out s := (step s).2`), while the term it is
compared with has the wrapper's body: `isDefEq` then unfolds the library's
definitions under it (`step`) instead of the wrapper. For each command, the
definitions of this package its syntax names that are not recursive, with the
constants their body's head reaches (through projections and other such
definitions): `leanprof elab --why` suggests unfolding the wrapper when one of
those is what the profile shows unfolded at a high cost. -/

/-- Every identifier in `stx`, as written. -/
partial def identsOf (stx : Syntax) (acc : Array Name := #[]) : Array Name :=
  match stx with
  | .ident _ _ n _ => if n.isAnonymous || acc.contains n then acc else acc.push n
  | .node _ _ args => args.foldl (fun acc a => identsOf a acc) acc
  | _ => acc

/-- The head constant of a definition's body: under its binders, through `let`s,
metadata and projections (`(step s).2` is `step`'s). -/
partial def bodyHead (env : Environment) : Expr → Option Name
  | .lam _ _ b _ | .letE _ _ _ b _ | .mdata _ b => bodyHead env b
  | .proj _ _ e => bodyHead env e
  | e =>
    match e.getAppFn with
    | .const f _ =>
      match env.getProjectionFnInfo? f with
      | some info =>
        match e.getAppArgs[info.numParams]? with
        | some s => bodyHead env s
        | none => some f
      | none => some f
    | .mdata _ b => bodyHead env (mkAppN b e.getAppArgs)
    | _ => none

/-- A definition of the package being profiled (this file, or a module with the
same root), safe and not recursive: its body, if so. -/
def wrapperBody? (env : Environment) (root : Name) (n : Name) : Option Expr := do
  let .defnInfo d ← env.find? n | none
  guard (d.safety == .safe)
  match env.getModuleIdxFor? n with
  | none => pure ()
  | some idx =>
    let some mod := env.header.moduleNames[idx.toNat]? | none
    guard (mod.getRoot == root)
  -- a recursive definition is no thin wrapper
  guard (!d.value.getUsedConstants.contains n)
  if let some h := bodyHead env d.value then
    guard (!(h == ``WellFounded.fix || h == ``WellFounded.fixF ||
      (match h with | .str _ s => s == "brecOn" || s == "rec" || s == "binductionOn" | _ => false)))
  return d.value

/-- The constants `n`'s body reaches, nearest first: its head, and when that is
another definition of the package, that one's head, up to `depth` levels. -/
def reaches (env : Environment) (root : Name) (n : Name) (depth : Nat := 4) : Array Name := Id.run do
  let mut out : Array Name := #[]
  let mut cur := n
  for _ in [0:depth] do
    let some body := wrapperBody? env root cur | break
    let some h := bodyHead env body | break
    if h == cur || out.contains h then break
    out := out.push h
    cur := h
  return out

/-- The package's own definitions that `env` holds, by last component, for the
identifiers of each command to be matched against. -/
def packageDefs (env : Environment) (root : Name) : Std.HashMap String (Array Name) := Id.run do
  let mut out : Std.HashMap String (Array Name) := {}
  let add (out : Std.HashMap String (Array Name)) (n : Name) : Std.HashMap String (Array Name) :=
    if n.isInternal then out else
    match n with
    | .str _ s => out.insert s ((out.getD s #[]).push n)
    | _ => out
  out := env.constants.foldStage2 (fun o n ci => match ci with | .defnInfo _ => add o n | _ => o) out
  for mod in env.header.moduleNames, data in env.header.moduleData do
    unless mod.getRoot == root do continue
    for n in data.constNames do
      if let some (.defnInfo _) := env.find? n then out := add out n
  return out

/-- Does `full` end with the components of `written` (`out`, `Foo.out` for `A.Foo.out`)? -/
def endsWithName (full written : Name) : Bool :=
  match full, written with
  | _, .anonymous => true
  | .str p s, .str q t => s == t && endsWithName p q
  | .num p i, .num q j => i == j && endsWithName p q
  | _, _ => false

/-- For each command: the thin wrappers it names, as `leanprof-wrapper` messages.
The snapshots of a command-line run do not keep the commands' syntax: the file is
parsed again, with the final environment's parsers. -/
partial def emitWrappers (inputCtx : Parser.InputContext) (env : Environment) (opts : Options) (root : Name)
    (start : Parser.ModuleParserState) : IO Unit := do
  let defs := packageDefs env root
  if defs.isEmpty then return
  let pmctx : Parser.ParserModuleContext := { env, options := opts }
  let mut st := start
  let mut msgs : MessageLog := {}
  repeat
    let (stx, st', msgs') := Parser.parseCommand inputCtx pmctx st msgs
    msgs := msgs'
    if st'.pos == st.pos || Parser.isTerminalCommand stx then break
    st := st'
    let some p := stx.getPos? | continue
    let mut seen : Array Name := #[]
    for w in identsOf stx do
      let some last := (match w with | .str _ s => some s | _ => none) | continue
      for n in defs.getD last #[] do
        unless endsWithName n w && !seen.contains n do continue
        seen := seen.push n
        let r := reaches env root n
        if r.isEmpty then continue
        let q := inputCtx.fileMap.toPosition p
        let e := inputCtx.fileMap.toPosition ((stx.getTailPos?).getD p)
        IO.println (Json.mkObj [("severity", "information"),
          ("pos", Json.mkObj [("line", q.line), ("column", q.column)]),
          ("endPos", Json.mkObj [("line", e.line), ("column", e.column)]),
          ("data", Json.str ("leanprof-wrapper " ++ (Json.mkObj [("name", Json.str n.toString),
            ("written", Json.str w.toString), ("reaches", Json.arr (r.map (Json.str ·.toString)))]).compress))]).compress

/-! ## Options the file cannot change

A file's `set_option` wins over the options a process starts with: `set_option diagnostics
false` would leave a `--counts` profile without counters (issue #4), `set_option Elab.async
true` would elaborate a time profile's declarations in parallel again, each time then
including the wait for a worker thread (issue #5). The driver keeps the options a profile
needs whatever the file sets: after a `set_option` command (also the one `set_option ... in`
expands to) they are set again, and a term's or tactic's `set_option ... in` of one of them
is checked and then ignored. Each command's options are checked afterwards all the same, in
case other code changed them (`overriddenOptions`). -/

/-- `--counts` with the counters on (not `--compact`, which drops them, nor `--no-defs`). -/
def Args.counting (a : Args) : Bool := !a.compact && a.defs && a.counts

/-- `opts` with the options the profile needs: with `--counts`, Lean's counters for every
command and no warning turned into an error (the counters are extra messages: a warning
they bring out must not make the file be profiled again without them), except in the
commands `#guard_msgs` checks, which run without the counters (`quietGuardMsgs`: a
`set_option ... in` there must not turn them back on, or the guard would see them); with
`--sequential`, one declaration at a time. -/
def Args.force (a : Args) (opts : Options) : Options := Id.run do
  let mut opts := opts
  if a.counting && !opts.getBool guardedOpt then
    opts := opts.setBool `diagnostics true |>.set `diagnostics.threshold (0 : Nat) |>.setBool `warningAsError false
  if a.sequential then opts := Elab.async.set opts false
  return opts

/-- The options `Args.force` sets. -/
def Args.forced (a : Args) : Array Name :=
  (if a.counting then #[`diagnostics, `diagnostics.threshold, `warningAsError] else #[]) ++
  (if a.sequential then #[`Elab.async] else #[])

/-- The options of `forced` whose value in `opts` is not the one the profile needs. -/
def Args.overridden (a : Args) (opts : Options) : Array Name :=
  a.forced.filter fun k => match k with
    | `diagnostics => !opts.getBool `diagnostics
    | `diagnostics.threshold => opts.get `diagnostics.threshold (100 : Nat) != 0
    | `warningAsError => opts.getBool `warningAsError
    | _ => Elab.async.get opts

/-- Where the file changed an option `a` forces, other than with `set_option`: (option,
line, column) of the first command after which it had another value (`keepForced`). -/
abbrev Overridden := IO.Ref (Array (Name × Nat × Nat))

/-- The environment with the `set_option` command, term and tactic unable to change the
options `a` forces (see above), and every command checked afterwards: an option it left
with another value is recorded in `over`, once. -/
def keepForced (a : Args) (fm : FileMap) (over : Overridden) (env : Environment) : Environment :=
  if a.forced.isEmpty then env else
  let forcedIn (stx : Syntax) : Bool := a.forced.contains stx[1].getId.eraseMacroScopes
  let check (stx : Syntax) : Command.CommandElabM Unit := do
    let opts ← getOptions
    -- the commands `#guard_msgs` checks run without the counters on purpose
    let guarded := opts.getBool guardedOpt
    for k in a.overridden opts do
      if guarded && k != `Elab.async then continue
      if (← over.get).any (·.1 == k) then continue
      let p := fm.toPosition ((stx.getPos?).getD 0)
      over.modify (·.push (k, p.line, p.column))
  let env := Command.commandElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es =>
        t.insert k (es.map fun e =>
          { e with value := fun stx => do
              e.value stx
              if k == ``Lean.Parser.Command.«set_option» then
                Command.modifyScope fun sc => { sc with opts := a.force sc.opts }
              check stx }) }
  let env := Term.termElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es =>
        t.insert k (if k != ``Lean.Parser.Term.«set_option» then es else es.map fun e =>
          { e with value := fun stx expectedType? => do
              unless forcedIn stx do return ← e.value stx expectedType?
              -- the file's value is still checked
              discard <| Elab.elabSetOption stx[1] stx[3]
              Lean.Elab.withSaveInfoContext <| Lean.Elab.Term.elabTerm stx[5] expectedType? }) }
  Tactic.tacticElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es =>
        t.insert k (if k != ``Lean.Parser.Tactic.«set_option» then es else es.map fun e =>
          { e with value := fun stx => do
              unless forcedIn stx do return ← e.value stx
              discard <| Elab.elabSetOption stx[1] stx[3]
              Term.withNarrowedArgTacticReuse (argIdx := 5) Tactic.evalTactic stx }) }

/-- After the file: each option of `over` as `leanprof-overridden NAME` at the command,
which `leanprof elab` reads: that file's counts, or times, are not what the profile says. -/
def reportOverridden (over : Overridden) : IO Unit := do
  for (k, line, column) in ← over.get do
    IO.println (Json.mkObj [("severity", "information"),
      ("pos", Json.mkObj [("line", line), ("column", column)]),
      ("data", Json.str s!"leanprof-overridden {k}")]).compress

def run (a : Args) : IO UInt32 := do
  initSearchPath (← findSysroot)
  unsafe enableInitializersExecution
  let input ← IO.FS.readFile a.file
  let inputCtx := Parser.mkInputContext input a.file
  let setup? ← a.setup.mapM ModuleSetup.load
  let mainModule ← match setup? with
    | some s => pure s.name
    | none => try moduleNameOfFileName a.file none catch _ => pure `_stdin
  -- what `lean -D...` sets for `leanprof elab`
  let mut opts : Options := {}
  opts := opts.setBool `trace.profiler true |>.set `trace.profiler.threshold (a.threshold : Nat)
    |>.set `trace.profiler.output ("leanprof" : String)  -- keep the traces; nothing is written
    -- every command, even under the threshold: kernel and compiler work is named after it
    |>.setBool `trace.Elab.command true
  if a.heartbeats then opts := opts.setBool `trace.profiler.useHeartbeats true
  if !a.compact && a.defs then
    for c in [`Meta.isDefEq.delta.unfoldLeft, `Meta.isDefEq.delta.unfoldRight,
              `Meta.isDefEq.delta.unfoldLeftRight, `Meta.Tactic.simp.rewrite] do
      opts := opts.setBool (`trace ++ c) true
  -- `--why`: every recursive definition whose termination measure Lean had to search for
  -- says which it found; every `simp` says which lemmas it used (`tactic.simp.trace`, set
  -- per call by `wrapTactic`)
  if a.why then opts := opts.setBool `showInferredTerminationBy true
  if let some s := setup? then opts := opts.mergeBy (fun _ _ v => v) s.options.toOptions
  -- what the profile needs (`Args.force`), set after the package's options so that they win,
  -- and kept whatever the file sets (`keepForced`)
  opts := a.force opts
  unless a.sequential do opts := Elab.async.setIfNotSet opts true
  opts := Lean.internal.cmdlineSnapshots.setIfNotSet opts true
  if let some s := setup? then s.dynlibs.forM Lean.loadDynlib
  let (header, parserState, msgs) ← Parser.parseHeader inputCtx
  let header : HeaderSyntax := header
  let (env, msgs) ← loadHeader header (setup?.bind (·.imports?) |>.getD header.imports)
    (setup?.any (·.isModule) || header.isModule) opts msgs inputCtx (believerTrustLevel () + 1) setup? mainModule
  printMessages msgs
  if msgs.hasErrors then return 3
  let mut opts' ← Language.Lean.reparseOptions opts
  -- not a registered option: set after Lean checks them
  if a.compact then opts' := opts'.setBool compactOpt true
  if a.why then opts' := opts'.setBool whyOpt true
  let ranges : Ranges ← IO.mkRef #[]
  let over : Overridden ← IO.mkRef #[]
  let env := instrument ranges env
  let cmdState := Command.mkState (keepForced a inputCtx.fileMap over (if a.counting then quietGuardMsgs env else env)) {} opts'
  let cmdState := { cmdState with infoState.enabled := true }
  let first ← Language.Lean.processCommands inputCtx parserState cmdState
  let c : Ctx := { fm := inputCtx.fileMap, src := input, hb := a.heartbeats, fullNames := a.defs, compact := a.compact,
                   why := a.why }
  -- messages and traces of each snapshot as it completes, in order
  let lastPos ← IO.mkRef (0 : String.Pos.Raw)
  let errors ← IO.mkRef false
  (Language.toSnapshotTree first.get).forM (m := IO) fun snap => do
    if snap.diagnostics.msgLog.hasErrors then errors.set true
    printMessages snap.diagnostics.msgLog
    for t in snap.traces.traces do
      let pos ← match t.ref.getPos? with
        | some p => lastPos.set p; pure p
        | none => lastPos.get
      emitTrace c pos t
  -- the kernel's work on the last declarations
  let finalEnv := (lastCmd first.get).elabSnap.resultSnap.get.cmdState.env
  let _ ← IO.wait finalEnv.checked
  reportOverridden over
  if a.why then emitWrappers inputCtx finalEnv opts' mainModule.getRoot parserState
  -- `--why`: the whole range of each `simp` (its suggestion's message covers its first word)
  for (s, e, kind) in ← ranges.get do
    let p := c.fm.toPosition ⟨s⟩
    let q := c.fm.toPosition ⟨e⟩
    IO.println (Json.mkObj [("severity", "information"),
      ("pos", Json.mkObj [("line", p.line), ("column", p.column)]),
      ("endPos", Json.mkObj [("line", q.line), ("column", q.column)]),
      ("data", Json.str s!"leanprof-range {kind}")]).compress
  return if ← errors.get then 1 else 0

/-! ## Memory per command (`--memory`)

`leanprof build-memory --decls` elaborates a file serially (`Elab.async` off, one
command at a time, each command's proofs and kernel checks finished before the
next starts) and reads the process's memory between commands (`c/memstat.c`).
With nothing else running in the process, a rise of the process's peak during
a command happened while that command was elaborated. It does not say the
command owns that memory: the peak includes the imported environment and
everything earlier commands left behind, and memory the allocator keeps after a
free still counts as resident. Output: one JSON line after the imports, then one
per command. -/

@[extern "leanprof_mem_stat"]
opaque memStat (which : UInt32) : IO Nat

/-- The process's memory and Lean's heartbeat counter, at one moment. -/
def memSample (tag : String) : IO (List (String × Json)) := do
  let hb ← IO.getNumHeartbeats
  return [(s!"rss_{tag}", toJson (← memStat 0)), (s!"peak_{tag}", toJson (← memStat 1)),
    (s!"private_{tag}", toJson (← memStat 2)), (s!"private_peak_{tag}", toJson (← memStat 3)),
    (s!"heartbeats_{tag}", toJson hb)]

/-- The name a command declares, if any. -/
def declaredName (stx : Syntax) : String :=
  match stx.find? (·.isOfKind ``Parser.Command.declId) with
  | some d => d[0].getId.toString
  | none => ""

def memoryRun (a : Args) : IO UInt32 := do
  initSearchPath (← findSysroot)
  unsafe enableInitializersExecution
  let input ← IO.FS.readFile a.file
  let inputCtx := Parser.mkInputContext input a.file
  let setup? ← a.setup.mapM ModuleSetup.load
  let mainModule ← match setup? with
    | some s => pure s.name
    | none => try moduleNameOfFileName a.file none catch _ => pure `_stdin
  let start ← memSample "start"
  let mut opts : Options := {}
  if let some s := setup? then opts := opts.mergeBy (fun _ _ v => v) s.options.toOptions
  -- serial: each command, with its proofs, finished before the next
  opts := Elab.async.set opts false
  if let some s := setup? then s.dynlibs.forM Lean.loadDynlib
  let (header, parserState, msgs) ← Parser.parseHeader inputCtx
  let header : HeaderSyntax := header
  let (env, msgs) ← loadHeader header (setup?.bind (·.imports?) |>.getD header.imports)
    (setup?.any (·.isModule) || header.isModule) opts msgs inputCtx (believerTrustLevel () + 1) setup? mainModule
  if msgs.hasErrors then
    for m in msgs.toList do IO.eprintln (← m.toString)
    return 3
  IO.println (Json.mkObj ([("imports", Json.bool true)] ++ start ++ (← memSample "after"))).compress
  let opts' ← Language.Lean.reparseOptions opts
  let cmdState := { Command.mkState env msgs opts' with infoState.enabled := true }
  let mut st : Frontend.State := { commandState := cmdState, parserState, cmdPos := parserState.pos }
  let mut i := 0
  repeat
    let before ← memSample "before"
    let (done, st') ← (Frontend.processCommand { inputCtx }).run st
    -- the kernel's checks of what the command declared
    let _ ← IO.wait st'.commandState.env.checked
    let after ← memSample "after"
    if let some cmd := st'.commands.back? then
      if let some p := cmd.getPos? then
        let e := (cmd.getTailPos?).getD p
        let line := (inputCtx.fileMap.toPosition p).line
        let text := ((String.Pos.Raw.extract input p e).splitOn "\n").headD ""
        IO.println (Json.mkObj ([("command", toJson i), ("line", toJson line),
          ("end_line", toJson (inputCtx.fileMap.toPosition e).line), ("name", Json.str (declaredName cmd)),
          ("text", Json.str (String.ofList (text.toList.take 100)))] ++ before ++ after)).compress
    i := i + 1
    st := { st' with commands := #[] }
    if done then break
  let log := st.commandState.messages
  for m in log.toList do
    if m.severity == .error then IO.eprintln (← m.toString)
  return if log.hasErrors then 1 else 0

/-! ## A file's `set_option`s, read by Lean's parser (`--set-options`)

`leanprof elab --no-driver` elaborates with `lean`, which lets a file's `set_option` win
over the options the profile needs. It asks the driver which `set_option`s the file has.
The file is read by Lean's own parser, with its imports and its setup, so that what is
parsed is what `lean` parses: a value on the next line, the imports' notation, notation the
file declares or opens. Nothing of the file is elaborated or evaluated but what decides
how the rest parses, by Lean's own elaborators (`parsingCommand`): every other command,
an imported custom command among them, is only parsed, so that nothing the file does
happens twice (here, and in the `lean` that profiles it). For the same reason the imports'
initializers do not run (`loadImportsOnly`), nor are plugins or shared libraries loaded.
Linters do not run. Each
`set_option` (command, `set_option ... in`, term, tactic) is printed as
`{"name", "value", "line"}`, then `{"unparsed": N}`: commands that did not parse here
(syntax a command that is not run here would have declared). Each of those is printed
first as `{"unparsed_line": L, "options": [...]}`: the registered options its lines name
(`optionsNamed`), so that one which names none of the options the profile needs can be
told from a `set_option` of them. -/

/-- The commands that decide how what follows parses (`parsingCommand`), which
`--set-options` runs with Lean's own elaborators: the scope commands (`namespace`,
`section`, `end`, `open`: the notation they bring into scope), and the syntax
declarations (`syntaxKinds`). `infix` and the like, and `... in`, are macros, expanded as
`lean` expands them (a macro is a pure function: it has no effect). -/
def scopeKinds : Array SyntaxNodeKind :=
  #[``Lean.Parser.Command.namespace, ``Lean.Parser.Command.section, ``Lean.Parser.Command.end,
    ``Lean.Parser.Command.open]

/-- The syntax declarations: each declares a parser, as a definition of its own
(`declaration`, which runs within one of them only), and `macro`, `elab`, `notation` its
rules, which are not run (`macro_rules`, `elab_rules`, an unexpander). -/
def syntaxKinds : Array SyntaxNodeKind :=
  #[``Lean.Parser.Command.syntax, ``Lean.Parser.Command.syntaxAbbrev, ``Lean.Parser.Command.syntaxCat,
    ``Lean.Parser.Command.macro, ``Lean.Parser.Command.elab, ``Lean.Parser.Command.notation]

def parsingCommand (k : SyntaxNodeKind) (within : List SyntaxNodeKind) : Bool :=
  scopeKinds.contains k || syntaxKinds.contains k ||
    (k == ``Lean.Parser.Command.declaration && within.head?.any syntaxKinds.contains)

/-- The command elaborators of `env` as `--set-options` runs them: Lean's own for
`parsingCommand` (`builtins`, the original ones), nothing for every other command and
for every elaborator not Lean's own. `within`: the commands being run, innermost first.
Applied again after each scope command, which brings into scope the elaborators
declared `scoped` in the namespaces it opens. -/
partial def parseOnly (builtins : KeyedDeclsAttribute.Table Command.CommandElab)
    (within : IO.Ref (List SyntaxNodeKind)) (env : Environment) : Environment :=
  Command.commandElabAttribute.ext.modifyState env fun s =>
    { s with table := s.table.fold (init := {}) fun t k es =>
        t.insert k (es.map fun e => { e with value := fun stx => do
          let original := if e.isBuiltin then (builtins.findD k []).find? (·.declName == e.declName) else none
          let some original := original | return
          unless parsingCommand k (← within.get) do return
          within.modify (k :: ·)
          try original.value stx finally within.modify List.tail
          if scopeKinds.contains k then
            modifyEnv (parseOnly builtins within) }) }

/-- The `set_option`s in `stx` (command, term, tactic), as (option, value, position). -/
partial def setOptionsIn (stx : Syntax) : Array (String × String × String.Pos.Raw) :=
  let here := if stx.isOfKind ``Lean.Parser.Command.«set_option» || stx.isOfKind ``Lean.Parser.Term.«set_option» ||
      stx.isOfKind ``Lean.Parser.Tactic.«set_option» then
    #[(stx[1].getId.eraseMacroScopes.toString, ((stx[3].reprint.getD "").trimAscii.toString), (stx.getPos?).getD 0)]
  else #[]
  stx.getArgs.foldl (fun out a => out ++ setOptionsIn a) here

/-- The registered options (`decls`) that `text` names: its words, as Lean writes
names (letters, digits, `_`, `'`, `.`), that are an option's name. -/
def optionsNamed (decls : OptionDecls) (text : String) : Array String := Id.run do
  let mut out : Array String := #[]
  let mut word := ""
  for c in text.toList ++ [' '] do
    if c.isAlphanum || c == '_' || c == '\'' || c == '.' then
      word := word.push c
    else
      if !word.isEmpty && decls.contains word.toName && !out.contains word then out := out.push word
      word := ""
  return out

/-- The imports' environment as `lean` loads it (`processHeaderCore`), but for one
thing: no imported module's initializer runs (its `initialize` blocks; no plugin is
loaded). `lean`, which profiles the file afterwards, runs them; run here as well, an
effect they have outside Lean (a file written, a process started) would happen twice.
Each environment extension Lean registers gets the imported entries, as `importModules
(loadExts := true)` gives them, but without its step that runs the `[init]` declarations:
the notation, syntax and scoped entries the file is parsed with are such entries. What
only an imported initializer declares (an extension, a parser alias, an option) is not
there; a command that needs it does not parse, and is reported as such (`unparsed`). -/
def loadImportsOnly (imports : Array Import) (isModule : Bool) (opts : Options) (msgs : MessageLog)
    (inputCtx : Parser.InputContext) (startPos : String.Pos.Raw) (trustLevel : UInt32)
    (setup? : Option ModuleSetup) (mainModule : Name) : IO (Environment × MessageLog) := do
  try
    let env ← importModules (loadExts := false) (level := if isModule then .exported else .private)
      imports opts trustLevel (arts := setup?.map (·.importArts) |>.getD {})
    let mut env := env
    for ext in ← persistentEnvExtensionsRef.get do
      let s := ext.toEnvExtension.getState (asyncMode := .sync) env
      let state ← ext.addImportedFn s.importedEntries { env, opts }
      env := ext.toEnvExtension.setState (asyncMode := .sync) env { s with state := state }
    return (env.setMainModule mainModule |>.setModulePackage (setup?.bind (·.package?)), msgs)
  catch e =>
    let pos := inputCtx.fileMap.toPosition startPos
    let msg : Message := { fileName := inputCtx.fileName, data := toString e, pos }
    return (← mkEmptyEnvironment, msgs.add msg)

def setOptionsRun (a : Args) : IO UInt32 := do
  initSearchPath (← findSysroot)
  let input ← IO.FS.readFile a.file
  let inputCtx := Parser.mkInputContext input a.file
  let setup? ← a.setup.mapM ModuleSetup.load
  let mainModule ← match setup? with
    | some s => pure s.name
    | none => try moduleNameOfFileName a.file none catch _ => pure `_stdin
  let mut opts : Options := {}
  if let some s := setup? then opts := opts.mergeBy (fun _ _ v => v) s.options.toOptions
  opts := Elab.async.set opts false
  -- the setup's shared libraries are not loaded: their code would run without its
  -- module's initializer (`loadImportsOnly`); the imports' code is interpreted instead
  let (header, parserState, msgs) ← Parser.parseHeader inputCtx
  let header : HeaderSyntax := header
  let (env, msgs) ← loadImportsOnly (setup?.bind (·.imports?) |>.getD header.imports)
    (setup?.any (·.isModule) || header.isModule) opts msgs inputCtx header.startPos (believerTrustLevel () + 1)
    setup? mainModule
  if msgs.hasErrors then
    for m in msgs.toList do IO.eprintln (← m.toString)
    return 3
  let env := parseOnly (← Command.commandElabAttribute.tableRef.get) (← IO.mkRef []) env
  Command.lintersRef.set #[]
  let opts' ← Language.Lean.reparseOptions opts
  let mut st : Frontend.State :=
    { commandState := Command.mkState env msgs opts', parserState, cmdPos := parserState.pos }
  let mut unparsed := 0
  let decls ← getOptionDecls
  let lines := input.splitOn "\n"
  repeat
    let first := (inputCtx.fileMap.toPosition st.parserState.pos).line
    let (done, st') ← (Frontend.processCommand { inputCtx }).run st
    for cmd in st'.commands do
      if cmd.hasMissing then
        unparsed := unparsed + 1
        -- every line it spans, to where the parser went on: whatever it skipped too
        let last := (inputCtx.fileMap.toPosition st'.parserState.pos).line
        let text := "\n".intercalate ((lines.drop (first - 1)).take (last + 1 - first))
        IO.println (Json.mkObj [("unparsed_line", toJson first),
          ("options", toJson (optionsNamed decls text))]).compress
      for (name, value, pos) in setOptionsIn cmd do
        IO.println (Json.mkObj [("name", Json.str name), ("value", Json.str value),
          ("line", toJson (inputCtx.fileMap.toPosition pos).line)]).compress
    st := { st' with commands := #[] }
    if done then break
  IO.println (Json.mkObj [("unparsed", toJson unparsed)]).compress
  return 0

/-! ## Where constants are declared

`leanprof elab` looks the constants behind the work up in the environment of the
profiled modules. It reads only `.olean` files of its own Lean; for a project on
another Lean it asks this driver, built with the project's Lean:
`--locate REQUEST.json`, where the request is `{"modules": [...], "names": [...]}`,
prints `{"NAME": [module, line, unfoldable]}`. -/

/-- `Foo.bar`, `«a b».c`, `_private.M.0.f` as a `Name`. -/
def parseName (s : String) : Name := Id.run do
  let mut parts : Array String := #[]
  let mut cur := ""
  let mut inQuote := false
  for c in s.toList do
    if c == '«' then inQuote := true
    else if c == '»' then inQuote := false
    else if c == '.' && !inQuote then
      parts := parts.push cur
      cur := ""
    else cur := cur.push c
  parts := parts.push cur
  return parts.foldl (fun n p => match p.toNat? with
    | some k => if p.all Char.isDigit then .num n k else .str n p
    | none => .str n p) .anonymous

def lookup (env : Environment) (names : Array String) (out : Std.HashMap String Json) : Std.HashMap String Json := Id.run do
  let mut out := out
  for s in names do
    if out.contains s then continue
    let n := parseName s
    let ranges? := declRangeExt.find? (level := .server) env n <|> declRangeExt.find? env n <|>
      -- auxiliary recursors and `match_` functions: the declaration they belong to
      declRangeExt.find? (level := .server) env n.getPrefix
    let some ranges := ranges? | continue
    let some idx := env.getModuleIdxFor? n | continue
    let some mod := env.header.moduleNames[idx.toNat]? | continue
    let unfoldable := match env.find? n with
      | some (.defnInfo _) | some (.thmInfo _) | some (.opaqueInfo _) => true
      | _ => false
    -- a copy: the module's name lives in its .olean data, unmapped after `withImportModules`
    out := out.insert s (Json.arr #[Json.str (String.ofList mod.toString.toList), toJson ranges.range.pos.line, Json.bool unfoldable])
  return out

def locate (request : String) : IO UInt32 := do
  initSearchPath (← findSysroot)
  let j ← IO.ofExcept (Json.parse (← IO.FS.readFile request))
  let strs (k : String) : Array String :=
    ((j.getObjVal? k >>= Json.getArr?).toOption.getD #[]).filterMap fun x => x.getStr?.toOption
  let names := strs "names"
  let mut built : Array Import := #[]
  for m in (strs "modules").toList.eraseDups do
    if let some f ← (try some <$> findOLean (parseName m) catch _ => pure none) then
      if ← f.pathExists then built := built.push { module := parseName m }
  let mut out : Std.HashMap String Json := {}
  if !built.isEmpty then
    let joint ← try some <$> importModules built {} (loadExts := false) catch _ => pure none
    if let some env := joint then
      out := lookup env names out
    else
      -- modules that cannot be imported together (two executables' `main`): one at a time
      for m in built do
        if names.all out.contains then break
        try out ← unsafe withImportModules #[m] {} fun env => pure (lookup env names out)
        catch _ => pure ()
  IO.println (Json.mkObj out.toList).compress
  return 0

end Leanprof.ElabDriver

def main (args : List String) : IO UInt32 := do
  if args == ["--githash"] then
    IO.println Lean.githash
    return 0
  if let ["--locate", request] := args then
    return ← Leanprof.ElabDriver.locate request
  if let "--set-options" :: rest := args then
    match Leanprof.ElabDriver.parseArgs {} rest with
    | .ok a => return ← Leanprof.ElabDriver.setOptionsRun a
    | .error e => IO.eprintln s!"leanprof-elab-driver: {e}"; return 2
  if let "--memory" :: rest := args then
    match Leanprof.ElabDriver.parseArgs {} rest with
    | .ok a => return ← Leanprof.ElabDriver.memoryRun a
    | .error e => IO.eprintln s!"leanprof-elab-driver: {e}"; return 2
  match Leanprof.ElabDriver.parseArgs {} args with
  | .error e =>
    IO.eprintln s!"leanprof-elab-driver: {e}\nusage: leanprof-elab-driver [--compact] [--heartbeats] [--defs] [--counts] [--why] [--sequential] [--threshold N] [--setup FILE] FILE.lean"
    return 2
  | .ok a => Leanprof.ElabDriver.run a
