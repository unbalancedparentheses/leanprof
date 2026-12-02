/-!
A proof that is slow because a local wrapper hides the head of the goal: `exact h`
must show `(out s).vals 8 "x" = v` from `h : (step s).2.vals 8 "x" = v`. `out s` is
`(step s).2` by definition, but `isDefEq` does not unfold `out` first: `Env.vals` is
a projection, so it unfolds `Env.vals` on both sides and `whnf` evaluates `step`
(every `work` condition of `run`). `rw [out]` before `exact h` makes both sides the
same term (`fast`). With `lean -Dprofiler=true` (Lean 4.32.1), `exact h` in `slow`
takes about 100 ms and the proof of `fast` under 2 ms.
`leanprof elab --why Examples/ElabWrapper.lean` suggests unfolding `out`
(`Leanprof/ElabWhy.lean`, the `wrapper` finding). Not part of any executable.
-/

namespace ElabWrapper

-- `whnf` of `step` goes deeper than the default allows
set_option maxRecDepth 4000

structure Env where
  vals : Nat → String → Nat

/-- Work that `whnf` can only do one step at a time. -/
def work : Nat → Nat → Nat
  | 0, a => a
  | n + 1, a => if work n a % 3 == 0 then work n a + 1 else work n a + 2

/-- An interpreter: which branch is taken depends on `work`. -/
def run : List Nat → Nat → Env → Nat × Env
  | [], s, e => (s, e)
  | k :: ks, s, e => if work 30 k % 2 == 0 then run ks (s + k) e else run ks s e

/-- The expensive definition (a library's `stepDesign`). -/
def step (s : Nat) : Nat × Env := run (List.range 30) s { vals := fun _ _ => 0 }

/-- A thin local wrapper around it. -/
def out (s : Nat) : Env := (step s).2

theorem slow (s v : Nat) (h : (step s).2.vals 8 "x" = v) : (out s).vals 8 "x" = v := by
  exact h

theorem fast (s v : Nat) (h : (step s).2.vals 8 "x" = v) : (out s).vals 8 "x" = v := by
  rw [out]
  exact h

end ElabWrapper
