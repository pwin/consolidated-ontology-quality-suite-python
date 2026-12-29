"""
turtle_parser.py

RDF parsing for the ontology documentation generator, on SemOps System's
HOLOS (`semops_system.holos.parse_text`). This module is a thin adapter:
it converts what HOLOS reads into the (subject, predicate, object) triple
list and term types (`IRI`, `BNode`, `Literal`, `Collection`) that
`extract_ontology_data.py` consumes, so no other file needed to change.

**The triples come in the order the document writes them.** That is the
point of reading through HOLOS rather than rdflib. rdflib's in-memory
store keeps triples in a `set`, whose iteration order follows Python's
randomised string hashing, so every run handed the extractor a different
order, and `docgen` reshuffled its classes, properties, imports and
sections on each run (issue #3). `parse_text` reads the document itself
rather than a store, and returns its quads as written. Everything
downstream keeps the order it is given, so the page now lists the
vocabulary in the order its author wrote it, the same on every run.

Two shapes `extract_ontology_data.py` expects, both handled below:

  - An RDF collection (`( ... )`, e.g. inside `owl:intersectionOf`) is
    read as an `rdf:first`/`rdf:rest` blank-node chain. `_to_triples`
    folds each chain back into a `Collection` (an ordered Python list of
    terms) wherever it is referenced, and drops the chain's own triples.
  - Only the prefixes the document declares are wanted, for the
    "namespaces used by this ontology" list. `parse_text` gives exactly
    those, in the order they are declared.

A plain literal reads with datatype `xsd:string`, and a language-tagged
one with `rdf:langString`. Both are given `datatype=None` here, as the
extractor has always expected of them.
"""

from semops_system import holos as _holos

_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
_RDF_LANGSTRING = _RDF + "langString"
_RDF_FIRST = _RDF + "first"
_RDF_REST = _RDF + "rest"
_RDF_NIL = _RDF + "nil"


# ---------------------------------------------------------------------------
# Term types
# ---------------------------------------------------------------------------

class IRI(str):
    """An absolute IRI. Subclasses str so it can be used directly as a
    dict key / compared naturally, while remaining distinguishable from
    a plain Literal value via isinstance()."""
    __slots__ = ()

    def __repr__(self):
        return f"<{str(self)}>"


class BNode(str):
    """A blank node, identified by a generated or parsed label."""
    __slots__ = ()

    def __repr__(self):
        return f"_:{str(self)}"


class Literal:
    __slots__ = ("value", "lang", "datatype")

    def __init__(self, value, lang=None, datatype=None):
        self.value = value
        self.lang = lang
        self.datatype = datatype

    def __repr__(self):
        if self.lang:
            return f'"{self.value}"@{self.lang}'
        if self.datatype:
            return f'"{self.value}"^^{self.datatype}'
        return f'"{self.value}"'

    def __eq__(self, other):
        return (
            isinstance(other, Literal)
            and self.value == other.value
            and self.lang == other.lang
            and self.datatype == other.datatype
        )

    def __hash__(self):
        return hash((self.value, self.lang, self.datatype))


class Collection(list):
    """An RDF collection `( a b c )`, kept as an ordered list of terms
    rather than expanded into an rdf:first/rdf:rest blank-node chain."""
    __slots__ = ()


RDF_TYPE = IRI(_RDF + "type")


# ---------------------------------------------------------------------------
# HOLOS term -> our term types
# ---------------------------------------------------------------------------

def _key(term):
    """A hashable identity for a HOLOS term, its kind kept apart."""
    if isinstance(term, _holos.BlankNode):
        return ("bnode", term.label)
    if isinstance(term, _holos.IRI):
        return ("iri", str(term))
    return ("other", repr(term))


def _convert_term(term, first, rest, cache):
    """Convert one HOLOS term into an IRI/BNode/Literal/Collection,
    folding an RDF-collection blank node into a Collection."""
    if isinstance(term, _holos.Literal):
        datatype = str(term.datatype)
        if term.language or datatype in (_XSD_STRING, _RDF_LANGSTRING):
            datatype = None
        return Literal(str(term), lang=term.language or None, datatype=IRI(datatype) if datatype else None)

    if isinstance(term, _holos.IRI):
        if str(term) == _RDF_NIL:
            return Collection()
        return IRI(str(term))

    if isinstance(term, _holos.BlankNode):
        key = _key(term)
        if key in first or key in rest:
            if key in cache:
                return cache[key]  # guards against a malformed recursive list
            collection = Collection()
            cache[key] = collection
            cursor, seen = term, set()
            while cursor is not None and not (isinstance(cursor, _holos.IRI) and str(cursor) == _RDF_NIL):
                cursor_key = _key(cursor)
                if cursor_key in seen:
                    break  # malformed/recursive rdf:rest chain - stop rather than loop forever
                seen.add(cursor_key)
                item = first.get(cursor_key)
                collection.append(None if item is None else _convert_term(item, first, rest, cache))
                cursor = rest.get(cursor_key)
            return collection
        return BNode(term.label)

    # An RDF 1.2 triple term: the extractor has no shape for one, so it is
    # kept as its N-Triples text, as an IRI was the old adapter's fallback.
    return IRI(str(term))


def _to_triples(quads):
    """The quads' triples, in document order, with list chains folded."""
    first, rest = {}, {}
    for s, p, o, _graph in quads:
        if str(p) == _RDF_FIRST:
            first.setdefault(_key(s), o)
        elif str(p) == _RDF_REST:
            rest.setdefault(_key(s), o)
    cache, triples = {}, []
    for s, p, o, _graph in quads:
        if _key(s) in first or _key(s) in rest:
            # a list cell's own rdf:first/rdf:rest plumbing, already folded
            # into a Collection wherever the list is referenced
            continue
        triples.append((
            _convert_term(s, first, rest, cache),
            _convert_term(p, first, rest, cache),
            _convert_term(o, first, rest, cache),
        ))
    return triples


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def parse_turtle(text, source=None):
    """Parse RDF text, returning (triples, prefixes) where triples is
    a list of (subject, predicate, object) tuples using the IRI/BNode/
    Literal/Collection term types above, in the order the document writes
    them, and prefixes is a {prefix: IRI} dict of exactly the prefix
    declarations present in the source text, in the order they are made.

    Named for Turtle because that is what `--ontology` is, and Turtle stays
    the assumption when nothing says otherwise. `source` is the path the text
    came from, when there is one: `--ref` takes whatever serialisation the
    upstream vocabulary publishes, and FOAF publishes RDF/XML. Handing that
    to the Turtle parser crashed on the XML comment header -- a real report,
    and an unhelpful one, since the error named a Turtle syntax problem in a
    file containing no Turtle.

    `io_utils.resolve_format` decides: the extension's guess, overridden when
    the content plainly disagrees. Bytes are evidence, an extension is only a
    claim -- and `.owl` files written in Turtle are common enough that the
    override earns its keep in both directions.

    A syntax error raises `ValueError`, naming where it is. HOLOS can read
    past one, but documentation generated from part of an ontology would
    look complete and not be.
    """
    if source is None:
        fmt = "turtle"
    else:
        from .. import io_utils
        fmt = io_utils.resolve_format(source, text.encode("utf-8"))
    document = _holos.parse_text(text, format=fmt)
    if document["errors"]:
        error = document["errors"][0]
        where = f"{source}: " if source else ""
        raise ValueError(
            f"{where}line {error['line'] + 1}, column {error['column'] + 1}: {error['message']}"
            + (f" (and {len(document['errors']) - 1} more)" if len(document["errors"]) > 1 else "")
        )
    prefixes = {prefix: IRI(namespace) for prefix, namespace in document["prefixes"].items()}
    return _to_triples(document["quads"]), prefixes
