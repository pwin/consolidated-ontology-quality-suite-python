"""Always-available reasoning backend: materializes an RDFS/OWL 2 RL closure,
then reruns this suite's own pattern-based contradiction checks against the
closure -- so entailed contradictions surface (e.g. an individual's
disjoint-class membership only implied via a subclass chain), not just
directly-asserted ones.

This is sound (every finding is a genuine entailment) but not complete for
full OWL2 DL: OWL 2 RL is deliberately a tractable fragment -- a class can be
genuinely unsatisfiable in full OWL2 DL without any RL rule ever firing. The
ontology stage pairs it with SemOps System's OWL 2 reasoning (REA-020 to
REA-022, ``consistency.semops_reasoning_rows``), or an external DL reasoner
(``external_backend.py``) when one is asked for.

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

REA-005 AND REA-006, FROM THE CLOSURE'S OWN CONTRADICTIONS
------------------------------------------------------------
``entail`` also reports the inconsistencies the OWL 2 RL rules find, each
with the rule that concluded ``false`` and the terms it matched. Two of the
31 parity cases are contradictions none of the queries above catch under
either engine, and the report names both. One is an individual in a class
and its ``owl:complementOf`` (rule ``cls-com``). The other is a functional
property forcing ``owl:sameAs`` onto two ``owl:differentFrom`` individuals
(``eq-diff1``). So the report becomes findings, under the two registry
checks written for exactly this:

- ``REA-005``: an individual both ``owl:sameAs`` and ``owl:differentFrom``
  another (``eq-diff1``, ``eq-diff2``). The focus is the first, and the
  value is the other.
- ``REA-006``: any other contradiction the rules find -- ``cls-com``,
  ``prp-npa``, ``prp-pdw``, ``cls-maxc1`` and any rule added later. It is
  reported rather than dropped, as that check's description asks.

The clashes REA-001 to REA-004 already report as queries over the closure
(``cax-dw``, ``cls-nothing2``, ``prp-asyp``, ``prp-irp``) are left to them,
so no contradiction is reported twice. So are two that semops-system 0.36.0
added (pwin/SemopsSystem#118), comparing literals by value, which checks
outside the reasoning category already report: two values of a functional
data property (``prp-fp``) is LOG-002's, and an ill-typed literal
(``dt-not-type``) is DAT-001's. A data property's maximum cardinality broken
by data values (``cls-maxc2``) has no other check and is REA-006.

This is the split SemOps System's ``semops check`` makes
(``crates/semops-checks/src/run/reasoning.rs``, since 0.34.0) and the VS
Code extension follows, messages word for word, so the three tiers name the
same contradiction the same way. Until this, the registry listed both
checks as the extension's alone.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF

from ...checks.holos_sparql import HolosSession
from ...checks.merge import ResultRow, build_unified_results
from ...checks.registry import OQ, Registry
from ...checks.sparql_runner import SparqlCheckOutcome, run_sparql_checks

SH = Namespace("http://www.w3.org/ns/shacl#")

#: The source REA-005 and REA-006 findings carry -- the closure, not a query.
SOURCE = "owlrl-closure"

#: The rules whose clash is REA-005.
SAME_AND_DIFFERENT = ("eq-diff1", "eq-diff2")

#: The rules REA-001 to REA-004 cover, as queries over the closure, and the two
#: LOG-002 (a functional data property's values) and DAT-001 (an ill-typed
#: literal) cover.
COVERED_ELSEWHERE = ("cax-dw", "cls-nothing2", "prp-asyp", "prp-irp", "prp-fp", "dt-not-type")

#: The checks the report feeds.
CONTRADICTION_CHECKS = ("REA-005", "REA-006")


def closure_and_report(graph: Graph) -> Tuple[Graph, Dict[str, Any]]:
    """``graph``'s OWL 2 RL closure, RDFS folded in, and HOLOS's report on it.

    One ``entail`` call gives both: the closure the queries rerun over, and
    the inconsistencies `contradiction_results` turns into REA-005/006.
    """
    with HolosSession(graph) as session:
        report = session.entail("owl-rl")
        closure = session.graph()
    for prefix, ns in graph.namespaces():
        closure.bind(prefix, ns)
    return closure, report


def materialize_closure(graph: Graph) -> Graph:
    """Return a new graph containing ``graph``'s triples plus everything
    entailed by OWL 2 RL rules (with the RDFS closure folded in), as HOLOS
    materialises them."""
    return closure_and_report(graph)[0]


def _rdflib_term(term: Any):
    """A HOLOS term object as the rdflib term the rest of the suite reads."""
    if isinstance(term, (URIRef, BNode, Literal)):
        return term
    kind = type(term).__name__
    if kind == "IRI":
        return URIRef(term.value)
    if kind == "BlankNode":
        return BNode(term.label)
    if kind == "Literal":
        if term.language:
            return Literal(term.value, lang=term.language)
        return Literal(term.value, datatype=URIRef(term.datatype.value))
    return Literal(str(term))


def _name(term) -> str:
    """A term as the message names it: an IRI bare, a blank node never by its
    label (labels are not stable across engines -- see checks/merge.py)."""
    if isinstance(term, URIRef):
        return str(term)
    if isinstance(term, BNode):
        return "[a blank node]"
    return term.n3()


def contradiction_results(report: Dict[str, Any]) -> Graph:
    """REA-005 and REA-006 as ``sh:ValidationResult``s, from ``entail``'s report.

    The shape is the one the ``.rq`` checks construct, so the findings go
    through the same merge and carry the registry's title and severity.
    """
    results = Graph()
    for clash in report.get("inconsistencies", []):
        rule = clash.get("rule", "")
        if rule in COVERED_ELSEWHERE:
            continue
        terms = [_rdflib_term(t) for t in clash.get("terms", [])]
        if not terms or not isinstance(terms[0], (URIRef, BNode)):
            continue
        if rule in SAME_AND_DIFFERENT:
            # The pair is symmetric. Up to semops-system 0.34.1 HOLOS listed
            # it in the order the triples were loaded -- which here is
            # rdflib's N-Triples serialisation, and that changes between
            # processes with the hash seed. Found by the same test passing
            # alone and failing in the full run. So the focus is whichever
            # sorts first, and a report says the same thing on every run.
            # From 0.34.2 HOLOS orders the pair by value itself, IRIs by
            # lexical form and blank nodes last (pwin/SemopsSystem#104); the
            # sort stays, because it is this suite's promise, not HOLOS's.
            terms[:2] = sorted(terms[:2], key=lambda t: (isinstance(t, BNode), str(t)))
        first, rest = terms[0], terms[1:]
        if rule in SAME_AND_DIFFERENT:
            check_id, values = "REA-005", rest[:1]
            other = _name(rest[0]) if rest else "?"
            message = (f"{_name(first)} is both owl:sameAs and owl:differentFrom {other}, "
                       f"after the OWL 2 RL closure (rule {rule}).")
        else:
            check_id, values = "REA-006", rest
            message = f"The OWL 2 RL closure is contradictory: {clash.get('message', '')} (rule {rule})."
        result = BNode()
        results.add((result, RDF.type, SH.ValidationResult))
        results.add((result, SH.resultSeverity, SH.Violation))
        results.add((result, SH.focusNode, first))
        results.add((result, SH.sourceConstraintComponent, OQ[check_id]))
        results.add((result, SH.resultMessage, Literal(message)))
        for value in values:
            results.add((result, SH.value, value))
    return results


def run_owlrl_checks(
    graph: Graph, registry: Registry, sparql_dirs: List[str | Path]
) -> Tuple[List[ResultRow], List[SparqlCheckOutcome]]:
    """Materialize the OWL 2 RL closure of ``graph``, then run every ``.rq``
    check under each of ``sparql_dirs`` (typically ``sparql/logical`` and
    ``sparql/reasoning``) against the closure, and add REA-005/006 from the
    contradictions the closure itself reports.

    Returns unified ``ResultRow``s (tagged with source ``"owlrl-closure"``)
    plus the raw per-check outcomes (so a query that fails to execute against
    the closure -- e.g. one using a construct the closure's extra triples
    confuse -- is still visible to the caller).
    """
    closure, report = closure_and_report(graph)

    merged_results = Graph()
    all_outcomes: List[SparqlCheckOutcome] = []
    for sparql_dir in sparql_dirs:
        if not Path(sparql_dir).is_dir():
            continue
        results, outcomes = run_sparql_checks(closure, sparql_dir)
        for triple in results:
            merged_results.add(triple)
        all_outcomes.extend(outcomes)
    for triple in contradiction_results(report):
        merged_results.add(triple)

    rows = build_unified_results(Graph(), merged_results, registry, None)
    for row in rows:
        if row.check_id in CONTRADICTION_CHECKS:
            # No query found these; the merge labels whatever arrives in the
            # results graph as `sparql`, which would say otherwise.
            row.sources = [SOURCE]
        else:
            row.sources = sorted(set(row.sources) | {SOURCE})
    return rows, all_outcomes
