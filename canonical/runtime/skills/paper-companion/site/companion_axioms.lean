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
walk with a cache shared across declarations is not public: one walk serves every name, so each body is read
once. Unlike that walk, it gathers the axioms of a cycle (an inductive type and its constructors, a mutual block)
as one, with Tarjan's algorithm, and keeps no partial result for a constant met in a cycle, so the axioms of a
name do not depend on the names walked before it.
-/
import Lean

open Lean

/-- The walk's state: the axioms of every constant whose cycle is closed; the entry number of every constant
still open (being walked, or walked but in a cycle not yet closed), and the open constants in entry order; the
next entry number; and the axioms gathered for the constant being walked. -/
structure Walk where
  seen : NameMap (Array Name) := {}
  index : NameMap Nat := {}
  stack : List Name := []
  next : Nat := 0
  axioms : NameSet := {}

/-- The lower of two entry numbers of open constants; `none` is no such constant. -/
def lower : Option Nat → Option Nat → Option Nat
  | none, b => b
  | a, none => a
  | some a, some b => some (min a b)

/-- Walk the constants `c` depends on and merge its axioms into those of the constant above it; the result is the
lowest entry number of an open constant the walk met. The constants that reach each other (an inductive type and
its constructors, a mutual block) form a cycle, found as in Tarjan's algorithm: an open constant met again is not
walked again, and when the constant the cycle was entered at finishes, every constant of the cycle gets the axioms
gathered for the whole cycle, which all of them reach. So each body is read once, and no constant keeps the
partial result that `Lean.CollectAxioms` keeps for a constant met in a cycle. -/
partial def walk (env : Environment) (c : Name) : StateM Walk (Option Nat) := do
  let s ← get
  if let some found := s.seen.find? c then
    set { s with axioms := found.foldl (·.insert ·) s.axioms }
    return none
  if let some n := s.index.find? c then
    return some n
  let entry := s.next
  let saved := s.axioms
  set { s with axioms := {}, index := s.index.insert c entry, stack := c :: s.stack, next := entry + 1 }
  let visit (names : Array Name) : StateM Walk (Option Nat) := do
    let mut low : Option Nat := none
    for d in names do
      low := lower low (← walk env d)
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
  let gathered := (← get).axioms
  let root : Bool := match low with
    | some n => n >= entry
    | none => true
  if root then
    -- Close the cycle: pop the open constants down to `c`, each with the axioms of the whole cycle.
    let found := gathered.toArray.qsort Name.lt
    let mut stack := (← get).stack
    let mut members : Array Name := #[]
    let mut closed := false
    while !closed do
      match stack with
      | x :: rest =>
        stack := rest
        members := members.push x
        closed := x == c
      | [] => closed := true
    modify fun s => { s with
      seen := members.foldl (fun m x => m.insert x found) s.seen,
      index := members.foldl (fun m x => m.erase x) s.index,
      stack := stack,
      axioms := gathered.toArray.foldl (·.insert ·) saved }
    return none
  else
    modify fun s => { s with axioms := gathered.toArray.foldl (·.insert ·) saved }
    return low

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
      discard <| walk full n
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
