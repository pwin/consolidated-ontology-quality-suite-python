"""docgen's overview diagrams as Graphviz DOT, rendered to SVG when the page is built
(docgen/diagrams.py, `docgen --diagrams graphviz`)."""
import json
import re
from pathlib import Path

import pytest

from ontology_suite import config
from ontology_suite.docgen import build_documentation, diagrams, extract_ontology_data

DOC = {
    "classes": [
        {"id": "ex:Vehicle", "label": "Vehicle", "definition": "A thing that moves people or goods.",
         "subClassOf": ["gist:Equipment"], "equivalentClass": None, "section": "General"},
        {"id": "ex:Car", "label": "Car", "definition": "A road vehicle.",
         "subClassOf": ["ex:Vehicle"], "equivalentClass": None, "section": "General"},
        {"id": "ex:Taxi", "label": "Taxi", "definition": "A car for hire.", "subClassOf": [],
         "equivalentClass": "ex:Car and (ex:forHire value true)", "section": "General"},
    ],
    "objectProperties": [
        {"id": "ex:drives", "label": "drives", "definition": "", "domain": ["gist:Person"],
         "range": ["ex:Vehicle"], "domainIncludes": [], "rangeIncludes": []},
        {"id": "ex:parkedAt", "label": "parked at", "definition": "", "domain": [], "range": [],
         "domainIncludes": ["ex:Car"], "rangeIncludes": ["gist:Place"]},
    ],
}


def test_the_edges_are_the_pages_own():
    local = diagrams.hierarchy_edges(DOC, local=True)
    assert [(e.child, e.parent, e.dashed) for e in local] == [
        ("ex:Car", "ex:Vehicle", False), ("ex:Taxi", "ex:Car", True)]
    external = diagrams.hierarchy_edges(DOC, local=False)
    assert [(e.child, e.parent) for e in external] == [("ex:Vehicle", "gist:Equipment")]
    props = diagrams.property_edges(DOC)
    assert [(e.child, e.parent, e.dashed, e.label) for e in props] == [
        ("gist:Person", "ex:Vehicle", False, "ex:drives"),
        ("ex:Car", "gist:Place", True, "ex:parkedAt")]       # a domainIncludes hint is dashed


def test_a_hierarchy_runs_left_to_right_and_links_each_class_to_its_card():
    dot = diagrams.to_dot(diagrams.hierarchy_edges(DOC, local=True), DOC, "h", rankdir="RL")
    assert "rankdir=RL" in dot
    assert 'URL="#ex-Car"' in dot and 'URL="#ex-Vehicle"' in dot
    assert 'tooltip="Car — A road vehicle."' in dot
    assert "arrowhead=empty" in dot and "style=dashed" in dot
    external = diagrams.to_dot(diagrams.hierarchy_edges(DOC, local=False), DOC, "x", rankdir="RL")
    # An external term has no card: no link, and the external colours, in its vocabulary's cluster.
    gist_node = next(line for line in external.splitlines() if 'label="gist:Equipment"' in line)
    assert "URL" not in gist_node and diagrams.EXT_FILL in gist_node
    assert 'label="External · gist"' in external


def test_inlined_svgs_replace_the_mermaid_elements_and_nothing_else():
    template = config.DEFAULT_DOCGEN_TEMPLATE.read_text(encoding="utf-8")
    svg = '<svg viewBox="0 0 10 10"><text>x</text></svg>'
    html = build_documentation.inline_diagrams(template, {"diagram-local-hierarchy": svg})
    assert '<div class="diagram-svg" id="diagram-local-hierarchy">' + svg in html
    assert '<div class="diagram-viewport is-svg" data-diagram-viewport="diagram-local-hierarchy">' in html
    assert '<div class="mermaid" id="diagram-local-hierarchy">' not in html
    assert '<div class="mermaid" id="diagram-properties"></div>' in html       # still Mermaid's
    with pytest.raises(ValueError):
        build_documentation.inline_diagrams(template, {"diagram-nowhere": svg})


FIXTURES = Path(__file__).parent / "fixtures" / "docgen_diagrams"
EXAMPLES = {
    # name: extract_ontology_data arguments. The DOT in FIXTURES is what these give; it is also
    # the acceptance input for a renderer of SemOps System's own (pwin/SemopsSystem#161).
    "gist": ["--ontology", "examples/vehicle/gistCore14.1.0.ttl"],
    "vehicle": ["--ontology", "examples/vehicle/vehicle-ontology.ttl", "--ref", "examples/vehicle/gistCore14.1.0.ttl"],
    "acme": ["--ontology", "examples/acme_robotics/acme-org-v1.ttl",
             "--ref", "examples/acme_robotics/reference_vocab/org.ttl",
             "--ref", "examples/acme_robotics/reference_vocab/foaf.rdf"],
}


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_examples_give_the_dot_in_the_fixtures(tmp_path, name):
    data_path = tmp_path / "data.json"
    extract_ontology_data.main([*EXAMPLES[name], "--out", str(data_path)])
    dots = diagrams.overview_dots(json.loads(data_path.read_text(encoding="utf-8")))
    expected = {p.stem.removeprefix(f"{name}-"): p.read_text(encoding="utf-8")
                for p in FIXTURES.glob(f"{name}-*.dot")}
    assert {k.removeprefix("diagram-"): v for k, v in dots.items()} == expected


@pytest.mark.skipif(diagrams.graphviz() is None, reason="Graphviz's dot is not installed")
def test_graphviz_renders_each_overview_to_an_svg_the_page_can_size(tmp_path):
    svgs = diagrams.overview_svgs(DOC)
    assert set(svgs) == {"diagram-local-hierarchy", "diagram-external-alignment", "diagram-properties"}
    for svg in svgs.values():
        assert svg.startswith("<svg") and "viewBox=" in svg
        assert not re.match(r'<svg width=', svg)              # the page sets the width
        assert "<text" in svg and "foreignObject" not in svg  # vector text, redrawn when zoomed
    assert 'href="#ex-Car"' in svgs["diagram-local-hierarchy"]
