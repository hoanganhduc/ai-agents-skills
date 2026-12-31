# Math Manuscript Style

This overlay applies to mathematical manuscripts, TCS notes, graph-theoretic
drafts, proof sketches, Lean-synchronized papers, and similar technical prose.
It extends `writing-style-settings.md`.

For combinatorics and graph theory, also apply
`graph-combinatorics-style.md`, which carries the terminology and notation
conventions specific to those fields.

Every rule below states what to do and why it helps the reader. A rule you
cannot explain to a student does not belong in a manuscript.

## How Notation Is Written Here

Mathematical notation in this document, and in the overlays that extend it, is
written as LaTeX inside `$...$`. So the rules below say $xy$-path, $\Delta(G)$
and $v \in V(G)$ rather than spelling those out in plain characters or Unicode.
Read every such span as LaTeX source, and reproduce it as LaTeX.

The same applies to the manuscript being written: every mathematical symbol that
appears in running prose goes in math mode, including a bare variable name.

- Wrong: `Let G be a graph with n vertices, and let k be at most n.`
- Right: `Let $G$ be a graph with $n$ vertices, and let $k$ be at most $n$.`

A symbol set as ordinary text gets the wrong font, the wrong spacing, and the
wrong line-breaking, and the difference is visible on the page. Backticks in
these documents mark literal text — a package name, a command, a term being
discussed as a word — and never mathematics.

## Activation

Use this overlay whenever the writing task contains theorem statements, formal
definitions, mathematical notation, proof text, graph-theoretic terminology, or
LaTeX manuscript source. Record it in `active_overlays` as
`math-manuscript-style`.

When the subject is graphs, digraphs, hypergraphs, designs, posets, matroids or
other finite combinatorial structures, load `graph-combinatorics-style.md` as
well and record `graph-combinatorics-style` in `active_overlays` alongside this
one. Route conditional overlays here so consumers do not have to list each
domain overlay individually.

When the requested output is a Mathematical Reviews/MathSciNet or zbMATH
bibliographic review, load `mathscinet-zbmath-review-style.md` and record
`mathscinet-zbmath-review-style` in `active_overlays`. Do not infer that the
reviewed item was supplied by either service merely because the user requests
a review for that service.

## Definitions And Notation

Define every nonstandard concept and every piece of notation before first use
in a formal statement or argument. An informal introductory mention may precede
that definition under the placement rules below.
A domain overlay may admit a basic field-standard term without an explicit
definition only after its standard meaning and notation have been checked; if
conventions vary or the intended meaning is narrower, define it locally.

Place each definition by where the concept is used. Unless the author or the
project settings ask for a different arrangement, use this default:

- a concept used in several sections of the paper goes in the preliminaries,
  even if it is used only a few times; shared notation goes there only when it
  prevents ambiguity or reduces real repetition later;
- a concept used only within one section, whether in one paragraph, in one
  proof, or in several places of that section, is defined at its first use, or
  as close before it as the restrictions below allow, however often it is used;
  if it is used only a few times, its definition is recalled briefly at each
  later use far from it.

Defining a shared concept once in the preliminaries is the reduction of
repetition that the selectivity rule under Sections And Preliminaries asks
for. An informal explanation in the introduction or proof overview does not
replace the formal definition: when the overview uses a term before its formal
definition, it explains the term informally at that point, and the formal
definition is placed by the rules above. If that explanation states the
defining condition, it is the term's first introduction for emphasis, as
described below. Do not define notation inside a theorem, lemma, proposition,
or corollary statement, and do not leave a definition inside a proof when any
text outside that proof also uses it.

Explain what an important concept means; see also the rule below on stating an
important definition twice. When a concept comes from earlier work, cite that
work. Prefer an existing concept to a new one, as described under Terminology
And Jargon.

Define each variable, at least informally, where it first appears. A reader who
meets an undefined symbol stops reading and starts searching.

Mark a term with `\emph{}` at the point where it is defined, and only there. The
emphasis is what lets a reader scanning backwards find the definition, and
seeing the same term unemphasised later confirms they are not at a second
definition.

When an overview or introduction already states a term's defining condition,
that statement is the term's first introduction. Emphasize the term there, and
do not emphasize it again at the later formal restatement.

- Wrong: `A graph is bipartite if its vertex set admits ...`
- Right: `A graph is \emph{bipartite} if its vertex set admits ...`

Use `\emph{}` rather than `\textit{}`. Emphasis nests: inside an italic context
such as a theorem statement, `\emph{}` switches to upright and stays visible,
while `\textit{}` would change nothing the reader can see.

State an important definition twice, in complementary ways. One phrasing gives
the rule, the other gives the idea, and together they survive a careless first
reading.

- Weaker: $L(C,P)$ is the set of all sums $c + p_1 + \dots + p_m$.
- Better: $L(C,P)$ is the set of all sums $c + p_1 + \dots + p_m$; equivalently,
  it is the smallest set containing $C$ and closed under adding elements of $P$.

Use one notation for one thing, and one thing for one notation. If indices run
$1 \le j \le n$ in one place, do not switch to $1 \le k \le n$ elsewhere without a
reason. Reusing a symbol for two meanings costs the reader more than any saving
in letters.

A proof may reuse a local name for a new object only as a narrow exception to
this rule, and it must say so where the new meaning begins, as in "Let $L$ now
denote ...". When a local abbreviation such as $p = p_j$ is used again far from
where it was introduced, repeat it there.

Define local notation formally: state its domain, its codomain when it has one,
its rule, and the statements or the proof in which it holds.

Do not introduce a symbol that the paper never uses again.

To name an object that may not exist, write "Such a ..., if it exists, is
called a ...", with the conditional set off by commas.

Write each definition as a short, complete declarative sentence.

## Notation Economy

Notation should carry the parameters that matter and hide the ones that do not.
Notation is a tool for suppressing detail, so let it suppress the routine detail
and leave the interesting detail visible.

Introduce notation only for what recurs. An expression used once can be written
out; an expression used three or more times earns a name.

Do not get carried away by subscripts. Naming the elements of a set forces
subscripted subscripts on every later subset, so leave the elements unnamed and
speak of elements $x$ and $y$ of $X$ where that is enough.

- Weaker: Let $X = \{x_1, \dots, x_n\}$, then later $\{x_{i_1}, \dots, x_{i_m}\}$.
- Better: Let $X$ be a finite set, then later a subset of $X$.

Give peripheral objects bland names and save suggestive names for the central
ones. "Type I" and "Type II" tell the reader that nothing turns on the name;
a vivid name for a minor object misdirects attention.

Do not name a concept after yourself or after people close to you. Readers
cannot tell whether the name records a debt or a joke.

Stay compatible with the notation already used in the literature you build on.
A reader arriving from those papers should not have to relearn the alphabet.

Follow the field's implicit conventions about which letters denote what — $x$
for a real, $z$ for a complex number, $n$ for a natural number, $\varepsilon$ for a small
positive quantity. These carry type information for free, so a reader who has
forgotten a definition can still follow the argument; violating them costs
attention for no gain.

Put the quantity being controlled on the left of an inequality and the known
bound on the right, and order a bound with its main term first and its error
terms after.

- Weaker: $5 > x$, and $x < \varepsilon + 1$
- Better: $x < 5$, and $x < 1 + \varepsilon$

## Prose Carries The Argument

Write the argument in words and reserve symbols for computation. Plain English
is more informative than a symbol chain, and it costs nothing in rigour.

Separate symbols belonging to different formulas with words.

- Wrong: Consider $S_q$, $q < p$.
- Right: Consider $S_q$, where $q < p$.

Never begin a sentence with a symbol. The reader cannot tell a sentence
boundary from a subscript.

- Wrong: $x^n - a$ has $n$ distinct zeroes.
- Right: The polynomial $x^n - a$ has $n$ distinct zeroes.

Do not use logical symbols such as $\forall$, $\exists$, $\implies$, or $\iff$ as
abbreviations in running prose. Write the words. Logic papers, where these are
the subject matter, are the exception.

Connective words carry the shape of the argument. "also", "but", "since",
"however" tell the reader how the next step relates to the last one, and
deleting them to save space deletes the relation.

A sentence should still read smoothly when every formula in it is replaced by a
nonsense word. Many readers skim formulas on a first pass, and a sentence that
collapses without them cannot be skimmed.

Do not list formulas the way a homework solution does. Tie consecutive steps
together with a running commentary that says what is being done and why.

Prefer plain words to ornamental ones. The purpose of the writing is to inform,
not to impress, and an unusual word costs the reader a pause.

## Terminology And Jargon

Prefer standard terminology over private names. If a nonstandard term is
necessary, define it, explain why it earns its place, and use it only after the
reader has the underlying object in view.

Before defining a new concept, go and look for an existing one that already
covers it. Check the standard references of the field and the papers you are
citing, and search for the notion under the names it would plausibly carry.
This is a search, not a recollection: a concept that is new to you is often
twenty years old under another name.

If an existing notion covers the case, use it, with its established name and
notation, even when your own framing feels more natural. A second name for an
object that already has one splits the literature, and every later reader has to
work out that the two are the same thing before they can use either.

Coin a new concept only when no existing one fits. When you do, say what it
generalises or specialises, name the closest existing notion, and say why that
notion does not suffice. A definition that arrives without that comparison reads
as though the search was never made.

Do not use jargon that the argument does not need. Specialists also read more
comfortably in a non-specialist's vocabulary; unnecessary jargon narrows the
audience without adding precision.

Choose the simpler and more common word wherever one exists, and keep the
sentence forms ordinary. An unfamiliar word makes the reader stop to decide
whether it carries a technical meaning; an unusual construction makes them
re-read to recover the grammar. Neither pause buys anything, and both are paid
by every reader.

- Wrong: `We elucidate the requisite machinery in the sequel.`
- Right: `We set up the machinery we need in the next section.`

The test is whether a competent reader outside your exact sub-problem would
have to look anything up. If the answer is yes and the word was not a technical
term, replace it.

Avoid long strings of nouns used as adjectives. Each noun in the chain could
modify any later one, so the reader has to try the combinations.

- Wrong: `the packet switched data communication network protocol problem`
- Right: `the protocol problem for packet-switched data networks`

Settle terminology once and keep it. Choosing between "vertex" and "node", or
between "nonnegative" and "non-negative", is less important than making the
same choice every time.

Once a concept is defined, write the proofs that use it in the terms and
notation of its definition. A paraphrase makes the reader check that it means
the same thing as the definition.

Preserve distinctions that the language still makes: "imply" is not "infer",
"maximal" is not "maximum", "distinct" is not "unique". A lost distinction
cannot be recovered by the reader.

## Sentence Openings

Use the general research-paper sentence-opening rule from
`writing-style-settings.md`. In mathematical prose, standard openings such as
"Let ... be ...", "Suppose ...", "Assume ...", and "Recall ..." are normal and
should be kept when they give the shortest precise setup. Avoid command-style
openings such as "Set", "Put", "Choose", "Apply", or "Consider" when a full
declarative sentence or a standard setup sentence is clearer.

## Statements

Mathematical statements must be self-contained. All hypotheses, graph classes,
operations, parameters, and reconfiguration rules used in a statement must be
common or defined before the statement.

Keep statements short. Do not define terms, add discussion, or motivate inside
a theorem or lemma; introduce what is needed before the statement so the
statement itself can be read as one claim.

Use the environment that names the statement's role: theorem, proposition,
lemma, or corollary. Do not hide these distinctions behind a generic statement
environment.

State a hardness result for the most restricted class for which it holds, and
mark the restriction with "even", as in "... is $\mathsf{PSPACE}$-complete even
when the input graph is planar".

Do not put the role of a result only in a parenthetical theorem title. Add one
to three short sentences before important statements explaining what the result
says and why it is needed.

Make that lead-in name the statement it introduces ("The next lemma shows that
...", "The following theorem ...") and say what the statement means or what it
is for. A reader then knows which statement the sentence is about and what to
take from it before reading the formal version.

- Keep the lead-in about meaning, not method. How the result is proved belongs
  in the proof opening, not before the statement.
- Do not repeat the statement word for word; a restatement directly above the
  statement tells the reader nothing new.
- Keep the statement's hypotheses. The lead-in must claim neither more nor less
  than the statement, so a condition such as "for connected graphs" stays when
  it restricts the claim.

- Weaker: `Contracting an edge lowers the order by one.` / Lemma. ...
- Better: `The next lemma shows that every graph in the class has a vertex of
  degree at most two, which drives the induction below.` / Lemma. ...

The sentence immediately before a statement must be a complete sentence, or end
with a colon.

- Wrong: `We now have the following` / Theorem. $H(x)$ is continuous.
- Right: `We can now prove the main result of this section.` /
  Theorem. The function $H(x)$ defined in (5) is continuous.

Capitalize numbered names: Theorem 1, Lemma 2, Algorithm 3.

## Sections And Preliminaries

Each section except an introduction or concluding remarks should begin with a
short outline paragraph that starts with "In this section, ..." and says what
the section contains, in order, and why the reader needs it. Begin each
subsection the same way, with "In this subsection, ...". Preliminaries should
be selective: keep terminology or notation only when it prevents ambiguity or
reduces real repetition later.

Unless the venue or the author asks otherwise, make Section 2 the
preliminaries.

Separate parts of the text with section and subsection headings only. Do not
use `\paragraph` headings or bold run-in labels to divide prose or a proof into
steps; open each paragraph with a sentence that says what it does and how it
follows from the previous one.

When the main result is an algorithm, organize the body in the usual order of
an algorithmic paper: describe the whole algorithm, prove that it is correct,
and then analyze its running time, each in its own section. A long structural
argument that the correctness proof uses as a black box is stated where it is
used and proved in a later section, so that the reader meets the complete
algorithm and its analysis first. Keep the number of top-level sections small
enough that the table of contents shows this structure.

Write in modules of one to three pages, each with a stated purpose. Section and
subsection titles are signposts, and a reader who has lost the thread recovers
it from them.

A section that presents a result usually needs more than the result: what the
section contributes, the statement, an interpretation, the idea of the proof,
the limits of the statement, and an example.

Make the opening paragraph the best paragraph, and its first sentence the best
sentence. A reader who stumbles at the start reads the rest defensively.

- Weaker: `An important method for internal sorting is quicksort.`
- Better: `Quicksort is an important method for internal sorting, because ...`

Motivate before you state. Say what the reader is about to get and why it is
worth the effort; a definition introduced by decree is harder to hold on to
than one introduced by a question it answers.

Before a general result, it often helps to give a toy case or a less technical
special case first, for the flavour of the statement and the shape of the
proof — even when that case is already known.

Include heuristic and motivational reasoning, and mark it as such. Put it in a
remark or a footnote so it is never mistaken for part of the formal argument.

Describe your own results without superlatives. Let the statement carry the
weight.

Start a new section at each turning point in the argument, and keep closely
related facts together in one. Place a lemma close to where it is used,
especially when it is used only once.

Put the milestones early and the technical machinery late. A reader should meet
the statement of a key proposition before the details of its proof, and the
learning curve should rise rather than start steep.

Send to an appendix any material that is necessary but different in nature from
the rest of the paper, and demote a peripheral result to a remark or footnote.

Never save the punch line for the last page. A paper whose point arrives at the
end is read as though it had no point until then.

## Proofs

Begin every proof with a sentence that names what is proved and the method,
such as "To show ..., we ...", "We prove ... by ...", "The idea to prove ...
is ...", or "For the converse, we ...". A proof that starts with an
unannounced description of a mechanism leaves the reader guessing what the
sentence is for. For a long, technical, or important proof, follow that
sentence with a short paragraph that explains the idea of the proof, such as
the main induction, reduction, counting argument, case split, or invariant,
before the details begin. Each claim in the opening must be one the proof
actually carries out. If a result has numbered or lettered parts, the proof
should follow the same structure.

Vary the openings of nearby proofs, so that consecutive proofs do not start
with the same words. Common openings in this style are "We prove ... by ...",
"Suppose for contradiction that ...", "It follows from Lemma ... that ...", "We
reduce from ..., which is known to be ...-complete [..].", and "Given ..., we
construct ... as follows."

In a proof, give each step its own sentence, in the order claim,
justification, conclusion, and split a sentence that does two jobs. A
definition or a formal statement may run longer.

Organize a hardness proof in three parts. First state membership in the class
with its justification and citation, as in "Since ... is in $\mathsf{NP}$, ...
is in $\mathsf{PSPACE}$ [..]. It is therefore sufficient to construct a
polynomial-time reduction from ...". Then give the construction ("We construct
... as follows."), and prove correctness in two labelled directions,
($\Rightarrow$) and ($\Leftarrow$).

Announce a case split with its number, as in "There are two cases.", and
reduce a symmetric case explicitly: "By applying the above argument for $Y$
instead of $X$, ...".

End a proof with several cases with "This completes the proof.", and a
symmetric argument with "The proof is similar." or "The proof is analogous."

Do not re-prove what a cited lemma already gives, and do not state a
nontrivial case and its proof in the same sentence. Do not open a sentence in a
proof with "It is obvious that" or "Clearly"; write "One can verify that ..." or
state the fact.

When a proof appears far from its statement, for example in a later section,
restate the statement with its number immediately before the proof, so that
the reader can check the proof without turning back.

- Weaker: `\begin{proof} Contracting an edge lowers the order by one. ...`
- Better: `\begin{proof} To prove the bound, we contract an edge and apply the
  induction hypothesis to the smaller graph. ...`

When the idea is borrowed from earlier work, give the credit with a citation in
a footnote attached to the sentence that states the idea, and add a locator,
such as "[proof of Theorem 4.1]", only when the reader needs it to check the
adapted argument. The credit stays exact, and the opening still
reads as one uninterrupted plan.

Proofs are discovered backwards and must be written forwards. Establish the
lemmas, then combine them, then conclude. A proof that withholds its structure
until the last line reads as a sequence of unmotivated steps.

Keep the argument locally linear. Each sentence should rest on what precedes
it, not on what follows.

- Weaker: By Lemma 1, $2k$ is composite, because $2k$ is even.
- Better: The number $2k$ is even. By Lemma 1, $2k$ is composite.

Prefer a direct proof to a proof by contradiction when both are available.
Contradiction is often the easiest route to a discovery and the hardest route
for a reader.

Tell the reader when a step is being skipped. A gap that is announced is a
convenience; a gap that is concealed is an error the reader must find.

Move long technical arguments to an appendix, and keep the main text
self-contained: no references to lemmas or notation that live only in the
appendix.

Do not nest proof environments. A second proof label before the first
end-of-proof marker leaves the reader unsure which claim is being closed.

Give the most care to the places where the statements suddenly get stronger —
where something true for one value becomes true for many, or where an argument
in dimension $d$ is converted into one in dimension $d+1$. That is where the
idea powering the proof sits, so it is where the reader most needs help. It is
also where a flawed proof usually fails, which is another reason to make the
step explicit rather than brisk.

Remember that a reader who meets an undefined term or an unexplained step stops
there, exactly as a compiler does. A single typo or a missing definition can
halt comprehension of everything after it, so state the dependency between
consecutive steps rather than leaving it to be inferred.

## Quantifiers

State quantifiers in an unambiguous order. Quantifier scope is the most common
silent ambiguity in mathematical prose, and English word order does not always
fix it.

- Ambiguous: for every $n$, we have $n < c$, for some $c$
- Clear: there exists $c$ such that $n < c$ for every $n$
- Clear: for every $n$ there exists $c$ such that $n < c$

Use "each" or "every" for universal quantification over a singular object. The
word "any" reads as "some" in some contexts and "all" in others.

When an asymptotic bound hides quantifiers, state them. $T = O(n^d)$ means
there is a constant, and the reader needs to know what it may depend on.

Place `only` and every other scope-bearing modifier immediately next to the
expression it modifies. A displaced modifier changes which variable, case, or
claim is being restricted.

## Equations And Numbers

Write formulas inline by default, in definitions and proofs as well as in
running prose. Display a formula only when it is long, needs alignment, or is
central to the argument, such as a definition used throughout or a formula
referred to by number.

Display an important formula on a line of its own, and number the ones that are
referred to from elsewhere.

End a displayed formula with the punctuation its sentence needs at that point:
a period when the sentence ends there, and a comma or nothing when it
continues, as the grammar of the sentence requires.

- Wrong: `we obtain \[ \sum_{v \in V(G)} \deg_G(v) = 2|E(G)| \]` (the sentence ends there)
- Right: `we obtain \[ \sum_{v \in V(G)} \deg_G(v) = 2|E(G)|. \]`
- Right: `\[ \sum_{v \in V(G)} \deg_G(v) = 2|E(G)|, \] because each edge has two ends.`

Avoid inline fractions built with a fraction bar; they shrink the type and
disturb line spacing. Write $(x + 2)/(x + 3)$ instead.

Add `\displaystyle` to an inline formula only when an unavoidable tall or
stacked operator, such as $\sum$, $\prod$, $\bigcup$, $\bigcap$, or a binomial
coefficient, would otherwise be compressed past legibility. An ordinary inline
formula does not take it: the enlarged expression opens up the line spacing
around it and claims an importance the formula does not have. For a fraction,
prefer the slash form above to a displayed fraction bar set inline.

- Wrong: `the bound $\displaystyle 2k + 1$ holds`
- Right: `the bound $2k + 1$ holds` / `$\displaystyle\sum_{v \in S} \deg(v)$`

Use spacing to help the reader parse a long expression, especially around a
conditioning bar or a set-builder colon.

Spell out small numbers used as adjectives, and keep numerals for numbers being
discussed as numbers.

- Wrong: `The method requires 2 passes.`
- Right: `The method requires two passes.` / `Method 2 requires 17 passes.`

## Figures And Examples

Use a figure when prose leaves a structure, process, or proof idea opaque. Put
the figure near the passage that interprets it, define its nonstandard symbols,
and keep its caption aligned with the claim made in the surrounding prose.
Related examples should build on one another when a cumulative sequence makes
the general idea easier to recover.

This semantic decision does not itself trigger figure generation. When a figure
is requested and can be expressed as TikZ, route its production and verification
through `tikz-draw` as specified below.

Say in each caption what the figure or table shows and, for a construction or
key example, what the reader should notice. Refer to every figure and table at
least once, with `\cref`, in the passage that interprets it.

When panels show successive configurations of one object, such as the steps of
a reconfiguration sequence, draw every panel with the same layout and vertex
positions, so that only the change differs.

Refer to the parts of a figure by the objects they show, such as "the vertices
of $X$", not by their position, such as "the middle row".

Introduce a figure by what it shows, as in "\Cref{fig:x} illustrates ..." or
"(See \cref{fig:x} for an example.)".

When a figure supports a proof, refer to it in the proof's opening sentence or
in its caption, not in a separate sentence before the proof.

Every label drawn in a figure names an object that the body text near the
figure introduces; for a panel letter, introduce the panel by what it shows. A
sentence in the caption alone is not enough. An object already introduced in
that nearby text needs no second introduction.

Use one visual convention for one meaning across all figures of a paper, and
state the convention in the captions. By default, draw a token as a dot inside
its vertex circle. Keep label sizes consistent across the panels and figures of
the paper at their placed size.

Place every figure and table with `[ht]`. Do not put a float environment in the
middle of a paragraph in the source; place it just after that paragraph, so
that the paragraph is not split.

Make every figure readable in black and white; do not let color alone carry a
distinction.

## Abstracts

Write the abstract so that it survives being separated from the paper. It is
reproduced on its own by reviewing and indexing services — Zentralblatt and
zbMATH publish authors' abstracts in place of reviews, and arXiv distributes it
as a standalone plain-text field — so anything in it that points back into the
article is lost in transit. That rules out references to numbered sections,
numbered equations, and the bibliography.

State the problem or context, the principal result, what is new, and any
limitation needed to interpret the claim. Mention the method only when it is
part of the contribution. This is a content checklist; the next
paragraph gives the default order.

Unless the venue or the author asks otherwise, write the abstract in 100 to 200
words and four moves, in this order: define the central object or problem
setting in one formal sentence; state the question studied; state the known
landscape in one sentence; announce the results. Open with the defining
sentence. Identify the type of each new result, such as an algorithm, a
hardness result, a structural characterization or a complexity dichotomy.
For papers about graph classes, name the classes studied. When hardness and
tractability hold for adjacent parameter values, say so. Do not restate the
problem definition after announcing the results, do not hedge the main
results, and cut any sentence that does not serve one of the four moves.

Never cite in an abstract by number or by author-year. If a work must be cited
there, supply the whole reference. Under `biblatex` this is `\fullcite`, which
expands the entry in place; naming the work in words does the same job.

- Wrong: `improving the bound of [3]`
- Wrong: `improving the bound of Smith and Jones (2019)`
- Right: `improving the bound of \fullcite{smith2019}`
- Right: `improving the bound of Smith and Jones, "Title", J. Combin. Theory
  Ser. B 137 (2019), 1--23`

The AMS Author Handbook states the rule and the reason directly: *"The abstract
should contain no text references to the bibliography unless the bibliographic
reference is fully supplied. For example, [3] is meaningless to the reader once
the abstract is separated from the article."*

Two practical consequences. First, prefer an abstract with no citation at all;
a result is usually better described than attributed, and the introduction is
where attribution belongs. Second, the arXiv abstract field is plain text with
a 1920-character limit and no macro expansion, so a `\fullcite` does not reach
it — write that reference out there, using the `arXiv:YYMM.NNNNN` form when
citing a preprint.

Use no self-defined macros in the abstract. Write problem names with standard
commands such as `\textsc{...}`, and keep to `\emph{...}` and mathematics
otherwise, so that the abstract can be copied unchanged into a metadata field.

## Introductions

The introduction is where the paper is read or put down. Say what the results
are, why they are new, and where they are proved.

State the key point prominently. A contribution buried in a footnote or a
closing remark will be missed, and the reader will conclude the paper has less
in it than it does.

Unless the author asks otherwise, order the introduction as follows: a
paragraph on the research area, ending with a pointer to surveys such as "For an
overview of this research area, we refer readers to the recent surveys [..].";
a concrete, named example that maps onto the formal framework; the problem
definition with its history and the complexity of the source problem; the known
results, organized by graph class or parameter value, in the form "[Problem] is
known to be [complexity] on [class] [..].", with the most relevant result of
each cited work highlighted by "In particular, they showed that ..."; a
paragraph opening "In this paper, we ..." (or "In this paper, we initiate the
study of ..." for a new problem) that lists the results as items with theorem
references, with a summary table in a longer paper; and, as the last sentence,
"The rest of this paper is organized as follows." In a long paper, the overview
of the argument described below comes before that sentence. A broad framing
sentence such as "Recently, [field] has attracted the attention from both
theoretical and practical viewpoints." is one way to open, not a required
sentence; the first sentence should still be the best sentence of the
paragraph. A longer paper puts the results in a subsection such as "Our
results". Keep motivation and the problem definition in separate paragraphs,
define the problem before discussing prior work, and keep vague future-work or
impact claims out of the introduction.

Correct errors in earlier work, including the authors' own, explicitly in the
introduction rather than in a footnote, as in "We note that in a preliminary
version of [..], the authors wrongly claimed that ... The reason is that ...".

Compare the work against the literature, and say what is new or surprising
given that context. If new difficulties had to be resolved that earlier work did
not face, name them; that is usually the real contribution.

State or paraphrase the main results, and say where each is proved. When the
main result is too technical to state early, state a simpler special case that
is still interesting, and give the general form later.

Give counterexamples that show the result cannot be improved in the obvious
directions. Without them a reader assumes the obvious improvement was missed.

In a long paper, give an overview of the argument in the introduction, and
title it by what it explains: an overview of an algorithm and its analysis is
not a "proof overview". Open with the general idea, that is, how the main
result is obtained from the input. Then follow the route step by step. Each
step says what it contributes to the main result and how it brings the
argument closer to it, and consecutive steps are joined by saying what has
been achieved so far and what comes next, so that the overview reads as one
complete chain of reasoning. When a question splits into smaller questions,
say so and answer them in turn, so that the reader sees the tree of the
argument. Close with how the steps combine and where each one is carried out.

Title section headings by what they contain.

- Weaker: `Section 4. Step 2`
- Better: `Section 4. Proof of the decomposition lemma`

## Describing Results

Neither understate nor overstate what was proved. Overstatement is caught by
referees; understatement means the work is read as smaller than it is.

Say plainly where the result is unsatisfactory — a hypothesis stronger than one
would like, a conclusion weaker than expected — and say what is not known:
"We do not know whether hypothesis H is necessary."

Record the interesting questions left open. They are part of the contribution.

Announce results in the standard forms "[Problem] can be solved in polynomial
time (linear time) on [class]", "the problem is in $\mathsf{P}$" rather than
"polynomial-time solvable", and "[Problem] is [class]-complete even for
[restricted class]". Call an instance a yes-instance or a no-instance of the
problem. Set complexity classes with `\mathsf`: $\mathsf{P}$, $\mathsf{NP}$,
$\mathsf{PSPACE}$, $\mathsf{coNP}$.

Keep result summaries and table entries short but self-contained, and list
open cases only in a table meant to track open problems.

Make the concluding section add to the abstract rather than repeat it. Restate
the main result in one sentence, state each question left open precisely, as a
concrete problem, and name specific directions. Do not summarize the paper
section by section, and do not end on vague future work.

Keep the concluding section to one to three paragraphs. State an open problem
in the form "It remains unknown whether ..." or "It remains open whether ...",
keep hedged impact claims such as "We believe that this will also be useful for
..." for the conclusion, and refer to follow-up papers by name when they exist.

Mark any non-trivial assertion made without proof or citation, so the reader
does not hunt for a justification that is not there.

- Right: `It can be shown that ...`
- Right: `Although we will neither need nor prove this here, ...`

When a famous conjecture is used as motivation, say candidly how far the work
actually goes towards it. Naming a conjecture the paper does not approach reads
as advertising.

Keep the name and the type of the main problem consistent in the title,
abstract, problem definition, main theorem and conclusion. Define a search or
optimization problem by its input and output, and do not switch to a decision
version in some places.

Check each claim made in the title, abstract, introduction and conclusion
against the formal statement it summarizes. Its hypotheses, graph class,
parameters and quantifiers must match that statement, or the text must say that
it states a special case or a simplified form.

State running times as functions of the size parameters of the input, such as
the number of vertices and, if needed, the number of edges of an input graph,
and say which operations take unit time. Describe the algorithm and its proofs
in the language of the field, for example in graph terms, rather than in terms
of an encoding of the input.

When a polynomial bound has a large degree, give the degree, say which part of
the argument causes it, and say plainly that the bound is of theoretical
interest when that is the case.

## Detail

Dwell on what is important, innovative, and load-bearing, in plenty of prose.
Detail is a budget: spend it where the reader cannot reconstruct the step alone.

Omit what is routine to an expert in the field. The audience is the field, not
the author: having only recently learned a standard technique is not a reason
to reproduce its standard proof.

State an obscure lemma from earlier work in full, with a precise citation, and
sketch its proof when the argument leans on it. A reader should not have to
find an out-of-print paper to check a step.

Whatever is omitted must leave the reader a clearly circumscribed small problem
to solve, not an open-ended one. Two omitted trivialities can add up to an
impasse, because the reader cannot tell where one ends and the next begins.

## Lemmas

Encapsulate an intermediate fact as a lemma when the main argument would
otherwise have to carry it. If A, B and C exist only to give D, state D as a
lemma and hide A, B and C in its proof; the reader then carries one fact
instead of three.

State a lemma so that it is easy to **use**, not easy to prove. Hypotheses
should be natural and easy to check; the conclusion should be manifestly the
thing the main argument wants. Push the awkwardness into the proof.

Restate the running hypotheses and notational conventions inside the lemma. A
reader arriving at Lemma 12 should not have to reconstruct the ambient
assumptions from Section 2.

Merge two lemmas that are only ever useful together. An intermediate technical
statement that is never used on its own belongs inside a proof, not in the
numbered sequence.

## Restraint

A shorter paper is not automatically a simpler one. Removing examples, remarks,
motivation and connecting prose in favour of compressed symbols produces a paper
that reads as harder, not shorter.

Optimising readability is always worth it, except at the expense of rigour or
accuracy. Optimising constants, generality or technical strength is worth it
only when a sequel depends on it, or the paper will be the reference treatment
for years.

Weakening hypotheses and strengthening conclusions past the point of need
lengthens proofs and obscures how the result connects to the rest of the paper.
State one form and note the alternative in a remark.

Include cheap consequences, variants and illustrative counterexamples when they
cost little; they save every later reader from rederiving them. Conversely, cut
a section whose length is out of proportion to what it adds, or reduce it to a
remark.

## Voice And Attribution

Paraphrase and interpret earlier work; do not copy its text. Copying a
paragraph from a prior paper is a plagiarism risk even when the source is
cited, and rewriting text one does not fully understand propagates its errors.

Apply the same transparency to the author's own previously published text and
figures. Cosmetic edits do not make reused material original. Disclose and cite
reuse, and obtain permission when copyright, license, or venue policy requires
it.

Cite the source when paraphrasing an argument: "The proof here is loosely based
on that in [5]."

Introduce a named result from the literature with its correct type, theorem,
lemma, proposition, or corollary, at first use, and refer to it the same way
afterwards.

State a known result before its citation: "[Problem] is
$\mathsf{PSPACE}$-complete on [class] [..]." Highlight the most relevant result
of a cited work with "In particular, they showed that ...", point to a survey
with "Readers are referred to [..] for ...", and claim novelty only in the
hedged form "As far as we know, ... has not been explored yet."

Reserve direct quotation for a historical point. Quoting to display familiarity
reads as name-dropping.

Write in a voice that is your own rather than an imitation of a particular
author. A draft that mixes several borrowed voices reads strangely, and the
mimicry is often unwelcome to the person imitated.

Assign credit, provenance and precedence accurately, and keep references
current. Separate your opinion from the record: mark a judgement as a judgement.

Choose references for relevance, support, provenance, and credit. Do not add a
reference to influence an editor or referee, inflate a metric, or manufacture
the appearance that a topic is current.

Avoid witty, philosophical or knowingly obscure asides. They date badly, they
distract, and on a second reading they are what the reader remembers instead of
the argument.

## Before Submitting

Do not submit while you are still finding typographical errors, and do not
submit while you are still adding results or commentary. Either means the draft
is not finished.

Check the citations against the primary sources, not against another paper's
reference list. Confirm that no important reference is mentioned only in
passing, cited inaccurately, or missing.

Check each entry of the bibliography as well, against a record rather than
memory: the author's library first, then a bibliographic database such as
those `paper-lookup` searches. Confirm that the work exists, that its authors,
title, year and venue match the record, that it is the work meant and not one
with a similar title, and that it appears only once. When a cited preprint has
since been published, tell the author, with the published record; the author
decides which version to cite. In the report, not in the `.bib` file, note the
record each entry was checked against, and mark an entry that cannot be
verified as unchecked. If the author asks for corrections, make them only in
the manuscript's `.bib` file, following the `.bib` rule under LaTeX
Manuscripts, and leave the library unchanged.

Careless English suggests a careless paper, and a referee who has been given
that impression reads the mathematics differently.

Send colleagues a proofread draft, not an early one. Their time is the scarce
resource.

When possible, suggest that the author also ask a reader outside the subfield
to read the title, abstract and introduction, and to say what they take the
main result to be and where they stopped following. The answer shows what the
opening leaves unexplained, which an expert reader supplies without noticing. A
reading simulated by an agent is advisory and does not count as a reader's
feedback.

Run separate passes for mathematical correctness; organization and logic;
prose and notation; and surface copyediting. In the copyediting pass, also
search the source for the violations a search can find, such as a bare `\ref`,
a comment left in a submission source, or a leftover author note. After
editorial, copyediting, or production changes, recheck equations, citations,
cross-references, captions, and the claim ledger. Polished prose is not
evidence that the mathematics survived the edit. In the correctness and prose
passes, also apply the checks under Signs Of Unchecked Or Machine-Written Text.

Just before submitting, read the venue's current policy on the use of AI for
the track concerned, from the venue's own pages, and record the source and the
date read; do not rely on memory. Tell the author what the policy requires or
forbids; the author decides on any disclosure and supplies its wording.

After the last edit, prepare the abstract for the arXiv and submission-system
fields from the final source, and check it against the final PDF.

## Signs Of Unchecked Or Machine-Written Text

Apply these checks whenever a mathematical manuscript is drafted, revised or
reviewed; the author does not need to ask for them. Most of these signs mark
text that nobody checked, and a referee reads such text as careless. The checks
do not estimate how machine-like a text is and promise nothing about detectors:
in the only benchmark published by December 2026, a detector calibrated for
mathematical text caught most machine-written proofs, whether or not they were
correct. Report each sign as the defect it is, never as evidence of how the
text was produced.

### Mathematical Signs

These signs are errors. Fix them by checking the mathematics, not by rewording
the sentence that shows them. Each such fix changes a claim: propose it to the
author through the claim ledger, and treat an agent's own check of a proof as a
screen, not a verdict.

- A reference that cannot be traced, or a citation that does not say what the
  text attributes to it. Check each one as described under Before Submitting,
  and never let an agent generate a reference or describe a cited work from
  memory: an invented reference looks exactly like a real one.
- `clearly`, `trivially`, `it is easy to see`, or another phrase that leaves a
  step to the reader, such as `one can verify that`, over a step that is long
  or false. Write the step out, or say why it is routine. The phrase tells the
  reader to stop checking exactly where checking is needed.
- A general claim drawn from small cases, or a method that is announced and
  never carried out. Give the general argument, state the claim as a
  conjecture, or restrict it to the cases checked.
- A crucial hypothesis that the proof never uses in an essential way, or a
  hypothesis that the proof uses but the statement does not state. Compare
  each statement with its proof; an argument that never uses a crucial
  hypothesis usually proves too much.
- A claim whose status is unclear. Say once whether it is proved, cited,
  conjectured, heuristic, or checked by computation, and whether a computation
  is exact or numerical. Write `first` or `novel` only when a recorded
  literature search supports it, and `This completes the proof` only when the
  proof is complete.
- One object with several names, one symbol with several meanings, or a symbol
  used before its definition. Keep a notation list: a reader who meets a second
  name assumes a second object.
- A quantifier that a revision may have changed. Apply the rules under
  Quantifiers and the rule on logical symbols under Prose Carries The
  Argument. After each revision, compare the logical words, such as `every`,
  `some`, `only if` and `at most`, and each strict or non-strict inequality,
  with the previous version.
- Leftover chat text, such as a reply to the user (`Here is the revised
  proof`) or a note to or from a language model. Remove it and reread the
  passage around it, which has probably not been checked either.

### Prose Signs

Fix these by rewording, and only after freezing what the wording must not
change: the statements of theorems, propositions, lemmas, corollaries and
definitions; formulas; hypotheses, quantifiers and their order; graph classes,
parameters, problem names and technical terms; numbers, bounds and running
times; citation keys and where each citation sits; labels and
cross-references; inferential connectives; the order of proof steps; and the
case structure. An edit that touches any of them is a mathematical change and
needs the author's approval. Take any content that a fix needs and the draft
lacks, such as an example, an open problem or a source, from the author or a
checked record.

- An opener that only announces importance, such as `It is important to note
  that` or `plays a crucial role`. Keep the statement and drop the shell, but
  keep a phrase that carries information, such as one that announces an
  omitted step.
- Promotional words about the paper's own results, such as `pivotal`,
  `groundbreaking` or `paves the way`. State the result itself, with its graph
  class, parameters, bound or complexity class, and let the reader judge it.
- A trailing participial comment, such as `, highlighting ...` or `, showing
  that ...`. Propose to the author a connective that names the inference,
  such as `Hence,`, keeping its direction; drop a clause that only comments.
- A connective that does not name the relation it marks. `Moreover` adds a
  fact, `Hence` and `Therefore` give a consequence, and `However` marks a
  contrast. Propose a corrected connective to the author, because changing an
  inferential connective changes the argument. Do not delete one because the
  paragraph seems to flow without it.
- Stacked hedges, such as `may possibly` or `could potentially`. Keep one
  hedge of the same strength; a claim whose status is unclear is a
  Mathematical Sign. A proved statement takes no hedge of certainty, but keep a
  qualifier that limits the claim, such as `essentially` or `roughly speaking`.
- Vague attribution, such as `studies show` or `experts argue`. Cite the
  specific source, checked as above.
- Generic motivation, or a conclusion that summarizes the paper section by
  section or ends on vague future work. Give a concrete, named example, and
  state each open problem precisely.
- A sentence that restates the statement just given in other words and adds no
  interpretation. Cut it, or turn it into a sentence about the role of the
  statement; keep a definition that is stated twice on purpose.
- Chat formatting left in a `.tex` source, such as `**`, `###`, bold-label
  lists in place of an argument, or generic headings. Follow the author's or
  the venue's LaTeX conventions.
- Uniformity created by the revision itself: one repair applied the same way
  everywhere, or sentences of the same length and shape. Judge each instance
  on its own, vary sentence length only where the logic calls for it, and never
  vary wording where terms, notation or parallel content must match.

### Conventions To Keep

Do not flag a phrase or structure that the user's instructions, the active
style profile or an overlay prescribes, even when a generic list of
machine-writing signs includes it. This covers the organization paragraph that
ends the introduction, a section opening that says what appears in the section,
a lead-in before a statement, a proof-strategy sentence, `Moreover`, `Thus` and
`In particular`, a definition stated twice on purpose, parallel wording for
parallel content, a formal register, bold case headings, the one-sentence
restatement of the main result in the conclusion, `As far as we know`, and
`we prove`. These conventions predate language models and help the reader.
Check only that each one carries content: an organization paragraph says what
each section contains, a strategy sentence names a method that the proof then
carries out, a phrase that leaves a step to the reader stands over a short,
true step, and `As far as we know` rests on a recorded literature search.

### Tactics To Avoid

By default, do not use any of these to make a draft look human-written:
inserting errors or typos; adding an informal register, slang, humor or
opinions that the author did not express; inserting look-alike or invisible
characters; cycling synonyms or paraphrasing in bulk; using a detector's score
to revise, select or accept text; or removing a watermark. Each one either
changes the mathematics or misleads the reader. If the author asks for one
anyway, first state its risk to the mathematics and to the reader, and say that
an online detector receives the text it scores; then follow the author's
decision.

Never invent details, such as a constant, bound, example or citation; never
help evade similarity or plagiarism checks; and never hide a use of AI that the
venue requires to be disclosed. These are research misconduct rather than
writing choices: decline them and say why, whoever asks.

A pass that makes a draft read less like machine-written text is itself
AI-assisted editing, which some venues require to be disclosed. Record what the
pass changed, so that the author can decide, and apply the AI-policy check
under Before Submitting.

## LaTeX Manuscripts

Start a new manuscript from the author's article template, at
`https://github.com/hoanganhduc/TeX-Templates`, directory
`A Simple Article Template`. It already carries the conventions below, so
starting elsewhere means re-deriving them and getting some of them wrong:
`cleveref`, `biblatex` with the `biber` backend, `tikz`, `enumerate`, and
theorem environments sharing one counter through `aliascnt`.

Having copied the template, follow the global LaTeX source-preservation rule in
`writing-style-settings.md`. Comment out unused textual source rather than
deleting it, so the material can be restored later if needed. Delete content
from a `.tex` file only when deletion is genuinely necessary. Keep preserved
comments clearly separated from active manuscript content so a co-author, a
submission system, or a later maintainer does not mistake them for part of the
paper. Never preserve secrets, personal or confidential data, restricted
material, text that must be anonymized or redacted, or unsafe executable
content merely to retain a restoration path; apply the mandatory removal
exception in the general policy.

Concretely, in a manuscript started from the template above: the committed
`main.pdf` is the template's own preview and is rebuilt on the first
compilation; `mplainnat.bst` serves the optional BibTeX path, which this policy
does not take; the example figure under `figs/` is a placeholder, not a figure
of this paper; and only one of `Makefile` and `make.bat` is used on a given
machine. Remove the template's own `refs.bib` entries rather than leaving
sample references in the bibliography. Remove unnecessary template files from
the manuscript copy when appropriate; deletion of a whole file is distinct from
deletion of content inside a `.tex` file and follows the ordinary filesystem
safety rules.

This applies to the copy, not to the template repository, which keeps all of
these on purpose.

Make every cross-reference with `\cref`, not with a bare `\ref` and a
hand-written word. `\cref` supplies the object's name, keeps "Theorem" and
"Lemma" consistent everywhere, and cannot fall out of step with the target when
a lemma becomes a proposition.

- Wrong: `by Lemma~\ref{lem:main}`
- Right: `by \cref{lem:main}`

Refer to numbered steps, cases or parts with `\cref` as well. Give them a
counter and a cleveref name instead of typing their numbers by hand.

Manage the bibliography with `biblatex` and `biber`. Entries stay in the `.bib`
file in one format, styles are selected by option rather than by a `.bst`, and
the same source compiles for a venue that wants a different citation style.

When editing an existing `.bib` file, keep its entry formatting, field order,
and key style, and change only the fields the task requires. A bibliography
reformatted in passing produces a diff in which the substantive change cannot
be found, and it rewrites entries that other manuscripts may share.

When preparing a camera-ready version, follow the journal's or conference's
instructions exactly, even where they contradict this policy. Their class file,
citation style, figure format, page limit and metadata requirements take
precedence; record any rule of this policy that was overridden and why.

Unless the venue asks otherwise, a camera-ready source is a single `main.tex`
with the preamble, all sections and the figures inlined, together with the
`.bib` file and the compiled PDF. Such a source carries no comments, as the
source-preservation rule in `writing-style-settings.md` requires. Add sections
such as Acknowledgments or a declaration of AI use only when the author asks
for them, and take their wording from the author.

Set problem names in small caps through a macro built on
`\textnormal{\textsc{...}}`, so that a name stays upright inside an italic
theorem statement. In a bold title, keep the name in bold upright type, since
the default Latin Modern fonts have no bold small caps.

Draw figures with TikZ whenever the figure can be expressed as one, and produce
them through the `tikz-draw` skill rather than by hand. A TikZ figure carries
the document's fonts and line weights, stays readable when the layout changes,
and can be diffed and corrected; an imported raster cannot.

## Enumerated Statements And Their Proofs

When a statement carries several parts to be proved, or several conditions to be
established, enumerate them explicitly with `\begin{enumerate}[(1)]` or an
equivalent labelled form. A reader can then cite part (2) rather than "the
second half of Theorem 3".

With the `enumerate` package, the optional argument of `\begin{enumerate}` is a
literal label template: `[(1)]` or `[(a)]` prints parenthesised labels such as
(1) or (a), whereas `[a]` prints bare letters. Do not drop the parentheses.

Then give the proof the same structure, with the same labels, so each part of
the proof visibly answers one part of the statement.

```latex
\begin{theorem}\label{thm:main}
Let $G$ be a connected graph. Then
\begin{enumerate}[(1)]
  \item $G$ has a spanning tree, and
  \item every spanning tree of $G$ has $|V(G)| - 1$ edges.
\end{enumerate}
\end{theorem}

\begin{proof}
\begin{enumerate}[(1)]
  \item ... proof of the first part ...
  \item ... proof of the second part ...
\end{enumerate}
\end{proof}
```

A proof whose shape does not match its statement forces the reader to work out
which paragraph settles which claim, and it hides a part that was never proved
at all.

Prove an if-and-only-if statement as two labelled directions, `($\Rightarrow$)`
and `($\Leftarrow$)`, as items of one list, whenever the two implications are
argued separately. The labels say which implication a paragraph settles without
the reader reconstructing it from the opening line.
Give these labels as optional item labels, `\item[($\Rightarrow$)]` and
`\item[($\Leftarrow$)]`, not as body text after a bullet, such as
`\item ($\Rightarrow$) ...`. Unlike the case headings below, they are short
enough to fit the label box.

List the cases of a case analysis with `itemize` when the cases are parallel,
and put the case heading in the item body rather than in the optional label.

- Wrong: `\item[Case 1] $G$ is bipartite.`
- Right: `\item \textbf{Case 1: $G$ is bipartite.}`

An optional label is typeset in a fixed narrow box, so a heading placed there
overflows or wraps as soon as it carries a condition. Use one emphasis style
for every case heading in a manuscript, and prefer bold where the paper has no
competing convention.

## Voice And Sentences

Prefer the active voice. "We show" is easier to follow than "it is shown", and
it tells the reader who is responsible for the step.

Use the active voice by default. The passive is allowed for a known result
stated with its citation, as in "It is known that ... [..]" or "It has been
shown that ... [..]".

Where the plural "we" would be a formal substitute for "I" rather than an
invitation to the reader, a label or an imperative is often clearer.

- Heavier: `We can now prove the following result:`
- Lighter: `Consequence: A implies B.`
- Lighter: Replace $x$ by 7 throughout.

Keep "that" after "assume" and "suppose" when what follows is a clause; it
marks the clause boundary. Do not write "we have that x = y"; write
"we have x = y".

Break up long sentences. A sentence carrying three subordinate clauses and two
formulas will be read twice.

Split a sentence of more than 60 words unless every clause is essential to the
step.

Reserve each qualifier for its job: "We note that" for a correction or a
non-obvious qualification, not as a generic opener; "It is not hard to verify
that" for a step genuinely left to the reader; "Roughly speaking" for an
informal preview placed before the formal statement; "In other words" for a
reformulation that adds clarity; "Intuitively" for an informal explanation next
to a formal argument; and "It seems to be more difficult to ..." to flag a
difficulty without claiming a complexity result.

Prefer these verbs for technical claims: "we show that" for results in general,
"we prove that" for results proved directly, "we design (present, give) a
polynomial-time algorithm", "it follows (from ...) that" for chaining, "one can
(readily) verify that" for steps left to the reader, "one can see that" for
direct observations, "observe that" for a straightforward observation when no
declarative sentence states it as concisely, and "recall that" for a fact
established earlier or in the literature.

Typical transitions are "From the construction of ..., ...", "As a result,",
"Therefore,", "Thus,", "Moreover,", "Additionally,", "Without loss of
generality," (or "w.l.o.g.,"), and "Similarly," for symmetric cases.

Every pronoun must point at exactly one thing. If "it" could refer to either of
two objects in the previous clause, name the object.

Use parallel wording for parallel content, and vary wording that is not
parallel.

Write running prose so that it remains grammatical and intelligible when
subsection headings and parenthetical citation markers are temporarily omitted.
This is a readability test only: it does not authorize removing required
citations or attribution from the delivered text.

- Weaker: (a) For all even integers $n$, property $P_n$ holds.
  (b) However, property $Q_n$ holds if $n$ is odd.
- Better: (a) For all even integers $n$, property $P_n$ holds.
  (b) For all odd integers $n$, property $Q_n$ holds.

Do not echo an unusual word in an unrelated passage. Two appearances of a
striking word invite the reader to connect two places you did not mean to
connect.

Put a comma after an introductory word or phrase that opens a sentence. The
comma marks where the connective ends and the claim begins, which is exactly the
boundary a reader scanning a proof needs.

- Wrong: `Therefore the sequence converges.`
- Right: `Therefore, the sequence converges.`

This covers the conjunctive adverbs — `Therefore`, `However`, `Thus`, `Hence`,
`Moreover`, `Nevertheless`, `Consequently`, `Furthermore` — the sequencing words
`First`, `First of all`, `Second`, `Finally`, and the introductory phrases `For
example`, `In particular`, `On the other hand`, `In addition`, `As a result`.

Apply it uniformly. West allows the monosyllables `Hence` and `Thus` to stand
without a comma, on the grounds that a single syllable does not need the pause;
this policy takes the simpler rule instead, because a reader should not have to
count syllables to know whether a comma was omitted deliberately.

## Gaps And Verification

Separate theorem statement, proof idea, verification status, and open gaps. Do
not claim a proof is complete when checks are partial.

## Organization

Organize the material, and do not distract the reader. Every other rule here is
a special case of one of those two.

The order of exposition is rarely the order of discovery, and rarely a straight
line. Decide the order deliberately, then make the transitions visible.
