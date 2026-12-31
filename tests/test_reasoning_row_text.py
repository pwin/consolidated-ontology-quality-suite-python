"""HermiT's REA-020 to REA-022 rows read as the same checks as the default reasoner's.

The default, SemOps System's OWL 2 reasoning, reports these three with the registry's title and
remediation. The rows `external_backend.py` builds for HermiT and Pellet used to spell their own,
written when HermiT was the default, and kept the old wording after the registry moved on
(pwin/SemopsSystem#188): a report could carry two titles for one check.
"""
import json

import pytest

from ontology_suite import config
from ontology_suite.reasoning.backends import external_backend

REGISTRY = {c["id"]: c for c in json.loads(config.DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8"))["checks"]}


@pytest.mark.parametrize("row", [
    external_backend.unavailable_row("hermit", "no Java"),
    external_backend._inconsistent_ontology_row("hermit"),
], ids=["REA-022", "REA-020"])
def test_a_hermit_row_takes_the_registry_s_text(row):
    entry = REGISTRY[row.check_id]
    assert row.title == entry["title"]
    assert row.remediation == entry["remediation"]


def test_the_registry_text_names_no_external_reasoner_as_the_only_source():
    for check_id in ("REA-020", "REA-021", "REA-022"):
        assert "external DL reasoner" not in REGISTRY[check_id]["title"]
