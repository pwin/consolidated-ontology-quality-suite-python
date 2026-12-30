"""Command-line interface for the consolidated ontology suite.

Subcommands mirror the pipeline stages in ``pipeline.py``:

    ontology-quality-suite ontology            --ontology domain.ttl
    ontology-quality-suite checks              --ontology domain.ttl [--data data.ttl]
    ontology-quality-suite sketch              --queries queries/ [--ontology domain.ttl]
    ontology-quality-suite triplify            --csv-dir csv/ --queries queries/
    ontology-quality-suite data                data.ttl [more.ttl ...] [--ontology domain.ttl]
    ontology-quality-suite docgen              --ontology domain.ttl [--instances data.ttl] [--ref imported.ttl ...]
    ontology-quality-suite run                 whichever of --ontology/--queries/--csv-dir/--data apply
    ontology-quality-suite version-diff        old.ttl new.ttl
    ontology-quality-suite consistency         --new domain.ttl [--old domain-v1.ttl] [--queries queries/] [--apply-repairs]
    ontology-quality-suite consistency-remote  --query-endpoint URL --manifest graphs.json [--update-endpoint URL]
    ontology-quality-suite pattern-consistency --queries queries/ --ontology domain.ttl --taxonomy taxonomy.ttl

Each subcommand is independently runnable (matching each ported tool's own
original standalone CLI) and writes, under ``--out-dir``: ``report.html``,
``full_results.csv``, per-category/per-check summaries, ``cucumber.json``,
and Gherkin ``features/*.feature`` -- via the same report layer regardless
of which stage(s) produced the underlying findings. ``run`` additionally
merges every applicable stage's findings into one combined report.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from . import config, io_utils, pipeline
from . import consistency as consistency_api
from . import pattern_consistency
from .checks.merge import ResultRow, is_run_level, merge_across_stages
from .checks.registry import Registry
from .checks.shapes import ShapesRejected
from .checks import severity_policy
from .dataquality import data_quality
from .reasoning.consistency import REASONER_CHOICES
from .remote import fuseki
from .remote import manifest as graph_manifest
from .report.cucumber import write_cucumber_json, write_gherkin_feature_files
from .report.findings_text import load_themes, write_findings_text
from .checks.locate import locate_rows
from .report.html_report import write_html_report
from .report.plots import write_all_plots
from .report.tables import write_all_tables
from .sketch import prefix_alignment as pa
from .sketch import tarql_visualiser
from .ontologyeval import ontology_evaluation
from .versioning import diff as version_diff

SEVERITY_THRESHOLD = {"Violation": 0, "Warning": 1, "Info": 2}


def _write_reports(
    rows: List[ResultRow],
    registry: Registry,
    out_dir: Path,
    title: str,
    artifacts: Optional[List[Tuple[str, Path]]] = None,
    sources: Optional[Sequence[Optional[str]]] = None,
    themes_path: Optional[str] = None,
    reports: str = "all",
) -> None:
    """One file per audience, and no file that restates another.

    `findings.txt` for a person, `full_results.csv` for a script,
    `cucumber.json` (and the `features/` rendering of it) for CI, `report.html`
    for a browser, `plots/` because the HTML embeds them.

    `reports="minimal"` writes the first two and stops. It is for the runs
    where nobody opens a browser: a CI gate reads the exit code and maybe the
    CSV, and a fixture that seeds one defect does not need three charts of
    three findings. Skipping them also skips the plotting, which on a small
    run is most of the time spent.

    `sources` are the files the findings are about, searched in order for each
    focus node's declaring line. Rows that already carry a position keep it,
    so a TARQL finding placed exactly by the query parser is never overwritten
    by a guess. Done here rather than at each subcommand so there is one place
    where a finding acquires a position.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for source in sources or []:
        if source:
            locate_rows(rows, source)
    themes = load_themes(themes_path) if themes_path else None
    write_findings_text(rows, registry, out_dir / "findings.txt", themes)
    write_all_tables(rows, registry, out_dir)
    if reports == "minimal":
        return
    write_all_plots(rows, out_dir / "plots")
    write_cucumber_json(rows, registry, out_dir / "cucumber.json")
    write_gherkin_feature_files(rows, registry, out_dir / "features")
    write_html_report(rows, registry, out_dir / "plots", out_dir / "report.html", title=title, artifacts=artifacts)


def _print_summary(rows: List[ResultRow], out_dir: Path, warnings: List[str]) -> dict:
    counts = {sev: sum(1 for r in rows if r.severity == sev) for sev in ("Violation", "Warning", "Info")}
    print(f"Findings: {len(rows)} total ({counts['Violation']} Violation, {counts['Warning']} Warning, {counts['Info']} Info)")
    print(f"Reports written to: {out_dir.resolve()}")
    print(f"  - {out_dir / 'findings.txt'} (start here -- what, where, and the source line)")
    if (out_dir / "report.html").exists():
        print(f"  - {out_dir / 'report.html'}")
    print(f"  - {out_dir / 'full_results.csv'}")
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    return counts


BUILTIN_QUERIES = "@builtin"

_OXI_GEN_BIN_HELP = (
    "ignored since 0.29.0, and kept because scripts pass it: triplify runs on tarka, which comes "
    "with semops-system, so there is no binary to name. Passing it prints a warning."
)

_SHAPES_HELP = (
    "a directory of SHACL shape files, or @builtin for the suite's own wherever this "
    "install put it. NOT repeatable: the engine loads every *.ttl in one directory into "
    "one shapes graph, so naming your own replaces the suite's rather than adding to it. "
    "To run both, copy the installed shapes alongside yours into one directory -- the run "
    "warns when built-in shapes are dropped. See docs/EXTENDING.md."
)

_SPARQL_HELP = (
    "a directory of .rq check queries, or @builtin for the suite's own tree wherever this "
    "install put it. Repeatable: pass it more than once to run a project's "
    "own checks alongside the suite's, which is what you almost always want. Given at all, it "
    "replaces the built-in tree, so `--sparql mine` runs only yours -- the run warns when that "
    "happens. See docs/EXTENDING.md."
)


def _resolve_shapes_dir(value: Optional[str], warnings: List[str]) -> str:
    """The shapes directory to load, and a warning if it is not the suite's own.

    `--shapes` is not `--sparql`. It takes one directory and is not
    repeatable, because the engine loads every `*.ttl` in that directory into
    a single shapes graph -- so naming your own replaces the suite's six files
    outright rather than adding to them.

    That made it the one remaining flag with the failure `--sparql` was given
    a warning for in 0.18.0: pointing it at a project's own shapes drops the
    SHACL arm of every dual-formulated check and says nothing. Measured on
    `examples/riverside_library` with `--engine shacl`: 37 findings with the
    built-in shapes, 1 with a house directory holding a single shape, and no
    warning either way.

    The remedy is a merged directory rather than a second flag, so the warning
    names the copy instead of telling the reader to pass the built-ins as well
    -- there is no second flag to pass them in. `@builtin` is accepted for
    symmetry with `--sparql`, so a config file can name the installed tree
    without hard-coding a path that is wrong on every other machine.

    Counting shapes rather than files, because files are not the unit anyone
    cares about: the suite's 21 shape-backed checks live in 6 files, and a
    project's may live in one.
    """
    if value is None or value == BUILTIN_QUERIES:
        return str(config.DEFAULT_SHAPES_DIR)

    default = config.DEFAULT_SHAPES_DIR.resolve()
    if Path(value).resolve() == default:
        return value

    # A path that is not there loads no shapes at all, and the generic
    # "replaced the suite's shapes" message below would send the reader off to
    # copy files into a directory that does not exist. Name the actual fault.
    if not Path(value).is_dir():
        warnings.append(
            f"--shapes {value} is not a directory, so no SHACL shapes will load and "
            f"the SHACL formulation will report nothing. Check the path."
        )
        return value

    from .checks.shapes import declared_check_ids, engine_rejection

    try:
        mine = len(declared_check_ids(value))
        theirs = len(declared_check_ids(config.DEFAULT_SHAPES_DIR))
    except Exception:  # noqa: BLE001 - a warning must never break the run
        return value

    # A directory rdflib parses is not necessarily one the engine compiles, and
    # the counts above are computed from the parse. This cannot be a warning:
    # warnings print from `_print_summary` at the end of a run, and this run
    # ends in the engine raising the same refusal out of `compile_shapes` as a
    # traceback several frames deep, with nothing in it naming --shapes. So it
    # is a refusal, in the shape the manifest's got in 0.24.1 -- one line, the
    # engine's own words, exit 2.
    rejection = engine_rejection(value)
    if rejection is not None:
        raise ShapesRejected(
            f"--shapes {value} parses as Turtle, but the SHACL engine will not "
            f"compile it, so no shape in it can run: {rejection}\n"
            f"       Nothing else about the run is at fault; fix the shape file "
            f"and the same command will work."
        )

    lost = theirs - mine
    if lost > 0:
        warnings.append(
            f"--shapes replaced the suite's own shapes: {mine} project shape-backed "
            f"check(s) will run and {theirs} built-in one(s) will not. --shapes is not "
            f"repeatable -- the engine reads one directory -- so to run both, copy the "
            f"installed shapes alongside yours into one directory and point --shapes at "
            f"that. The installed ones are at {config.DEFAULT_SHAPES_DIR}, which "
            f"`python -c \"from ontology_suite import config; print(config.DEFAULT_SHAPES_DIR)\"` "
            f"prints on any install. See docs/EXTENDING.md."
        )
    return value


def _resolve_sparql_dirs(values: Optional[List[str]], warnings: List[str]) -> List[str]:
    """The query trees to run, and a warning if the suite's own is not among them.

    `--sparql mine` means only `mine`, which is the behaviour this flag has
    always had and is sometimes exactly right -- the competency harness runs
    one tree at a time on purpose. What was wrong was the silence. Pointing
    the flag at a project's eight checks dropped the suite's 42 and said
    nothing, so a CI gate reported a clean run having skipped almost
    everything it was built to catch. Found in exactly that state.

    The warning names the count rather than telling the reader what to do
    about it, because both answers are legitimate: add the built-in tree as a
    second `--sparql`, or keep the narrow run deliberately.
    """
    if not values:
        return [str(config.DEFAULT_SPARQL_DIR)]

    # `@builtin` is the suite's own tree, wherever this install put it. The
    # alternative is writing the absolute path into a committed config, which
    # is wrong on every other machine and wrong again after an upgrade -- an
    # editable checkout resolves it to the source tree and a wheel to
    # site-packages, and a gate config cannot know which it is looking at.
    values = [str(config.DEFAULT_SPARQL_DIR) if v == BUILTIN_QUERIES else v for v in values]

    default = config.DEFAULT_SPARQL_DIR.resolve()
    if not any(Path(v).resolve() == default for v in values):
        from .checks.sparql_runner import discover_queries
        mine = len(discover_queries(values))
        theirs = len(discover_queries(config.DEFAULT_SPARQL_DIR))
        warnings.append(
            f"--sparql replaced the suite's own query tree: {mine} project check(s) ran and "
            f"{theirs} built-in check(s) did not. Pass --sparql {BUILTIN_QUERIES} as well to "
            f"run both."
        )
    return values


def _filter_own_namespace(
    rows: List[ResultRow],
    own_namespace: Optional[str],
    warnings: Optional[List[str]] = None,
) -> List[ResultRow]:
    """Restrict a finished ResultRow set to findings in the caller's own
    namespace -- a report-layer filter (applied after checking, right before
    writing reports/printing the summary), not a re-scoping of what's
    checked. Findings against imported vocabulary terms (e.g. a domain
    violation on a foaf: property) are still computed correctly -- imports
    stay resolved -- they're just excluded from the shown/written results."""
    if not own_namespace:
        return rows
    # A finding about the *run* rather than about a term survives the filter.
    # REA-022 says the external DL reasoner could not run, so the findings that
    # follow are sound but not complete -- and its focus node is the sentinel
    # `oq:Graph`, which is nobody's namespace. It was therefore dropped by
    # every scoped run, which is the worst possible case for it: the output
    # looked complete precisely because the caveat had been removed.
    matched = [r for r in rows if r.focus_node.startswith(own_namespace)]
    # Run-level findings are kept but are not *matches*: the near-miss warning
    # below asks whether anything in the caller's namespace was found, and
    # counting the caveat as an answer would switch the warning off on exactly
    # the runs that most need it. Keeping them in `kept` and out of `matched`
    # is the whole distinction.
    kept = matched + [
        r for r in rows
        if is_run_level(r.focus_node) and not r.focus_node.startswith(own_namespace)
    ]

    # A filter that removes everything is indistinguishable from a clean run,
    # and this one is a literal IRI-prefix string match: a wrong scheme, host
    # or trailing separator silently reports success. Reported from real use
    # -- `http://example.org/acme#` against an ontology whose namespace is
    # `https://acme.example.org/ns/` printed "0 total" and looked like a pass.
    #
    # The warning fires only when there *were* findings to lose, because
    # "nothing matched because there was nothing" is a genuinely clean run and
    # saying otherwise would train people to ignore the message. The nearest
    # real namespaces are named, since the usual cause is a near miss and the
    # answer is nearly always visible in that list.
    if rows and not matched:
        seen = sorted({
            r.focus_node.rsplit("#", 1)[0] + "#" if "#" in r.focus_node
            else r.focus_node.rsplit("/", 1)[0] + "/"
            for r in rows
            # Blank nodes are not namespaces, and they sort to the front of the
            # list -- so the first thing the hint showed was the one entry that
            # could never be the answer.
            #
            # Matching on a `_:` prefix did not work: `str(BNode())` is a bare
            # label like `N094f676089dd497bbcc34c900805dc6a` with no prefix at
            # all, and that is what `merge` puts in `focus_node`. The guard
            # never fired on real data, and the derivation below then turned
            # the label into `N094f.../` and offered it as a namespace. It was
            # pinned by a test that fed it `_:0_b56` -- a shape the pipeline
            # does not produce -- so the test passed while the code did
            # nothing. A namespace has a scheme; that is the thing worth
            # testing for.
            if r.focus_node and "://" in r.focus_node
        })
        if warnings is not None:
            warnings.append(
                f"--own-namespace {own_namespace} matched none of the {len(rows)} findings, "
                f"so this run reports nothing. It is a literal IRI-prefix match -- check the "
                f"scheme, host and trailing separator against the ontology's own @prefix line. "
                f"Namespaces actually seen: {', '.join(seen[:5])}"
                + (f" (+{len(seen) - 5} more)" if len(seen) > 5 else "")
            )
    return kept


def _exit_code(counts: dict, fail_on: str) -> int:
    if fail_on == "never":
        return 0
    threshold = SEVERITY_THRESHOLD[fail_on]
    triggered = any(n > 0 for sev, n in counts.items() if SEVERITY_THRESHOLD[sev] <= threshold)
    return 1 if triggered else 0


def _add_common_reasoning_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--reasoner", default="auto", choices=list(REASONER_CHOICES),
        help="reasoning backend: auto (owlrl + SemOps System's OWL 2 reasoning, no Java), owlrl-only, "
             "hermit or pellet (owlrl + that external reasoner, through owlready2), or none",
    )
    p.add_argument("--fail-on", default="Violation", choices=["Violation", "Warning", "Info", "never"])
    _add_severity_policy_args(p)


_SEVERITY_POLICY_HELP = (
    "a JSON file mapping check ids to the severity this project wants them "
    "reported at, optionally per named stage. Applied to finished findings, so "
    "it needs no copy of the suite's checks and works for project-local checks "
    "merged into --registry as well as the suite's own. Every re-mapping is "
    "printed and recorded in full_results.csv's declared_severity column, so "
    "nothing is relabelled quietly. See docs/SEVERITY_POLICY.md."
)

_STRINGENCY_HELP = (
    "which stage of --severity-policy to apply. Stage names come from the "
    "file; the suite has no opinion about them. Optional when the policy "
    "declares exactly one stage."
)


def _add_severity_policy_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--severity-policy", default=None, help=_SEVERITY_POLICY_HELP)
    p.add_argument("--stringency", default=None, help=_STRINGENCY_HELP)


def _apply_severity_policy(rows, args, registry, warnings: List[str]):
    """Re-map finished rows per the policy, before reports, counts or exit.

    Here rather than inside a stage for two reasons. The policy has to see one
    row per finding, which is only true after the stage join dedups a check
    that ran as both a shape and a query -- apply it earlier and a dual
    formulation could be half re-mapped. And counts, reports and `--fail-on`
    all read these rows, so a single application point is what keeps the
    printed summary, the CSV and the exit code telling the same story.
    """
    policy_path = getattr(args, "severity_policy", None)
    stringency = getattr(args, "stringency", None)
    if not policy_path:
        if stringency:
            raise SystemExit(
                "error: --stringency needs --severity-policy; there is no "
                "default policy to take a stage from"
            )
        return rows

    policy = severity_policy.SeverityPolicy.load(policy_path)
    stage, resolved = policy.resolve(stringency)
    severity_policy.SeverityPolicy.validate(resolved, registry.all_ids())
    rows, changes = severity_policy.SeverityPolicy.apply(rows, resolved)

    # Printed, always, on the run that did it. A policy that silently changed
    # what blocks a build would be exactly the thing CLAUDE.md warns against;
    # this is the line that makes it an audit trail instead.
    print(f"Severity policy '{stage}' from {Path(policy_path).name}: "
          f"{len(changes)} check(s) re-mapped")
    for change in changes:
        print(f"  {change.describe()}")
    if not changes:
        # A policy that matched nothing is usually a wrong stage or a stale
        # id list, and it is indistinguishable from a correct run otherwise.
        warnings.append(
            f"severity policy stage '{stage}' changed nothing: none of its "
            f"{len(resolved)} check(s) produced a finding whose severity "
            f"differed. Check the stage name if that is a surprise."
        )
    return rows


def _add_reports_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--reports", default="all", choices=["all", "minimal"],
        help="which report files to write under --out-dir: 'all' (default) writes "
             "findings.txt, full_results.csv, report.html, cucumber.json, features/ and "
             "plots/; 'minimal' writes findings.txt and full_results.csv only -- the one "
             "for a person and the one for a script -- and skips the plotting, which is "
             "most of the time a small run spends",
    )


def _add_profile_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--profile", action="append", choices=["EL", "QL", "RL"], default=[], dest="profile",
        help="check OWL2 profile membership (repeatable, e.g. --profile EL --profile QL). "
             "Off by default -- the ontology is assumed to be full OWL2 DL, and no profile-violation "
             "findings (REA-010/011/012) are reported unless a profile is explicitly requested here.",
    )


def _add_import_args(p: argparse.ArgumentParser) -> None:
    """Every subcommand that takes --ontology resolves owl:imports the same
    way (local-first, network only if asked) -- shared so behavior can't
    silently drift between them the way it once did (checks/sketch/data
    used to load the ontology file alone, with no import resolution at
    all, even when these flags were passed to `run`)."""
    p.add_argument("--import-dir", default=None, help="searched recursively for local copies of imports (default: the ontology file's own directory)")
    p.add_argument("--exclude-imports", action="store_true", help="evaluate the ontology file alone; owl:imports are neither fetched nor merged")
    p.add_argument("--allow-network", action="store_true", help="fetch an unresolved owl:imports IRI over HTTP (off by default)")


def _add_engine_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--engine", default=pipeline.default_engine(), choices=list(pipeline.ENGINE_CHOICES),
        help="which formulation of the registry-driven suite to run. 'both' runs the SHACL shapes "
             "and the portable SPARQL layer and cross-checks them for drift; 'sparql' runs the "
             "portable layer alone -- every check has a SPARQL form, so it finds the same real "
             "findings without the drift signal; 'shacl' runs the shapes alone. 'native' and "
             "'native+sparql' are older spellings of 'shacl' and 'both', kept because scripts pass "
             "them. Every SHACL spelling runs the SHACL engine from semops-system, a runtime dependency: "
             "pyshacl is now a test-only second opinion (tests/test_engine_parity_stress.py) and no "
             "engine choice selects it.",
    )


def _add_verbose_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "-v", "--verbose", action="store_true",
        help="print what each input option actually resolved to before running: which query/data "
             "files --query-pattern/--data-pattern matched, which owl:imports resolved (and from where) or failed to, "
             "and which check engine ran",
    )


def _add_own_namespace_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--own-namespace", default=None,
        help="only show findings whose focus node starts with this IRI prefix (repeatable-free; a "
             "single prefix, e.g. 'https://example.org/acme/'). Filters the report, it does not change "
             "what's checked -- imports are still resolved and reasoned over normally, so a finding in "
             "your own terms that depends on an imported vocabulary's declarations is still caught. "
             "Unlike --exclude-imports, this does not introduce undeclared-term noise; it just hides "
             "pre-existing findings that belong to an imported vocabulary rather than your own.",
    )


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ontology-quality-suite", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    ont = sub.add_parser("ontology", help="Evaluate the ontology as authored: OntoQA/OQuaRE, expressivity, OWL2 profile, consistency")
    ont.add_argument("--ontology", required=True)
    _add_import_args(ont)
    ont.add_argument("--registry", default=str(config.DEFAULT_REGISTRY_PATH))
    ont.add_argument("--themes", default=None,
                       help="a JSON or CSV map of check id to a question in your own words, used to add a \"by question\" index to findings.txt -- see docs/REPORTS.md")
    ont.add_argument("--sparql", action="append", default=None, help=_SPARQL_HELP)
    ont.add_argument("--out-dir", default="out/ontology")
    _add_reports_arg(ont)
    _add_profile_arg(ont)
    _add_common_reasoning_args(ont)
    _add_verbose_arg(ont)

    chk = sub.add_parser("checks", help="Run the registry-driven SHACL+SPARQL suite")
    chk.add_argument("--ontology", default=None)
    chk.add_argument("--data", default=None)
    _add_import_args(chk)
    chk.add_argument("--shapes", default=str(config.DEFAULT_SHAPES_DIR), help=_SHAPES_HELP)
    chk.add_argument("--sparql", action="append", default=None, help=_SPARQL_HELP)
    chk.add_argument("--registry", default=str(config.DEFAULT_REGISTRY_PATH))
    chk.add_argument("--themes", default=None,
                       help="a JSON or CSV map of check id to a question in your own words, used to add a \"by question\" index to findings.txt -- see docs/REPORTS.md")
    chk.add_argument(
        "--inference", default="none", choices=["none", "rdfs"],
        help="materialise an RDFS closure before the checks run. Applied once to the graph both "
             "formulations read, so --engine sparql, shacl and both all see it and agree; it used "
             "to be a parameter of the SHACL arm alone, which left the two arms checking different "
             "graphs and did nothing at all under --engine sparql. Expect findings to move in both "
             "directions: entailed triples reveal some and resolve others. 'owlrl'/'both' are "
             "refused: most checks flood over an OWL2-RL closure (60 findings became 27,978 on "
             "examples/vehicle), so that closure is its own stage, which reruns only the "
             "closure-safe checks (reasoning/backends/owlrl_backend.py).",
    )
    _add_engine_arg(chk)
    chk.add_argument("--out-dir", default="out/checks")
    _add_reports_arg(chk)
    chk.add_argument("--fail-on", default="Violation", choices=["Violation", "Warning", "Info", "never"])
    _add_severity_policy_args(chk)
    _add_own_namespace_arg(chk)
    _add_verbose_arg(chk)

    skt = sub.add_parser("sketch", help="Sketch the graph shape of a folder of TARQL/oxi-gen CONSTRUCT queries")
    skt.add_argument("--queries", required=True)
    skt.add_argument("--ontology", default=None, help="if given, diff the sketch's classes/properties against the ontology's declarations")
    _add_import_args(skt)
    skt.add_argument("--query-pattern", "--file-pattern", dest="query_pattern",
                     default=tarql_visualiser.DEFAULT_QUERY_GLOBS,
                     help=f"comma-separated glob pattern(s) used to find query files when --queries is a "
                     f"folder (default: {tarql_visualiser.DEFAULT_QUERY_GLOBS}). Also accepted as --file-pattern, "
                     f"the older spelling.")
    skt.add_argument("--registry", default=str(config.DEFAULT_REGISTRY_PATH))
    skt.add_argument("--themes", default=None,
                       help="a JSON or CSV map of check id to a question in your own words, used to add a \"by question\" index to findings.txt -- see docs/REPORTS.md")
    skt.add_argument(
        "--sparql", action="append", default=None,
        help="query tree holding the check files; repeatable, and its `tarql/` subdirectory is run against the "
             "BIND facts graph built from --queries. Point it at your own tree to add "
             "project-specific query-source checks -- see docs/TESTING_TARQL.md",
    )
    skt.add_argument("--out-dir", default="out/sketch")
    _add_reports_arg(skt)
    skt.add_argument("--fail-on", default="never", choices=["Violation", "Warning", "Info", "never"])
    _add_severity_policy_args(skt)
    _add_verbose_arg(skt)

    trp = sub.add_parser("triplify", help="Run CSV files through their TARQL queries with tarka to produce real RDF data")
    trp.add_argument("--csv-dir", required=True)
    trp.add_argument("--queries", required=True)
    trp.add_argument("--oxi-gen-bin", default=None, help=_OXI_GEN_BIN_HELP)
    trp.add_argument("--delimiter", default=None)
    trp.add_argument("--tab", action="store_true")
    trp.add_argument("--no-header-row", action="store_true")
    trp.add_argument("--normalize", action="store_true")
    trp.add_argument("--ntriples", action="store_true")
    trp.add_argument("--dedup", type=int, default=None)
    trp.add_argument("--test", type=int, default=None, dest="test_rows")
    trp.add_argument("--out-dir", default="out/data")

    dat = sub.add_parser("data", help="Assess real triplified data, optionally against the ontology it should conform to")
    dat.add_argument("data", nargs="+", help="turtle file(s) and/or folder(s) of them")
    dat.add_argument("--ontology", default=None)
    _add_import_args(dat)
    dat.add_argument("--data-pattern", "--file-pattern", dest="data_pattern",
                      default=data_quality.DEFAULT_DATA_GLOBS,
                      help=f"comma-separated glob pattern(s) used to find data files when a `data` argument is a "
                      f"folder (default: {data_quality.DEFAULT_DATA_GLOBS}). Also accepted as --file-pattern, "
                      f"the older spelling.")
    dat.add_argument("--registry", default=str(config.DEFAULT_REGISTRY_PATH))
    dat.add_argument("--themes", default=None,
                       help="a JSON or CSV map of check id to a question in your own words, used to add a \"by question\" index to findings.txt -- see docs/REPORTS.md")
    dat.add_argument("--sparql", action="append", default=None, help=_SPARQL_HELP)
    dat.add_argument("--shapes", default=str(config.DEFAULT_SHAPES_DIR), help=_SHAPES_HELP)
    dat.add_argument("--sample", type=int, default=None, help="cap the reasoning pass to a CBD sample of this many named subjects")
    _add_engine_arg(dat)
    dat.add_argument("--out-dir", default="out/data-eval")
    _add_reports_arg(dat)
    _add_common_reasoning_args(dat)
    _add_own_namespace_arg(dat)
    _add_verbose_arg(dat)

    doc = sub.add_parser("docgen", help="Generate a human-readable reference documentation page for the ontology (classes, properties, diagrams)")
    doc.add_argument("--ontology", required=True)
    doc.add_argument("--instances", default=None, help="an instance-data file, to show per-class individual counts")
    doc.add_argument("--ref", action="append", default=[], help="an imported ontology, to resolve external-term definitions (repeatable)")
    doc.add_argument("--prefix", default=None, help="the ontology's own prefix, if it can't be auto-detected")
    doc.add_argument("--template", default=str(config.DEFAULT_DOCGEN_TEMPLATE))
    doc.add_argument("--no-class-diagrams", action="store_true",
                      help="skip per-class .dot/.svg/.png/.ttl diagram generation (on by default, local classes only)")
    doc.add_argument("--diagram-imports", action="store_true",
                      help="also generate diagrams for external/imported classes resolved via --ref (off by default)")
    doc.add_argument("--diagrams", choices=["mermaid", "graphviz"], default="mermaid",
                     help="how the overview diagrams are drawn: mermaid, in the reader's browser (the default), or graphviz, rendered to SVG now and laid out left to right so a large hierarchy stays legible (needs Graphviz's dot)")
    doc.add_argument("--out-dir", default="out/docgen")

    run = sub.add_parser("run", help="Run every applicable stage given the inputs provided, into one combined report")
    run.add_argument("--ontology", default=None)
    _add_import_args(run)
    run.add_argument("--docgen", action="store_true", help="also generate the ontology-documentation.html reference page (requires --ontology)")
    run.add_argument("--instances", default=None, help="docgen: an instance-data file, to show per-class individual counts")
    run.add_argument("--ref", action="append", default=[], help="docgen: an imported ontology, to resolve external-term definitions (repeatable)")
    run.add_argument("--doc-prefix", default=None, help="docgen: the ontology's own prefix, if it can't be auto-detected")
    run.add_argument("--doc-template", default=str(config.DEFAULT_DOCGEN_TEMPLATE), help="docgen: template path")
    run.add_argument("--no-class-diagrams", action="store_true",
                      help="docgen: skip per-class .dot/.svg/.png/.ttl diagram generation")
    run.add_argument("--diagram-imports", action="store_true",
                      help="docgen: also generate diagrams for external/imported classes resolved via --ref")
    run.add_argument("--doc-diagrams", choices=["mermaid", "graphviz"], default="mermaid",
                     help="docgen: how the overview diagrams are drawn (see docgen --diagrams)")
    run.add_argument("--queries", default=None)
    run.add_argument("--query-pattern", default=tarql_visualiser.DEFAULT_QUERY_GLOBS,
                      help=f"comma-separated glob pattern(s) used to find query files under --queries, if it's a "
                           f"folder (default: {tarql_visualiser.DEFAULT_QUERY_GLOBS})")
    run.add_argument("--csv-dir", default=None)
    run.add_argument("--data", nargs="*", default=None)
    run.add_argument("--data-pattern", default=data_quality.DEFAULT_DATA_GLOBS,
                      help=f"comma-separated glob pattern(s) used to find data files under --data, for any "
                           f"argument that's a folder (default: {data_quality.DEFAULT_DATA_GLOBS})")
    run.add_argument("--registry", default=str(config.DEFAULT_REGISTRY_PATH))
    run.add_argument("--themes", default=None,
                       help="a JSON or CSV map of check id to a question in your own words, used to add a \"by question\" index to findings.txt -- see docs/REPORTS.md")
    run.add_argument("--shapes", default=str(config.DEFAULT_SHAPES_DIR), help=_SHAPES_HELP)
    run.add_argument("--sparql", action="append", default=None, help=_SPARQL_HELP)
    run.add_argument("--oxi-gen-bin", default=None, help=_OXI_GEN_BIN_HELP)
    run.add_argument("--sample", type=int, default=None)
    _add_engine_arg(run)
    run.add_argument("--out-dir", default="out")
    _add_reports_arg(run)
    _add_profile_arg(run)
    _add_common_reasoning_args(run)
    _add_own_namespace_arg(run)
    _add_verbose_arg(run)

    vdiff = sub.add_parser("version-diff", help="Compare two versions of an ontology and suggest a semver-style bump")
    vdiff.add_argument("old", help="the earlier ontology version")
    vdiff.add_argument("new", help="the later ontology version")
    vdiff.add_argument("--import-dir", default=None, help="applies to both --old and --new; searched recursively (default: each file's own directory)")
    vdiff.add_argument("--exclude-imports", action="store_true", help="diff each file alone; owl:imports are neither fetched nor merged for either version")
    vdiff.add_argument("--allow-network", action="store_true")
    vdiff.add_argument("--out-dir", default="out/version-diff")
    vdiff.add_argument("--json", action="store_true", help="also write diff.json (always writes diff.txt)")
    vdiff.add_argument(
        "--fail-on", default="never", choices=["major", "minor", "patch", "never"],
        help="exit non-zero if the detected bump is at/above this level (default: never)",
    )
    _add_verbose_arg(vdiff)

    cons = sub.add_parser(
        "consistency",
        help="Check ontology-version and TARQL/oxi-gen-vs-ontology consistency together, with suggested repair "
             "diffs. Does NOT check a taxonomy layer -- a query hard-coding a nonexistent controlled-vocabulary "
             "reference reports clean here; see the separate 'pattern-consistency' subcommand for that boundary.",
    )
    cons.add_argument("--new", required=True, help="the ontology version to check against")
    cons.add_argument("--old", default=None, help="an earlier ontology version, to also run version-diff + rename detection")
    cons.add_argument("--queries", action="append", default=[], help="a TARQL/oxi-gen query file or folder (repeatable)")
    cons.add_argument("--ontology", action="append", default=[], dest="ontology_paths",
                       help="an additional ontology file to consider for TARQL alignment (repeatable; --new is "
                            "always included). --new's own owl:imports are already resolved automatically via "
                            "--import-dir/--allow-network below -- this flag is for extra files outside that "
                            "resolution, e.g. a vocabulary not reachable via owl:imports at all")
    cons.add_argument("--query-pattern", "--file-pattern", dest="query_pattern",
                      default=tarql_visualiser.DEFAULT_QUERY_GLOBS,
                      help=f"comma-separated glob pattern(s) used to find query files when --queries is a "
                      f"folder (default: {tarql_visualiser.DEFAULT_QUERY_GLOBS}). Also accepted as --file-pattern, "
                      f"the older spelling.")
    _add_import_args(cons)
    cons.add_argument("--out-dir", default="out/consistency")
    cons.add_argument("--apply-repairs", action="store_true",
                       help="write suggested repairs to their target files in place (default: write .patch files under --out-dir/repairs only)")
    cons.add_argument("--min-confidence", type=float, default=0.5,
                       help="only apply/write repairs at or above this confidence (default: 0.5)")
    # One spelling across every subcommand. `consistency` and
    # `consistency-remote` called this `--fail-on-misalignment` and
    # `pattern-consistency` called it `--fail-on-mismatch`, while every other
    # subcommand takes `--fail-on <severity>` -- three names for "make this
    # fail the build", which is the first flag anyone reaches for in CI.
    #
    # The old names are kept as aliases rather than renamed: a committed CI
    # config or a gate.yml using one must keep working. argparse stores both
    # spellings in the same `dest`, so the consuming code sees one flag.
    cons.add_argument("--fail-on-anything", "--fail-on-misalignment",
                       dest="fail_on_misalignment", action="store_true",
                       help="exit 1 if any TARQL/ontology misalignment is found (default: always exit 0, report-only)")
    _add_verbose_arg(cons)

    consr = sub.add_parser(
        "consistency-remote",
        help="Run the TARQL/ontology-vs-live-data three-way consistency check against a Fuseki (SPARQL 1.1 Protocol) dataset",
    )
    consr.add_argument("--query-endpoint", required=True, help="the dataset's SPARQL query service URL")
    consr.add_argument("--update-endpoint", default=None, help="the dataset's SPARQL update service URL (only needed to apply repairs remotely)")
    consr.add_argument("--auth-user", default=None)
    consr.add_argument("--auth-password", default=None)
    consr.add_argument("--manifest", required=True, help="a remote.manifest.GraphManifest JSON file binding named graphs to their role/tarql source/ontology graph")
    consr.add_argument("--sample-limit", type=int, default=None, help="cap how many triples are pulled per named graph (see remote.fuseki.load_named_graph)")
    consr.add_argument("--out-dir", default="out/consistency-remote")
    consr.add_argument("--fail-on-anything", "--fail-on-misalignment",
                        dest="fail_on_misalignment", action="store_true",
                        help="exit non-zero if any misalignment was found "
                             "(--fail-on-misalignment is the older spelling)")

    patc = sub.add_parser(
        "pattern-consistency",
        help="Check modelling-pattern consistency across an ontology, a taxonomy, a TARQL/oxi-gen "
             "transformation, and (optionally) real triplified output data",
    )
    patc.add_argument("--queries", action="append", required=True, help="a query file or folder of them (repeatable)")
    patc.add_argument("--ontology", action="append", required=True, dest="ontologies",
                       help="an ontology file (repeatable)")
    patc.add_argument("--taxonomy", action="append", required=True, dest="taxonomies",
                       help="a taxonomy file of controlled-vocabulary individuals (repeatable)")
    patc.add_argument("--output-data", action="append", default=None, dest="output_data",
                       help="real triplified output to also check (repeatable; omit to skip this layer)")
    patc.add_argument("--query-pattern", "--file-pattern", dest="query_pattern",
                       default=tarql_visualiser.DEFAULT_QUERY_GLOBS,
                       help=f"comma-separated glob pattern(s) used to find query files when --queries is a "
                       f"folder (default: {tarql_visualiser.DEFAULT_QUERY_GLOBS}). Also accepted as --file-pattern, "
                       f"the older spelling.")
    patc.add_argument("--ignore-prefix", action="append", default=[],
                       help="an additional prefix name to ignore in the ontology<->transformation prefix check "
                            "(repeatable)")
    patc.add_argument("--dot", default=None,
                       help="also write a Graphviz .dot file visualising the transform's CONSTRUCT-template "
                            "shape, coloured red/green/gray by gap/ok/unverified (see "
                            "docs/MODELLING_PATTERN_CONSISTENCY.md) -- render with e.g. "
                            "'dot -Tsvg file.dot -o file.svg'")
    patc.add_argument("--out-dir", default="out/pattern-consistency")
    patc.add_argument("--fail-on-anything", "--fail-on-mismatch",
                       dest="fail_on_mismatch", action="store_true",
                       help="exit 1 if any modelling-pattern inconsistency is found across ontology, taxonomy, "
                            "transformation, or output data (default: always exit 0, report-only)")
    _add_verbose_arg(patc)

    return p


def cmd_ontology(args) -> int:
    out_dir = Path(args.out_dir)
    warnings: List[str] = []
    sparql_dirs = _resolve_sparql_dirs(args.sparql, warnings)
    registry = Registry.load(args.registry)
    stage = pipeline.run_ontology_stage(
        args.ontology, out_dir,
        import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
        reasoner=args.reasoner, registry=registry, sparql_root=sparql_dirs, profiles=tuple(args.profile),
    )
    if args.verbose:
        print(pipeline.format_import_report(args.ontology, stage.artifacts["import_report"]))
    artifacts = [("ontology_evaluation.txt", out_dir / "ontology_evaluation.txt"),
                 ("ontology_evaluation.json", out_dir / "ontology_evaluation.json")]
    stage.warnings[:0] = warnings
    rows = _apply_severity_policy(stage.rows, args, registry, stage.warnings)
    _write_reports(rows, registry, out_dir, "Ontology Evaluation Report", artifacts,
                   sources=[args.ontology], themes_path=args.themes, reports=args.reports)
    counts = _print_summary(rows, out_dir, stage.warnings)
    return _exit_code(counts, args.fail_on)


def cmd_checks(args) -> int:
    out_dir = Path(args.out_dir)
    if not args.ontology and not args.data:
        print("error: 'checks' needs at least one of --ontology or --data", file=sys.stderr)
        return 2
    warnings: List[str] = []
    sparql_dirs = _resolve_sparql_dirs(args.sparql, warnings)
    shapes_dir = _resolve_shapes_dir(args.shapes, warnings)
    registry = Registry.load(args.registry)
    stage = pipeline.run_checks_stage(
        registry, out_dir, ontology_path=args.ontology, data_path=args.data,
        shapes_dir=shapes_dir, sparql_dir=sparql_dirs, inference=args.inference, engine=args.engine,
        import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
        verbose=args.verbose,
    )
    stage.warnings[:0] = warnings
    rows = _filter_own_namespace(stage.rows, args.own_namespace, stage.warnings)
    rows = _apply_severity_policy(rows, args, registry, stage.warnings)
    _write_reports(rows, registry, out_dir, "Registry Checks Report",
                   sources=[args.ontology, args.data], themes_path=args.themes, reports=args.reports)
    counts = _print_summary(rows, out_dir, stage.warnings)
    return _exit_code(counts, args.fail_on)


def cmd_sketch(args) -> int:
    out_dir = Path(args.out_dir)
    warnings: List[str] = []
    sparql_dirs = _resolve_sparql_dirs(args.sparql, warnings)
    registry = Registry.load(args.registry)
    stage = pipeline.run_sketch_stage(
        args.queries, out_dir, ontology_path=args.ontology, query_pattern=args.query_pattern,
        import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
        verbose=args.verbose, registry=registry, sparql_dir=sparql_dirs,
    )
    artifacts = [
        ("sketch.ttl", stage.artifacts["sketch_path"]),
        ("bind-review.txt", stage.artifacts["bind_report_path"]),
        ("bind-facts.ttl", stage.artifacts["bind_facts_path"]),
    ]
    stage.warnings[:0] = warnings
    rows = _apply_severity_policy(stage.rows, args, registry, stage.warnings)
    _write_reports(rows, registry, out_dir, "TARQL/oxi-gen Sketch Report", artifacts,
                   sources=[args.ontology], themes_path=args.themes, reports=args.reports)
    counts = _print_summary(rows, out_dir, stage.warnings)
    gm = stage.artifacts["graph_metrics"]
    print(f"Sketch used {len(stage.artifacts['used_queries'])} query file(s); "
          f"{gm['sizes']['triple_count']} triples, {gm['sizes']['entity_count']} entities.")
    return _exit_code(counts, args.fail_on)


def cmd_triplify(args) -> int:
    out_dir = Path(args.out_dir)
    stage = pipeline.run_triplify_stage(
        args.csv_dir, args.queries, out_dir, oxi_gen_bin=args.oxi_gen_bin,
        delimiter=args.delimiter, tab=args.tab, no_header_row=args.no_header_row,
        normalize=args.normalize, ntriples=args.ntriples, dedup=args.dedup, test_rows=args.test_rows,
    )
    for w in stage.warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    output_paths = stage.artifacts.get("output_paths", [])
    print(f"Triplified {len(output_paths)} file(s) into {out_dir.resolve()}")
    for p in output_paths:
        print(f"  - {p}")
    return 1 if not output_paths else 0


def cmd_data(args) -> int:
    out_dir = Path(args.out_dir)
    warnings: List[str] = []
    sparql_dirs = _resolve_sparql_dirs(args.sparql, warnings)
    shapes_dir = _resolve_shapes_dir(args.shapes, warnings)
    registry = Registry.load(args.registry)
    stage = pipeline.run_data_stage(
        args.data, out_dir, ontology_path=args.ontology, registry=registry,
        sparql_root=sparql_dirs, shapes_dir=shapes_dir, sample=args.sample, reasoner=args.reasoner,
        engine=args.engine, data_pattern=args.data_pattern,
        import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
        verbose=args.verbose,
    )
    stage.warnings[:0] = warnings
    rows = _filter_own_namespace(stage.rows, args.own_namespace, stage.warnings)
    rows = _apply_severity_policy(rows, args, registry, stage.warnings)
    _write_reports(rows, registry, out_dir, "Data Quality & Conformance Report",
                   sources=[args.ontology], themes_path=args.themes, reports=args.reports)
    counts = _print_summary(rows, out_dir, stage.warnings)
    if stage.artifacts.get("sample_note"):
        print(stage.artifacts["sample_note"])
    return _exit_code(counts, args.fail_on)


def cmd_docgen(args) -> int:
    out_dir = Path(args.out_dir)
    stage = pipeline.run_docgen_stage(
        args.ontology, out_dir,
        instances_path=args.instances, ref_paths=args.ref, prefix=args.prefix, template_path=args.template,
        class_diagrams=not args.no_class_diagrams, diagram_imports=args.diagram_imports,
        diagrams=args.diagrams,
    )
    for w in stage.warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    print(f"Reference documentation written to: {stage.artifacts['html_path']}")
    if stage.artifacts.get("class_diagrams"):
        print(f"{len(stage.artifacts['class_diagrams'])} class diagram(s) written to: {out_dir / 'class-diagrams'}")
    return 0


def _load_ontology_for_diff(path: str, args):
    if args.exclude_imports:
        graph, report = ontology_evaluation.load_without_imports(path)
    else:
        graph, report = ontology_evaluation.resolve_imports(
            path, args.import_dir, args.allow_network, ontology_evaluation.DEFAULT_IMPORT_GLOBS
        )
    if args.verbose:
        print(pipeline.format_import_report(path, report))
    return graph


def cmd_version_diff(args) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    old_graph = _load_ontology_for_diff(args.old, args)
    new_graph = _load_ontology_for_diff(args.new, args)
    diff, bump = version_diff.diff_ontologies(old_graph, new_graph)

    text = version_diff.format_report(diff, bump, args.old, args.new)
    (out_dir / "diff.txt").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nWritten to: {out_dir / 'diff.txt'}")

    if args.json:
        import json
        (out_dir / "diff.json").write_text(json.dumps(version_diff.to_json(diff, bump), indent=2), encoding="utf-8")
        print(f"Written to: {out_dir / 'diff.json'}")

    if args.fail_on == "never":
        return 0
    order = {"none": 0, "patch": 1, "minor": 2, "major": 3}
    threshold = {"patch": 1, "minor": 2, "major": 3}[args.fail_on]
    return 1 if order[bump.value] >= threshold else 0


def cmd_consistency(args) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    report = consistency_api.check_consistency(
        args.new,
        old_ontology=args.old,
        tarql_sources=args.queries,
        ontology_paths=[args.new] + args.ontology_paths,
        query_pattern=args.query_pattern,
        import_dir=args.import_dir,
        exclude_imports=args.exclude_imports,
        allow_network=args.allow_network,
        verbose=args.verbose,
    )

    text = consistency_api.format_consistency_report(report)
    (out_dir / "consistency.txt").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nWritten to: {out_dir / 'consistency.txt'}")

    eligible = [r for r in report.repairs if r.confidence >= args.min_confidence]
    if args.apply_repairs:
        applied = consistency_api.apply_repairs(eligible, min_confidence=args.min_confidence)
        print(f"\nApplied {len(applied)}/{len(report.repairs)} suggested repair(s) directly to their target files "
              f"(confidence >= {args.min_confidence:.0%}).")
    elif report.repairs:
        patch_paths = consistency_api.write_repair_patches(eligible, out_dir / "repairs")
        print(f"\nWrote {len(patch_paths)}/{len(report.repairs)} suggested repair(s) as .patch files under "
              f"{out_dir / 'repairs'} (confidence >= {args.min_confidence:.0%}). Re-run with --apply-repairs to apply them directly.")

    if args.fail_on_misalignment and not report.is_clean:
        return 1
    return 0


def cmd_consistency_remote(args) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    auth = (args.auth_user, args.auth_password) if args.auth_user else None
    dataset = fuseki.FusekiDataset(query_endpoint=args.query_endpoint, update_endpoint=args.update_endpoint, auth=auth)
    # A manifest that names an unknown graph role is refused rather than
    # compared (it would compare nothing and exit 0). Caught here so a typo in
    # a config file reads as a one-line error, not a Python traceback: §7.4 of
    # the manual rightly complained about that shape when `--inference owlrl`
    # had it, and this is the same thing -- a user's input, not a bug.
    try:
        manifest = graph_manifest.GraphManifest.load(args.manifest)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    reports = graph_manifest.check_manifest_consistency(dataset, manifest, sample_limit=args.sample_limit)

    all_clean = True
    for report in reports:
        all_clean = all_clean and report.is_clean
        lines = [f"=== {report.graph_uri} ===", f"  source_tarql: {report.source_tarql}", f"  ontology_graph_uri: {report.ontology_graph_uri}"]
        for w in report.warnings:
            lines.append(f"  WARNING: {w}")
        if report.template_vs_ontology is not None:
            lines.append(
                "  template vs ontology: "
                + ("clean" if not report.template_vs_ontology else f"{len(report.template_vs_ontology)} undeclared term(s)")
            )
        if report.live_data_vs_ontology is not None:
            u = report.live_data_vs_ontology
            lines.append(f"  live data vs ontology: {len(u['undeclared_classes_used'])} undeclared class(es), "
                         f"{len(u['undeclared_properties_used'])} undeclared propert(y/ies)")
        if report.template_vs_live_data is not None:
            t = report.template_vs_live_data
            lines.append(f"  template vs live data: {sum(len(v) for v in t.values())} discrepanc(y/ies) " + str(t))
        text = "\n".join(lines)
        print(text)
        safe_name = report.graph_uri.replace("://", "_").replace("/", "_")
        (out_dir / f"{safe_name}.txt").write_text(text, encoding="utf-8")

    print(f"\nReports written to: {out_dir.resolve()}")
    if args.fail_on_misalignment and not all_clean:
        return 1
    return 0


def cmd_pattern_consistency(args) -> int:
    """The taxonomy<->transformation boundary `consistency` doesn't check --
    see `pattern_consistency.py`'s module docstring for why a query
    referencing a nonexistent taxonomy value looks identical, from
    `consistency`'s own checks alone, to a legitimately unverifiable one."""
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.verbose:
        expanded = io_utils.expand_sources(args.queries, args.query_pattern)
        print(f"[verbose] {args.queries} (--query-pattern {args.query_pattern}): {len(expanded)} query file(s) matched:")
        for p in expanded:
            print(f"    {p}")
        print(f"[verbose] {len(args.ontologies)} ontology file(s): {args.ontologies}")
        print(f"[verbose] {len(args.taxonomies)} taxonomy file(s): {args.taxonomies}")
        if args.output_data:
            print(f"[verbose] {len(args.output_data)} output-data file(s): {args.output_data}")

    ignore_prefixes = pa.DEFAULT_IGNORED_PREFIXES | set(args.ignore_prefix)
    report = pattern_consistency.check_four_layer_consistency(
        args.queries, args.ontologies, args.taxonomies,
        output_data_paths=args.output_data,
        query_pattern=args.query_pattern,
        ignore_prefixes=ignore_prefixes,
    )
    text = pattern_consistency.format_four_layer_report(report)
    (out_dir / "pattern-consistency.txt").write_text(text, encoding="utf-8")
    print(text)
    print(f"\nWritten to: {out_dir / 'pattern-consistency.txt'}")

    if args.dot:
        dot_path = pattern_consistency.write_consistency_dot(
            args.queries, args.ontologies, args.taxonomies, args.dot,
            query_pattern=args.query_pattern, ignore_prefixes=ignore_prefixes,
        )
        print(f"Wrote {dot_path}")

    if args.fail_on_mismatch and not report.is_clean:
        return 1
    return 0


def cmd_run(args) -> int:
    out_dir = Path(args.out_dir)
    registry = Registry.load(args.registry)
    rows: List[ResultRow] = []
    warnings: List[str] = []
    artifacts: List[Tuple[str, Path]] = []
    sparql_dirs = _resolve_sparql_dirs(args.sparql, warnings)
    shapes_dir = _resolve_shapes_dir(args.shapes, warnings)

    if args.ontology:
        stage = pipeline.run_ontology_stage(
            args.ontology, out_dir / "ontology", reasoner=args.reasoner, registry=registry, sparql_root=sparql_dirs,
            import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
            profiles=tuple(args.profile),
        )
        rows += stage.rows
        warnings += stage.warnings
        artifacts += [("ontology_evaluation.txt", out_dir / "ontology" / "ontology_evaluation.txt")]
        if args.verbose:
            print(pipeline.format_import_report(args.ontology, stage.artifacts["import_report"]))

    if args.docgen:
        if not args.ontology:
            print("WARNING: --docgen requires --ontology; skipping.", file=sys.stderr)
        else:
            docgen_stage = pipeline.run_docgen_stage(
                args.ontology, out_dir / "docgen",
                instances_path=args.instances, ref_paths=args.ref, prefix=args.doc_prefix, template_path=args.doc_template,
                class_diagrams=not args.no_class_diagrams, diagram_imports=args.diagram_imports,
                diagrams=args.doc_diagrams,
            )
            artifacts += [("ontology-documentation.html", docgen_stage.artifacts["html_path"])]
            warnings += docgen_stage.warnings

    if args.ontology or args.data:
        stage = pipeline.run_checks_stage(
            registry, out_dir / "checks", ontology_path=args.ontology,
            data_path=(args.data[0] if args.data and len(args.data) == 1 else None),
            shapes_dir=shapes_dir, sparql_dir=sparql_dirs, engine=args.engine,
            import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
            verbose=args.verbose,
        )
        rows += stage.rows
        warnings += stage.warnings

    if args.queries:
        stage = pipeline.run_sketch_stage(
            args.queries, out_dir / "sketch", ontology_path=args.ontology, query_pattern=args.query_pattern,
            import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
            verbose=args.verbose, registry=registry, sparql_dir=sparql_dirs,
        )
        rows += stage.rows
        warnings += stage.warnings
        artifacts += [
            ("sketch.ttl", stage.artifacts["sketch_path"]),
            ("bind-review.txt", stage.artifacts["bind_report_path"]),
        ]

    triplified_paths: List[str] = []
    if args.csv_dir and args.queries:
        stage = pipeline.run_triplify_stage(args.csv_dir, args.queries, out_dir / "data", oxi_gen_bin=args.oxi_gen_bin)
        warnings += stage.warnings
        triplified_paths = [str(p) for p in stage.artifacts.get("output_paths", [])]
        for p in triplified_paths:
            artifacts.append((Path(p).name, Path(p)))

    data_paths = list(args.data or []) + triplified_paths
    if data_paths:
        stage = pipeline.run_data_stage(
            data_paths, out_dir / "data-eval", ontology_path=args.ontology, registry=registry,
            sparql_root=sparql_dirs, shapes_dir=shapes_dir, sample=args.sample, reasoner=args.reasoner,
            engine=args.engine,
            data_pattern=args.data_pattern,
            import_dir=args.import_dir, exclude_imports=args.exclude_imports, allow_network=args.allow_network,
            verbose=args.verbose,
        )
        rows += stage.rows
        warnings += stage.warnings

    # `run` concatenates several stages' rows and each deduplicated only its
    # own -- same contradiction, two LOG-001 rows. See merge_across_stages.
    rows = merge_across_stages(rows)
    rows = _filter_own_namespace(rows, args.own_namespace, warnings)
    rows = _apply_severity_policy(rows, args, registry, warnings)
    _write_reports(rows, registry, out_dir, "Consolidated Ontology Suite Report", artifacts,
                   sources=[args.ontology, *data_paths], themes_path=args.themes, reports=args.reports)
    counts = _print_summary(rows, out_dir, warnings)
    return _exit_code(counts, args.fail_on)


def main(argv=None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    handlers = {
        "ontology": cmd_ontology,
        "checks": cmd_checks,
        "sketch": cmd_sketch,
        "triplify": cmd_triplify,
        "data": cmd_data,
        "docgen": cmd_docgen,
        "run": cmd_run,
        "version-diff": cmd_version_diff,
        "consistency": cmd_consistency,
        "consistency-remote": cmd_consistency_remote,
        "pattern-consistency": cmd_pattern_consistency,
    }
    try:
        return handlers[args.command](args)
    except (severity_policy.PolicyError, ShapesRejected) as exc:
        # Both are usage errors, not crashes: the message already says which
        # file, which stage and which ids -- or, for the shapes, what the
        # engine objected to -- and a traceback on top of it only buries that.
        # Exit 2, as argparse does for a bad invocation, which also keeps it
        # distinguishable from 1 ("findings reached --fail-on") in a CI
        # script.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
