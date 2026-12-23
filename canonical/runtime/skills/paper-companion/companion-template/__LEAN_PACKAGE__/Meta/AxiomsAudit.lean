-- SPDX-License-Identifier: Apache-2.0
import {{LEAN_PACKAGE}}

/-!
# Axioms of the main theorems

`lake env lean {{LEAN_PACKAGE}}/Meta/AxiomsAudit.lean` prints the axioms of every main
theorem. The library does not import this file. Each main theorem listed in
`companion/correspondence.json` appears here exactly once, and it may depend only on
axioms listed there for it: no axiom, or some of `propext`, `Classical.choice` and
`Quot.sound`.

A separate axiom-audit module follows HighContrastHomogenization
(https://github.com/scottnarmstrong/HighContrastHomogenization).
-/

-- One line per main theorem, for example:
-- #print axioms {{LEAN_PACKAGE}}.mainTheorem
