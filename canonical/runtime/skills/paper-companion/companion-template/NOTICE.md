# Licence and third-party notices

The project is distributed under the [Apache License 2.0](LICENSE) (Apache-2.0). The copy of the paper in [paper/](paper/) is not covered by Apache-2.0: it <!-- fill: "is distributed under {{PAPER_LICENSE_LINK}}, the licence of the paper on arXiv"; or, when arXiv does not have it under this licence, "is distributed under {{PAPER_LICENSE_LINK}}"; or, when its authors give no public licence, "has no public licence, and all rights stay with its authors" -->.

The Python programs in [site/](site/) are distributed under [GNU GPL version 3 or later](site/COPYING). The files in [site/assets/](site/assets/) carry their own notices. The website lists the third-party software it uses in `THIRD_PARTY_LICENSES.txt`.

The project includes files and passages adapted from <!-- fill: how many, such as "another public project" or "three other public projects" -->. Each project link points to the version used here. The licence texts are included with the sources.

| Files | Project | Author | Licence |
| --- | --- | --- | --- |
| [verify.yml](.github/workflows/verify.yml) in [.github/workflows/](.github/workflows/), [check_axioms.py](scripts/check_axioms.py), [check_inventory.py](scripts/check_inventory.py) and [gen_correspondence.py](scripts/gen_correspondence.py) in [scripts/](scripts/), and the general descriptions in [README.md](README.md) and [Challenge.lean](Challenge.lean) | [TSTJ-Small-Treewidth](https://github.com/hoanganhduc/TSTJ-Small-Treewidth/tree/9dfc97020622e23273af5751f8000f27cf8805e0) | Niranka Banerjee and Duc A. Hoang | [Apache-2.0](licenses/LICENSE-TSTJ-Small-Treewidth.txt) |
<!-- fill: one row in this form for each project from which files or passages are copied or adapted, with its licence text in licenses/ -->

<!-- fill: what was changed in the files and passages of the other rows, where each of them names its source, and which files in Challenge/ repeat definitions from these projects; or nothing -->

The comments `% lax begin <Lean name>` and `% lax end` in [paper/paper.tex](paper/paper.tex) use the notation of the [Lax archive](https://laxarchive.org) by Édouard Bonnet, Jan Dreier and Clemens Kuske.
