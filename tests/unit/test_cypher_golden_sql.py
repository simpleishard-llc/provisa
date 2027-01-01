# Copyright (c) 2026 Kenneth Stott
# Canary: f2685139-b100-4edd-9599-6d517beefa70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every Cypher query the repository has compiles to the SQL it compiled to before the graph
compiler was split (REQ-2135).

tests/fixtures/cypher_golden holds each translation captured from 3c3aff532 (scripts/cypher_golden.py):
the unit tests' Cypher, the demo tours', the perf bench's and the UI e2e specs'. Each is parsed
here by the Cypher front end and translated by the back end with the label map and parameters it
was given then, and must produce byte-identical SQL, the same parameter order and the same
graph-variable kinds -- or be refused the same way."""

# Requirements: REQ-2135
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "scripts"))

import cypher_golden  # noqa: E402

_ENTRIES = [
    json.loads(line)
    for name in ("entries.jsonl", "approved.jsonl")
    for line in (cypher_golden.GOLDEN / name).read_text().splitlines()
    if line.strip()
]


def _produced(entry: dict) -> dict:
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    label_map = cypher_golden.load_blob(entry["label_map"])
    params = cypher_golden.load_blob(entry["params"])
    try:
        ast = parse_cypher(entry["cypher"])
        if entry["call"] is not None:
            ast = ast.call_subqueries[entry["call"]].body
        return cypher_golden.rendered(cypher_to_sql(ast, label_map, params))
    except Exception as exc:
        return cypher_golden.refused(exc)


def test_the_corpus_is_every_kind_of_cypher_the_repository_has():
    origins = {e["origin"].split(":", 1)[0].split("#", 1)[0] for e in _ENTRIES}
    assert {"test", "tour", "bench", "e2e"} <= origins
    assert len(_ENTRIES) >= 700


@pytest.mark.parametrize(
    "entry", _ENTRIES, ids=[f"{i}:{e['origin'][:80]}" for i, e in enumerate(_ENTRIES)]
)
def test_the_same_sql_as_before_the_split(entry):
    assert _produced(entry) == entry["expected"]


#: The model each non-test corpus was compiled against.
_MODELS = {
    "bench:perf": "demo/named/perf/config.yaml",
    "e2e": "config/provisa.yaml",
}


# REQ-2163: the label map's SQL-only tables (sql_only_nodes, sql_only_tables) and the relationships
# touching them (sql_only_relationships, sql_only_aliases) came after it too.
_ADDED_AFTER_THE_SPLIT = frozenset(
    {
        "property_types",
        "key_columns",
        "sql_only_nodes",
        "sql_only_tables",
        "sql_only_relationships",
        "sql_only_aliases",
        "unserved",  # REQ-442: the tables a hop is refused at, no nodes
        "role_id",  # REQ-442: the role such a refusal names
        "attribute_types",  # REQ-2176: a junction attribute's registered type
        "number_attributes",  # REQ-2171: a junction attribute declared a number (money)
        "registered",  # REQ-1586: whether a registered relationship row declares the edge
        "directed",  # REQ-2176: a stored edge (only the session's) has one direction
        "identity_column",  # REQ-2176: a stored edge (only the session's) is its own row
        "property_zones",  # REQ-2176: a session date time's zone (only the session's)
        "alias",  # REQ-1385: a table's alias, its model name for SPARQL's IRIs
        "property_aliases",  # REQ-1385: each aliased column's alias, its model name
        "relation_kind",  # REQ-2371: the declaring relationship's kind, read by SPARQL's reasoner
        "source_types",  # REQ-1586: a junction pair's types, cast where not coercible
        "target_types",  # REQ-1586
        "published",  # REQ-040: the name each stored column is published under, which a read writes
        "source_published",  # REQ-040
        "target_published",  # REQ-040
        "memo",  # REQ-2403: what requests keep with the map once built; empty as it is built
    }
) | frozenset(
    # Dropped after the split: labels are case-sensitive (openCypher), so no case-folding index of
    # nodes, domains or tables is built.
    {"_nodes_ci", "_domains_ci", "_nodes_by_table_ci"}
)


def _structure(value):
    """A label map as plain data, compared field by field: it defines no equality of its own."""
    import dataclasses

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        # A field added after the split carries what the split never built (REQ-778: each
        # property's registered type; REQ-2136: a compound key's columns); the comparison is of
        # what the split moved.
        return (
            type(value).__name__,
            {
                f.name: _structure(getattr(value, f.name))
                for f in dataclasses.fields(value)
                if f.name not in _ADDED_AFTER_THE_SPLIT
            },
        )
    if isinstance(value, dict):
        return {k: _structure(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_structure(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(map(repr, value))
    if hasattr(value, "__dict__") and type(value).__module__.startswith("provisa"):
        return (
            type(value).__name__,
            {k: _structure(v) for k, v in vars(value).items() if k not in _ADDED_AFTER_THE_SPLIT},
        )
    return value


_MODEL_MAPS = {}
for _entry in _ENTRIES:
    _origin = _entry["origin"].split("#", 1)[0]
    if not _origin.startswith(("test:", "approved:")):
        _MODEL_MAPS.setdefault(_origin, _entry["label_map"])


# REQ-1586 (amended 2026-11-18): a junction table that registered relationships of its own join
# (Join through keeps its two hops beside the joined relationship) keeps its node and every edge
# into and out of it, where the split's label map dropped it. These are the junction labels each
# model keeps; the comparison leaves them, and the edges that touch them, out.
_KEPT_JUNCTION_LABELS = {
    "tour:sonnets": frozenset({"S__Echo"}),
    "tour:worldcup": frozenset({"W__CountryAlias"}),
}


def _without_labels(value, labels):
    """A _structure with the given node labels, and every edge that touches one, removed."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and "::" in k:
                ends = k.split("::", 1)[1].split("→")
                if any(e in labels for e in ends):
                    continue
            if k in labels:
                continue
            kept = _without_labels(v, labels)
            if kept == [] and v != []:
                continue
            out[k] = kept
        return out
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], dict):
        return (value[0], _without_labels(value[1], labels))
    if isinstance(value, list):
        kept = []
        for v in value:
            if isinstance(v, str) and v in labels:
                continue
            if (
                isinstance(v, tuple)
                and len(v) == 2
                and isinstance(v[1], dict)
                and (v[1].get("source_label") in labels or v[1].get("target_label") in labels)
            ):
                continue
            kept.append(_without_labels(v, labels))
        return kept
    return value


# REQ-194 (dcb6300ba8, 2026-11-21): a relationship field's head noun that neither the supplement,
# the dictionary nor lemminflect knows stays as written, where the split's rule appended "s". These
# are the relationship field names each model renamed so; the comparison expects the new name.
_RENAMED_RELATIONSHIP_FIELDS = {
    "bench:perf": {"placeds": "placed"},
}


def _with_field_names(value, renames):
    """A _structure with each relationship field name in ``renames`` replaced by its new name."""
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], dict):
        fields = {k: _with_field_names(v, renames) for k, v in value[1].items()}
        if value[0] == "RelationshipMapping" and fields.get("field_name") in renames:
            fields["field_name"] = renames[fields["field_name"]]
        return (value[0], fields)
    if isinstance(value, dict):
        return {k: _with_field_names(v, renames) for k, v in value.items()}
    if isinstance(value, list):
        return [_with_field_names(v, renames) for v in value]
    return value


# REQ-2141 (07a8662a16, 2026-12-08): a class term needs a key, so the graphql-demo employees table
# declares id its primary key in the e2e and perf models, where the split's model declared none.
# REQ-2281 (2eaacc3de6, 2026-12-18): the worldcup model keys world_cups on year, the key its
# entity's groundings locate a row by, where the split's model declared none.
# REQ-603 (2027-01-01): the perf model registers id as the key of its pets and users, which a walk
# the relationship guard follows starts from, where the split's model declared none.
# These are the primary keys each model declared so; the comparison expects them.
_KEYS_DECLARED_AFTER_THE_SPLIT = {
    "bench:perf": {"S__Employees": ["id"], "PS__Pets": ["id"], "PS__Users": ["id"]},
    "e2e": {"S__Employees": ["id"]},
    "tour:worldcup": {"W__WorldCups": ["year"]},
}


def _with_pk_columns(value, keys):
    """A _structure with each node label in ``keys`` given its declared primary key columns."""
    name, fields = value
    nodes = {
        label: (node[0], {**node[1], "pk_columns": keys[label]}) if label in keys else node
        for label, node in fields["nodes"].items()
    }
    return (name, {**fields, "nodes": nodes})


# REQ-2130 (2026-12-10): a shipped demo leaves no identity gap, so the perf model declares the
# one-to-one same-entity relationships dim_pet.id -> pets.id (SAME_PET) and orders.order_id ->
# Order.order_id (SAME_ORDER) that the split's model never had. Both pet-store models declare the
# one-to-many animal_breeds.name -> assignments.breed_name (BREED_ASSIGNMENTS), so a query rooted at
# pets reaches the employees responsible for them through the breed. These are the relationships
# each model declared so, as (rel_type, source_label, target_label, source_column, target_column,
# field_name, many); the comparison expects each as an edge and its alias.
_BREED_ASSIGNMENTS = (
    "BREED_ASSIGNMENTS",
    "S__AnimalBreeds",
    "S__Assignments",
    "name",
    "breed_name",
    "assignments",
    True,
)
_RELATIONSHIPS_DECLARED_AFTER_THE_SPLIT = {
    "bench:perf": [
        ("SAME_PET", "PS__DimPet", "PS__Pets", "id", "id", "pet", False),
        ("SAME_ORDER", "PB__Orders", "PB__Order", "order_id", "order_id", "order", False),
        _BREED_ASSIGNMENTS,
    ],
    "e2e": [_BREED_ASSIGNMENTS],
}


def _with_relationships(value, declared):
    """A _structure with each declared relationship added as an edge and as its alias."""
    name, fields = value
    relationships = dict(fields["relationships"])
    aliases = dict(fields["aliases"])
    for rel_type, source, target, source_column, target_column, field_name, many in declared:
        mapping = (
            "RelationshipMapping",
            {
                "rel_type": rel_type,
                "source_label": source,
                "target_label": target,
                "join_source_column": source_column,
                "join_target_column": target_column,
                "field_name": field_name,
                "source_constant": None,
                "source_expr": None,
                "target_expr": None,
                "many": many,
                "via": None,
            },
        )
        relationships[f"{rel_type}::{source}→{target}"] = mapping
        aliases[rel_type] = [*aliases.get(rel_type, []), mapping]
    return (name, {**fields, "relationships": relationships, "aliases": aliases})


# REQ-2475 (2026-12-28): the shelter's staff tables hold the SSN as a column of its own, where the
# captured maps have it inside the contact object. By model, the labels and columns declared since.
_COLUMNS_DECLARED_AFTER_THE_SPLIT = {
    "bench:perf": {"S__Employee": ["ssn"], "S__Employees": ["ssn"]},
    "e2e": {"S__Employee": ["ssn"], "S__Employees": ["ssn"]},
}


def _with_columns(value, columns):
    """A CypherLabelMap _structure whose named nodes hold each column of ``columns`` too, served
    under its own name."""
    name, fields = value
    nodes = dict(fields["nodes"])
    for label, added in columns.items():
        kind, node = nodes[label]
        own = {c: c for c in added}
        nodes[label] = (
            kind,
            {
                **node,
                "properties": {**node["properties"], **own},
                "physical_properties": {**node["physical_properties"], **own},
            },
        )
    return (name, {**fields, "nodes": nodes})


@pytest.mark.parametrize("origin", sorted(_MODEL_MAPS))
def test_each_models_label_map_is_built_as_before_the_split(origin):
    config = _MODELS.get(origin) or f"demo/named/{origin.split(':', 1)[1]}/config.yaml"
    built = _structure(cypher_golden.model_label_map(_REPO / config))
    built = _without_labels(built, _KEPT_JUNCTION_LABELS.get(origin, frozenset()))
    expected = _structure(cypher_golden.load_blob(_MODEL_MAPS[origin]))
    expected = _with_field_names(expected, _RENAMED_RELATIONSHIP_FIELDS.get(origin, {}))
    expected = _with_pk_columns(expected, _KEYS_DECLARED_AFTER_THE_SPLIT.get(origin, {}))
    expected = _with_relationships(
        expected, _RELATIONSHIPS_DECLARED_AFTER_THE_SPLIT.get(origin, [])
    )
    expected = _with_columns(expected, _COLUMNS_DECLARED_AFTER_THE_SPLIT.get(origin, {}))
    assert built == expected
