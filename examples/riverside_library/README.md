# Adding your own checks: the Riverside Library example

This example shows how to run the suite's standard checks over your data, and
then run **your own extra checks alongside them** without changing or copying
anything the suite ships.

Everything here is invented. Riverside Library does not exist, the namespace is
`example.org`, and the data is six records written to make four house rules
fire.

Every number and every command below was run against this folder. If you follow
the steps you should see the same figures.

---

## The idea in one paragraph

The suite finds its checks by **looking in directories**, not by reading a list.
So to add your own, you put `.rq` query files in a directory of your own and
name that directory as well as the suite's. Each check also needs an entry in a
**registry**, which is where its title, severity and fix-it advice come from.
The `--sparql` option can be given more than once, so query directories add up.
The `--registry` option can only be given once, so you need one file holding
both the suite's entries and yours. A small script builds that file.

---

## What is in this folder

```
examples/riverside_library/
├── README.md                        <- this file
├── merge_registry.py                <- builds the combined registry (see step 3)
├── ontology/
│   └── riverside-v1.ttl             <- the model: books, borrowers, loans
├── data/
│   └── catalogue.ttl                <- six invented records
└── house_checks/                    <- EVERYTHING THAT IS "OURS" LIVES HERE
    ├── registry-fragment.json       <- our four entries, and nothing else
    └── sparql/
        ├── structural/
        │   ├── LIB-001.rq           <- book with no ISBN          (Violation)
        │   └── LIB-002.rq           <- loan with no borrower       (Violation)
        ├── quality/
        │   └── LIB-003.rq           <- book with no shelf mark     (Warning)
        └── data/
            └── LIB-004.rq           <- book with zero copies held  (Info)
```

To do this in your own project, that `house_checks/` folder is the whole of
what you add. Nothing else on disk changes, and you never edit a file inside
`ontology_suite/`.

### The four house rules, and why each has the severity it has

| Check | Fires when | Severity | Why that level |
|---|---|---|---|
| `LIB-001` | a book has no `lib:isbn` | **Violation** | Riverside's ordering system keys on the ISBN. A title without one cannot be reordered. |
| `LIB-002` | a loan has no `lib:borrowedBy` | **Violation** | The book is out and nobody is recorded as having it. It can never be chased. |
| `LIB-003` | a book has no `lib:shelfMark` | **Warning** | The record still works. A borrower just cannot find the book on the shelf. |
| `LIB-004` | a book has `lib:copies 0` | **Info** | Nothing is wrong. The catalogue is correctly saying there are none. |

None of these is a general truth about libraries. They are Riverside's rules,
which is exactly what a house check is for.

---

## Step 1 — run the standard checks on their own

Start here, so you can see what the suite finds before you add anything.

```bash
uv run python -m ontology_suite.cli checks \
  --ontology examples/riverside_library/ontology/riverside-v1.ttl \
  --data examples/riverside_library/data/catalogue.ttl \
  --engine sparql --fail-on never \
  --out-dir out/riverside/default
```

Result:

```
Findings: 56 total (4 Violation, 35 Warning, 17 Info)
```

Those 56 come from ten of the suite's own checks. One of them is `QUA-001`,
"missing label", firing on `lib:Shelf` — the one class in the model that was
deliberately left without an `rdfs:label`, so that this step has something real
to report.

No `LIB-` findings appear, because we have not asked for them yet.

> **`--fail-on never` means "always exit 0".** It is used here so the command
> never stops the walkthrough. Step 5 covers what to use for a real build.

> **Two ways to type the command.** `uv run python -m ontology_suite.cli` is
> used throughout because it works from inside a clone of this repository. In
> your own project, where you have installed the suite with
> `pip install ontology-quality-suite`, the command is simply
> `ontology-quality-suite`. The options are identical either way:
>
> ```bash
> ontology-quality-suite checks --ontology … --data …
> ```

---

## Step 2 — read one check file

Open [`house_checks/sparql/structural/LIB-001.rq`](house_checks/sparql/structural/LIB-001.rq).
A check is an ordinary SPARQL `CONSTRUCT` query that builds one SHACL
validation result per problem it finds:

```sparql
CONSTRUCT {
  _:r a sh:ValidationResult ;
    sh:resultSeverity sh:Violation ;          # how serious
    sh:focusNode ?book ;                      # what is at fault
    sh:sourceConstraintComponent oq:LIB-001 ; # which check this is
    sh:resultMessage ?msg .                   # your own wording
}
WHERE {
  ?book a lib:Book .
  FILTER(isIRI(?book))
  FILTER NOT EXISTS { ?book lib:isbn ?anyIsbn }
  BIND(CONCAT("Book ", STR(?book), " has no lib:isbn. ...") AS ?msg)
}
```

Four things matter:

1. **`sh:sourceConstraintComponent` carries the id.** The suite reads the id
   from here, then looks it up in the registry to get the title and remediation.
2. **`sh:resultSeverity` is what actually counts.** It decides the Violation /
   Warning / Info tallies and whether a build fails.
3. **It must match `default_severity` in the registry.** The registry's copy is
   used for report badges and tags; the query's copy drives behaviour. If they
   disagree, your report says one thing and your exit code does another.
   Nothing checks this for you, so keep them in step by hand.
4. **`sh:resultMessage` is free text**, so the wording is entirely yours.

---

## Step 3 — build the combined registry

```bash
uv run python examples/riverside_library/merge_registry.py
```

```
wrote out\riverside\merged-registry.json
  61 checks from the installed suite
  4 from examples\riverside_library\house_checks\registry-fragment.json
  65 in total -- pass this file to --registry
```

The script reads the registry from **the suite you have installed** and adds our
fragment to it. That matters: when you upgrade the suite and it adds a check or
improves some advice, you get the new version automatically.

> **Do not copy the suite's `registry.json` and paste your entries into it.**
> It works today and rots silently. Your copy keeps the old 61 entries for ever,
> and nothing will tell you they have moved on. Keep your fragment holding only
> the checks you own, and merge at run time.

The script also refuses to run if one of your ids is already used by the suite,
because two entries sharing an id means whichever the lookup happens to reach
decides what your report says.

Run it again after any suite upgrade. It is cheap and repeatable.

---

## Step 4 — run the standard checks *and* yours

Two changes from step 1: point `--registry` at the merged file, and give
`--sparql` twice.

```bash
uv run python -m ontology_suite.cli checks \
  --ontology examples/riverside_library/ontology/riverside-v1.ttl \
  --data examples/riverside_library/data/catalogue.ttl \
  --registry out/riverside/merged-registry.json \
  --sparql examples/riverside_library/house_checks/sparql \
  --sparql @builtin \
  --engine sparql --fail-on never \
  --out-dir out/riverside/with_house
```

Result:

```
Findings: 60 total (6 Violation, 36 Warning, 18 Info)
```

Compared with step 1:

| | step 1, defaults only | step 4, with house rules |
|---|---|---|
| total | 56 | **60** |
| Violation | 4 | **6** &nbsp;(+ `LIB-001`, `LIB-002`) |
| Warning | 35 | **36** (+ `LIB-003`) |
| Info | 17 | **18** (+ `LIB-004`) |

All 56 original findings are still there. Four were added, one per rule, each on
exactly the record written to trip it:

```
LIB-001  Violation  .../book-02   Book missing an ISBN
LIB-002  Violation  .../loan-02   Loan does not record a borrower
LIB-003  Warning    .../book-03   Book has no shelf mark
LIB-004  Info       .../book-04   Book catalogued with no copies held
```

The titles in that last column came from the registry fragment, which is how you
can tell the merge worked.

### What `@builtin` means

`@builtin` is the suite's own query directory, wherever your installation put
it. Write that rather than the real path: the path differs between an editable
checkout and an installed package, so a path written into a committed config is
wrong on someone else's machine and wrong again after an upgrade.

### Where to put your query files

Any folder names will do — `structural/`, `quality/` and `data/` here simply
match the suite's own grouping. **One exception:** do not name a folder
`tarql`. That name is reserved for checks that need a special input, and the
suite skips such a folder in a normal run.

---

## Step 5 — make it fail a build

`--fail-on` sets the lowest severity that causes a non-zero exit. Measured on
this example:

| flag | exit code | meaning |
|---|---|---|
| `--fail-on Violation` | **1** | fails, because `LIB-001` and `LIB-002` are Violations |
| `--fail-on Warning` | **1** | fails, because there are Warnings too |
| `--fail-on never` | **0** | never fails, whatever is found |

`--fail-on Violation` is the usual choice for a pull-request gate.

> **Set each check's severity to what is true, then use `--fail-on` to decide
> what blocks a build.** It is tempting to label something a Warning so the
> build goes green. Resist it: severity is a statement about the finding, and
> once it is bent to manage a build nobody can compare two projects' reports.

---

## Step 6 — the same check as a SHACL shape (optional)

Everything so far used SPARQL. You can write a house check as a **SHACL
shape** instead, or as well. Doing it as well is the only reason that is
interesting: when a check has both formulations, the report records which
found it, so `sources` reading `shacl+sparql` means two independent
implementations agreed.

`house_checks/shapes/house.ttl` is `LIB-001` written the second way.

**`--shapes` does not work like `--sparql`, and this is the thing to get
right.** It takes one directory and is *not* repeatable, because the engine
loads every `*.ttl` in that directory into a single shapes graph. So naming
your own directory **replaces** the suite's six files rather than adding to
them. Measured here with `--engine shacl`:

| `--shapes` | findings |
|---|---|
| default (the installed shapes) | 37 |
| `house_checks/shapes` alone | **1** |
| the merged directory | 38 |

Thirty-six findings gone. From suite 0.26.0 the run warns about it; before
that it said nothing at all.

Since no flag composes, the merge is a **directory**:

```bash
uv run python examples/riverside_library/merge_shapes.py
```

```
wrote out/riverside/shapes
  6 shape file(s) from the installed suite, declaring 21 checks
  1 from house_checks/shapes, declaring 1: LIB-001
  22 shape-backed checks in total -- pass this directory to --shapes
  the `shacl` engine compiles it (checked, not assumed)
```

That last line is not decoration. Three different components look at a shapes
directory and they answer different questions:

- **rdflib parses** the `*.ttl` files.
- **holosdb answers the query** "which check ids does this directory declare",
  which is where the counts above come from. The suite moved its checks off
  rdflib's graph API because rdflib is lenient where the specification is not
  (see `docs/ARCHITECTURE.md`), and a number printed to you gets the same
  engine the checks get.
- **the `shacl` engine confirms it will compile the directory**, which the
  other two cannot. A `sh:sparql` body is a string literal to a Turtle parser
  and a SPARQL query to the engine, so a shape can parse cleanly and still be
  one the engine refuses. Without this, the script would print "22
  shape-backed checks" for a directory that validates nothing, and the run
  three commands later would fail with an error naming neither `--shapes` nor
  the file.

The same check now runs inside the CLI, so `--shapes` at a directory the
engine will not compile is refused up front:

```
error: --shapes my_shapes parses as Turtle, but the SHACL engine will not compile it, so no shape in it can run: SPARQL error: error at 1:30: expected OPTIONAL
       Nothing else about the run is at fault; fix the shape file and the same command will work.
```

Exit 2 — the code a bad invocation gets, not 1 (“findings reached
`--fail-on`”), so a CI script can still tell the two apart. It has to be a
refusal rather than a warning: warnings are printed at the end of a run, and
this run does not reach the end.

Then run with both merged inputs:

```bash
uv run python -m ontology_suite.cli checks \
  --ontology examples/riverside_library/ontology/riverside-v1.ttl \
  --data examples/riverside_library/data/catalogue.ttl \
  --registry out/riverside/merged-registry.json \
  --shapes out/riverside/shapes \
  --sparql examples/riverside_library/house_checks/sparql \
  --sparql @builtin \
  --engine both --fail-on never \
  --out-dir out/riverside/both
```

```
Findings: 60 total (6 Violation, 36 Warning, 18 Info)
```

Still 60 — the shape found the same single defect the query did, so nothing
was added. What changed is the evidence:

```
LIB-001  sources=shacl+sparql     <- both formulations agreed
LIB-002  sources=sparql
LIB-003  sources=sparql
LIB-004  sources=sparql
```

### What a shape looks like, and the trap in writing one

```turtle
oq:LIB-001                                  # the node IRI IS the check id
  a sh:NodeShape ;
  rdfs:label "LIB-001: book missing an ISBN" ;
  sh:targetClass lib:Book ;
  sh:severity sh:Violation ;                # must match the .rq and the registry
  sh:sparql [
    a sh:SPARQLConstraint ;
    sh:message "Book {$this} has no lib:isbn." ;
    sh:select """
      PREFIX lib: <https://example.org/riverside/>
      SELECT $this WHERE { FILTER NOT EXISTS { $this lib:isbn ?i } }
    """ ;
  ] .
```

Three things to know:

1. **Severity is now declared in three places** and all three must agree:
   `sh:severity` here, `sh:resultSeverity` in the `.rq`, and
   `default_severity` in the registry fragment.

2. **The two arms must agree on focus node, path and value** — that tuple is
   the deduplication key. The first version of this file used `sh:property`
   with `sh:path lib:isbn`, which makes the engine report `sh:resultPath`,
   while `LIB-001.rq` reports none. `LIB-001` came back **twice**:

   ```
   LIB-001  sources=shacl    path=lib:isbn
   LIB-001  sources=sparql   path=(none)
   ```

   One defect, two rows, and the total read 61 instead of 60. Written as
   SHACL-SPARQL with `SELECT $this`, the shape reports no path either, the
   two arms line up and merge.

   Either direction works — what matters is that they match. Where the suite
   *does* use a `sh:property` shape, its `.rq` twin emits the matching
   `sh:resultPath`; `DAT-001` and `LOG-003` are examples. So use core SHACL
   constraints freely, and make the query agree.

3. **The shapes glob is not recursive.** `load_shapes_graph` reads `*.ttl` at
   the top level of the directory only. A `shapes/house/` subdirectory is
   silently ignored.

If you only want the rule enforced, the `.rq` on its own is enough — 21 of
the suite's 61 checks are dual-formulated, not all of them.

## Two mistakes that are easy to make

Both were run for real, and both are quiet, which is what makes them worth
knowing.

### Mistake 1 — passing your own fragment to `--registry`

```bash
--registry examples/riverside_library/house_checks/registry-fragment.json
```

```
Findings: 60 total (6 Violation, 36 Warning, 18 Info)
```

Sixty, as with the merged registry, and that is what makes it easy to miss.
`--registry` **replaces**, so the suite's 61 entries are simply not there. The
suite's checks still run — they are found by looking in directories — but none
of their ids resolves, so 56 findings are reported as `UNMAPPED`, with no title
and no remediation.

Up to suite 0.35.1 it was worse: the run reported 58, because once every suite
finding carried the same id `UNMAPPED`, findings that differed only by which
check produced them looked identical and collapsed together. A configuration
mistake quietly reduced the count. From 0.35.2 each `UNMAPPED` finding is kept
apart by the query or shape it came from.

The fix is step 3: give `--registry` the merged file.

### Mistake 2 — forgetting `--sparql @builtin`

```bash
--sparql examples/riverside_library/house_checks/sparql
```

```
WARNING: --sparql replaced the suite's own query tree: 4 project check(s) ran
and 42 built-in check(s) did not. Pass --sparql @builtin as well to run both.
Findings: 4 total (2 Violation, 1 Warning, 1 Info)
```

Four findings, and a green-looking run that checked almost nothing. The suite
warns about this because a real project's CI gate was once found in exactly this
state. Note the warning goes to **stderr**, so a CI step that captures only
stdout will not show it.

---

## Checklist for your own project

1. Make one folder for your checks, with a `sparql/` tree inside it and a
   `registry-fragment.json` beside it.
2. Give your checks a prefix of your own — `LIB-`, `ACME-`, anything — so a
   reader can always tell your rules from the suite's.
3. Write one `.rq` per check. Copy `LIB-001.rq` as a starting point.
4. Add an entry per check to your fragment. All nine fields are needed: `id`,
   `category`, `metric`, `default_severity`, `title`, `description`,
   `remediation`, `cucumber_feature`, `cucumber_scenario`.
5. Keep each entry's `default_severity` equal to its query's
   `sh:resultSeverity`.
6. Copy `merge_registry.py` and change `FRAGMENT` to point at your fragment.
7. Run with `--registry <merged file>` and `--sparql <yours> --sparql @builtin`.
8. Choose `--fail-on` for your build.

If you would rather keep the settings in a file than type them each time, there
is a worked gate configuration — `ontology-suite.yml` plus a small `gate.py`
that reads it — in the `consolidated-ontology-suite-python-testing` repository.
It uses this same two-tree, merged-registry arrangement.
