"""The documentation page's overview diagrams, as Graphviz DOT, rendered to SVG when the page
is built.

The page used to draw these in the reader's browser with Mermaid, from the embedded JSON. Two
things made a whole hierarchy unreadable there, and they are separate:

* **Text that blurs when zoomed.** Mermaid wrote every label as HTML inside a
  `<foreignObject>`, and the page zoomed with a CSS transform, which rasterises such text.
  Graphviz writes labels as SVG `<text>`, and the page zooms by the SVG's `viewBox`, so text
  is redrawn as vectors at every scale.
* **A layout too wide to read at any size that fits.** A taxonomy is wide and shallow: drawn
  top-down, every sibling of a busy class sits on one rank, the drawing is thousands of units
  wide, and fitting it to the page makes each label a few pixels high. No renderer fixes
  that; the layout has to. Here a hierarchy runs left to right, so siblings stack down the
  page as in an outline, and a wide fan of leaves is staggered over several columns
  (`unflatten`'s idea). A hierarchy too big to read whole is drawn as one diagram per
  top-level subtree, each at a legible size, with an overview of how the subtrees connect.

Every node links to its card in the page's reference section, and carries the class's label
and definition as its tooltip.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# The page's palette, from documentation-template.html.
FILL, BORDER, TEXT, LINE = "#E7EFF5", "#1D4E78", "#13202B", "#4C5F70"
EXT_FILL, EXT_BORDER = "#F6E9D8", "#8A5A1C"
FONT = "Consolas"
FONT_SIZE = 11

_CURIE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]*:[A-Za-z0-9_-]+")


def anchor(curie: str) -> str:
    """The card's element id, as the template's `anchor` helper makes it."""
    return re.sub(r"[:#/]", "-", curie)


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _node_id(curie: str) -> str:
    return "n_" + re.sub(r"[^A-Za-z0-9]", "_", curie)


@dataclass
class Edge:
    child: str
    parent: str
    dashed: bool = False
    label: str = ""


@dataclass
class Diagram:
    """One diagram: its key, a title for the page, and its DOT."""
    key: str
    title: str
    dot: str
    nodes: int
    edges: int
    svg: str | None = None
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- the edges
def hierarchy_edges(doc: dict, local: bool) -> list[Edge]:
    """subClassOf and (first named) equivalentClass edges between local classes (`local`),
    or from a local class to an external one (not `local`)."""
    local_ids = {c["id"] for c in doc["classes"]}
    edges = []
    for c in doc["classes"]:
        for s in c.get("subClassOf") or []:
            if (s in local_ids) == local:
                edges.append(Edge(c["id"], s))
        eq = c.get("equivalentClass")
        if eq:
            m = _CURIE.search(eq)
            if m and m.group(0) != c["id"] and (m.group(0) in local_ids) == local:
                edges.append(Edge(c["id"], m.group(0), dashed=True))
    return edges


def property_edges(doc: dict) -> list[Edge]:
    """domain -> range for each object property; dashed where either end is only a
    gist:domainIncludes/rangeIncludes hint."""
    edges = []
    for p in doc["objectProperties"]:
        dom = p["domain"] or p.get("domainIncludes") or []
        rng = p["range"] or p.get("rangeIncludes") or []
        hint = (not p["domain"] and bool(dom)) or (not p["range"] and bool(rng))
        for d in dom:
            for r in rng:
                edges.append(Edge(d, r, dashed=hint, label=p["id"]))
    return edges


# --------------------------------------------------------------------------- the layout
def _info(doc: dict) -> dict:
    by_id = {}
    for c in doc["classes"]:
        by_id[c["id"]] = c
    for p in doc["objectProperties"]:
        by_id[p["id"]] = p
    return by_id


def _cluster(curie: str, doc: dict) -> tuple[str, str]:
    for c in doc["classes"]:
        if c["id"] == curie:
            return "local:" + (c.get("section") or "General"), c.get("section") or "General"
    prefix = curie.split(":", 1)[0] if ":" in curie else ""
    return "ext:" + prefix, f"External · {prefix}" if prefix else "External"


def _node(curie: str, doc: dict, info: dict) -> str:
    local = any(c["id"] == curie for c in doc["classes"])
    entry = info.get(curie, {})
    tip = entry.get("label") or curie
    if entry.get("definition"):
        tip += " — " + entry["definition"]
    attrs = [f"label={_q(curie)}", f"tooltip={_q(tip)}"]
    if local:
        attrs.append(f'URL="#{anchor(curie)}"')
    else:
        attrs.append(f'fillcolor="{EXT_FILL}" color="{EXT_BORDER}"')
    return f"  {_node_id(curie)} [{', '.join(attrs)}];"


def _stagger(edges: list[Edge], fan: int) -> list[str]:
    """Invisible edges that spread a wide fan of leaf children over several columns, as
    Graphviz's `unflatten -l` does: a parent with more than `fan` leaf children gets them
    chained in groups, each group one column further from the parent than the last."""
    children: dict[str, list[str]] = {}
    has_children = {e.parent for e in edges}
    for e in edges:
        children.setdefault(e.parent, []).append(e.child)
    out = []
    for parent, kids in children.items():
        leaves = sorted(k for k in kids if k not in has_children)
        if len(leaves) <= fan:
            continue
        columns = -(-len(leaves) // fan)
        for i, leaf in enumerate(leaves):
            step = i % columns
            if step:
                prev = leaves[i - 1]
                out.append(f"  {_node_id(prev)} -> {_node_id(leaf)} [style=invis, weight=0];")
    return out


def to_dot(edges: list[Edge], doc: dict, name: str, rankdir: str = "LR", stagger: int = 0,
           clusters: bool = True, edge_labels: bool = False) -> str:
    """DOT for `edges`: child -> parent with a hollow arrowhead (UML generalisation), or
    domain -> range with the property as the label (`edge_labels`)."""
    info = _info(doc)
    nodes = sorted({e.child for e in edges} | {e.parent for e in edges})
    lines = [
        f"digraph {_q(name)} {{",
        f'  graph [rankdir={rankdir}, fontname="{FONT}", fontsize={FONT_SIZE + 1}, nodesep=0.12, '
        f'ranksep=0.45, newrank=true, bgcolor="transparent", pad=0.1];',
        f'  node [shape=box, style="rounded,filled", fillcolor="{FILL}", color="{BORDER}", '
        f'fontcolor="{TEXT}", fontname="{FONT}", fontsize={FONT_SIZE}, height=0.28, margin="0.08,0.03"];',
        f'  edge [color="{LINE}", arrowsize=0.7, fontname="{FONT}", fontsize={FONT_SIZE - 1}];',
    ]
    if clusters:
        groups: dict[str, tuple[str, list[str]]] = {}
        for n in nodes:
            key, label = _cluster(n, doc)
            groups.setdefault(key, (label, []))[1].append(n)
        if len(groups) == 1:
            groups = {}
        for i, (key, (label, members)) in enumerate(sorted(groups.items(), key=lambda kv: kv[1][0])):
            lines.append(f"  subgraph cluster_{i} {{")
            lines.append(f'    label={_q(label)}; style="rounded,dashed"; color="#9AA9B6"; fontcolor="#4C5F70";')
            lines += ["  " + _node(n, doc, info) for n in members]
            lines.append("  }")
        placed = {n for _, members in groups.values() for n in members}
        lines += [_node(n, doc, info) for n in nodes if n not in placed]
    else:
        lines += [_node(n, doc, info) for n in nodes]
    for e in edges:
        attrs = []
        if edge_labels:
            attrs.append(f"label={_q(e.label)}")
            src, dst = e.child, e.parent
        else:
            attrs.append("arrowhead=empty")
            src, dst = e.child, e.parent
        if e.dashed:
            attrs.append("style=dashed")
        lines.append(f"  {_node_id(src)} -> {_node_id(dst)} [{', '.join(attrs)}];")
    if stagger:
        lines += _stagger(edges, stagger)
    lines.append("}")
    return "\n".join(lines) + "\n"


def subtrees(edges: list[Edge]) -> dict[str, list[Edge]]:
    """The hierarchy split at its roots' children: for each child of a root (a class with no
    parent in `edges`), the edges below it. A class under two such subtrees is in both."""
    parents: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {}
    for e in edges:
        parents.setdefault(e.child, []).append(e.parent)
        children.setdefault(e.parent, []).append(e.child)
    roots = sorted(n for n in children if n not in parents)
    out: dict[str, list[Edge]] = {}
    for root in roots:
        for top in sorted(children[root]):
            seen, stack, part = set(), [top], []
            while stack:
                n = stack.pop()
                if n in seen:
                    continue
                seen.add(n)
                for k in children.get(n, []):
                    part.append(Edge(k, n, any(e.dashed for e in edges if e.child == k and e.parent == n)))
                    stack.append(k)
            part.append(Edge(top, root))
            out[f"{root} › {top}"] = part
    return out


# --------------------------------------------------------------------------- rendering
def graphviz() -> str | None:
    """The `dot` to render with: $GRAPHVIZ_DOT, else the newest on PATH."""
    import os
    exe = os.environ.get("GRAPHVIZ_DOT") or shutil.which("dot")
    return exe


def render_svg(dot: str, exe: str | None = None) -> str:
    """SVG from DOT, by Graphviz's `dot`, without the XML prolog, ready to inline."""
    exe = exe or graphviz()
    if not exe:
        raise RuntimeError("Graphviz's dot was not found: set GRAPHVIZ_DOT or put dot on PATH")
    r = subprocess.run([exe, "-Tsvg"], input=dot.encode("utf-8"), capture_output=True, check=True)
    svg = r.stdout.decode("utf-8")
    return svg[svg.index("<svg"):]


def svg_size(svg: str) -> tuple[float, float]:
    """The drawing's width and height in points, from its viewBox."""
    m = re.search(r'viewBox="([-\d.]+) ([-\d.]+) ([\d.]+) ([\d.]+)"', svg)
    return (float(m.group(3)), float(m.group(4))) if m else (0.0, 0.0)


def overview_dots(doc: dict) -> dict[str, str]:
    """The page's three overview diagrams as DOT, keyed by the element id each replaces: the
    local hierarchy and the alignment with external terms, laid out left to right from the
    most general class, and the object properties, domain to range. A diagram with no edges
    is left out, and the page says so in words as before."""
    sets = {
        "diagram-local-hierarchy": (hierarchy_edges(doc, local=True), "RL", False),
        "diagram-external-alignment": (hierarchy_edges(doc, local=False), "RL", False),
        "diagram-properties": (property_edges(doc), "LR", True),
    }
    return {key: to_dot(edges, doc, key, rankdir=rankdir, edge_labels=labels)
            for key, (edges, rankdir, labels) in sets.items() if edges}


def overview_svgs(doc: dict, exe: str | None = None) -> dict[str, str]:
    """`overview_dots`, rendered to inline SVG by Graphviz."""
    exe = exe or graphviz()
    out = {}
    for key, dot in overview_dots(doc).items():
        svg = render_svg(dot, exe)
        # The page sizes the drawing; Graphviz's width and height in points would fix it.
        out[key] = re.sub(r'<svg width="[^"]*" height="[^"]*"', "<svg", svg, count=1)
    return out


def legible_at(svg: str, width_px: float = 900.0, font_pt: float = FONT_SIZE) -> float:
    """The labels' height in CSS pixels when the whole drawing is fitted to `width_px`, at
    most its natural size (1 pt of SVG to 1.333 px)."""
    w, _ = svg_size(svg)
    if not w:
        return 0.0
    natural = font_pt * 4 / 3
    return min(natural, font_pt * width_px / w)
