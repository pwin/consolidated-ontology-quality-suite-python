"""Regenerates docs/CHECKS.md from ontology_suite/resources/registry.json.

Run after adding/editing any check:  python docs/generate_checks_md.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from ontology_suite import config  # noqa: E402

REGISTRY_PATH = config.DEFAULT_REGISTRY_PATH
OUT_PATH = REPO_ROOT / "docs" / "CHECKS.md"

CATEGORY_TITLES = {
    "structural": "Structural integrity",
    "logical": "Logical cogency",
    "quality": "Quality / documentation",
    "efficiency": "Structural & runtime efficiency",
    "style": "Naming style",
    "data": "Data quality",
    "reasoning": "Reasoning (OWL2 profile & consistency)",
    "conformance": "Ontology conformance (data/sketch vs. declarations)",
    "tarql": "TARQL query consistency (query source, not a graph)",
    "vocabulary": "Vocabulary integrity (closed-world axiom references)",
}

# Declared in the shared registry, implemented in the VS Code extension
# (consolidated_ontology_suite_webapp/src/checks/) and SemOps System's
# `semops check`, not here. Marked because this catalogue is otherwise read
# as a list of what `ontology-quality-suite` runs, and this entry is not.
# REA-005/006 left the set when the reasoning backend moved to HOLOS, whose
# OWL 2 RL report names their contradictions. Kept in step with
# tests/test_check_coverage.py's EXTENSION_ONLY_IDS, which is what fails if
# one of them ever grows an implementation here.
EXTENSION_ONLY = {"VOC-001"}


def main() -> None:
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    by_category = defaultdict(list)
    for check in registry["checks"]:
        by_category[check["category"]].append(check)

    lines = [
        "# Check catalogue",
        "",
        f"Generated from `registry.json` by `docs/generate_checks_md.py` -- "
        f"{len(registry['checks'])} checks across {len(by_category)} categories. "
        "Do not hand-edit; re-run the generator instead.",
        "",
        "`registry.json` is shared data: the same file ships in the VS Code "
        "extension, which loads it at runtime and can be pointed at a checkout "
        "of this repo instead. So it declares every check *any* implementation "
        "produces, and the "
        f"{len(EXTENSION_ONLY)} the CLI cannot run are marked below.",
        "",
        "To add a check of your own, see [`EXTENDING.md`](EXTENDING.md) for the "
        "mechanics and "
        "[`../examples/riverside_library/README.md`]"
        "(../examples/riverside_library/README.md) for a runnable worked "
        "example. Note that the registry declares what a finding is *called*; "
        "it does not decide which checks run -- discovery is filesystem-based, "
        "so a query with no entry here still runs and reports `UNMAPPED`, and "
        "an entry here with no file never fires at all.",
        "",
    ]

    for category, checks in sorted(by_category.items(), key=lambda kv: CATEGORY_TITLES.get(kv[0], kv[0])):
        title = CATEGORY_TITLES.get(category, category.title())
        lines.append(f"## {title} (`{category}`)")
        lines.append("")
        for check in sorted(checks, key=lambda c: c["id"]):
            lines.append(f"### `{check['id']}` -- {check['title']}")
            lines.append("")
            if check["id"] in EXTENSION_ONLY:
                lines.append(
                    "- **Not available in the CLI** -- implemented in the VS Code extension only."
                )
            lines.append(f"- **Default severity:** {check['default_severity']}")
            lines.append(f"- **Metric:** {check['metric']}")
            lines.append(f"- **Description:** {check['description']}")
            lines.append(f"- **Remediation:** {check['remediation']}")
            lines.append(f"- **Cucumber:** {check['cucumber_feature']} / {check['cucumber_scenario']}")
            lines.append("")

    OUT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({len(registry['checks'])} checks)")


if __name__ == "__main__":
    main()
