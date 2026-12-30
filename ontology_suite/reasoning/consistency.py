"""Dispatches OWL2 logical-validity / consistency checking to whichever
backend(s) apply, and returns a single unified ``ResultRow`` list so the
report layer never needs to know which backend produced a finding.

``owlrl_backend`` always runs (the OWL 2 RL closure on HOLOS). The OWL 2
reasoning checks, REA-020 to REA-022, come by default from SemOps System's own
reasoning (`so.check`): its OWL 2 bounds decide consistency, its OWL 2 EL
classifier finds unsatisfiable classes, and REA-022 names what it leaves
undecided. That needs no Java and gives the same answer on every run, which the
external reasoner did not: whether HermiT ran followed the hash seed. HermiT or
Pellet, through owlready2, run only when asked for (`--reasoner hermit` or
`pellet`), as the extra they now are.
"""
from __future__ import annotations

from pathlib import Path

from ..checks.sparql_runner import as_dirs
from typing import List

from rdflib import Graph

import semops_system as so

from ..checks.merge import ResultRow, row_from_semops
from ..checks.registry import Registry
from .backends import external_backend, owlrl_backend

REASONER_CHOICES = ("auto", "owlrl-only", "hermit", "pellet", "none")


def run_consistency_checks(
    graph: Graph,
    registry: Registry,
    sparql_root: str | Path,
    reasoner: str = "auto",
) -> List[ResultRow]:
    """Run the reasoning/consistency layer over ``graph``.

    ``reasoner``:
      - ``"auto"``       -- owlrl always, plus SemOps System's OWL 2 reasoning
        (REA-020 to REA-022, no Java)
      - ``"owlrl-only"``  -- owlrl only
      - ``"hermit"`` / ``"pellet"`` -- owlrl plus that external reasoner, through
        owlready2, in place of SemOps System's reasoning
      - ``"none"``        -- skip all reasoning (registry/SPARQL checks elsewhere are unaffected)
    """
    if reasoner not in REASONER_CHOICES:
        raise ValueError(f"Unknown reasoner {reasoner!r}; choose one of {REASONER_CHOICES}")

    # One root or several -- `--sparql` is repeatable, so a project's own
    # closure-safe or reasoning queries are found alongside the suite's.
    sparql_roots = as_dirs(sparql_root)
    rows: List[ResultRow] = []

    if reasoner == "none":
        return rows

    # Only sparql/logical/closure-safe/*.rq (not the whole logical/ tree) --
    # LOG-003/006/007 describe an *authored-axiom* property (a redundant
    # equivalentClass+subClassOf pair; a symmetric/transitive property's own
    # declared domain/range) rather than a genuine contradiction. Rerunning
    # them against the owlrl closure produces false positives: OWL2 RL
    # entails the reciprocal subClassOf from every equivalentClass axiom
    # (making LOG-003 fire on every one, authored redundantly or not), and
    # RDFS's subPropertyOf domain/range propagation can entail a mismatched
    # domain/range onto a property that never declared either directly
    # (LOG-006/007). Caught as a real bug against a real vehicle ontology
    # importing gist 14.1.0: LOG-003 went from 0 genuinely-redundant pairs
    # to 164 spurious findings (all 59 of the ontology's equivalentClass
    # axioms, none authored redundantly) purely from this. See
    # docs/REASONING.md.
    owlrl_rows, _outcomes = owlrl_backend.run_owlrl_checks(
        graph, registry,
        [root / part for root in sparql_roots
         for part in (Path("logical") / "closure-safe", Path("reasoning"))]
    )
    rows.extend(owlrl_rows)

    if reasoner == "owlrl-only":
        return rows

    if reasoner == "auto":
        rows.extend(semops_reasoning_rows(graph))
        return rows

    backend_name = "pellet" if reasoner == "pellet" else "hermit"
    external_rows = external_backend.run_external_reasoner(graph, reasoner=backend_name)
    if external_rows is None:
        rows.append(external_backend.unavailable_row(backend_name, "owlready2 is not installed"))
    else:
        rows.extend(external_rows)

    return rows


#: The OWL 2 reasoning checks SemOps System runs natively.
SEMOPS_REASONING = ("REA-020", "REA-021", "REA-022")


def semops_reasoning_rows(graph: Graph) -> List[ResultRow]:
    """REA-020 to REA-022 from SemOps System's own OWL 2 reasoning over ``graph``."""
    run = so.check_text(graph.serialize(format="nt"), "nt", checks=list(SEMOPS_REASONING))
    return [row_from_semops(f) for f in run["findings"]]
