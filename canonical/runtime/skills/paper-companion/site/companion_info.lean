/-
SPDX-License-Identifier: Apache-2.0
Facts about Lean names for a paper-companion site, read from the built library.

Run inside the paper's Lake project:
  lake env lean --run companion_info.lean <module>... -- <name>...
The modules are imported with their environment extensions, so that signatures are printed with
the notations of Lean and Mathlib; loading the extensions runs the `initialize` code of the imported
modules, which `lake build` of the same library has already run. For each name one JSON object is
printed on its own line:
- a declaration: kind, signature, docstring, module and source lines;
- a module name: the same facts for each declaration it holds (marks may name a whole module);
- anything else: kind "missing".
-/
import Lean
open Lean Meta

def kindOf : ConstantInfo → String
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "def"
  | .axiomInfo _ => "axiom"
  | .opaqueInfo _ => "opaque"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"
  | .quotInfo _ => "quot"

def runMeta (env : Environment) (x : MetaM α) : IO α := do
  let ctx : Core.Context := { fileName := "<companion>", fileMap := default, options := {} }
  let (a, _) ← (x.run' {} {}).toIO ctx { env }
  return a

/-- Declarations Lean adds to every structure or inductive type. -/
def generatedSuffixes : List String := ["inj", "injEq", "sizeOf_spec", "noConfusionType", "ctorIdx"]

/-- Declarations a reader would look for: no internal, generated or auxiliary names, and none of
the reserved names Lean makes on demand (equation lemmas, `congr_simp`). -/
def listed (env : Environment) (name : Name) : Bool :=
  !name.isInternal && !isAuxRecursor env name && !isNoConfusion env name && !isMatcherCore env name &&
    !isReservedName env name &&
    !name.components.any (fun part => part.toString.startsWith "match_") &&
    (match name with
     | .str _ last => !generatedSuffixes.contains last
     | _ => true) &&
    match env.find? name with
    | some (.ctorInfo _) | some (.recInfo _) | none => false
    | _ => true

partial def describe (env : Environment) (name : Name) : IO Json := do
  match env.find? name with
  | some info =>
    -- A mark names one thing: a declaration whose name is also a module's is reported, not guessed.
    if env.header.moduleNames.contains name then
      return Json.mkObj [("name", toJson name.toString), ("kind", toJson "ambiguous")]
    let doc ← findDocString? env name
    let moduleName := (env.getModuleIdxFor? name).map fun idx => env.header.moduleNames[idx.toNat]!
    let ranges ← runMeta env (findDeclarationRanges? name)
    let signature ← runMeta env do return (← PrettyPrinter.ppSignature name).fmt.pretty 100
    return Json.mkObj [
      ("name", toJson name.toString), ("kind", toJson (kindOf info)),
      ("signature", toJson signature), ("doc", toJson doc),
      ("module", toJson (moduleName.map (·.toString))),
      ("start_line", toJson (ranges.map (·.range.pos.line))),
      ("end_line", toJson (ranges.map (·.range.endPos.line)))]
  | none =>
    match env.header.moduleNames.findIdx? (· == name) with
    | some idx =>
      let names := env.header.moduleData[idx]!.constNames.filter (listed env)
      let declarations ← names.mapM (describe env)
      return Json.mkObj [
        ("name", toJson name.toString), ("kind", toJson "module"),
        ("declarations", Json.arr declarations)]
    | none => return Json.mkObj [("name", toJson name.toString), ("kind", toJson "missing")]

unsafe def main (args : List String) : IO UInt32 := do
  -- importModules may load extensions only after this call; without them, no notation is printed.
  enableInitializersExecution
  let modules := args.takeWhile (· != "--")
  let names := (args.dropWhile (· != "--")).drop 1
  if modules.isEmpty || names.isEmpty then
    IO.eprintln "usage: lean --run companion_info.lean <module>... -- <name>..."
    return 2
  initSearchPath (← findSysroot)
  let env ← importModules (modules.map fun m => { module := m.toName }).toArray {} (trustLevel := 1024)
    (loadExts := true)
  for name in names do
    IO.println (← describe env name.toName).compress
  return 0
