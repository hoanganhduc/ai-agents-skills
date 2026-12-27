-- fill: `import Challenge.<File>` for the files of Challenge/. They hold copies of every definition of
-- this project behind the statements, one file for each file of the project that holds some: Lean shares
-- its internal functions for pattern matching within a file, so another division gives them other names,
-- and the comparison fails. When the statements use no definition of this project, there is no such folder;
-- import the modules of Mathlib, or of another library, that hold the definitions.

/-!
# Statements checked by the comparator

This file states exactly the theorems selected in `comparator.json` from `{{MAIN_MODULE}}`, each with `sorry` in place of its proof.
-- fill: "The files in `Challenge/` repeat every definition of this project that these statements use.
-- They import nothing from the project, so they can be read on their own."; or, without this folder,
-- "It imports nothing from the project, so it can be read on its own."

`lake comparator --config comparator.json` compares this file with `{{MAIN_MODULE}}`. The
configuration names all theorems below. The comparison succeeds only if

* every theorem below is proved in `{{MAIN_MODULE}}` with the same statement;
* every definition behind the statements has the same type and the same body on both sides;
* the proofs use no axioms except `propext`, `Quot.sound` and `Classical.choice`;
* the Lean kernel accepts the proofs.

This file and its imports specify the claims covered by the comparison.
The comparison ignores comments and the names of bound variables. Whether the definitions express the
notions of the paper remains a question for the reader. The `sorry`s here are intentional. No other
file of the project imports this one or contains a `sorry`.

## How to read the statements

-- fill: one item, "* ", for each notion that these statements use: what it means, how it encodes that of
-- the paper, and which hypotheses are published results that are not proved here
-/

-- fill: {{MAIN_THEOREM}} and the other theorems of comparator.json in their namespaces, each with
-- `:= by sorry` as its whole proof and without `:=`, `=>` or `where` in its statement: `fun x ↦ …` and
-- `@f V …` do without them. The docstring of each quotes, in “…”, the LaTeX source of every numbered
-- statement that the paper marks with its name, without the title, the label and the comments, or, when
-- the paper marks it only at another passage, such as a footnote, words of this passage;
-- scripts/gen_correspondence.py compares them. Below the quotation it says how to read the Lean statement.
