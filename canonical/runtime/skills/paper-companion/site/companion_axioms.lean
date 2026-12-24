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
shared dependency is read once.
-/
import Lean

open Lean

/-- The axioms found so far for each constant, and those of the constant being walked. -/
structure Walk where
  seen : NameMap (Array Name) := {}
  axioms : NameSet := {}

/-- Walk the constants `c` depends on and record its axioms in `seen`. A constant met again while it is
being walked (an inductive type and its constructors) counts as having none, as in `Lean.CollectAxioms`. -/
partial def walk (env : Environment) (c : Name) : StateM Walk Unit := do
  if let some found := (← get).seen.find? c then
    modify fun s => { s with axioms := found.foldl (·.insert ·) s.axioms }
    return
  let saved := (← get).axioms
  modify fun s => { s with axioms := {}, seen := s.seen.insert c #[] }
  let visit (e : Expr) : StateM Walk Unit := e.getUsedConstants.forM (walk env)
  match env.find? c with
  | some (.axiomInfo v) =>
    modify fun s => { s with axioms := s.axioms.insert c }
    visit v.type
  | some (.defnInfo v) => visit v.type *> visit v.value
  | some (.thmInfo v) => visit v.type *> visit v.value
  | some (.opaqueInfo v) => visit v.type *> visit v.value
  | some (.quotInfo _) => pure ()
  | some (.ctorInfo v) => visit v.type
  | some (.recInfo v) => visit v.type
  | some (.inductInfo v) => visit v.type *> v.ctors.forM (walk env)
  | none => pure ()
  let found := (← get).axioms.toArray.qsort Name.lt
  modify fun s => { s with seen := s.seen.insert c found, axioms := found.foldl (·.insert ·) saved }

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
      walk full n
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
