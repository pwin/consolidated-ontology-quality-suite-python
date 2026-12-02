"""Always-available reasoning backend: materializes an RDFS/OWL 2 RL closure,
then reruns this suite's own pattern-based contradiction checks against the
closure -- so entailed contradictions surface (e.g. an individual's
disjoint-class membership only implied via a subclass chain), not just
directly-asserted ones.

This is sound (every finding is a genuine entailment) but not complete for
full OWL2 DL: OWL 2 RL is deliberately a tractable fragment (see
``reasoning/profile.py``) -- a class can be genuinely unsatisfiable in full
OWL2 DL without any RL rule ever firing. Pair with ``external_backend.py`` for
a real DL reasoner when that matters.

HOLOS COMPUTES THE CLOSURE, NOT ``owlrl``
-----------------------------------------
Until semops-system 0.32.0 this module ran the ``owlrl`` package, because
SemOps had no OWL 2 RL to offer from Python. 0.32.0 added
``Store.entail(profile="owl-rl")``: the OWL 2 RL/RDF rules of the OWL 2
Profiles recommendation on top of RDFS. So the closure is now HOLOS's, like
the SPARQL the checks run on.

Measured before the switch, running this backend's checks over each closure:

- identical findings on all six example ontologies, the vehicle ontology with
  gist 14.1.0 imported among them -- 0.6 s against owlrl's 6.2 s there;
- identical findings on 31 contradictions written to need entailment:
  subclass chains, domain and range, inverses, ``owl:sameAs``, functional and
  inverse-functional properties, intersections, unions, ``hasValue``,
  ``someValuesFrom``, ``allValuesFrom``, property chains, equivalence,
  sub-properties, symmetric and transitive properties, ``owl:Nothing``, and
  two consistent controls. ``tests/test_owl_rl_parity.py`` keeps that
  comparison running.

The closures themselves differ in two ways, neither of which reaches a
finding. HOLOS leaves out every term ``owl:sameAs`` itself, as RDFS leaves
out rdfs4, and owlrl's rules about literals, which RDF cannot write as
subjects. The suite dropped those already on the way into HOLOS -- 1,773 of
the vehicle closure's 10,176 triples (``HolosSession.skipped``). So the
closure is now plain RDF from the start.

``owlrl`` stays as a development dependency, as pyshacl and pyoxigraph do for
the other two engines: its job now is to disagree with HOLOS when HOLOS is
wrong.

The names are kept: this module, ``materialize_closure``,
``run_owlrl_checks``, the ``owlrl-only`` reasoner choice and the
``owlrl-closure`` source tag. Scripts and reports refer to them, and here
"owlrl" names the OWL 2 RL closure rather than the package.

Not used yet: the inconsistencies ``entail`` reports, each with the rule
that concluded false. Two of the 31 cases are contradictions none of these
checks catch under either engine -- an individual in a class and its
``owl:complementOf`` (rule ``cls-com``), and a functional property forcing
``owl:sameAs`` onto two ``owl:differentFrom`` individuals (``eq-diff1``) --
and HOLOS reports both. Surfacing them is a new finding, which needs a
registry entry in all three copies of the registry.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from rdflib import Graph

from ...checks.holos_sparql import HolosSession
from ...checks.merge import ResultRow, build_unified_results
from ...checks.registry import Registry
from ...checks.sparql_runner import SparqlCheckOutcome, run_sparql_checks


def materialize_closure(graph: Graph) -> Graph:
    """Return a new graph containing ``graph``'s triples plus everything
    entailed by OWL 2 RL rules (with the RDFS closure folded in), as HOLOS
    materialises them."""
    with HolosSession(graph) as session:
        session.entail("owl-rl")
        closure = session.graph()
    for prefix, ns in graph.namespaces():
        closure.bind(prefix, ns)
    return closure


def run_owlrl_checks(
    graph: Graph, registry: Registry, sparql_dirs: List[str | Path]
) -> Tuple[List[ResultRow], List[SparqlCheckOutcome]]:
    """Materialize the OWL 2 RL closure of ``graph``, then run every ``.rq``
    check under each of ``sparql_dirs`` (typically ``sparql/logical`` and
    ``sparql/reasoning``) against the closure.

    Returns unified ``ResultRow``s (tagged with source ``"owlrl-closure"``)
    plus the raw per-check outcomes (so a query that fails to execute against
    the closure -- e.g. one using a construct the closure's extra triples
    confuse -- is still visible to the caller).
    """
    closure = materialize_closure(graph)

    merged_results = Graph()
    all_outcomes: List[SparqlCheckOutcome] = []
    for sparql_dir in sparql_dirs:
        if not Path(sparql_dir).is_dir():
            continue
        results, outcomes = run_sparql_checks(closure, sparql_dir)
        for triple in results:
            merged_results.add(triple)
        all_outcomes.extend(outcomes)

    rows = build_unified_results(Graph(), merged_results, registry, None)
    for row in rows:
        row.sources = sorted(set(row.sources) | {"owlrl-closure"})
    return rows, all_outcomes
