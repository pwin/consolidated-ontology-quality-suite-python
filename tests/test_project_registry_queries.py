"""A project registry does not stop the queries it has no entry for (issue #18).

Suite 0.34.0 handed the checks to SemOps System with `checks=` set to the
registry's ids. SemOps keeps only the findings of checks it is asked for by
name, so with a project's one-entry registry and `--sparql @builtin` the built-in
queries ran for nothing: 0 findings where 0.33.1 reported 491, all UNMAPPED, and
nothing on the console. UNMAPPED is the honest answer -- the query ran and the
registry cannot name it -- so that is what comes back.
"""
import json

from rdflib import Graph

from ontology_suite import config
from ontology_suite.checks.registry import Registry
from ontology_suite.pipeline import CHECKED_ELSEWHERE, run_registry_suite_on_graph

# A class with no label: QUA-001 among the built-in queries reports it.
TTL = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix ex: <https://example.org/> .
ex: a owl:Ontology .
ex:Widget a owl:Class .
"""

QUERY = """PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX ex: <https://example.org/>
CONSTRUCT { _:r a sh:ValidationResult ; sh:focusNode ex:Nothing ; sh:resultSeverity sh:Violation ;
                sh:resultMessage "never" }
WHERE { FILTER(false) }
"""


def _project(tmp_path):
    registry = {
        "namespace": "https://example.org/checks/",
        "checks": [{
            "id": "PRJ-001",
            "category": "structural",
            "metric": "a house rule",
            "default_severity": "Violation",
            "title": "A house rule",
            "description": "Never fires here.",
            "remediation": "None needed.",
            "cucumber_feature": "House rules",
            "cucumber_scenario": "The house rule holds",
        }],
    }
    (tmp_path / "registry.json").write_text(json.dumps(registry), encoding="utf-8")
    sparql = tmp_path / "sparql" / "structural"
    sparql.mkdir(parents=True)
    (sparql / "PRJ-001.rq").write_text(QUERY, encoding="utf-8")
    return Registry.load(tmp_path / "registry.json"), tmp_path / "sparql"


def _graph():
    g = Graph()
    g.parse(data=TTL, format="turtle")
    return g


def test_the_built_in_queries_still_run_under_a_one_entry_registry(tmp_path):
    registry, project = _project(tmp_path)
    rows = run_registry_suite_on_graph(_graph(), registry, sparql_dir=[project, config.DEFAULT_SPARQL_DIR],
                                       engine="sparql")
    unmapped = [r for r in rows if r.check_id is None]
    assert unmapped, "the built-in queries ran and their findings came back UNMAPPED"
    assert any("Widget" in (r.focus_node or "") for r in unmapped)


def test_no_check_another_stage_owns_comes_back(tmp_path):
    registry, project = _project(tmp_path)
    rows = run_registry_suite_on_graph(_graph(), registry, sparql_dir=[project, config.DEFAULT_SPARQL_DIR],
                                       engine="sparql")
    assert not {r.check_id for r in rows} & CHECKED_ELSEWHERE


def test_a_registry_that_names_every_query_is_unchanged(tmp_path):
    """The bundled registry names every bundled query, so nothing is unmapped and
    nothing comes back without an id."""
    rows = run_registry_suite_on_graph(_graph(), Registry.load(config.DEFAULT_REGISTRY_PATH), engine="sparql")
    assert rows
    assert all(r.check_id is not None for r in rows)
    assert not {r.check_id for r in rows} & CHECKED_ELSEWHERE


# An employee who works in a department nothing describes: STR-006 (an untyped object) and
# DAT-002 (a dangling reference) both report the same focus, path and value.
TWO_CHECKS_ONE_TRIPLE = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix ex: <https://example.org/> .
ex: a owl:Ontology .
ex:worksIn a owl:ObjectProperty .
ex:alice ex:worksIn ex:ENG .
"""


def test_two_unmapped_checks_on_one_triple_stay_two_findings(tmp_path):
    """pwin/SemopsSystem#187: with the registry naming neither check, both findings are
    UNMAPPED with one focus, path and value. SemOps keeps them apart; this suite's merge
    across stages used to fold them into one again."""
    registry, project = _project(tmp_path)
    g = Graph()
    g.parse(data=TWO_CHECKS_ONE_TRIPLE, format="turtle")
    rows = run_registry_suite_on_graph(g, registry, sparql_dir=[project, config.DEFAULT_SPARQL_DIR],
                                       engine="sparql")
    on_triple = [r for r in rows if r.check_id is None and r.focus_node == "https://example.org/alice"
                 and r.value == "https://example.org/ENG"]
    messages = [r.message for r in on_triple]
    assert any("never given an rdf:type" in m for m in messages), messages
    assert any("dangling" in m for m in messages), messages
    assert len(set(messages)) == len(messages), "each check's finding keeps its own message"
