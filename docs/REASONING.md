# Reasoning: OWL2 profiles and consistency checking

Two distinct questions, both handled by `ontology_suite/reasoning/`:

- **"How expressive is this ontology?"** -- SemOps System's OWL 2 profile
  checker, run by the `ontology` stage when a profile is asked for. No
  reasoner involved.
- **"Is this ontology (plus data) logically consistent?"** --
  `reasoning/consistency.py`, dispatching to one or two reasoning backends.

## OWL2 profile membership (SemOps System's profile checker)

The OWL2 Profiles recommendation defines three tractable fragments of OWL2
DL, each trading expressiveness for a complexity/tooling guarantee:

| Profile | Guarantee | Typical engine |
|---|---|---|
| **EL** | Polynomial-time classification | ELK, or SemOps System's own EL classifier |
| **QL** | First-order-rewritable query answering (SQL-like) | Ontop and similar OBDA tools |
| **RL** | Rule-based reasoning | HOLOS's OWL 2 RL closure, or any OWL2 RL engine |

From suite 0.35.0, `REA-010` (outside EL), `REA-011` (outside QL) and
`REA-012` (outside RL) come from SemOps System's profile checker
(`so.check_text(..., checks=["REA-010", ...])`), which applies each profile's
grammar exactly, as the W3C recommendation writes it: every finding names the
axiom and the rule it breaks. Up to suite 0.34 they came from a heuristic of
this suite's own (`reasoning/profile.py`), which flagged constructs by name and
got some wrong: OWL 2 EL allows `owl:disjointWith` and functional data
properties, which it reported as outside EL.

- **Off by default.** No profile is checked, and no `REA-010`/`011`/`012`
  findings appear at all, unless you explicitly opt in with `--profile EL` /
  `--profile QL` / `--profile RL` (repeatable) on `ontology-quality-suite
  ontology` or `ontology-quality-suite run`. The ontology is assumed to be full
  OWL2 DL by default -- the common case, needing no profile-violation noise;
  ask for a specific profile only when you actually care whether the ontology
  fits it (e.g. before feeding it to ELK, ask `--profile EL`).
- It reads the merged graph, imports included, as the `ontology` stage builds
  it.
- **Exceeding a profile is not a defect.** `REA-010`/`011`/`012` are
  `Info`-severity by convention -- most ontologies are deliberately full
  OWL2 DL, and gist-style ontologies routinely use `gist:Category`
  enumerations (`owl:oneOf`) and similar constructs that are expected to sit
  outside EL/QL/RL. Treat these findings as an expressiveness *report*, not
  a to-do list, unless you specifically need one of these profiles' tooling.

## Consistency checking (`reasoning/consistency.py`)

The OWL 2 RL closure always runs, then, unless `--reasoner` says otherwise,
SemOps System's OWL 2 reasoning:

### 1. `reasoning/backends/owlrl_backend.py` -- always on

HOLOS materializes an RDFS/OWL2-RL deductive closure of the graph
(`Store.entail(profile="owl-rl")`, in `semops-system` since 0.32.0; the
`owlrl` package did this until then). The backend then reruns
`sparql/logical/closure-safe/*.rq` and `sparql/reasoning/REA-00x.rq`
against the *closed* graph -- so a contradiction that only becomes visible
after inference (an individual's disjoint-class membership entailed via a
subclass chain, for instance) surfaces, not just directly-asserted ones.
The two closures gave identical findings on every fixture compared, and
`tests/test_owl_rl_parity.py` keeps owlrl running against HOLOS to say so --
see "OWL 2 RL is HOLOS's since 0.32.0" in docs/ARCHITECTURE.md.

The closure also reports its own contradictions, each with the OWL 2 RL rule
that concluded `false`. Two kinds no query sees become findings. `REA-005`
is an individual both `owl:sameAs` and `owl:differentFrom` another, which a
functional property can force. `REA-006` is any other contradiction, such as
an individual in a class and its `owl:complementOf`, or two disjoint
properties both holding. Contradictions REA-001 to REA-004 already report are
not repeated. SemOps System's `semops check` and the VS Code extension
report the same two checks the same way.

**Sound but not complete** for full OWL2 DL: OWL2 RL is a deliberately
tractable fragment (see the profile table above).
A class can be genuinely unsatisfiable in full OWL2 DL without any RL rule
ever firing -- `REA-004` (an individual inferred into `owl:Nothing`) will
catch many real cases, but its absence is not a consistency proof.

**Not every `sparql/logical/*.rq` check is safe to rerun post-closure.**
Only `sparql/logical/closure-safe/` (`LOG-001`/`002`/`004`/`005`) is
rerun against the closure; plain `sparql/logical/` (`LOG-003`/`006`/`007`)
is checked pre-closure only, by the ordinary `checks` stage. Some "logical
cogency" checks describe a genuine contradiction that's just as real
whether asserted or entailed (a class disjoint with its own ancestor, a
functional property with two distinct values) -- rerunning those
post-closure is exactly the reasoning layer's purpose. Others describe
something about how the ontology's own axioms were *authored* -- a
redundant `equivalentClass`+`subClassOf` pair (`LOG-003`), a symmetric/
transitive property's own declared domain/range (`LOG-006`/`007`) -- and
rerunning *those* post-closure produces false positives, because OWL2 RL
unconditionally entails the reciprocal `subClassOf` from every
`equivalentClass` axiom (making `LOG-003` fire on every one, authored
redundantly or not) and RDFS's `rdfs:subPropertyOf` domain/range
propagation can entail a mismatched domain/range onto a property that
never declared either directly (`LOG-006`/`007`). Caught as a real bug
against a real vehicle ontology importing gist 14.1.0: `LOG-003` produced
164 findings post-closure -- every one of gist's 59 `equivalentClass`
axioms, none of them actually authored redundantly -- and `LOG-007` went
from 0 to 12. See `sparql/logical/closure-safe/README.md` for the full
per-check reasoning.

One subtlety worth knowing if you extend the reasoning-category checks:
**`owl:disjointWith` is not necessarily symmetrized by the closure.** If
`A owl:disjointWith B` is asserted, the closure may not add
`B owl:disjointWith A` -- a check that assumes symmetry (e.g. to dedupe
`(A,B)`/`(B,A)` pairs with a `FILTER(STR(?a) < STR(?b))`) needs to match
*either* direction explicitly (see `sparql/reasoning/REA-001.rq`'s `UNION`
for the fix, and `docs/EXTENDING.md`'s note on testing new checks -- this
exact bug shipped once already).

### 2. SemOps System's OWL 2 reasoning -- the default

From suite 0.35.0, `--reasoner auto` runs REA-020 to REA-022 from SemOps
System's own OWL 2 reasoning (`reasoning/consistency.py`'s
`semops_reasoning_rows`, one `so.check_text` call):

- its OWL 2 bounds decide whether the ontology and its individuals are
  consistent -> `REA-020` (`Violation`) when they are not;
- its OWL 2 EL classifier finds unsatisfiable named classes -> `REA-021` per
  class (`Violation`);
- what it leaves undecided (axioms outside OWL 2 EL that bear on a class) ->
  `REA-022` (`Info`), naming the reasons.

It needs no Java and gives the same answer on every run. The external
reasoner below did not: whether HermiT ran at all followed `PYTHONHASHSEED`
(the SemOps Manual measures it, C14.06 and C14.08). On the fixtures in
`examples/`, where HermiT degraded to `REA-022`, SemOps names the classes:
`acme:Contractor`, the stress fixture's `ContraA`, `ContraB` and `ContraC`,
and `domain.ttl`'s `Reptile`.

### 3. `reasoning/backends/external_backend.py` -- optional, best-effort

Uses `owlready2` (the `reasoner` extra: `uv sync --extra reasoner`) to run
a real OWL2 DL reasoner (HermiT by default, or Pellet) -- itself a Java
process owlready2 shells out to, so a working Java runtime is also
required. **Complete** for full OWL2 DL when it runs successfully: it can
prove a class unsatisfiable even when no RL rule fires.

Every entry point degrades gracefully rather than raising:

- `owlready2` not installed -> `REA-022` (Info): "only the OWL2-RL closure checks ran."
- `owlready2` installed but the reasoner invocation fails (no Java, an
  unsupported datatype, etc.) -> the same `REA-022`, with the specific
  failure in the message.
- Reasoner runs and finds an inconsistency -> `REA-020` (`Violation`).
- Reasoner runs and finds specific unsatisfiable named classes without the
  whole ontology being inconsistent -> `REA-021` per class (`Violation`).
- Reasoner runs and finds nothing wrong -> no rows at all.

This backend is exercised by real, JVM-invoking integration tests
(`tests/test_external_reasoner.py`, skipped automatically if Java/owlready2
aren't actually usable here) -- getting it to genuinely run, not just
gracefully report "unavailable", surfaced two real bugs worth knowing about
if you touch this file:

1. **Windows file URIs.** The ontology is serialized to a temp file and
   loaded into owlready2's `World`; loading it via `Path.as_uri()` (a
   `file:///C:/...` URI) fails on Windows because owlready2 strips the
   `file://` scheme naively, leaving an invalid `/C:/...` path. Fixed by
   passing the plain filesystem path string instead -- owlready2's
   `get_ontology()` accepts that directly.
2. **Inconsistency looks like an exception, not a result.** An inconsistent
   ontology makes `owlready2.sync_reasoner()` *raise*
   `owlready2.OwlReadyInconsistentOntologyError` rather than return
   normally with `Thing`/`Nothing` in `inconsistent_classes()`. A generic
   `except Exception` around the reasoner call will catch this and
   misreport it as "reasoner unavailable" (`REA-022`) instead of the
   correct `REA-020` -- it needs its own `except` clause ahead of the
   generic one.
3. **`xsd:date` isn't in the OWL2 datatype map** (only `xsd:dateTime` is --
   see the [OWL2 spec's Datatype Maps section](https://www.w3.org/TR/owl2-syntax/#Datatype_Maps)).
   HermiT correctly refuses to process an ontology using it, which is why
   `examples/ontology/domain.ttl` (which does use `xsd:date`, for the
   `DAT-001` invalid-lexical-form check) degrades to `REA-022` under the
   external backend rather than actually running -- expected, not a bug;
   `tests/test_external_reasoner.py` covers this exact case with its own
   fixture that avoids the datatype so the reasoner can actually complete.

`--reasoner auto` (the default across every CLI subcommand that takes
reasoning options) runs the OWL2-RL closure and SemOps System's OWL 2
reasoning; `--reasoner owlrl-only` runs the closure alone; `--reasoner
hermit`/`--reasoner pellet` runs the closure and that external reasoner in
place of SemOps System's; `--reasoner none` skips reasoning entirely.
Up to suite 0.34, `auto` attempted the external reasoner and reported
`REA-022` wherever Java or owlready2 was missing.

## Sampling large data graphs (`reasoning/sampling.py`)

The `data` pipeline stage's `--sample N` runs the (comparatively expensive)
reasoning pass over a Concise Bounded Description of `N` randomly chosen
named subjects -- every triple each sampled subject appears in as subject,
recursing one level into blank-node objects so multi-triple structures
(restrictions, RDF lists) aren't cut in half -- rather than the whole
graph. The registry's SPARQL/SHACL checks are unaffected by `--sample` and
always run over the complete graph, since they're comparatively cheap.
