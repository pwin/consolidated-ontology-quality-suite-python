"""Tests for ontology_suite.docgen (ported from the standalone docgen3
project): extracts a JSON data model from an ontology and injects it into
the HTML documentation template.
"""
import json

from ontology_suite import config
from ontology_suite.docgen import build_documentation, extract_ontology_data

EXAMPLE_ONTOLOGY = "examples/ontology/domain.ttl"
GIST_ONTOLOGY = "examples/gist_versions_reference/gistCore14.1.0.ttl"


def test_extract_and_build_end_to_end(tmp_path):
    data_path = tmp_path / "data.json"
    html_path = tmp_path / "doc.html"

    extract_ontology_data.main(["--ontology", EXAMPLE_ONTOLOGY, "--prefix", "ex", "--out", str(data_path)])
    assert data_path.exists()

    data = json.loads(data_path.read_text(encoding="utf-8"))
    assert len(data["classes"]) == 12
    assert len(data["objectProperties"]) == 2
    assert len(data["datatypeProperties"]) == 4
    assert data["localPrefix"] == "ex"

    build_documentation.main(
        ["--data", str(data_path), "--template", str(config.DEFAULT_DOCGEN_TEMPLATE), "--out", str(html_path)]
    )
    assert html_path.exists()
    html = html_path.read_text(encoding="utf-8")
    assert "__ONTOLOGY_DATA_JSON__" not in html  # placeholder must be replaced
    assert '"localPrefix": "ex"' in html  # the extracted data actually got embedded


def test_extraction_matches_docgen3s_own_gist_benchmark(tmp_path):
    """docgen3's own README documents gistCore14.1.0 extracting to exactly
    96 classes / 66 object properties / 50 datatype properties; this is a
    real-world regression check that the port didn't change that."""
    data_path = tmp_path / "gist_data.json"
    extract_ontology_data.main(["--ontology", GIST_ONTOLOGY, "--prefix", "gist", "--out", str(data_path)])

    data = json.loads(data_path.read_text(encoding="utf-8"))
    assert len(data["classes"]) == 96
    assert len(data["objectProperties"]) == 66
    assert len(data["datatypeProperties"]) == 50


# ---------------------------------------------------------------------------
# #3: the page listed the vocabulary in a different order on every run
# ---------------------------------------------------------------------------
# rdflib kept triples in a hash-seeded set, so each process handed the
# extractor a different order. The adapter now reads the document through
# SemOps System's HOLOS, which gives the quads in the order they are written.
SECTIONED = """@prefix acme: <https://acme.example.org/ns/> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

acme: a owl:Ontology .

# Section: People
acme:Employee   a owl:Class ; rdfs:label "Employee" .
acme:Contractor a owl:Class ; rdfs:label "Contractor" .

# Section: Payroll
acme:Payslip    a owl:Class ; rdfs:label "Payslip" .
acme:TaxCode    a owl:Class ; rdfs:label "Tax code" .

# Section: Zebra
acme:ZebraThing a owl:Class ; rdfs:label "Zebra thing" .
"""


def test_the_page_lists_the_vocabulary_in_document_order_whatever_the_hash_seed(tmp_path):
    """Run in separate processes under different hash seeds, which is what
    reshuffled the page: one order on every run, the author's."""
    import os
    import subprocess
    import sys

    ontology = tmp_path / "sections.ttl"
    ontology.write_text(SECTIONED, encoding="utf-8")
    outputs = []
    for seed in ("0", "1", "2", "3", "4"):
        out = tmp_path / f"seed{seed}.json"
        env = {**os.environ, "PYTHONHASHSEED": seed}
        subprocess.run(
            [sys.executable, "-m", "ontology_suite.docgen.extract_ontology_data",
             "--ontology", str(ontology), "--out", str(out)],
            check=True, env=env, cwd=config.REPO_ROOT,
        )
        outputs.append(out.read_bytes())
    assert len(set(outputs)) == 1, "the extraction differed between hash seeds"
    data = json.loads(outputs[0])
    assert data["sections"] == ["People", "Payroll", "Zebra"]
    assert [c["label"] for c in data["classes"]] == ["Employee", "Contractor", "Payslip", "Tax code", "Zebra thing"]


def test_the_parser_keeps_the_written_order_folds_lists_and_plain_literals():
    from ontology_suite.docgen.turtle_parser import IRI, Collection, Literal, parse_turtle

    triples, prefixes = parse_turtle(
        "@prefix ex: <https://example.org/> .\n"
        "@prefix b: <https://b.example/> .\n"
        "ex:z ex:p ( ex:one ex:two ) .\n"
        'ex:a ex:label "a" , "b"@en , "1"^^<http://www.w3.org/2001/XMLSchema#integer> .\n'
    )
    assert list(prefixes) == ["ex", "b"]
    assert [str(s) for s, _, _ in triples] == ["https://example.org/z"] + ["https://example.org/a"] * 3
    assert triples[0][2] == Collection([IRI("https://example.org/one"), IRI("https://example.org/two")])
    assert triples[1][2] == Literal("a")
    assert triples[2][2] == Literal("b", lang="en")
    assert triples[3][2] == Literal("1", datatype=IRI("http://www.w3.org/2001/XMLSchema#integer"))
