# Architecture

## What this suite is

Three sibling projects each solved one slice of "triplify CSV via
TARQL/oxi-gen-style SPARQL `CONSTRUCT` queries, against an OWL2 ontology,
then assess the result":

- **`oxi-gen`** (Rust) -- the triplifier the suite was built around. CSV +
  a SPARQL `CONSTRUCT` query (tarql-compatible syntax) -> Turtle/N-Triples.
  Since 0.29.0 the suite runs those same queries on **tarka** instead, which
  takes oxi-gen's dialect and options and ships in `semops-system`; see
  "Triplifying: from oxi-gen to tarka" below.
- **`ontology-quality-suite`** -- a registry-driven SHACL+SPARQL check
  suite (`registry.json`, `shapes/`, `sparql/<category>/*.rq`), ported here
  as `ontology_suite/checks/` and `ontology_suite/report/`.
- **`TarqlVisualisation`** -- five scripts ported here as
  `ontology_suite/sketch/` (`tarql_visualiser.py`, `graph_quality.py`,
  `ontology_quality.py`), `ontology_suite/dataquality/` (`data_quality.py`),
  and `ontology_suite/ontologyeval/` (`ontology_evaluation.py`).

None of the three did real logical/consistency reasoning or OWL2 profile
(EL/QL/RL) classification -- that gap is filled by `ontology_suite/reasoning/`,
genuinely new in this suite. `ontology_suite/versioning/` (semver-style
ontology version diffing) is also new, as is `ontology_suite/docgen/` --
ported from a fourth, separate project (`docgen3`): generates a
human-readable HTML reference documentation page for an ontology (class/
property tables, Mermaid class-hierarchy/object-property diagrams,
external-vocabulary cross-references), distinct in kind from everything
above -- it's reference documentation, not a quality assessment, and
produces no `ResultRow` findings at all, only an HTML artifact. See
"Reference documentation (`docgen`)" below.

## The unifying idea (inherited from ontology-quality-suite)

Every check -- whether SHACL, a portable SPARQL `CONSTRUCT`, or now a
Python-native computation (OWL2 profile membership, reasoner output,
ontology-conformance diffing, semver classification) -- ultimately becomes a
`ResultRow` (`ontology_suite/checks/merge.py`), the same shape pyshacl's own
`sh:ValidationResult` implies:

```
check_id, category, title, severity, focus_node, path, value, message, remediation, sources
```

The report layer (`ontology_suite/report/*.py`) only ever reads this shape.
It has no SHACL-only, SPARQL-only, *or* stage-only code path -- a finding
from the `ontology` pipeline stage, the `checks` stage, or the reasoning
layer renders in exactly the same tables/plots/HTML/Cucumber JSON. This is
why adding `reasoning`/`conformance` as brand-new registry categories
required zero changes to `report/tables.py`, `plots.py`, `cucumber.py`, or
`html_report.py` -- see `docs/EXTENDING.md`.

`registry.json` is still the single source of truth for every check's id,
category, severity, and remediation text, shared by:

1. **Standalone SPARQL `CONSTRUCT` tests** (`sparql/<category>/<id>.rq`) --
   bind `sh:sourceConstraintComponent` directly to `oq:<id>`. This is the
   portable path: it needs nothing but a SPARQL 1.1 engine.
2. **SHACL shapes** (`shapes/<category>.ttl`) -- named `oq:<id>` directly,
   or annotated `oq:checkId "<id>"` when a check needed several NodeShapes.
3. **Native Python findings** -- `reasoning/profile.py`,
   `reasoning/backends/*.py`, and `dataquality/data_quality.py`'s
   `conformance_to_rows` construct `ResultRow`s directly (no SHACL/SPARQL
   round-trip), tagged with the same registry ids. This is the one thing the
   original architecture doc didn't anticipate: not every useful check is a
   graph pattern over a single merged graph -- OWL2 profile membership is a
   syntactic classification, and a real DL reasoner's output isn't RDF at
   all until this suite shapes it into a `ResultRow`.
4. **A Python *supplement* to a portable check** --
   `checks/literal_typing.py` is the only one, and it exists because
   `DAT-001`'s question ("is this literal valid for its datatype?") is one
   SPARQL cannot ask: there is no such operator, so both portable
   formulations approximate it with a regex over the lexical form. Under
   rdflib that regex cannot see an invalid `xsd:boolean` at all -- rdflib
   rewrites `"yes"^^xsd:boolean` to `'false'` on parse, which the regex then
   accepts -- and it cannot express value-space impossibilities like
   `"2021-02-30"^^xsd:date`. The supplement emits ordinary
   `sh:ValidationResult` triples tagged `oq:DAT-001` and merges through the
   same dedup key as everything else, so a literal both it and the regex
   catch stays one row with `literal-typing` added to `sources`. It runs
   under every `--engine` value on purpose: the gap is in the check
   formulations, not in one engine, and `--engine` is not supposed to change
   which findings exist.

See `docs/EXTENDING.md` for exactly how to add a check of any of these three
kinds.

### Graph walks run on the heap, not the call stack

`ontology_suite/hierarchy.py` holds the shared `ancestors` / `depth` /
`descendants_inclusive` walks over a class hierarchy. They are iterative,
over an explicit stack, and that is deliberate.

Four modules -- `ontologyeval`, `sketch`, `dataquality`, and
`versioning/diff.py` -- each carried their own recursive copy, and all four
guarded *cycles* but not *descent*. Hierarchy depth follows the longest
`rdfs:subClassOf` chain in the input, one Python frame per link, against
CPython's default 1000-frame limit. Measured end to end:
`ontologyeval.compute_metrics` raised `RecursionError` at a chain depth of
900, `sketch.ontology_quality.compute_metrics` at 5,000 -- from what is only
a metrics report. Called directly, `dataquality._ancestors` and
`versioning.diff._descendants_inclusive` both went at 1,000.

Those thresholds differ even between modules running structurally identical
code, and that is the tell: memoisation hides the descent whenever classes
happen to be visited shallowest-first, so how deep a document can go before
it throws depends on the order its classes were declared in. Declaring the
same chain the other way round -- just as valid a document -- was enough to
trigger it.

The blank-node walks in `reasoning/sampling.py` (Concise Bounded
Description) and `reasoning/profile.py` had the same shape for a different
reason: an RDF collection is a *chain* of blank nodes, one `rdf:rest` cell
per member, so depth there is set by the longest list in the input, not by
nesting. A 5,000-item `owl:oneOf` was enough. Both are now iterative;
`docgen/class_diagrams.py`'s own CBD already was.

Two fixes were considered and rejected, and the reasoning is worth keeping
because it generalises:

- **`sys.setrecursionlimit(N)`** does not grow the actual C stack, so a
  limit high enough to cover a deep chain trades a catchable
  `RecursionError` for an uncatchable interpreter crash. Strictly worse:
  the failure stops being a traceback that names the input.
  `tests/test_hierarchy.py` fails if any module reaches for it.
- **A depth cap.** Any limit low enough to be safe under a 1000-frame
  ceiling is also low enough to silently truncate a real answer.

Walking on the heap removes the ceiling instead of choosing one: `depth`
now reports 100,000 for a 100,000-link chain. `ancestors` and
`descendants_inclusive` return a set per node, so their cost is quadratic
in depth -- inherent to what they return, not to the walk, and the
recursive form simply crashed before anyone could notice. Cycle handling,
memo contents and return values are unchanged, verified against the
recursive originals over random cyclic and acyclic graphs in every visit
order.

**What is deliberately still recursive.** Eight self-recursive functions
remain, and the distinction that matters is *length* versus *nesting*.
Length is set by the data and had to go: a 5,000-item list, a 100,000-link
subclass chain. Nesting is set by how an expression is written, and stays
shallow in any document a person or a generator actually produces. So
`docgen/turtle_parser.py`, `docgen/extract_ontology_data.py` and
`sketch/dot_export.py` all walk list *cells* iteratively -- verified against
a 5,000-member `owl:unionOf` -- and recurse only per level of
expression nesting, where they overflow somewhere past 400. Nobody writes
400 nested `owl:complementOf`. `checks/registry.py`'s shape walk and
`checks/merge.py`'s path-expression renderer are bounded by this repo's own
shapes (one level of `sh:property`) and by an explicit depth guard
respectively.

The same argument, in the same week, produced `shacl` 0.1.10 upstream --
see the `--engine` section below for why that one does not change anything
here.

### Choosing which engine actually runs (`--engine`)

Running both the SHACL and SPARQL formulation of every check is valuable
for catching drift between them, but it isn't free: measured against a
real ~3,300-triple ontology (the `examples/vehicle/` + gist fixture),
pyshacl takes **~193s** where the portable SPARQL layer alone takes **~27s**
for the same ~61-check pass -- pyshacl re-derives, via its own Python-level
shape traversal and constraint dispatch, findings the SPARQL layer already
produces directly by running the identical query.

At the time of writing, every check implemented in SHACL also has a
portable SPARQL twin -- there is no check unique to SHACL
(`tests/test_check_coverage.py` asserts this stays true). That means
`--engine sparql` (on `checks`, `data`, and `run`; see
`ontology_suite/pipeline.py::run_registry_suite_on_graph`) finds the exact
same real findings as pyshacl-backed `--engine both`, just without the
drift-detection signal, in roughly a seventh of the time. Reach for
`--engine sparql` when iterating quickly and the drift signal doesn't
matter (a suite-maintenance concern, not something that affects a user's
own ontology).

There's a third option that gets both the speed *and* the drift-detection
signal: `--engine native`/`--engine native+sparql`, which run the optional
native (Rust) SHACL engine (`checks/shacl_native_runner.py`,
https://github.com/pwin/SHACL_Engine) instead of pyshacl. Measured on the
exact same ~3,300-triple fixture used above, against `shacl` v0.1.3:
**0.29s**, vs. pyshacl's ~193s -- a ~665x speedup, with identical findings
*by identity* -- same 38 `(check_id, focus_node, value)` triples, same check
ids, zero discrepancies either direction; see `tests/test_shacl_native_runner.py`.
A larger, denser stress fixture (`examples/checks_stress_test/`,
`tests/test_engine_parity_stress.py`) confirms the same full parity at
scale for 18 of the 21 checks that have both a SHACL and SPARQL formulation
(the three it does not seed are named in that module, and the set is pinned
by a test so the number cannot drift again unremarked),
including two cases (`STY-003`, many blank-node focus nodes at once;
`STY-001`/`STY-002`, blank-node-typed anonymous class/property
expressions) that each found a real native-engine bug, since fixed in
`shacl` 0.1.4 and 0.1.5 respectively -- see that test module's docstring
for the history. Re-verified at `shacl` 0.1.10: 0.1.6-0.1.10 added SHACL-AF
`sh:rule` support and a recursion-guard performance fix, neither of which
touches the `sh:sparql`/SELECT constraint path this suite's own checks
use -- full parity holds.

**Severity is part of parity too, since the shapes stopped declaring it in
the wrong place.** SHACL defines `sh:severity` as a property of a *shape*.
Every shape here used to declare it one level down, on the
`sh:SPARQLConstraint` blank node inside its `sh:sparql [ ... ]` block --
legal Turtle that no processor is obliged to read, and pyshacl does not: it
fell back to the spec default and reported *every* SHACL-sourced finding as
`Violation`. The native engine did read the nested form, so the two engines
returned different severities for identical findings:
`examples/ontology/domain.ttl`'s 18 findings came back as 17 Violation/1
Warning/0 Info under `--engine shacl` and 1 Violation/15 Warning/2 Info
under `--engine native`.

That mattered because every subcommand defaults to `--fail-on Violation`:
the same ontology passed or failed a CI gate purely on which `--engine` was
passed, and a class named `person_record` (`STY-001`, registry default
`Warning`) failed exactly as hard as a logical contradiction. Moving each
declaration onto its enclosing shape fixed both engines at once -- both now
report 1 Violation/15 Warning/2 Info, matching `registry.json` exactly.
(`sh:severity` on a SHACL-core property shape -- e.g. `LOG-001`'s
`sh:property [...]` -- was always fine; a property shape *is* a shape.)

Guarded by `tests/test_shape_severity.py` (the placement itself, and each
shape against its registry `default_severity`) and
`tests/test_shacl_native_runner.py::test_every_severity_matches_the_registry_under_both_engines`
(the observable behavior, under both engines). `_row_key` in that module
now includes severity in the identity comparison, where it used to exclude
it precisely because of this divergence.

**Fixed history: blank-node focus nodes used to cross-join under the
native engine.** Before `shacl` 0.1.4, a `sh:sparql`-formulated check
whose target could include blank-node focus nodes (in this suite's own
shapes, only `STY-003`'s `sh:targetSubjectsOf rdfs:label`) didn't scope
`$this` per focus node correctly: N blank-node focus nodes sharing the
shape produced N² findings instead of N. Reported upstream and fixed in
`shacl` 0.1.4 (https://github.com/pwin/SHACL_Engine); confirmed fixed here
at N=2/3/4/60 -- `tests/test_engine_parity_stress.py` still carries a
regression test for it, so a pre-0.1.4 wheel ever getting reinstalled
(see the `uv sync` note below) is caught rather than silently corrupting
results.

**Fixed history: blank-node focus nodes used to leak past `isIRI($this)`.**
Found immediately after installing `shacl` 0.1.4 to verify the N²
cross-product fix above -- turned out to be a regression from (or a
boundary case left uncovered by) that same fix, since both involve the
same per-focus-node `$this`-scoping machinery. `FILTER(isIRI($this))`
inside a `sh:sparql` constraint stopped excluding blank-node focus nodes
in `shacl` 0.1.4: `STY-001` (`sh:targetClass owl:Class`) and `STY-002`
(`sh:targetClass owl:ObjectProperty`/`owl:DatatypeProperty`) both rely on
exactly this filter to exclude blank-node-typed anonymous class/property
expressions (`owl:unionOf`/`owl:intersectionOf` members, `owl:inverseOf`'s
anonymous object, etc. -- extremely common in real ontologies) from a
check that's only meaningful for a real, named local name. Confirmed
against real data: gist 14.1.0 alone has ~97 such blank nodes, and
`STY-001` reported every one of them as a false positive under `--engine
native`/`native+sparql` under 0.1.4, where pyshacl correctly found none.
Reported upstream and fixed in `shacl` 0.1.5 -- confirmed fixed here at
the same scale (real gist data, 56/56 full parity) -- see
`tests/test_engine_parity_stress.py::test_native_isiri_this_blank_node_regression`
and `tests/test_vehicle_gist_checks.py::test_native_engine_matches_pyshacl_on_the_real_vehicle_gist_fixture`,
which still carry regression tests for this.

`--engine native+sparql` and `--engine both` now name the same two engines,
so this comparison is history: it described the period when `both` meant
pyshacl and the choice was real. pyshacl is no longer a runtime dependency,
`shacl` is (no longer an opt-in extra), and `pipeline.default_engine()`
returns `"native+sparql"` unconditionally with no fallback. The
`native-shacl` extra is kept as an empty one so existing
`uv sync --extra native-shacl` invocations and requirements files stay valid
-- and the trap it used to carry is gone with it: plain `uv sync` used to
*uninstall* `shacl` and silently move the default engine back to pyshacl.

See `shacl_native_runner.py`'s module docstring for why its SHACL-core
(non-SPARQL) findings need a `sh:message`-text fallback to resolve a check id
(blank node identifiers don't survive the Rust/Python boundary the way
pyshacl's own in-process ones do).

`--inference rdfs` is supported (materialised into the data graph before
validation, the same semantics pyshacl's own RDFS option had).
`--inference owlrl`/`both` raise. The engine has had OWL2-RL since
semops-system 0.34.0, but most checks flood over an OWL2-RL closure (measured
below, under "OWL 2 RL is HOLOS's"), so the closure stays its own stage. `reasoning/backends/owlrl_backend.py`'s
OWL2-RL closure, computed by HOLOS since 0.32.0, remains the way to get one,
as its own stage.

## Which engine does the work

Two engines evaluate, and both are ours. Both come from one wheel,
[`semops-system`](https://github.com/pwin/SemopsSystem), built from one
commit of the SemOps System workspace at one version:

| Job | Engine | Where |
|---|---|---|
| The registry's checks: the portable `.rq` checks, the SHACL shapes and the literal-typing check, run and merged | **SemOps System's checks** (`semops_system.check_text`, HOLOS and the SHACL engine), since suite 0.34.0 | `pipeline.run_registry_suite_on_graph` |
| What rdflib rewrote as it parsed (`"yes"^^xsd:boolean`), which the N-Triples SemOps reads no longer carry | the suite's own literal-typing pass | `checks/literal_typing.py` |
| "Which check ids does this shapes directory declare?" | **HOLOS** | `checks/shapes.py` |
| "Which file declares each check's shape?" | **HOLOS** | `checks/shapes.py` |
| "Will the engine compile this shapes directory?" | **SHACL engine** | `checks/shapes.py` |
| The OWL 2 RL closure the reasoning checks rerun over | **HOLOS** (`Store.entail(profile="owl-rl")`, since 0.32.0) | `reasoning/backends/owlrl_backend.py` |

Up to suite 0.33 the suite ran the two arms itself, HOLOS over the portable
queries (`checks/holos_sparql.py`) and the SHACL engine over the shapes
(`checks/shacl_native_runner.py`), and merged their results
(`checks/merge.build_unified_results`). From 0.34.0 one `so.check_text` call
does all three, choosing the registry's checks this stage owns (the reasoning
and profile checks stay in the ontology stage; pwin/SemopsSystem#177) and
taking a project's own `--registry`, `--shapes` and `--sparql-dir`. On every
fixture in `examples/` and under every `--engine` it gives the rows the suite's
own runner gave, field for field. Those modules remain for the stages that
still use them and for the parity tests.

They used to arrive as two wheels, `holosdb` and `shacl`, each from its own
repository and release train. Those wheels still exist and carry the same
modules -- SemOps System publishes them from the same commit -- but taking
both engines from one package means one version to pin, and it is the
version SemOps System's `versions.toml` names for every consumer: the
browser editor, the VS Code extension and this suite. That is the point of
it: a graph should not pass in the editor and fail in CI because the two ran
different engine releases. The text below still says holosdb and `shacl`
where it describes history measured under those names.

rdflib is still a runtime dependency, and still does three things: it parses
input, it holds graphs, and it holds results. It no longer *evaluates*
anything. **The direction of travel is for holosdb and the `shacl` engine to
take the remaining jobs too**, and rdflib to become a parsing and term-model
facade that can eventually be dropped. Nothing new should route evaluation
through rdflib.

The last two rows are the most recent step on that road, and the smaller one
is the more instructive. `declared_check_ids` is a *query* -- it is the number
the `--shapes` warning quotes and the number
`examples/riverside_library/merge_shapes.py` prints -- and it was answered
with rdflib's graph API, so it was an answer about rdflib. It now runs as a
CONSTRUCT on holosdb and returns the same 21 for the suite's own shapes, which
is the result worth having: the move was made because the engine should be the
same one the checks use, not because the old answer was wrong.

The other row is a question neither of the first two can answer. A shapes
directory rdflib parses is not necessarily one the engine compiles: a
`sh:sparql` body is a string literal to a Turtle parser and a query to the
engine. So `engine_rejection` asks the engine, through the same
`compile_shapes` call a run makes -- not a lookalike, because a lookalike
answers a slightly different question. `--shapes` at a directory the engine
refuses is now a one-line refusal naming the flag and exit 2, where it used to
be a `ValueError` several frames inside `compile_shapes` that named neither.

### Why, concretely

Because leniency in a dependency became a defect in the field. rdflib does not
raise where the specification says a type error occurs, and `STY-003` built its
message with `STR(?focusNode)` -- which SPARQL 1.1 17.4.2.5 defines for
literals and IRIs only. Under rdflib the message was present and named the
internal blank node identifier; under any conformant engine the `CONCAT`
errored, `BIND` left the variable unbound, and the CONSTRUCT template dropped
the message entirely. 60 of 65 findings on `examples/checks_stress_test`, and
it shipped that way in the VS Code extension, which runs the same query files
through oxigraph and has no SHACL formulation to fall back on. Every test here
passed throughout: the check fired at the right count, the right severity and
the right focus node.

A second case, in the other direction. rdflib's `NORMALIZE_LITERALS` rewrites
an invalid `xsd:boolean` to `"false"` while parsing, so the authored lexical
form is gone before any SPARQL expression can see it and `DAT-001` cannot
report it. holosdb keeps it: 3 bad literals on the stress fixture where rdflib
finds 2. `checks/literal_typing.py` exists to cover that natively, and is what
makes the suite's answer complete either way.

### What is checked against what

Third-party engines are *development* dependencies now, and their job is to
disagree with ours when ours are wrong:

| Cross-check | Against | Test |
|---|---|---|
| HOLOS | rdflib, pyoxigraph | `tests/test_sparql_engine_parity.py` |
| SHACL engine | pyshacl | `tests/test_engine_parity_stress.py`, `tests/test_shacl_native_runner.py` |
| HOLOS's OWL 2 RL closure | owlrl | `tests/test_owl_rl_parity.py` |

Both are kept deliberately, and the reason is not symmetry. pyshacl has caught
real engine bugs, including the `isIRI($this)` blank-node regression fixed in
`shacl` 0.1.5; removing it would remove the evidence that the engine doing the
work is right. pyoxigraph plays the same part for SPARQL. Neither is a runtime
dependency, neither is in the wheel, and no `--engine` value selects either:
`shacl_runner.run_shacl` exists for the parity tests and nothing else, which is
why a released install never imports pyshacl at all.

pyoxigraph used to earn its place twice over, as the engine the VS Code
extension shipped for JavaScript. It no longer does: since the extension's
0.13.11 it runs HOLOS too, as `holos-wasm-node`. So pyoxigraph now speaks only
as an independent implementation, which is still the reason to keep it.

### What rdflib still does, and what the engines can now take over

The paragraph above says the direction of travel is for rdflib to become a
parsing and term-model facade. This is where that stands, measured against
`semops-system` 0.34.0 rather than estimated. rdflib is imported by 35 files
in the package and 45 in the tests.

Up to 0.31.1, `holos.Store` was a store, not a graph library: `add`, `load`,
`dump`, `query`, `update`, `validate` and housekeeping. 0.32.0 gave it most of
a graph library. It now has terms as objects that keep their kind (`IRI`,
`BlankNode`, `Literal` with `datatype`, `language`, `direction` and
`to_python()`, `TripleTerm`), and pattern reads over every graph or one:
`triples()`, `subjects()`, `predicates()`, `objects()`, `value()`, `items()`.
It also gained `load_text()` for a `str` or `bytes`, `serialize()`,
`prefixes()`/`prefixes_text()`, and `entail(profile="rdfs" | "owl-rl")`.
0.33.0 added `holosdb.parse_results()`, which reads another engine's SPARQL
results, and 0.34.0 gave each `entail` inconsistency the terms its rule
matched and gave the SHACL engine `inference="owl-rl"`.

**What the engines take, and have:** evaluation (SPARQL is HOLOS's and SHACL
is the SHACL engine's), the OWL 2 RL closure (HOLOS, since 0.32.0 -- see
below), and getting the graph under test into HOLOS (`load_text`, since
0.32.0, so no temporary file). `Store.load` also decompresses `.gz` by
extension, which is one of the reasons `io_utils.py` exists at all -- see its
docstring, point 2.

**What stays on rdflib, and why.** Each of these was checked against the
installed 0.34.0, not assumed:

| Job | Where it stands |
|---|---|
| The term model | Still rdflib's here. `URIRef`, `BNode`, `Literal` and `Identifier` are this suite's internal vocabulary -- `ResultRow`, `merge.py`, every check. HOLOS has term objects of its own since 0.32.0, and an `IRI` compares and hashes equal to its plain string, which eases a move. But the move is a new type threaded through everything that reports a finding. Nothing is missing upstream any more. |
| Graph traversal | 118 call sites across the package: `.subjects()` 40, `.subject_objects()` 31, `.objects()` 24, `.value()` 20, `.triples()` 3. Up to 0.31.1 `Store` had no accessor API, so each would have become a SPARQL query, the wrong shape inside per-shape and per-result loops (`registry.resolve_check_id`, `merge._path_expression`). 0.32.0 has the accessors. Moving them waits on the term model, since those call sites hold rdflib graphs. |
| Parsing from text | **Closed upstream in 0.32.0** by `Store.load_text`, and `checks/holos_sparql.py` uses it. The test fixtures and `docgen/turtle_parser.py` still parse with rdflib, because what they build is an rdflib graph. |
| Parsing over HTTP | `ontologyeval/ontology_evaluation.py` resolves a vocabulary by IRI. Fetching stays the caller's job (see below). `load_text` is what lets it hand the fetched bytes to HOLOS, which is not done yet. |
| Reading another engine's results | **Closed upstream in 0.33.0** by `holosdb.parse_results`, which reads JSON, XML or TSV results into the rows `Store.query()` returns. Not moved yet: `remote/fuseki.py`'s `run_query` is documented to return an rdflib `Result` (`.graph`, `.vars`, `.askAnswer`), and its CONSTRUCT path hands callers an rdflib graph. Moving means a typed return for SELECT and ASK, which is an API change, best made with a release note. |
| Holding results | Both engines hand back Turtle or N-Triples, which the suite parses into an rdflib results graph for `merge.py` to read. |

So the facade is thinner than it was. What stands in the way now is this
suite's own use of rdflib's term model, not anything missing from SemOps.
Nothing new should route *evaluation* through rdflib; that rule has not
changed and is not what the list above is about.

#### Reading RDF from memory: done in 0.32.0

Up to 0.31.1 this was a binding gap, not an engine one.
`holos_engine::Engine::bulk_load` takes `reader: impl Read + Send` and will
load from anything readable, but the Python binding narrowed it to a file.
0.32.0 added `Store.load_text` beside `load`. What that has changed here, and
what it has not yet:

- `checks/holos_sparql.py` no longer writes the graph as N-Triples to a
  temporary directory on every run. It hands the text straight to the store.
- The `DAT-001` gap that module's docstring records is still open. A literal
  rdflib normalised at parse time cannot be recovered by re-serialising, so
  the suite finds 2 bad literals on the stress fixture where HOLOS reading
  the source itself finds 3. Seeing the third in a run means loading the
  authored bytes into HOLOS instead of rdflib's graph. That changes what every
  other stage sees, so it is a decision of its own.
- HTTP can use it. Fetching is a caller's job -- redirects, content
  negotiation, timeouts, and whether a store should open arbitrary URLs at
  all, which is a security question an embedded engine should not answer by
  itself. `ontology_evaluation.py` already has that policy, in
  `allow_network`, and can now hand the bytes it fetched to HOLOS without a
  file. That move is not made yet.

A URL loader inside the engine is the larger and more opinionated change, and
is not needed for the suite to read RDF over HTTP on SemOps.

### OWL 2 RL is HOLOS's since 0.32.0

`reasoning/backends/owlrl_backend.py` used the `owlrl` package until
`semops-system` 0.32.0, because SemOps exposed no OWL 2 RL from Python.
0.32.0 added `Store.entail(profile="owl-rl")`: the OWL 2 RL/RDF rules of the
OWL 2 Profiles recommendation on top of RDFS, written into a graph of their
own, with the rules that conclude `false` reported as inconsistencies. The
backend now computes its closure there.

Measured before the switch, running the backend's checks over each closure:
identical findings on the six example ontologies, and on 31 contradictions
written so that each needs at least one entailment step. On the vehicle
ontology with gist 14.1.0 imported, HOLOS took 0.6 s where owlrl took 6.2 s.
The closures differ by design. HOLOS writes no reflexive `owl:sameAs` and no
literal subjects. owlrl wrote 1,773 of those into the vehicle closure's 10,176
triples, and the suite dropped them on the way into HOLOS anyway
(`HolosSession.skipped`). `tests/test_owl_rl_parity.py` keeps the comparison
running, with owlrl as a development dependency whose job is now to disagree
with HOLOS.

Two things followed the switch:

- **The inconsistency report is findings.** Two of the 31 contradictions
  are ones no query here catches under either engine: an individual in a
  class and its `owl:complementOf` (rule `cls-com`), and a functional property
  forcing `owl:sameAs` onto two `owl:differentFrom` individuals (`eq-diff1`).
  HOLOS's report names both, and the backend now reports them under the two
  registry checks written for this, which until then only the VS Code
  extension produced. REA-005 covers `eq-diff1`/`eq-diff2`, with the other
  individual as the value. REA-006 covers every other rule that concludes
  `false`. The clashes REA-001 to REA-004 already find by query (`cax-dw`,
  `cls-nothing2`, `prp-asyp`, `prp-irp`) are left to them. This is the split
  SemOps System's `semops check` makes (0.34.0) and the extension follows,
  messages word for word. See `contradiction_results` in the backend.
- **The wording.** The registry's REA-001/004/012/020/022 text no longer
  names the owlrl package. It changed in all three copies: here (#9), SemOps
  System (#71, in 0.33.0) and the extension (0.19.0).

The checks path keeps refusing `--inference owlrl`, though 0.34.0 gave the
SHACL engine `inference="owl-rl"` and the original reason -- no engine -- is
gone. The reason now is measured. Running the whole registry over HOLOS's
OWL 2 RL closure:

| Graph | asserted | RDFS closure | OWL 2 RL closure |
|---|---|---|---|
| `examples/acme_robotics/*.ttl` | 37 findings | 44 | 66 |
| `examples/vehicle` + gist 14.1.0 | 60 findings | 60 | 27,978 |

EFF-001 accounts for 27,423 of the vehicle findings and LOG-003 for 489:
checks written for the asserted graph read every entailed edge as a fault.
The checks that mean something over a closure are the closure-safe ones, and
the reasoning stage already reruns exactly those over this closure. So the
refusal stays, with that reason in its message (`pipeline._inference_refusal`).

`owlready2` and HermiT stay for a firmer reason:
SemOps has no OWL 2 DL reasoner at all, and OWL-RL is deliberately a tractable
fragment -- a class can be unsatisfiable in full DL without any RL rule firing.
That backend stays an optional extra, because it needs a Java runtime.

### The check registry has three copies and they agree

`resources/registry.json` here, `resources/checks-registry/registry.json` in
the VS Code extension, and a copy embedded in SemOps System's `semops-checks`
crate, reachable from Python as `semops_system.list_checks()`.

Measured on 0.31.1: all three hold the same 61 checks with the same ids, and
comparing `category`, `metric`, `default_severity`, `title`, `description` and
`remediation` across this repo's copy and the embedded one gives **zero**
differences.

The suite's copy and the extension's are held character-for-character
identical by `tests/test_shared_registry_parity.py`, which is a test in this
repo. Nothing yet compares either against the embedded copy, so that third
copy can drift without any test noticing -- the same gap `registry.json` had
between this repo and the extension before that parity test existed, which was
found by diffing rather than by failing. SemOps System is the natural source
of truth now that it publishes the engines, but it is not the source of truth
until something checks it.

### Consequences worth knowing

- **Blank node labels are not stable across engines.** A parsed document's
  labels are document-scoped and an engine may rename them; holosdb and
  oxigraph both do. So `merge.build_unified_results` cannot key its dedup on a
  blank node's label, and matches anonymous findings positionally within
  `(check, path, value)` instead -- see `merge._anonymous_key`.
- **A message must never be built out of a label.** Guarded in the queries with
  `IF(isBlank(?x), "[a blank node]", STR(?x))` and centrally for every shape in
  `merge.substitute_message_placeholders`.
- **Generalised RDF does not cross the boundary.** `owlrl`'s closure derived
  `owl:sameAs` and `rdf:type` over *literals* -- 1,773 of the vehicle fixture
  closure's 10,176 triples had a literal subject. rdflib stores them; no
  conformant engine can. They are dropped on transfer and counted
  (`HolosSession.skipped`). Since the closure moved to HOLOS (0.32.0) it
  produces none, so the count is zero on every path the suite itself takes.
  The guard stays for a graph from anywhere else.
- **`--inference owlrl`/`both` are gone** from the checks path. pyshacl served
  them. The `shacl` engine has had OWL2-RL since 0.34.0, but the registry's
  checks flood over that closure (60 findings to 27,978 on vehicle; see "OWL
  2 RL is HOLOS's"), and downgrading to RDFS would drop findings that depend
  on OWL2-RL rules.
  OWL2-RL closure remains available as its own stage
  (`reasoning/backends/owlrl_backend.py`), computed by HOLOS.
- **`--engine shacl` and `native` are the same thing now**, as are `both` and
  `native+sparql`. The pairs existed only while pyshacl and the `shacl` engine
  were two choices. Both spellings are kept because scripts pass them, and
  `pipeline.SHACL_ENGINES`/`SPARQL_ENGINES` are where that is decided.

## Pipeline stages (`ontology_suite/pipeline.py`, driven by `cli.py`)

1. **`ontology`** -- the ontology as authored: `ontology_evaluation.py`'s
   OntoQA/OQuaRE metrics, OWL2 expressivity counts, documentation coverage,
   and lint flags (unchanged from TarqlVisualisation), plus two new things:
   `reasoning/profile.py` (OWL2 EL/QL/RL) and
   `reasoning/consistency.py` (an OWL 2 RL closure on HOLOS, optionally a
   real DL reasoner).
   Optionally also generates the `docgen` reference documentation page (see
   below) when `--docgen` is passed to `run`, or always when invoked
   directly as `ontology-quality-suite docgen`.
2. **`checks`** -- the registry-driven SHACL+SPARQL suite
   (`checks/runner.py`), against the ontology and/or a data graph.
3. **`sketch`** -- `tarql_visualiser.py` builds a Turtle "sketch" of the
   graph shape a folder of oxi-gen/tarql `CONSTRUCT` queries would build (no
   CSV needed); `graph_quality.py`/`ontology_quality.py` analyse it as
   before. If an ontology is given, the sketch is run back through
   `data_quality.py`'s own `ontology_declarations` + `check_conformance` --
   the exact same conformance logic the `data` stage uses against real
   triplified output -- to diff the query shape against what the ontology
   actually declares (`CNF-00x` findings, category `conformance`).

   The stage also runs `sketch/bind_analysis.py` over the query *source*,
   with or without an ontology, writing `bind-review.txt` beside
   `sketch.ttl` (`TQL-00x` findings, category `tarql`). That half reads
   text rather than the sketch graph, and has to: `tarql_visualiser`
   keeps only each query's prefixes and its `CONSTRUCT` template, so the
   `WHERE` clause and every `BIND` expression in it are gone before the
   sketch graph exists.

   What it parses is then published as `bind-facts.ttl` -- a node per
   `BIND` carrying target, expression, skeleton, file and line, and one per
   `CONSTRUCT` variable -- and the `.rq` files under `sparql/tarql/` are run
   against *that* graph. So a query-source check is a query file and a
   registry entry like any other, including one a project keeps outside this
   package (`sketch --sparql`). Those queries are held back from the ontology
   and data sweeps (`sparql_runner.SUBJECT_SPECIFIC_DIRS`): a check that runs
   against every graph and matches almost everywhere is indistinguishable
   from one that has quietly stopped working. `TQL-001`..`TQL-003` predate
   the facts graph and remain native, because skeletonisation is a parse and
   SPARQL cannot do it. See `docs/TESTING_TARQL.md`.
4. **`triplify`** -- `triplify/tarka.py` runs tarka (`semops map run`,
   from `semops-system`) per CSV/query pair (paired by
   `triplify/discovery.py`'s naming convention) to produce real Turtle data.
5. **`data`** -- `data_quality.py`'s real-data-vs-ontology conformance
   report (same `check_conformance` as above, tagged `"data"` instead of
   `"sketch"`), the registry suite, and the reasoning layer -- optionally
   over a `reasoning/sampling.py` Concise-Bounded-Description sample of the
   data graph's named subjects, so the expensive reasoning pass stays
   tractable on large exports while the cheap SPARQL/SHACL checks still run
   over the whole thing.
6. **`run`** -- runs whichever stages apply given the inputs, into one
   `--out-dir`, then merges every stage's `ResultRow`s into one
   `report.html`/`full_results.csv`/`cucumber.json`.

`version-diff` is a separate, standalone subcommand (`ontology_suite/versioning/`)
-- it compares two ontology *files*, not a data pipeline stage, so it isn't
part of `run`. See `docs/VERSIONING.md`.

Every stage that takes `--ontology` (`ontology`, `checks`, `sketch`, `data`,
and `run`'s calls into each of them) resolves `owl:imports` the same way,
via the shared `pipeline.load_ontology_graph` helper -- transitively,
local-first, network only with `--allow-network`. This wasn't always true:
`checks`/`sketch`/`data` originally each loaded the ontology file alone
with a plain parse, no import resolution at all, and `run`'s own calls into
those stages didn't forward `--import-dir`/`--exclude-imports`/
`--allow-network` even though the separate `ontology` stage honored them.
A real user ran `ontology-quality-suite run --ontology ... --import-dir ...
--allow-network` and still got a near-total false-positive flood, because
the flags never reached the stage producing most of the findings. Fixed by
centralizing import resolution in one helper every stage calls.

**An import that fails to resolve is reported, not just recorded.** The
consequence of a missing `owl:imports` is not subtle: every term the
absent ontology declares is undeclared as far as
`data_quality.check_conformance` can tell, so one unresolved import becomes
a flood of false `CNF-001`/`CNF-002` findings. That flood used to arrive
with no stated cause -- `resolve_imports` returned the unresolved list, but
only `--verbose` ever printed it. A second user report made the cost plain:
an ontology importing three of its four modules produced 30 conformance
warnings, 28 of them false, and diagnosing it meant knowing to re-run with
`--verbose`. `pipeline.import_warnings` now turns the report's problem
sections into `StageResult.warnings`, so they show in the default summary
and name the consequence (`... every term they declare will be reported
undeclared (CNF-001/CNF-002)`) rather than leaving the reader to connect
cause to symptom. Three cases qualify:

- **unresolved** -- no local candidate declared the imported IRI, and
  either `--allow-network` was off or the fetch failed.
- **unparsable** -- a candidate file could not be parsed at all. Previously
  a bare `except Exception: continue` erased these without trace.
- **ambiguous** -- more than one file under `--import-dir` declares the same
  ontology IRI (a stale copy beside a current one, a file beside its
  backup). The sort-first file still wins; what changed is that the
  collision is now named instead of decided in silence.

Identifying every candidate costs one parse per file in `--import-dir`,
where the older early-`break` scan stopped at the first match. For more
than one `owl:imports` this is a net saving -- the old scan restarted from
the top for each pending IRI -- and it is what makes ambiguity detection
possible at all. A single import inside a very large `--import-dir` is the
one case that pays more.

### Loading files: local, http(s), and gzip (`io_utils.py`)

Every loader in this suite -- `--ontology`, `--data`, `--old`/`--new` (
`consistency`/`version-diff`), `tarql_sources`/`ontology_paths` (
`sketch.prefix_alignment`, the `repair`/`consistency` modules), folders
resolved by `dataquality.data_quality.resolve_input_paths` -- accepts a
local file path, an http(s) URL, or either gzip-compressed, via the shared
helpers in `io_utils.py`. Two real gaps that module exists to close, found
by testing actual behavior rather than assuming it:

1. `pathlib.Path("https://example.org/foo.ttl")` collapses the `//` into a
   single `/` on Windows (`WindowsPath('https:/example.org/foo.ttl')`),
   silently turning a valid URL into a nonexistent local path.
   `checks/runner.py::load_graph` (the `checks` stage's `--data` loader)
   had exactly this bug -- `ontology-quality-suite checks --data <url>` failed
   outright. `io_utils` never wraps a source in `Path` before checking
   whether it's a URL.
2. `rdflib.Graph.parse()` does not sniff for gzip -- handing it
   gzip-compressed bytes raises `UnicodeDecodeError`. `io_utils` checks
   every read for the gzip magic bytes (not just a `.gz` suffix, so a
   server-side `Content-Encoding: gzip` response under a plain `.ttl` URL
   is also caught) and transparently decompresses.
3. **The file extension lies, and when it does the failure is silent.**
   `guess_format` maps `.owl` to `xml`, but Protege writes `.owl` files in
   Turtle by default; the RDF/XML parser then throws on the first
   `@prefix`. Reported by a user whose imports sat in `--import-dir` as
   exactly such files: every import came back unresolved and every term
   declared in them was flagged `CNF-001`/`CNF-002` against queries that
   were correct. `sniff_format` reads the opening bytes, and
   `resolve_format` lets the content override the extension -- but only
   across format *families* (`_FORMAT_FAMILIES`). A `.n3` file opening with
   `@prefix` sniffs as `turtle` and stays `n3`, because N3 is a superset
   and downgrading it would reject the syntax the extension promised; a
   sniff that finds nothing conclusive (N-Triples has no header) leaves the
   guess alone. Bytes are evidence, an extension is only a claim.

**`allow_network`'s asymmetry is deliberate, not a bug.** A source the
caller names *explicitly* -- `--ontology <url>`, an entry in
`tarql_sources`/`ontology_paths` -- is something the user already consented
to by typing it, so it's allowed by default, with no flag needed. A source
*discovered* while parsing other content is not something the user directly
asked for; the only case in this suite is an `owl:imports` target found
inside an ontology file, and that stays gated behind `--allow-network`
exactly as before -- `ontology_evaluation.resolve_imports` is the only
caller that ever passes `allow_network=False` to `io_utils`. Repair
suggestions (`repair/tarql_repair.py`) are the one deliberate exception:
they write a patch back to the file they read, so they read with a plain
`Path(...).read_text()`, not `io_utils` -- a URL source there would have
nothing sensible to write the fix back to.

## The reasoning layer

- **`reasoning/profile.py`** -- a heuristic, syntactic OWL2 EL/QL/RL
  profile-membership checker (no reasoner needed). See `docs/REASONING.md`
  for exactly what it checks and its limits.
- **`reasoning/backends/owlrl_backend.py`** -- always available (HOLOS,
  `Store.entail(profile="owl-rl")`, since semops-system 0.32.0; the `owlrl`
  package before that): materializes an RDFS/OWL2-RL closure, then
  reruns `sparql/logical/*.rq` and the new `sparql/reasoning/REA-00x.rq`
  contradiction patterns against the *closed* graph, so entailed
  contradictions surface (e.g. an individual's disjoint-class membership
  that's only implied via a subclass chain), not just directly-asserted
  ones. Sound but not complete for full OWL2 DL.
- **`reasoning/backends/external_backend.py`** -- best-effort, optional
  (the `reasoner` extra: `owlready2`, which itself shells out to a Java
  HermiT/Pellet process). Complete for full OWL2 DL when available; reports
  a clean `REA-022` "unavailable" finding rather than failing when it isn't.
- **`reasoning/consistency.py`** -- dispatches to both, merges the result.
- **`reasoning/sampling.py`** -- Concise Bounded Description sampling for
  the `data` stage's `--sample N` flag.

## Reference documentation (`docgen`)

`ontology_suite/docgen/` is ported from a fourth, separate project
(`docgen3`) that has nothing to do with SHACL/SPARQL findings -- it's an
ontology *reference manual* generator:

- **`extract_ontology_data.py`** -- walks the ontology graph (via
  `turtle_parser.py`, a thin rdflib adapter -- see its docstring) and
  produces a JSON data model: classes, object/datatype properties (with
  domain/range and, separately, gist-style `domainIncludes`/`rangeIncludes`
  annotations, never merged with real OWL axioms since that would
  misrepresent an annotation hint as a logical one), comment-header
  sections, and external-vocabulary cross-references (resolved against
  `--ref` files if given). Correctly renders anonymous class expressions
  (`owl:Restriction`, `unionOf`/`intersectionOf`/`complementOf`, at
  arbitrary nesting) as readable text rather than raw blank-node ids.
- **`build_documentation.py`** -- injects that JSON into
  `templates/documentation-template.html` (Handlebars.js + Mermaid.js,
  loaded from CDN, rendering entirely in-browser), producing one
  self-contained `ontology-documentation.html`.
- **`class_diagrams.py`** -- one Graphviz `.dot`/`.svg`/`.png` diagram plus
  a `.ttl` of its own concise bounded description, per class -- unlike the
  three Mermaid diagrams above (whole-ontology, computed client-side from
  the flat JSON arrays), this runs at build time and writes real files
  under `class-diagrams/`, reusing `sketch.dot_export`'s rendering (the
  same one `pattern_consistency`'s gap diagrams use, so every diagram this
  suite produces shares one visual language). Local classes only by
  default -- `--diagram-imports` opts into diagramming external classes
  resolved via `--ref` too. See `docs/CLASS_DIAGRAMS.md`.

This is deliberately **not** part of `run`'s default output -- pass
`--docgen` to also generate it there, or run `ontology-quality-suite docgen`
directly. Only the HTML/JSON pair produces no `ResultRow` findings; the
class-diagram files are pure artifacts too (kept alongside the JSON so the
render step can be re-run alone after hand-editing the template, without
re-parsing the ontology or regenerating diagrams). Validated against real
gist 14.1.0 (96 classes / 66 object properties / 50 datatype properties,
matching `docgen3`'s own documented benchmark exactly --
`tests/test_docgen.py`).

## Triplifying: from oxi-gen to tarka

Until 0.29.0 `triplify` shelled out to a built `oxi-gen` binary, found
through `--oxi-gen-bin`, `ONTOLOGY_SUITE_OXI_GEN_BIN`, a sibling
`../oxi-gen` checkout or `PATH`, and produced nothing without one -- which
on CI was always, so every notebook cell that read triplified data skipped
there. oxi-gen was referenced rather than vendored because it was an
independently versioned Rust project with its own build.

tarka replaced it. It runs TARQL as written for oxi-gen, takes oxi-gen's
options under the same names, and ships in `semops-system`, the wheel HOLOS
and the SHACL engine already come from -- so triplifying needs nothing
installed beyond `uv sync`. `triplify/tarka.py` runs it as
`python -m semops_system map run` with the suite's own interpreter, which
pins it to the locked `semops-system` rather than whatever `semops` is on
`PATH`. That module's docstring says why a subprocess rather than the
in-process `semops_system.tarka` API (two options the API lacks), what that
costs (about 200 ms per CSV), and what changed for a caller.

Measured before the switch, oxi-gen against tarka: the same RDF graph on 25
real CSV + query pairs from this repository and the testing repository, and
for each option the suite passes. The differences found were all oxi-gen
failing where tarka does not: a missing CSV made it panic and leave an
empty output file, and `FILTER(BOUND(?column))` made it panic outright.
`tests/test_triplify_tarka.py` keeps oxi-gen as a second opinion, the way
pyshacl and pyoxigraph are kept for the other two engines, wherever a build
is on the machine. `--oxi-gen-bin` is still accepted, because scripts pass
it, and is ignored with a warning.

`turtle-editor-viewer` (a companion React/TypeScript Turtle editor and
SPARQL-in-browser tool) is still referenced rather than vendored: the
hosted instance at `https://semantechs.co.uk/turtle-editor-viewer-new/` is
linked directly from `report/html_report.py`'s "Artifacts" section next to
every `.ttl` file a stage produced, with no local build step required to
use it.

## Why the Rust check-runner (`oq-lint`) was dropped

`ontology-quality-suite` shipped a second, Rust-only runner that
re-executes the portable SPARQL layer via oxigraph, as a lighter-weight
alternative to pyshacl. This suite carries forward only the Python
framework: maintaining two check engines wasn't worth it once `oxi-gen`
already covers this project's Rust component (triplification, where
performance actually matters for large CSVs). The portable `.rq` checks
remain plain SPARQL 1.1, so nothing stops a future contributor from adding
a Rust runner back if it's ever needed -- see `docs/EXTENDING.md`.

## Aggregate / graph-wide checks and the synthetic focus node

A few checks describe a property of the whole graph rather than of one
resource, and have no natural focus node. These report against a synthetic
anchor, `oq:Graph`, rather than a real resource -- called out in the check's
description in `registry.json`/`docs/CHECKS.md`. The full set:

| Check | What it describes |
|---|---|
| `EFF-002` | blank-node ratio across the graph |
| `QUA-005` | the ontology has no identifying IRI at all |
| `STY-005` | mixed local-name separator style |
| `REA-020` | the ontology is inconsistent |
| `REA-022` | the external DL reasoner could not run |

Two consequences worth knowing.

**`--own-namespace` must not drop them.** That filter keeps findings whose
focus node starts with the project's namespace, and this anchor starts with
nobody's, so every one of these was silently removed from a scoped run. The
worst case was `REA-022`: it is the finding that says "what follows is sound
but not complete", so a scoped run came back looking *complete* precisely
because the completeness caveat had been filtered out of it. `QUA-005` is
pointed in a second way: an ontology with no identifying IRI has no namespace
of its own to match, so scoping it dropped the finding that says exactly that.
The filter now asks `checks.merge.is_run_level()` instead of matching
prefixes.

Run-level findings are kept but do not count as *matches*. The near-miss
warning asks whether anything in the caller's namespace was found, and
counting the caveat as an answer would switch that warning off on precisely
the runs that most need it.

**There are two spellings in circulation.** The `.rq` queries and `.ttl`
shapes write `oq:Graph` against a declared prefix, so rdflib expands it and
the row carries `https://semantechs.co.uk/ontology-quality/Graph`. The Python
reasoning backends write the string `"oq:Graph"` and nothing expands it, so
that row carries a prefixed name in a field that holds an IRI everywhere
else. `is_run_level()` recognises both. Collapsing them onto the expanded
form would be tidier and is deliberately not done here: it changes the
`focus_node` column in every report mentioning `REA-020`/`REA-022`, including
committed CSV fixtures in the extension repo, so it belongs in a change of
its own rather than riding along with a filtering fix.
