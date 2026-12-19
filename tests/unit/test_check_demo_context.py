# Copyright (c) 2026 Kenneth Stott
# Canary: 185b39e7-bc89-4a2f-a1ec-8309d59b11e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""REQ-1858 (amended 2026-12-18): scripts/check_demo.py's context check. Every published demo
carries an entity grounded on one of its columns, a document its manifest keeps in its domain and
one of its terms cites, and two metrics on its tables, one naming a term; the check names what is
missing. Its exemptions are one list with reasons, and the demos still short of it a ratchet list
that only shrinks."""

# Requirements: REQ-1858

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]
_NAMED = _REPO / "demo" / "named"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_demo = _script("check_demo")

_CONFIG = {
    "domains": [{"id": "harbor"}],
    "tables": [
        {"table": "customers", "columns": [{"name": "id"}, {"name": "name"}]},
        {"table": "orders", "columns": [{"name": "id"}, {"name": "amount"}]},
    ],
    "glossary_terms": [
        {
            "name": "customer",
            "domains": ["harbor"],
            "entity": {"groundings": [{"table": "customers", "column": "name", "role": "name"}]},
        },
        {"name": "order", "domains": ["harbor"]},
    ],
    "metrics": [
        {"name": "order_count", "expression": "COUNT(orders.id)", "term": "order"},
        {"name": "order_revenue", "expression": "SUM(orders.amount)"},
    ],
}
_MANIFEST = {
    "documents": [{"file": "notes.md", "domains": ["harbor"], "terms": {"customer": "Customers"}}]
}
_MISSING = [
    "no entity grounded on one of the demo's columns (glossary_terms[].entity groundings)",
    "no document documents/documents.yaml keeps in the demo's domain and one of its terms cites",
    "0 metric(s) on the demo's tables; it needs 2",
    "no metric on the demo's tables names one of its terms (metrics[].term)",
]


def _demo(home: Path, config: dict, manifest: dict | None, published: bool = True) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    (home / "demo.yaml").write_text(yaml.safe_dump({"published": published}))
    if manifest is not None:
        (home / "documents").mkdir()
        (home / "documents" / "documents.yaml").write_text(yaml.safe_dump(manifest))
        (home / "documents" / "notes.md").write_text("# Notes\n\n## Customers\n\nWho buys.\n")
    return home


def test_a_demo_with_its_context_misses_nothing(tmp_path):
    assert check_demo.context_missing(_demo(tmp_path / "harbor", _CONFIG, _MANIFEST)) == []


def test_a_demo_without_context_is_told_each_thing_it_misses(tmp_path):
    config = {"domains": [{"id": "harbor"}], "tables": _CONFIG["tables"]}
    assert check_demo.context_missing(_demo(tmp_path / "harbor", config, None)) == _MISSING


def test_context_on_what_is_not_the_demo_s_own_does_not_count(tmp_path):
    """An entity grounded, and metrics written, on a table the demo does not have; a document kept
    in another domain; a metric naming a term the demo does not hold."""
    config = {
        **_CONFIG,
        "glossary_terms": [
            {
                "name": "customer",
                "domains": ["harbor"],
                "entity": {"groundings": [{"table": "clients", "column": "name", "role": "name"}]},
            }
        ],
        "metrics": [
            {"name": "a", "expression": "COUNT(invoices.id)", "term": "customer"},
            {"name": "b", "expression": "SUM(orders.amount)", "term": "order"},
            {"name": "c", "expression": "COUNT(orders.id)"},
        ],
    }
    elsewhere = {"documents": [{**_MANIFEST["documents"][0], "domains": ["sales"]}]}
    assert check_demo.context_missing(_demo(tmp_path / "harbor", config, elsewhere)) == _MISSING[
        :2
    ] + [_MISSING[3]]


def test_a_manifest_naming_a_missing_file_or_an_unknown_term_is_reported(tmp_path):
    manifest = {
        "documents": [
            {"file": "gone.md", "domains": ["harbor"], "terms": {"customer": "Customers"}},
            {"file": "notes.md", "domains": ["harbor"], "terms": {"customer": "x", "vessel": "y"}},
        ]
    }
    assert check_demo.context_missing(_demo(tmp_path / "harbor", _CONFIG, manifest)) == [
        "documents/documents.yaml: gone.md is not beside it",
        "documents/documents.yaml: notes.md: the glossary has no term 'vessel'",
    ]


def test_the_exempt_and_the_unpublished_are_not_checked(tmp_path):
    reasons = dict(check_demo.CONTEXT_EXEMPT)
    assert set(reasons) == {"perf", "reproduce", "testdata", check_demo.UNPUBLISHED}
    assert all(reason.strip() for reason in reasons.values())
    bare = {"domains": [{"id": "x"}]}
    for name in ("perf", "reproduce", "testdata"):
        assert check_demo.check_context(name, _demo(tmp_path / name, bare, None)) == []
    unpublished = _demo(tmp_path / "harbor", bare, None, published=False)
    assert check_demo.check_context("harbor", unpublished, frozenset()) == []
    published = _demo(tmp_path / "quay", bare, None)
    assert check_demo.check_context("quay", published, frozenset()) == _MISSING


def test_the_ratchet_holds_a_short_demo_and_refuses_one_that_has_its_context(tmp_path):
    short = _demo(tmp_path / "quay", {"domains": [{"id": "x"}]}, None)
    assert check_demo.check_context("quay", short, frozenset({"quay"})) == []
    whole = _demo(tmp_path / "harbor", _CONFIG, _MANIFEST)
    assert check_demo.check_context("harbor", whole, frozenset({"harbor"})) == [
        "harbor has its context: take it out of CONTEXT_RATCHET (scripts/check_demo.py)"
    ]


def _demos() -> list[str]:
    return sorted(p.name for p in _NAMED.iterdir() if (p / "config.yaml").is_file())


@pytest.mark.parametrize("name", _demos())
def test_every_named_demo_passes_the_context_check(name):
    """Every published demo has its context, or is in the ratchet still short of it."""
    assert check_demo.check_context(name, _NAMED / name) == []


def test_the_ratchet_and_the_exemptions_name_demos_there_are():
    named = set(_demos())
    exempt = {n for n, _ in check_demo.CONTEXT_EXEMPT if n != check_demo.UNPUBLISHED}
    assert exempt <= named
    assert check_demo.CONTEXT_RATCHET <= named
    assert not check_demo.CONTEXT_RATCHET & exempt


def test_the_context_check_runs_with_the_others():
    assert "context" in check_demo.checks("starthere", _NAMED / "starthere")


def test_starthere_ships_the_pet_store_documents_cited_by_its_terms():
    missing = check_demo.context_missing(_NAMED / "starthere")
    assert not [m for m in missing if "document" in m], missing


def test_starthere_has_all_its_context():
    # REQ-1858 (amended 848209ad4f): the adoption_rate metric names the adoption rate term.
    assert check_demo.context_missing(_NAMED / "starthere") == []


def test_a_demo_shipping_documents_needs_the_release_that_reads_them(tmp_path):
    home = _demo(tmp_path / "harbor", {"domains": [{"id": "harbor"}]}, _MANIFEST)
    assert check_demo.needed_release(home) == "0.1.0a520"
    (home / "demo.yaml").write_text("requires_provisa: 0.1.0a518\n")
    assert check_demo.check_features(home, "0.1.0a518") == [
        "demo.yaml: requires_provisa 0.1.0a518 is older than 0.1.0a520, which document files "
        "shipped with a documents manifest (REQ-1858) needs"
    ]
