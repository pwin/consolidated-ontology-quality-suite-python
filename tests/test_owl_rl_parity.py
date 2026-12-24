"""HOLOS's OWL 2 RL closure against owlrl's, through the reasoning checks.

`reasoning/backends/owlrl_backend.py` materialises the closure on HOLOS since
semops-system 0.32.0. Before that it ran the `owlrl` package, which stays as a
development dependency for this file. Like pyshacl and pyoxigraph for the
other two engines, it is here to disagree with HOLOS when HOLOS is wrong.

Each case hides its contradiction behind at least one entailment step, so a
closure that misses the step misses the finding. The comparison is on the
findings the backend reports, not on the closures. Those differ by design:
HOLOS writes no reflexive `owl:sameAs` and no literal subjects, and the suite
used to drop owlrl's literal-subject triples on the way into HOLOS anyway.
"""
import pytest
from rdflib import Graph

from ontology_suite import config
from ontology_suite.checks.holos_sparql import HolosSession
from ontology_suite.checks.registry import Registry
from ontology_suite.ontologyeval import ontology_evaluation as oe
from ontology_suite.reasoning.backends import owlrl_backend

owlrl = pytest.importorskip("owlrl", reason="owlrl is the reference engine for this comparison")

REGISTRY = Registry.load(str(config.DEFAULT_REGISTRY_PATH))
DIRS = [config.DEFAULT_SPARQL_DIR / "logical" / "closure-safe", config.DEFAULT_SPARQL_DIR / "reasoning"]
EXAMPLES = config.REPO_ROOT / "examples"

PREFIXES = """
@prefix ex: <https://example.org/t#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:A a owl:Class . ex:B a owl:Class . ex:A owl:disjointWith ex:B .
"""

#: name -> (Turtle after PREFIXES, the check that must fire or None for a control)
CASES = {
    "subclass chain": ("REA-001", "ex:C rdfs:subClassOf ex:D . ex:D rdfs:subClassOf ex:A . ex:x a ex:C , ex:B ."),
    "domain": ("REA-001", "ex:p rdfs:domain ex:A . ex:x ex:p ex:y . ex:x a ex:B ."),
    "range": ("REA-001", "ex:p rdfs:range ex:A . ex:y ex:p ex:x . ex:x a ex:B ."),
    "inverseOf and range": ("REA-001", "ex:p owl:inverseOf ex:q . ex:q rdfs:range ex:A . ex:x ex:p ex:y . ex:x a ex:B ."),
    "intersectionOf": ("REA-001", "ex:D owl:equivalentClass [ owl:intersectionOf ( ex:A ex:E ) ] . ex:x a ex:D , ex:B ."),
    "unionOf": ("REA-001", "ex:U owl:unionOf ( ex:C ex:E ) . ex:U rdfs:subClassOf ex:A . ex:x a ex:C , ex:B ."),
    "hasValue": ("REA-001", "ex:R owl:equivalentClass [ a owl:Restriction ; owl:onProperty ex:p ; owl:hasValue ex:v ] . "
                            "ex:R rdfs:subClassOf ex:A . ex:x ex:p ex:v . ex:x a ex:B ."),
    "someValuesFrom": ("REA-001", "ex:R owl:equivalentClass [ a owl:Restriction ; owl:onProperty ex:p ; "
                                  "owl:someValuesFrom ex:E ] . ex:R rdfs:subClassOf ex:A . "
                                  "ex:x ex:p ex:y . ex:y a ex:E . ex:x a ex:B ."),
    "allValuesFrom": ("REA-001", "ex:R rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:p ; "
                                 "owl:allValuesFrom ex:A ] . ex:x a ex:R ; ex:p ex:y . ex:y a ex:B ."),
    "sameAs": ("REA-001", "ex:x owl:sameAs ex:y . ex:x a ex:A . ex:y a ex:B ."),
    "functional property": ("REA-001", "ex:p a owl:FunctionalProperty . ex:z ex:p ex:a , ex:b . "
                                       "ex:a a ex:A . ex:b a ex:B ."),
    "inverse functional property": ("REA-001", "ex:p a owl:InverseFunctionalProperty . ex:a ex:p ex:z . "
                                               "ex:b ex:p ex:z . ex:a a ex:A . ex:b a ex:B ."),
    "property chain and domain": ("REA-001", "ex:gp owl:propertyChainAxiom ( ex:parent ex:parent ) . "
                                             "ex:gp rdfs:domain ex:A . ex:x ex:parent ex:y . "
                                             "ex:y ex:parent ex:z . ex:x a ex:B ."),
    "equivalentClass": ("REA-001", "ex:A2 owl:equivalentClass ex:A . ex:x a ex:A2 , ex:B ."),
    "subPropertyOf and domain": ("REA-001", "ex:q rdfs:subPropertyOf ex:p . ex:p rdfs:domain ex:A . "
                                            "ex:x ex:q ex:y . ex:x a ex:B ."),
    "asymmetric via inverseOf": ("REA-002", "ex:p a owl:AsymmetricProperty . ex:q owl:inverseOf ex:p . "
                                            "ex:a ex:p ex:b . ex:a ex:q ex:b ."),
    "asymmetric via subPropertyOf": ("REA-002", "ex:p a owl:AsymmetricProperty . ex:r rdfs:subPropertyOf ex:p . "
                                                "ex:a ex:p ex:b . ex:b ex:r ex:a ."),
    "asymmetric via symmetric": ("REA-002", "ex:p a owl:AsymmetricProperty . "
                                            "ex:s a owl:SymmetricProperty ; rdfs:subPropertyOf ex:p . ex:a ex:s ex:b ."),
    "irreflexive via transitive": ("REA-003", "ex:p a owl:IrreflexiveProperty , owl:TransitiveProperty . "
                                              "ex:a ex:p ex:b . ex:b ex:p ex:a ."),
    "irreflexive via sameAs": ("REA-003", "ex:p a owl:IrreflexiveProperty . ex:a ex:p ex:b . ex:a owl:sameAs ex:b ."),
    "irreflexive via symmetric and transitive": ("REA-003", "ex:p a owl:IrreflexiveProperty , owl:SymmetricProperty , "
                                                            "owl:TransitiveProperty . ex:a ex:p ex:b ."),
    "owl:Nothing via subclass": ("REA-004", "ex:N rdfs:subClassOf owl:Nothing . ex:M rdfs:subClassOf ex:N . "
                                            "ex:x a ex:M ."),
    "disjoint with ancestor via chain": ("LOG-001", "ex:C rdfs:subClassOf ex:D . ex:D rdfs:subClassOf ex:E . "
                                                    "ex:C owl:disjointWith ex:E ."),
    "disjoint with ancestor via equivalentClass": ("LOG-001", "ex:C rdfs:subClassOf ex:E2 . "
                                                              "ex:E2 owl:equivalentClass ex:E . ex:C owl:disjointWith ex:E ."),
    "functional property, two literals": ("LOG-002", 'ex:p a owl:FunctionalProperty , owl:DatatypeProperty . '
                                                     'ex:x ex:p "1" , "2" .'),
    "two inverses via equivalentProperty": ("LOG-004", "ex:p owl:inverseOf ex:q . ex:q2 owl:equivalentProperty ex:q . "
                                                       "ex:p owl:inverseOf ex:r ."),
    "control: consistent taxonomy": (None, "ex:C rdfs:subClassOf ex:A . ex:E rdfs:subClassOf ex:B . ex:x a ex:C . "
                                           "ex:y a ex:E . ex:p rdfs:domain ex:A ; rdfs:range ex:B . ex:x ex:p ex:y ."),
    "control: consistent properties": (None, "ex:p a owl:TransitiveProperty , owl:FunctionalProperty . "
                                             "ex:q owl:inverseOf ex:p . ex:a ex:p ex:b . ex:a a ex:A ."),
}

#: Contradictions no query here catches under either closure. HOLOS's own
#: inconsistency report names them, and the backend reports them as
#: REA-005/006 -- name -> (rule, check, focus, Turtle).
REPORTED_FROM_THE_CLOSURE = {
    "complementOf": ("cls-com", "REA-006", "x",
                     "ex:NotA owl:complementOf ex:A . ex:x a ex:NotA , ex:A ."),
    "sameAs forced onto differentFrom": ("eq-diff1", "REA-005", "a",
                                         "ex:p a owl:FunctionalProperty . ex:q rdfs:subPropertyOf ex:p . "
                                         "ex:x ex:p ex:a . ex:x ex:q ex:b . ex:a owl:differentFrom ex:b ."),
    "disjoint properties": ("prp-pdw", "REA-006", "a",
                            "ex:p owl:propertyDisjointWith ex:q . ex:a ex:p ex:b . ex:a ex:q ex:b ."),
}


def _owlrl_closure(graph):
    """The closure this backend computed until semops-system 0.32.0."""
    closure = Graph()
    for triple in graph:
        closure.add(triple)
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, rdfs_closure=True,
                           axiomatic_triples=False, datatype_axioms=False).expand(closure)
    return closure


_HOLOS_CLOSURE_AND_REPORT = owlrl_backend.closure_and_report


def _findings(graph, closure, monkeypatch):
    """What the backend reports for ``graph`` with ``closure`` computing the closure.

    Only the closure is swapped. HOLOS's contradiction report, which REA-005
    and REA-006 come from, stays HOLOS's, so the comparison is between the
    two closures and nothing else. A blank-node focus is reduced to a marker,
    because each engine labels blank nodes its own way."""
    with monkeypatch.context() as m:
        if closure is not None:
            m.setattr(owlrl_backend, "closure_and_report",
                      lambda g: (closure(g), _HOLOS_CLOSURE_AND_REPORT(g)[1]))
        rows, outcomes = owlrl_backend.run_owlrl_checks(graph, REGISTRY, DIRS)
    assert [o.check_id for o in outcomes if o.error] == []
    return sorted({(r.check_id, r.focus_node if r.focus_node.startswith("http") else "_:")
                   for r in rows})


def _graph(body):
    return Graph().parse(data=PREFIXES + body, format="turtle")


@pytest.mark.parametrize("name", CASES)
def test_holos_and_owlrl_closures_give_the_same_findings(name, monkeypatch):
    expected_check, body = CASES[name]
    graph = _graph(body)
    holos = _findings(graph, None, monkeypatch)
    assert holos == _findings(graph, _owlrl_closure, monkeypatch)
    if expected_check is None:
        assert holos == []
    else:
        assert expected_check in {check for check, _focus in holos}


@pytest.mark.parametrize("name", REPORTED_FROM_THE_CLOSURE)
def test_contradictions_the_queries_miss_come_from_the_closures_report(name, monkeypatch):
    """REA-005/006: what HOLOS's rules conclude `false` about, and no query
    sees. The same split as SemOps System's `semops check` and the VS Code
    extension."""
    rule, check, focus, body = REPORTED_FROM_THE_CLOSURE[name]
    graph = _graph(body)
    with HolosSession(graph) as session:
        report = session.entail("owl-rl")
    assert rule in {i["rule"] for i in report["inconsistencies"]}
    findings = _findings(graph, None, monkeypatch)
    assert findings == [(check, f"https://example.org/t#{focus}")]
    assert findings == _findings(graph, _owlrl_closure, monkeypatch)


def test_same_and_different_names_the_other_as_value_and_rule_in_message():
    graph = _graph(REPORTED_FROM_THE_CLOSURE["sameAs forced onto differentFrom"][3])
    rows, _ = owlrl_backend.run_owlrl_checks(graph, REGISTRY, DIRS)
    (row,) = rows
    assert (row.check_id, row.value, row.sources) == ("REA-005", "https://example.org/t#b", ["owlrl-closure"])
    assert row.message == ("https://example.org/t#a is both owl:sameAs and owl:differentFrom "
                           "https://example.org/t#b, after the OWL 2 RL closure (rule eq-diff1).")
    assert row.severity == "Violation" and row.title  # from the registry


def test_what_rea_001_to_004_report_is_not_reported_again():
    """`cax-dw` is REA-001's contradiction, found by its query over the
    closure; the report's copy of it must not become a REA-006 as well."""
    rows, _ = owlrl_backend.run_owlrl_checks(_graph(CASES["subclass chain"][1]), REGISTRY, DIRS)
    assert {r.check_id for r in rows} == {"REA-001"}


def test_what_log_002_and_dat_001_report_is_not_reported_again():
    """From semops-system 0.36.0 HOLOS also concludes `false` on two values of a
    functional data property (`prp-fp`) and on an ill-typed literal
    (`dt-not-type`), pwin/SemopsSystem#118. Those are LOG-002's and DAT-001's
    findings, and must not become a REA-006 as well. A data property's maximum
    cardinality broken by data values has no other check, so it is REA-006."""
    xsd = "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    for rule, body in [
        ("dt-not-type", 'ex:acme ex:headcount "twelve"^^xsd:integer .'),
        ("prp-fp", "ex:founded a owl:DatatypeProperty , owl:FunctionalProperty . ex:acme ex:founded 1921 , 1923 ."),
    ]:
        _, report = owlrl_backend.closure_and_report(_graph(xsd + body))
        assert rule in {c["rule"] for c in report["inconsistencies"]}, "HOLOS reports it"
        assert len(owlrl_backend.contradiction_results(report)) == 0, rule
    maxc = ("ex:Firm owl:equivalentClass [ a owl:Restriction ; owl:onProperty ex:founded ; owl:maxCardinality 1 ] . "
            "ex:acme a ex:Firm ; ex:founded 1921 , 1923 .")
    rows, _ = owlrl_backend.run_owlrl_checks(_graph(maxc), REGISTRY, DIRS)
    assert "REA-006" in {r.check_id for r in rows}


def test_a_blank_node_is_never_named_by_its_label():
    graph = _graph("ex:NotA owl:complementOf ex:A . [] a ex:NotA , ex:A .")
    rows, _ = owlrl_backend.run_owlrl_checks(graph, REGISTRY, DIRS)
    (row,) = rows
    assert row.check_id == "REA-006"
    assert "[a blank node]" in row.message


def _example(*parts):
    return Graph().parse(str(EXAMPLES.joinpath(*parts)))


@pytest.mark.parametrize("parts", [
    ("acme_robotics", "acme-org-v2.ttl"),
    ("checks_stress_test", "stress-ontology.ttl"),
    ("ontology", "domain.ttl"),
    ("property_axioms", "ontology.ttl"),
    ("gist_patterns", "ontology.ttl"),
], ids=lambda parts: "/".join(parts))
def test_example_ontologies_give_the_same_findings(parts, monkeypatch):
    graph = _example(*parts)
    assert _findings(graph, None, monkeypatch) == _findings(graph, _owlrl_closure, monkeypatch)


def test_vehicle_with_gist_gives_the_same_findings(monkeypatch):
    """The largest closure here: 3,321 asserted triples, gist 14.1.0 imported.
    owlrl's closure held 10,176 triples, 1,773 of them with literal subjects
    that no conformant store can hold."""
    graph, _report = oe.resolve_imports(str(EXAMPLES / "vehicle" / "vehicle-ontology.ttl"),
                                        str(EXAMPLES / "vehicle"), False, oe.DEFAULT_IMPORT_GLOBS)
    assert _findings(graph, None, monkeypatch) == _findings(graph, _owlrl_closure, monkeypatch)


def test_the_holos_closure_is_plain_rdf():
    """Nothing for `HolosSession` to drop on the way back in, unlike owlrl's."""
    graph = _example("vehicle", "vehicle-ontology.ttl")
    closure = owlrl_backend.materialize_closure(graph)
    assert len(closure) > len(graph)
    with HolosSession(closure) as session:
        assert session.skipped == 0
        assert session.quads == len(closure)
