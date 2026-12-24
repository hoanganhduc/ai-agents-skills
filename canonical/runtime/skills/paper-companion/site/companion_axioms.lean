/-
SPDX-License-Identifier: Apache-2.0

The axioms of Lean declarations, for the paper-companion lane of ai-agents-skills:

  lake env lean --run companion_axioms.lean <module>... -- @<file of names, one per line>

The modules are imported without running their initializers and without their environment extensions. For
each name, one JSON object: {"name", "axioms"} with the axioms its declaration depends on, or
{"name", "missing": true}. The axioms are read from the declarations themselves, not from the text
`#print axioms` prints, which a library's own macros or a `#print "..."` line can imitate, and not from the
axioms Lean stores for each declaration of a built module, which `#print axioms` reads.

The walk follows `Lean.CollectAxioms` of Lean 4 (Apache-2.0, https://github.com/leanprover/lean4), whose
walk with a cache shared across declarations is not public: one walk serves every name, so the body of a
shared dependency is read once. Unlike that walk, it keeps no partial result for a constant met in a cycle, so
the axioms of a name do not depend on the names walked before it.
-/
import Lean

open Lean

/-- The axioms of each constant whose walk is complete, the depth of each constant being walked, and the axioms
gathered for the constant being walked. -/
structure Walk where
  seen : NameMap (Array Name) := {}
  active : NameMap Nat := {}
  axioms : NameSet := {}

/-- The lower of two depths of constants being walked; `none` is no such constant. -/
def lower : Option Nat → Option Nat → Option Nat
  | none, b => b
  | a, none => a
  | some a, some b => some (min a b)

/-- Walk the constants `c` depends on, `c` being at depth `depth` of the walk, and merge its axioms into those of
the constant above it. The result is the lowest depth of a constant being walked that the walk met: a constant
met again while it is walked (an inductive type through its constructors, a mutual block) adds its axioms when
its own walk ends. `c`'s axioms are complete, and kept in `seen`, only when the walk met no such constant above
`c`; otherwise a later walk reads `c` again. `Lean.CollectAxioms` keeps a constant met in a cycle with the
axioms found so far, which a later declaration walked with the same cache would read short. -/
partial def walk (env : Environment) (depth : Nat) (c : Name) : StateM Walk (Option Nat) := do
  let s ← get
  if let some found := s.seen.find? c then
    set { s with axioms := found.foldl (·.insert ·) s.axioms }
    return none
  if let some d := s.active.find? c then
    return some d
  let saved := s.axioms
  set { s with axioms := {}, active := s.active.insert c depth }
  let visit (names : Array Name) : StateM Walk (Option Nat) := do
    let mut low : Option Nat := none
    for d in names do
      low := lower low (← walk env (depth + 1) d)
    return low
  let mut low : Option Nat := none
  match env.find? c with
  | some (.axiomInfo v) =>
    modify fun s => { s with axioms := s.axioms.insert c }
    low ← visit v.type.getUsedConstants
  | some (.defnInfo v) =>
    low ← visit (v.type.getUsedConstants ++ v.value.getUsedConstants)
  | some (.thmInfo v) =>
    low ← visit (v.type.getUsedConstants ++ v.value.getUsedConstants)
  | some (.opaqueInfo v) =>
    low ← visit (v.type.getUsedConstants ++ v.value.getUsedConstants)
  | some (.quotInfo _) => pure ()
  | some (.ctorInfo v) =>
    low ← visit v.type.getUsedConstants
  | some (.recInfo v) =>
    low ← visit v.type.getUsedConstants
  | some (.inductInfo v) =>
    low ← visit (v.type.getUsedConstants ++ v.ctors.toArray)
  | none => pure ()
  let found := (← get).axioms.toArray.qsort Name.lt
  let above : Bool := match low with
    | some d => d < depth
    | none => false
  modify fun s => { s with
    active := s.active.erase c,
    seen := if above then s.seen else s.seen.insert c found,
    axioms := found.foldl (·.insert ·) saved }
  return if above then low else none

def main (args : List String) : IO UInt32 := do
  let modules := args.takeWhile (· != "--")
  let rest := (args.dropWhile (· != "--")).drop 1
  let names ← match rest with
    | [arg] =>
      if arg.startsWith "@" then
        let text ← IO.FS.readFile (System.FilePath.mk (arg.drop 1).toString)
        pure ((text.splitOn "\n").filter (· != ""))
      else pure [arg]
    | _ => pure rest
  if modules.isEmpty || names.isEmpty then
    IO.eprintln "usage: lean --run companion_axioms.lean <module>... -- @<file of names>"
    return 2
  initSearchPath (← findSysroot)
  let env ← importModules (modules.map fun m => { module := m.toName }).toArray {} (trustLevel := 1024)
  -- As `Lean.CollectAxioms` does, read the bodies that the module system keeps private too.
  let full := env.setExporting false
  let lookup (name : String) : StateM Walk (Option (Array Name)) := do
    let n := name.toName
    if full.contains n then
      discard <| walk full 0 n
      return some ((← get).seen.find? n |>.getD #[])
    else
      return none
  let (found, _) := (names.mapM lookup).run {}
  for (name, axioms) in names.zip found do
    match axioms with
    | some list =>
      IO.println (Json.mkObj [("name", toJson name), ("axioms", toJson (list.map (·.toString)))]).compress
    | none => IO.println (Json.mkObj [("name", toJson name), ("missing", toJson true)]).compress
  return 0
