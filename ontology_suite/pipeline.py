"""Orchestrates the suite's pipeline stages and merges every stage's
findings into one unified ``ResultRow`` list for the report layer.

Each stage is independently callable (mirroring the standalone CLIs each
ported tool already had) and also composable through ``cli.py``'s ``run``
subcommand, which runs whichever stages apply given the inputs provided.
Stage functions call into the ported tools' own pure functions directly
(e.g. ``ontology_evaluation.collect_schema``) for anything the unified
report needs structured data from, and capture each tool's own
``main(argv)`` text/JSON output verbatim into per-stage files under the
run's ``--out-dir`` for parity with the tool's original standalone behavior.
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import semops_system as so
from rdflib import Graph

from . import config
from .checks.literal_typing import SOURCE_LABEL as LITERAL_TYPING_SOURCE
from .checks.literal_typing import run_literal_typing_check
from .checks.merge import ResultRow, build_unified_results, merge_across_stages, row_from_semops
from .checks.registry import Registry
from .checks.runner import load_graph
from .checks.shacl_native_runner import rdfs_closure
from .checks.sparql_runner import as_dirs, discover_queries, run_sparql_checks
from .dataquality import data_quality
from .docgen import build_documentation, extract_ontology_data
from .docgen import class_diagrams as class_diagrams_module
from .docgen import diagrams as docgen_diagrams
from .ontologyeval import ontology_evaluation
from .reasoning import consistency
from .reasoning.sampling import sample_graph
from .sketch import bind_analysis, graph_quality, ontology_quality, prefix_alignment, tarql_visualiser
from .triplify import discovery, tarka


@dataclass
class StageResult:
    name: str
    rows: List[ResultRow] = field(default_factory=list)
    artifacts: dict = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _capture_stdout(fn, *args, **kwargs) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args, **kwargs)
    return buf.getvalue()


ENGINE_CHOICES = ("both", "sparql", "shacl", "native", "native+sparql")

#: Which names run the SHACL formulation, and which the portable one. `shacl`
#: and `native` are the same thing now, as are `both` and `native+sparql`: the
#: distinction existed only while pyshacl and the native engine were two
#: choices, and the names outlived it because scripts pass them.
SHACL_ENGINES = ("both", "shacl", "native", "native+sparql")

def _inference_refusal(inference: str) -> str:
    """Why ``--inference`` takes only none/rdfs on the checks path.

    It used to say the SHACL engine had no OWL2-RL reasoner. Since
    semops-system 0.34.0 it has one (``inference="owl-rl"``, computed by
    HOLOS), and the refusal stands for a different reason, measured: the
    registry's checks are written for the asserted graph, and over an OWL2-RL
    closure most of them flood. On examples/vehicle with gist 14.1.0 imported,
    60 findings became 27,978 (EFF-001 27,423, LOG-003 489). The checks that
    *are* meaningful over a closure are the closure-safe ones, and the
    reasoning stage already reruns exactly those over HOLOS's closure.
    """
    return (
        f"--inference {inference!r} is not available on the checks path "
        "(none/rdfs are). Most checks are written for the asserted graph and "
        "flood over an OWL2-RL closure -- 60 findings became 27,978 on "
        "examples/vehicle. Run the reasoning stage, which reruns the "
        "closure-safe checks over HOLOS's OWL2-RL closure."
    )
SPARQL_ENGINES = ("both", "sparql", "native+sparql")


def default_engine() -> str:
    """``"native+sparql"`` -- both formulations, each on its own engine.

    It used to depend on whether the optional `shacl` package was importable,
    falling back to `"both"`/pyshacl when it was not. There is no fallback
    now: pyshacl is not a runtime dependency, so the SHACL formulation either
    runs on the `shacl` engine or does not run, and `--engine sparql` is the
    answer for an environment without it.

    Deliberately *not* used as the default for `run_registry_suite_on_graph`/
    `run_checks_stage`/`run_data_stage` themselves: those keep a literal
    `"both"` default so library callers get deterministic, environment-
    independent behavior. `"both"` and `"native+sparql"` now name the same
    two engines, so that default no longer means a different engine from this
    one -- which is what it used to mean, and was a trap.
    """
    return "native+sparql"


def rdfs_closure_for(graph: Graph, inference: str) -> Graph:
    """``graph`` closed for ``inference``, or ``graph`` itself for ``"none"``.

    The one place that decides what an inference mode means, so a stage that
    needs the closed graph in its own hands gets the same graph the checks
    read rather than a second opinion.

    Blank node identities are not preserved. The closure round-trips through
    Turtle, so every blank node comes back relabelled -- a finding about one
    under ``--inference rdfs`` will not name the label the source file used.
    `checks/locate.py` already declines to place blank nodes, so nothing points
    at a wrong line because of it, but a reader comparing a focus node against
    their file will not find it.
    """
    if inference == "none":
        return graph
    if inference != "rdfs":
        raise ValueError(_inference_refusal(inference))
    return rdfs_closure(graph)


def run_registry_suite_on_graph(
    working_graph: Graph,
    registry: Registry,
    shapes_dir: str | Path = config.DEFAULT_SHAPES_DIR,
    sparql_dir: str | Path = config.DEFAULT_SPARQL_DIR,
    inference: str = "none",
    engine: str = "both",
) -> List[ResultRow]:
    """Run the registry-driven SHACL+SPARQL suite over an already-loaded,
    in-memory graph. Shared by ``run_checks_stage`` (which loads the graph
    from file paths first) and ``run_data_stage`` (which already has the
    aggregate data(+ontology) graph in memory).

    The checks run in SemOps System (https://github.com/pwin/SemopsSystem): one
    `so.check_text` call runs the shapes on its SHACL engine and the portable
    queries on HOLOS, and merges the findings. Up to suite 0.33 this function
    ran the two arms itself (`checks/shacl_native_runner.py`,
    `checks/holos_sparql.py`) and merged them (`checks/merge.py`); SemOps gives
    the same rows, so the suite no longer keeps a runner of its own. A
    project's own registry, shapes or queries go to it in place of the bundled
    ones. See "Which engine does the work" in docs/ARCHITECTURE.md.

    ``engine`` picks which of the two cross-validated formulations to run.

    - ``"both"`` (default) -- the SHACL formulation *and* the portable SPARQL
      layer, as originally designed, so a check that only fires from one and
      not the other is a visible signal that the two formulations have drifted
      apart (see docs/EXTENDING.md).
    - ``"sparql"`` -- portable SPARQL only. Every check with a SHACL shape
      also has a portable SPARQL twin, and there is no check implemented in
      SHACL alone -- which is the property that makes this a pure speed
      choice, and the one `tests/test_check_coverage.py` guards rather than
      leaving to this sentence. Running SPARQL-only therefore finds the exact
      same set of real findings, just without the cross-validation signal.
    - ``"shacl"`` -- the SHACL formulation only, for symmetry/completeness.
    - ``"native"`` -- a spelling of ``"shacl"``, and ``"native+sparql"`` a
      spelling of ``"both"``. They date from when the native engine was an
      opt-in alternative to pyshacl and are kept because scripts pass them:
      `tests/test_shacl_native_runner.py` pins the equivalence so the two
      spellings cannot drift.

    ``inference`` may be ``"none"`` or ``"rdfs"``. ``"owlrl"``/``"both"`` used
    to be served by pyshacl and now raise `ValueError`. Not for want of an
    engine any more -- the SHACL engine has OWL2-RL since semops-system 0.34.0
    -- but because most checks flood over a closure; see `_inference_refusal`.
    The OWL2-RL closure is its own stage, `reasoning/backends/owlrl_backend.py`,
    which reruns only the closure-safe checks over it.

    If a future check is ever added in SHACL only (no `.rq` twin),
    ``"sparql"`` would silently miss it -- `tests/test_check_coverage.py`
    guards against that by asserting the SHACL-only set stays empty.
    """
    if engine not in _SEMOPS_ENGINE:
        raise ValueError(f"unknown engine {engine!r}; expected one of {sorted(_SEMOPS_ENGINE)}")

    # Checked for every engine, not only the ones that run shapes. It used to
    # sit inside the `uses_shacl` branch, so `--engine sparql --inference owlrl`
    # was accepted and ignored -- and `--engine sparql` is the combination this
    # repo's own walkthrough recommends for CI.
    if inference not in ("none", "rdfs"):
        raise ValueError(_inference_refusal(inference))

    # Materialised once, here, so both arms read the same graph.
    #
    # This used to be a parameter of the SHACL arm's `validate` call, which the
    # portable SPARQL arm never makes -- so the closure reached half the suite.
    # The two arms then checked different graphs and their findings were merged
    # under one dedup key as though they were one run. On
    # examples/acme_robotics: 479 findings with `--engine both --inference
    # none`, 497 with `rdfs`, and the 18 were entailment findings the SPARQL
    # formulation of the very same checks could not see. Under `--engine
    # sparql` the flag did nothing at all and said nothing about it.
    #
    # The closure comes from the engine (`shacl.rdfs_closure`, added for this
    # in engine 0.3.3) rather than from owlrl or a handful of rules written
    # here, because a second closure would disagree with the engine's exactly
    # where two graphs did -- the same defect moved one level up.
    # Same helper a stage uses, so "what does this mode mean" has one answer.
    working_graph = rdfs_closure_for(working_graph, inference)

    # The checks themselves are SemOps System's: one `so.check_text` call runs
    # the shapes on its SHACL engine, the queries on HOLOS, the literal-typing
    # check (DAT-001, under every engine, as it always ran here), and merges the
    # findings. On every fixture in examples/ and under every engine it gives
    # the rows this function used to build from the two arms itself, field for
    # field (pwin/SemopsSystem#177), apart from blank-node labels quoted inside
    # a value, which neither side can keep stable.
    #
    # A project's own registry, shapes or queries go with it, each in place of
    # the bundled one, as `--registry`, `--shapes` and `--sparql-dir` say.
    custom = {}
    if registry.path is not None and Path(registry.path).resolve() != Path(config.DEFAULT_REGISTRY_PATH).resolve():
        custom["registry"] = str(registry.path)
    if Path(shapes_dir).resolve() != Path(config.DEFAULT_SHAPES_DIR).resolve():
        custom["shapes"] = str(shapes_dir)
    roots = [Path(d) for d in as_dirs(sparql_dir)]
    if [r.resolve() for r in roots] != [Path(config.DEFAULT_SPARQL_DIR).resolve()]:
        custom["sparql"] = [str(r) for r in roots]
    # The checks this stage owns are named, so SemOps leaves the others' to them. But a
    # name is a registry id, and SemOps keeps only named findings: a query the registry
    # has no entry for would not run, and nothing would say so (issue #18). Up to 0.33 it
    # ran and came back UNMAPPED, which says what is wrong. So when a query folder holds
    # one, nothing is named, and the other stages' checks are dropped from the rows.
    owned = [c for c in registry.all_ids() if c not in CHECKED_ELSEWHERE]
    unmapped = {q.stem for q in discover_queries(roots)} - set(registry.all_ids())
    run = so.check_text(
        working_graph.serialize(format="nt"),
        "nt",
        engine=_SEMOPS_ENGINE[engine],
        checks=None if unmapped else owned,
        **custom,
    )
    rows = [row_from_semops(f) for f in run["findings"] if f["check_id"] not in CHECKED_ELSEWHERE]
    # rdflib rewrites some ill-typed literals as it parses (`"yes"^^xsd:boolean`
    # becomes `false`), so the N-Triples SemOps reads carry a valid form and its
    # DAT-001 cannot see them. This suite's own pass reads rdflib's ill-typed
    # flag instead (checks/literal_typing.py), and its rows merge with SemOps's,
    # as they did with the two arms'. Handing SemOps the authored files, so its
    # DAT-001 reads the bytes as written, is the way to retire this.
    literal_rows = build_unified_results(
        Graph(), Graph(), registry, None,
        extra_results=[(run_literal_typing_check(working_graph), LITERAL_TYPING_SOURCE)],
    )
    return merge_across_stages(rows + literal_rows)


#: The OWL 2 profiles `--profile` takes, and the check that reports each.
PROFILE_CHECK = {"EL": "REA-010", "QL": "REA-011", "RL": "REA-012"}

#: The suite's `--engine` names, as SemOps System's.
_SEMOPS_ENGINE = {"both": "both", "native+sparql": "both", "sparql": "sparql", "shacl": "shacl", "native": "shacl"}

#: Checks in the registry this stage leaves to others: REA-005 and REA-006 come
#: from the OWL 2 RL closure in the ontology stage, REA-010 to REA-012 from its
#: profile checker (opt-in, `--profile`), REA-020 to REA-022 from its external
#: reasoner, and VOC-001 is run by the VS Code extension, not here.
CHECKED_ELSEWHERE = frozenset({
    "REA-005", "REA-006", "REA-010", "REA-011", "REA-012", "REA-020", "REA-021", "REA-022", "VOC-001",
})




def format_import_report(path: str | Path, report: dict) -> str:
    """Renders an ``ontology_evaluation.resolve_imports``/``load_without_imports``
    report as human-readable text -- shared by every ``--verbose`` print site
    so the same information reads identically everywhere it's shown."""
    lines = [f"[verbose] {path}:"]
    if report["excluded"]:
        lines.append(f"  owl:imports present but excluded (--exclude-imports): {', '.join(report['excluded'])}")
    if report["resolved"]:
        lines.append(f"  {len(report['resolved'])} owl:imports resolved:")
        for r in report["resolved"]:
            lines.append(f"    {r['iri']}  <-  {r['source']}")
    if report["unresolved"]:
        lines.append(
            f"  {len(report['unresolved'])} owl:imports UNRESOLVED "
            f"(--allow-network={report['network_allowed']}):"
        )
        for iri in report["unresolved"]:
            lines.append(f"    {iri}")
    for entry in report.get("ambiguous", []):
        lines.append(f"  AMBIGUOUS: {entry['iri']} is declared by more than one file; used {entry['chosen']}")
        for other in entry["also"]:
            lines.append(f"    also declared by (ignored): {other}")
    for entry in report.get("unparsable", []):
        lines.append(f"  UNPARSABLE candidate skipped: {entry['source']}")
        lines.append(f"    {entry['error']}")
    if not report["excluded"] and not report["resolved"] and not report["unresolved"]:
        lines.append("  no owl:imports found")
    return "\n".join(lines)


def import_warnings(ontology_path: str | Path, report: dict) -> List[str]:
    """The parts of an import report a user needs to see whether or not they
    passed ``--verbose``.

    An unresolved ``owl:imports`` is not a cosmetic detail: every term the
    missing ontology declares becomes undeclared as far as
    ``data_quality.check_conformance`` is concerned, so one unresolved
    import turns into a flood of false ``CNF-001``/``CNF-002`` findings.
    Caught from real user-reported output: an ontology that imported three
    of its four modules produced 30 conformance warnings, 28 of them false,
    with nothing in the default output pointing at the missing import --
    the report existed, but only ``--verbose`` ever printed it. These go
    into ``StageResult.warnings`` so the run summary shows them by default.
    """
    warnings: List[str] = []
    # Named before the unresolved list, because it explains it. A
    # `--import-dir` that does not exist resolves nothing and reads exactly
    # like an ontology whose imports are genuinely missing -- the unresolved
    # list is identical either way. Reported twice from real use, both a
    # mistyped path given alongside two correct ones, and both times the
    # output pointed at the imports rather than at the directory that was
    # never opened.
    if report.get("search_dir_explicit") and report.get("search_dir_missing"):
        warnings.append(
            f"--import-dir {report['search_dir']} does not exist -- no local file was searched, so "
            "every owl:imports below is unresolved for that reason alone. Check the path."
        )
    elif report.get("search_dir_explicit") and report.get("candidate_count") == 0 and report["unresolved"]:
        warnings.append(
            f"--import-dir {report['search_dir']} exists but holds no ontology files matching "
            f"{ontology_evaluation.DEFAULT_IMPORT_GLOBS} -- nothing local was available to resolve against."
        )
    if report["unresolved"]:
        warnings.append(
            f"{ontology_path}: {len(report['unresolved'])} owl:imports UNRESOLVED "
            f"(--allow-network={report['network_allowed']}) -- every term they declare will be "
            f"reported undeclared (CNF-001/CNF-002). Missing: {', '.join(report['unresolved'])}"
        )
    for entry in report.get("ambiguous", []):
        warnings.append(
            f"{ontology_path}: owl:imports {entry['iri']} is declared by more than one file under "
            f"--import-dir; used {entry['chosen']}, ignored {', '.join(entry['also'])}"
        )
    for entry in report.get("unparsable", []):
        warnings.append(
            f"{ontology_path}: skipped unparsable import candidate {entry['source']} -- {entry['error']}"
        )
    return warnings


def load_ontology_graph(
    ontology_path: str | Path,
    *,
    import_dir: Optional[str | Path] = None,
    exclude_imports: bool = False,
    allow_network: bool = False,
    verbose: bool = False,
    warnings: Optional[List[str]] = None,
) -> Graph:
    """Load an ontology file, transitively resolving its ``owl:imports`` the
    same way the ``ontology`` stage and ``version-diff`` already do (via
    ``ontology_evaluation.resolve_imports``/``load_without_imports``) --
    shared so every stage that takes ``--ontology`` behaves consistently.

    Before this existed, only ``run_ontology_stage`` actually resolved
    imports; ``run_checks_stage``, ``run_sketch_stage``, and
    ``run_data_stage`` each loaded the ontology file alone via a plain
    parse. Caught as a real bug from actual user-reported output: any
    ontology that imports another one by its own ``owl:versionIRI`` (gist's
    own convention, and this suite's own `examples/vehicle/` fixture) would
    have every imported term come back "undefined" for the `checks`/
    `sketch`/`data` stages specifically -- 358 findings, almost entirely
    false positives, even though `--import-dir`/`--allow-network` were
    passed on the command line, because `run`'s own call into the `checks`
    stage silently dropped them.
    """
    if exclude_imports:
        graph, report = ontology_evaluation.load_without_imports(ontology_path)
    else:
        graph, report = ontology_evaluation.resolve_imports(
            ontology_path, import_dir, allow_network, ontology_evaluation.DEFAULT_IMPORT_GLOBS
        )
    if verbose:
        print(format_import_report(ontology_path, report))
    if warnings is not None:
        warnings.extend(import_warnings(ontology_path, report))
    return graph


# --------------------------------------------------------------------------
# Stage 1: ontology -- the ontology as authored (OntoQA/OQuaRE, expressivity,
# lint) plus OWL2 profile membership and reasoner-backed consistency.
# --------------------------------------------------------------------------
def run_ontology_stage(
    ontology_path: str | Path,
    out_dir: str | Path,
    *,
    import_dir: Optional[str | Path] = None,
    exclude_imports: bool = False,
    allow_network: bool = False,
    reasoner: str = "auto",
    registry: Optional[Registry] = None,
    sparql_root: str | Path = config.DEFAULT_SPARQL_DIR,
    profiles: tuple = (),
) -> StageResult:
    out_dir = Path(out_dir)
    ontology_path = Path(ontology_path)

    argv = [str(ontology_path)]
    if import_dir:
        argv += ["--import-dir", str(import_dir)]
    if exclude_imports:
        argv += ["--exclude-imports"]
    if allow_network:
        argv += ["--allow-network"]

    _write_text(out_dir / "ontology_evaluation.txt", _capture_stdout(ontology_evaluation.main, argv))
    _write_text(out_dir / "ontology_evaluation.json", _capture_stdout(ontology_evaluation.main, argv + ["--json"]))

    if exclude_imports:
        graph, import_report = ontology_evaluation.load_without_imports(ontology_path)
    else:
        graph, import_report = ontology_evaluation.resolve_imports(
            ontology_path, import_dir, allow_network, ontology_evaluation.DEFAULT_IMPORT_GLOBS
        )

    schema = ontology_evaluation.collect_schema(graph)
    metrics = ontology_evaluation.compute_metrics(schema)

    # REA-010 to REA-012 from SemOps System's OWL 2 profile checker, which applies
    # the W3C profiles' grammar exactly: each finding names the axiom and the
    # rule it breaks. Up to suite 0.34 they came from a heuristic of this
    # suite's own (reasoning/profile.py), which flagged constructs by name and
    # got some wrong (OWL 2 EL allows disjointness and functional data
    # properties). Opt-in, as before: only the profiles asked for.
    profile_ids = [PROFILE_CHECK[p] for p in profiles if p in PROFILE_CHECK]
    rows: List[ResultRow] = []
    if profile_ids:
        run = so.check_text(graph.serialize(format="nt"), "nt", checks=profile_ids)
        rows = [row_from_semops(f) for f in run["findings"]]

    if registry is not None and reasoner != "none":
        rows += consistency.run_consistency_checks(graph, registry, sparql_root, reasoner=reasoner)

    return StageResult(
        name="ontology",
        rows=rows,
        warnings=import_warnings(ontology_path, import_report),
        artifacts={
            "graph": graph,
            "import_report": import_report,
            "metrics": metrics,
        },
    )


# --------------------------------------------------------------------------
# Stage 1b: docgen -- a human-readable reference documentation page for the
# ontology (class/property tables, Mermaid diagrams, external-vocabulary
# cross-references), ported from the standalone `docgen3` project. This is
# reference documentation, not a quality assessment -- it produces no
# ResultRow findings, only an HTML artifact.
# --------------------------------------------------------------------------
def run_docgen_stage(
    ontology_path: str | Path,
    out_dir: str | Path,
    *,
    instances_path: Optional[str | Path] = None,
    ref_paths: Optional[List[str | Path]] = None,
    prefix: Optional[str] = None,
    template_path: str | Path = config.DEFAULT_DOCGEN_TEMPLATE,
    class_diagrams: bool = True,
    diagram_imports: bool = False,
    diagrams: str = "mermaid",
) -> StageResult:
    """`diagrams` is how the page's three overview diagrams are drawn: "mermaid", in the
    reader's browser, or "graphviz", rendered to SVG now and laid out left to right so that a
    large hierarchy stays legible (docgen/diagrams.py). "graphviz" needs Graphviz's `dot`; without
    it the page falls back to Mermaid, with a warning."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_path = out_dir / "ontology_doc_data.json"
    html_path = out_dir / "ontology-documentation.html"

    extract_argv = ["--ontology", str(ontology_path), "--out", str(data_path)]
    if instances_path:
        extract_argv += ["--instances", str(instances_path)]
    for ref in ref_paths or []:
        extract_argv += ["--ref", str(ref)]
    if prefix:
        extract_argv += ["--prefix", prefix]

    extract_ontology_data.main(extract_argv)

    warnings: List[str] = []
    diagram_dir = out_dir / "class-diagrams"
    generated_diagrams = {}
    if class_diagrams:
        doc_data = json.loads(data_path.read_text(encoding="utf-8"))
        diagram_source_paths = [ontology_path] + (list(ref_paths or []) if diagram_imports else [])
        diagram_graph = prefix_alignment.load_merged_ontology_graph(diagram_source_paths)
        render_images = shutil.which("dot") is not None
        if not render_images:
            warnings.append(
                "class diagrams: `dot` (Graphviz) not found on PATH -- writing .dot/.ttl only, skipping .svg/.png"
            )
        generated_diagrams = class_diagrams_module.generate_class_diagrams(
            diagram_graph, doc_data, diagram_dir,
            include_external=diagram_imports, render_images=render_images,
        )
        class_diagrams_module.patch_doc_data_with_diagrams(doc_data, generated_diagrams, out_dir)
        data_path.write_text(json.dumps(doc_data, indent=2))

    svgs = None
    if diagrams == "graphviz":
        if docgen_diagrams.graphviz():
            svgs = docgen_diagrams.overview_svgs(json.loads(data_path.read_text(encoding="utf-8")))
        else:
            warnings.append("diagrams: `dot` (Graphviz) not found on PATH -- drawing the overview diagrams with Mermaid")
    build_documentation.build(str(data_path), str(template_path), str(html_path), svgs=svgs)

    return StageResult(
        name="docgen",
        artifacts={"data_path": data_path, "html_path": html_path, "class_diagrams": generated_diagrams},
        warnings=warnings,
    )


# --------------------------------------------------------------------------
# Stage 2: checks -- the registry-driven SHACL+SPARQL suite.
# --------------------------------------------------------------------------
def run_checks_stage(
    registry: Registry,
    out_dir: str | Path,
    *,
    ontology_path: Optional[str | Path] = None,
    data_path: Optional[str | Path] = None,
    shapes_dir: str | Path = config.DEFAULT_SHAPES_DIR,
    sparql_dir: str | Path = config.DEFAULT_SPARQL_DIR,
    inference: str = "none",
    engine: str = "both",
    import_dir: Optional[str | Path] = None,
    exclude_imports: bool = False,
    allow_network: bool = False,
    verbose: bool = False,
) -> StageResult:
    if not ontology_path and not data_path:
        raise ValueError("run_checks_stage needs at least one of ontology_path or data_path")

    warnings: List[str] = []
    working_graph = Graph()
    if ontology_path:
        ontology_graph = load_ontology_graph(
            ontology_path, import_dir=import_dir, exclude_imports=exclude_imports, allow_network=allow_network,
            verbose=verbose, warnings=warnings,
        )
        for triple in ontology_graph:
            working_graph.add(triple)
    if data_path:
        if verbose:
            print(f"[verbose] {data_path}: loaded as data")
        for triple in load_graph(data_path):
            working_graph.add(triple)

    if verbose:
        print(f"[verbose] engine: {engine}")
    # Closed here rather than inside the suite call, so that the graph this
    # stage publishes is the graph its findings came from.
    #
    # `run_registry_suite_on_graph` closes the graph it is given, but it does
    # so by rebinding its own local: the caller's graph is untouched, and this
    # stage was handing out `artifacts["graph"]` as the *unclosed* one while
    # `rows` described the closed one. Nothing reads that artefact today, which
    # is the only reason it was not a live bug.
    #
    # Merging the closure back into `working_graph` instead would be worse. The
    # closure round-trips through Turtle, so its blank nodes come back with
    # fresh identities; adding those triples to the original would leave every
    # blank-node subject in the graph twice under two labels. Replacing the
    # graph wholesale keeps it internally consistent, which is why that is what
    # the suite call does.
    if inference != "none":
        working_graph = rdfs_closure_for(working_graph, inference)
        inference = "none"
    rows = run_registry_suite_on_graph(working_graph, registry, shapes_dir, sparql_dir, inference, engine=engine)

    return StageResult(name="checks", rows=rows, artifacts={"graph": working_graph}, warnings=warnings)


# --------------------------------------------------------------------------
# Stage 3: sketch -- TARQL/oxi-gen CONSTRUCT-query graph-shape sketch, its
# own OQuaRE/OntoQA metrics, and (if an ontology is given) a conformance
# diff against the ontology's actual declarations.
# --------------------------------------------------------------------------
def run_sketch_stage(
    queries_dir: str | Path,
    out_dir: str | Path,
    *,
    ontology_path: Optional[str | Path] = None,
    query_pattern: str = tarql_visualiser.DEFAULT_QUERY_GLOBS,
    import_dir: Optional[str | Path] = None,
    exclude_imports: bool = False,
    allow_network: bool = False,
    verbose: bool = False,
    registry: Optional[Registry] = None,
    sparql_dir: str | Path = config.DEFAULT_SPARQL_DIR,
) -> StageResult:
    # Both default so every existing caller keeps working: the registry is
    # needed only to attach a check's title/severity/remediation to a
    # query-source finding, and loading the default one is what the CLI
    # would have passed anyway.
    if registry is None:
        registry = Registry.load(config.DEFAULT_REGISTRY_PATH)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sketch_path = out_dir / "sketch.ttl"
    used_queries = tarql_visualiser.visualise_folder(str(queries_dir), str(sketch_path), patterns=query_pattern)
    if verbose:
        print(f"[verbose] {queries_dir} (--file-pattern {query_pattern}): {len(used_queries)} query file(s) matched:")
        for p in used_queries:
            print(f"    {p}")

    ignored = graph_quality.default_ignored_predicates(
        tarql_visualiser.DEFAULT_BASE,
        tarql_visualiser.DEFAULT_NAMESPACE_PREDICATE,
        tarql_visualiser.DEFAULT_NAMESPACE_CONFLICT_PREDICATE,
    )
    sketch_graph, ignored_count = graph_quality.load_data_graph(str(sketch_path), ignored)

    graph_metrics = graph_quality.compute_metrics(sketch_graph)
    schema = ontology_quality.induce_schema(sketch_graph)
    schema_metrics = ontology_quality.compute_metrics(schema)

    rows: List[ResultRow] = []
    warnings: List[str] = []
    if ontology_path:
        ontology_graph = load_ontology_graph(
            ontology_path, import_dir=import_dir, exclude_imports=exclude_imports, allow_network=allow_network,
            verbose=verbose, warnings=warnings,
        )
        declarations = data_quality.ontology_declarations(ontology_graph)
        conformance = data_quality.check_conformance(declarations, sketch_graph)
        rows = data_quality.conformance_to_rows(conformance, "sketch")

    # The BIND review reads the query *text*, not the sketch graph, so it runs
    # whether or not an --ontology was given -- it is the one part of this
    # stage that needs nothing but the queries themselves. It also cannot be
    # expressed as a registry SPARQL/SHACL check at all: `visualise_folder`
    # above keeps only each query's CONSTRUCT template, discarding the WHERE
    # clause and with it every BIND expression, before the sketch graph
    # exists. See sketch/bind_analysis.py.
    bind_report = bind_analysis.analyse([str(p) for p in used_queries])
    rows += bind_analysis.bind_report_to_rows(bind_report)
    bind_report_path = out_dir / "bind-review.txt"
    _write_text(bind_report_path, bind_analysis.format_bind_report(bind_report))

    # ...and the same facts as RDF, so a TARQL check can be a query file
    # rather than Python. Adding one is now the two steps every other check
    # takes -- a `.rq` in `resources/sparql/tarql/` and a registry entry --
    # where before it meant editing bind_analysis.py. See
    # bind_analysis.bind_report_to_graph for why the facts are published
    # instead of more findings.
    #
    # These queries run against the facts graph and nothing else: the `tarql`
    # subdirectory is held back from the general sweep
    # (sparql_runner.SUBJECT_SPECIFIC_DIRS), because a check that runs
    # against every graph and matches almost everywhere is indistinguishable
    # from one that has quietly stopped working.
    bind_facts = bind_analysis.bind_report_to_graph(bind_report)
    bind_facts_path = out_dir / "bind-facts.ttl"
    bind_facts.serialize(destination=str(bind_facts_path), format="turtle")
    # The `tarql/` subdirectory of every root, so a project can add its own
    # query-source checks beside the suite's rather than instead of them.
    tarql_query_dirs = [d / "tarql" for d in as_dirs(sparql_dir) if (d / "tarql").is_dir()]
    if tarql_query_dirs:
        tarql_results, tarql_outcomes = run_sparql_checks(bind_facts, tarql_query_dirs)
        rows += build_unified_results(Graph(), tarql_results, registry)
        for outcome in tarql_outcomes:
            if not outcome.ok:
                warnings.append(f"{outcome.check_id} failed to run against the BIND facts: {outcome.error}")
        if verbose:
            print(f"[verbose] {len(bind_facts)} BIND-fact triples; "
                  f"{len(tarql_outcomes)} query-source check(s) run")

    return StageResult(
        name="sketch",
        rows=rows,
        warnings=warnings,
        artifacts={
            "sketch_path": sketch_path,
            "used_queries": used_queries,
            "bind_report": bind_report,
            "bind_report_path": bind_report_path,
            "bind_facts_path": bind_facts_path,
            "ignored_legend_triples": ignored_count,
            "graph_metrics": graph_metrics,
            "schema_metrics": schema_metrics,
        },
    )


# --------------------------------------------------------------------------
# Stage 4: triplify -- run real CSV data through tarka.
# --------------------------------------------------------------------------
def run_triplify_stage(
    csv_dir: str | Path,
    queries_dir: str | Path,
    out_dir: str | Path,
    *,
    oxi_gen_bin: Optional[str | Path] = None,
    **tarka_kwargs,
) -> StageResult:
    """Pair each CSV with its TARQL query and triplify it with tarka.

    tarka comes with `semops-system`, so there is no binary to find; see
    `triplify/tarka.py` for why it replaced oxi-gen and what changed.
    ``oxi_gen_bin`` is still accepted, because scripts pass it, and is
    ignored with a warning rather than silently -- a caller naming a binary
    should learn that it is no longer the thing running their queries.
    """
    out_dir = Path(out_dir)
    warnings: List[str] = []
    if oxi_gen_bin is not None:
        warnings.append(
            f"--oxi-gen-bin ({oxi_gen_bin}) is ignored: triplify runs on tarka, "
            "from semops-system, since 0.29.0 -- see triplify/tarka.py"
        )
    if not tarka.available():
        return StageResult(
            name="triplify",
            warnings=warnings + [
                "tarka is not available: it comes from `semops-system`, a runtime "
                "dependency -- run `uv sync` or `pip install semops-system`"
            ],
        )

    jobs, discovery_warnings = discovery.discover_jobs_verbose(csv_dir, queries_dir)
    results, errors = tarka.run_tarka_batch(jobs, out_dir, **tarka_kwargs)

    warnings += list(discovery_warnings) + [str(e) for e in errors]

    return StageResult(
        name="triplify",
        artifacts={
            "engine": f"tarka (semops-system {tarka.engine_version() or 'unknown'})",
            "jobs": jobs,
            "results": results,
            "output_paths": [r.output_path for r in results],
        },
        warnings=warnings,
    )


# --------------------------------------------------------------------------
# Stage 5: data -- real triplified data vs the ontology, registry checks,
# and (optionally sampled) reasoning-backed consistency checking.
# --------------------------------------------------------------------------
def run_data_stage(
    data_paths: List[str | Path],
    out_dir: str | Path,
    *,
    ontology_path: Optional[str | Path] = None,
    registry: Optional[Registry] = None,
    sparql_root: str | Path = config.DEFAULT_SPARQL_DIR,
    shapes_dir: str | Path = config.DEFAULT_SHAPES_DIR,
    sample: Optional[int] = None,
    reasoner: str = "auto",
    data_pattern: str = data_quality.DEFAULT_DATA_GLOBS,
    engine: str = "both",
    import_dir: Optional[str | Path] = None,
    exclude_imports: bool = False,
    allow_network: bool = False,
    verbose: bool = False,
) -> StageResult:
    ignored = graph_quality.default_ignored_predicates(
        tarql_visualiser.DEFAULT_BASE,
        tarql_visualiser.DEFAULT_NAMESPACE_PREDICATE,
        tarql_visualiser.DEFAULT_NAMESPACE_CONFLICT_PREDICATE,
    )
    resolved = data_quality.resolve_input_paths([str(p) for p in data_paths], data_pattern)
    aggregate_graph, per_file = data_quality.load_data_graphs(resolved, ignored)
    if verbose:
        print(f"[verbose] {len(resolved)} data file(s) matched:")
        for f in per_file:
            print(f"    {f['path']}  ({len(f['graph'])} triples, {f['ignored_triple_count']} ignored)")

    warnings: List[str] = []
    ontology_graph: Optional[Graph] = None
    if ontology_path:
        ontology_graph = load_ontology_graph(
            ontology_path, import_dir=import_dir, exclude_imports=exclude_imports, allow_network=allow_network,
            verbose=verbose, warnings=warnings,
        )

    rows: List[ResultRow] = []
    if ontology_graph is not None:
        declarations = data_quality.ontology_declarations(ontology_graph)
        conformance = data_quality.check_conformance(declarations, aggregate_graph)
        rows += data_quality.conformance_to_rows(conformance, "data")

    if registry is not None:
        working_graph = Graph()
        for triple in aggregate_graph:
            working_graph.add(triple)
        if ontology_graph is not None:
            for triple in ontology_graph:
                working_graph.add(triple)
        if verbose:
            print(f"[verbose] engine: {engine}")
        # shapes_dir, not the packaged default: a project could pass its own
        # SHACL shapes to `checks` but not to `data`, which ran the built-in
        # set regardless of what was asked for -- the same trap as --sparql
        # replacing the query tree, in the tier next door.
        rows += run_registry_suite_on_graph(working_graph, registry, shapes_dir, sparql_root, engine=engine)

    sample_note = None
    reasoning_graph = aggregate_graph
    if sample is not None:
        reasoning_graph = sample_graph(aggregate_graph, sample)
        sample_note = (
            f"reasoning pass sampled {len(set(reasoning_graph.subjects()))} named subjects "
            f"(of {len(set(aggregate_graph.subjects()))} total) via a Concise Bounded Description each"
        )

    if registry is not None and reasoner != "none":
        graph_for_reasoning = Graph()
        for triple in reasoning_graph:
            graph_for_reasoning.add(triple)
        if ontology_graph is not None:
            for triple in ontology_graph:
                graph_for_reasoning.add(triple)
        rows += consistency.run_consistency_checks(graph_for_reasoning, registry, sparql_root, reasoner=reasoner)

    graph_metrics = graph_quality.compute_metrics(aggregate_graph)

    # Joined from two `build_unified_results` calls -- the registry suite over
    # the asserted graph and the reasoning stage over the owlrl closure -- each
    # deduplicating only within itself. One contradiction came back as two
    # LOG-001 rows differing only in `sources`.
    rows = merge_across_stages(rows)

    return StageResult(
        name="data",
        rows=rows,
        warnings=warnings,
        artifacts={
            "per_file": per_file,
            "aggregate_graph": aggregate_graph,
            "graph_metrics": graph_metrics,
            "sample_note": sample_note,
        },
    )
