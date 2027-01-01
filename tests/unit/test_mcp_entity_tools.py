# Copyright (c) 2026 Kenneth Stott
# Canary: c597151f-e336-4be6-a557-2a7df9462795
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): the MCP server's entity tools.

Every hub, link and edge row a tool returns is read through the governed pipeline as the caller
(here a recorded stand-in for it); the link and edge tables of a domain the caller cannot read are
read as the system only to count them, and never reach the answer by value."""

# Requirements: REQ-2281, REQ-2372

from __future__ import annotations

import contextlib
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from provisa.api.mcp import entity_tools
from provisa.entities.graph import EdgeType
from provisa.entities.model import Entity
from provisa.entities.weights import NameWeight, explain
from tests.role_state import RoleState

pytestmark = pytest.mark.asyncio

_A1, _B2, _C3, _X9 = "key-a1", "key-b2", "key-c3", "key-x9"
_PARENT_OF = EdgeType("PARENT_OF", "lei", "lei", hierarchical=True)


class _Acquire:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


def _state():
    return RoleState(
        contexts={"analyst": object()},
        roles={"analyst": {"id": "analyst"}},
        model_db=SimpleNamespace(acquire=_Acquire),
    )


def _request():
    identity = SimpleNamespace(user_id="ana", roles=["analyst"], acting_roles=["analyst"])
    return SimpleNamespace(
        headers={},
        state=SimpleNamespace(identity=identity, active_org_id="acme", role="analyst"),
    )


class _Governed:
    """The governed pipeline as the caller: answers each statement from ``answers`` (the first
    whose marker the statement contains) and records every statement."""

    def __init__(self, answers: list[tuple[str, list[tuple]]]):
        self.answers = answers
        self.statements: list[str] = []

    async def __call__(self, sql: str, role: str) -> list[tuple]:
        assert role == "analyst"
        self.statements.append(sql)
        for marker, rows in self.answers:
            if marker in sql:
                return rows
        return []


class _SystemStore:
    """The entity store read as the system: ``tables`` by (schema, table), each a list of rows
    the statement filters by the keys it names."""

    matches_fuzzy = True

    def __init__(self, rows_by_ref: dict[str, list[tuple]]):
        self.rows_by_ref = rows_by_ref
        self.reads: list[str] = []

    async def exists(self, table) -> bool:
        return self.ref(table) in self.rows_by_ref

    def ref(self, table) -> str:
        return self.table(table.schema_name, table.table_name).sql(dialect="postgres")

    def table(self, schema_name: str, table_name: str):
        from sqlglot import exp

        return exp.table_(table_name, db=schema_name, quoted=True)

    def node(self, table):
        return self.table(table.schema_name, table.table_name)

    async def read(self, statement) -> list[tuple]:
        sql = statement.sql(dialect="postgres")
        self.reads.append(sql)
        [ref] = [r for r in self.rows_by_ref if r in sql]
        rows = self.rows_by_ref[ref]
        if sql.startswith("SELECT COUNT(*)"):
            return [(sum(1 for r in rows if f"'{r[0]}'" in sql),)]
        return [r for r in rows if f"'{r[0]}'" in sql or f"'{r[2]}'" in sql]


def _stored(kind: str, domain_id: str) -> str:
    """Domain ``domain_id``'s link or edge view (REQ-2281, amended 2026-12-01: a registered view)
    as the system store's read names its stored table."""
    from provisa.entities.served import entity_view

    view = entity_view(kind, domain_id)
    return f'"{view.schema_name}"."{view.table_name}"'


def _readers(allowed: frozenset[str] | None):
    return (
        patch("provisa.api.admin.entities_router._require_reader"),
        patch("provisa.api.admin.capabilities.allowed_domains_request", return_value=allowed),
    )


# --- resolve_entity ---------------------------------------------------------------------------


def _lei(**kw) -> Entity:
    return Entity(name="lei", name_rules=("trim", "lowercase"), **kw)


def _normalizer(by_rules: dict[tuple[str, ...], str]):
    """``store._normalized`` answering each value by the rules it is normalized with."""

    async def normalized(_conn, rules: list[str], _value: str) -> str:
        return by_rules[tuple(rules)]

    return normalized


#: REQ-2372: the weights of the names the CRM's rows hold, as a refresh wrote them.
_WEIGHTS = {
    "acme ltd": NameWeight("acme ltd", 2, 8, 0.25, 0.9, 0, math.log2(0.9 / 0.25), 0.9 / 1.15, True)
}


async def _resolve(
    governed, entity: Entity, normalized: str | dict, weights=None, reads_aliases=True, **kw
):
    by_rules = normalized if isinstance(normalized, dict) else {entity.name_rules: normalized}
    reader, allowed = _readers(frozenset({"crm"}))
    held = _WEIGHTS if weights is None else weights

    async def name_weights(name, domains, names):
        # Only the domains the caller reaches are read.
        assert (name, domains) == ("lei", ["crm"])
        return {n: held[n] for n in names if n in held}

    async def kept_reads(_conn, role):
        # The caller reads every name of the entity as it is: a weight is counted over every
        # domain feeding it.
        assert role == "analyst"
        return SimpleNamespace(
            entity=lambda entity, _roles: entity == "lei",
            aliases=lambda entity: entity == "lei" and reads_aliases,
            approved=AsyncMock(),
        )

    sources = [{"domain_id": "crm"}, {"domain_id": "hr"}]
    with (
        reader,
        allowed,
        patch("provisa.entities.store.entity_for_build", new=AsyncMock(return_value=entity)),
        patch("provisa.entities.store._normalized", new=_normalizer(by_rules)),
        patch("provisa.entities.groundings.entity_sources", new=AsyncMock(return_value=sources)),
        patch("provisa.api._entity_tables.name_weights", new=name_weights),
        patch("provisa.api._entity_admission.kept_reads", new=kept_reads),
        patch.object(entity_tools, "_governed", new=governed),
    ):
        return await entity_tools.resolve_entity(_state(), "analyst", _request(), "lei", **kw)


async def test_resolve_entity_reads_the_hub_row_holding_the_name_as_the_caller():
    governed = _Governed([("entities.lei", [(_A1, "Acme Ltd", 1)])])
    answer = await _resolve(governed, _lei(), "acme ltd", value=" Acme Ltd ")
    assert answer == {
        "entity": "lei",
        "value": " Acme Ltd ",
        "normalized": "acme ltd",
        "matches": [
            {
                "hub_key": _A1,
                "display_name": "Acme Ltd",
                "score": 1.0,
                "matched": "acme ltd",
                "explanation": explain("acme ltd", "acme ltd", _WEIGHTS["acme ltd"]),
            }
        ],
    }
    [sql] = governed.statements
    # The hub row is found by its values (its names), never by a column the hub does not have.
    assert "entities.lei__values" in sql and "v.value = 'acme ltd'" in sql
    assert "v.role = 'name'" in sql
    assert "h.excluded = FALSE" in sql and "h.retired = FALSE" in sql
    assert "levenshtein" not in sql and "canonical_value" not in sql


async def test_resolve_entity_matches_an_identifier_by_its_kinds_rules():
    entity = _lei(identifier_rules={"lei": ("trim", "uppercase")})
    governed = _Governed([("entities.lei", [(_A1, "Acme Ltd", 1)])])
    answer = await _resolve(
        governed,
        entity,
        {entity.name_rules: "5493001", ("trim", "uppercase"): "5493001KJTIIGC8Y1R12"},
        value=" 5493001kjtiigc8y1r12 ",
        kind="lei",
    )
    assert answer["normalized"] == "5493001KJTIIGC8Y1R12" and answer["kind"] == "lei"
    # An identifier matches exactly: no name band explains it.
    assert "explanation" not in answer["matches"][0]
    [sql] = governed.statements
    assert "v.role = 'identifier'" in sql and "v.key_space = 'lei'" in sql
    assert "v.value = '5493001KJTIIGC8Y1R12'" in sql


async def test_resolve_entity_refuses_an_identifier_kind_without_rules():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="no normalization rules"):
        await _resolve(_Governed([]), _lei(), "x", value="X", kind="duns")


async def test_resolve_entity_refuses_similarity_for_an_identifier():
    entity = _lei(identifier_rules={"lei": ("trim",)})
    with pytest.raises(ValueError, match="exactly"):
        await _resolve(_Governed([]), entity, "x", value="X", kind="lei", min_score=0.5)


async def test_resolve_entity_maps_an_alias_to_the_name_it_stands_for():
    governed = _Governed([])
    await _resolve(governed, _lei(aliases={"alpha": "acme ltd"}), "alpha", value="Alpha")
    # REQ-2281 (amended 2026-12-14): the name it stands for is shown to a role reading every source
    # it may be of; to another, the value resolves by its own column's.
    stands_for, itself = governed.statements
    assert "v.value = 'acme ltd'" in stands_for and "v.value = 'alpha'" in itself


async def test_resolve_entity_reads_an_alias_once_where_its_name_is_found():
    governed = _Governed([("entities.lei", [(_A1, "Acme Ltd", 1)])])
    answer = await _resolve(governed, _lei(aliases={"alpha": "acme ltd"}), "alpha", value="Alpha")
    assert answer["matches"][0]["matched"] == "acme ltd" and len(governed.statements) == 1


async def test_resolve_entity_matches_nothing_for_a_negative_alias():
    governed = _Governed([])
    answer = await _resolve(governed, _lei(negative_aliases=frozenset({"n/a"})), "n/a", value="N/A")
    assert answer["matches"] == [] and answer["negative_alias"] is True
    assert governed.statements == []


async def test_resolve_entity_names_no_negative_alias_to_a_role_not_shown_the_aliases():
    negative = _lei(negative_aliases=frozenset({"n/a"}))
    answer = await _resolve(_Governed([]), negative, "n/a", value="N/A", reads_aliases=False)
    assert answer["matches"] == [] and "negative_alias" not in answer


async def test_resolve_entity_below_one_scores_names_by_similarity():
    governed = _Governed([("entities.lei", [(_A1, "Acme Ltd", 0.5, "acme ltd")])])
    with patch(
        "provisa.api._entity_tables.entity_store", return_value=SimpleNamespace(matches_fuzzy=True)
    ):
        answer = await _resolve(governed, _lei(), "acme", value="Acme", min_score=0.5)
    told = explain("acme", "acme ltd", _WEIGHTS["acme ltd"])
    assert answer["matches"] == [
        {
            "hub_key": _A1,
            "display_name": "Acme Ltd",
            "score": 0.5,
            "matched": "acme ltd",
            "explanation": told,
        }
    ]
    # REQ-2372: 1 - 4/8 is the far band, a twentieth of m, against the hub name's frequency.
    assert (told["band"], told["similarity"]) == ("far", 0.5)
    assert told["score"] == pytest.approx(0.045 / (0.045 + 0.25))
    [sql] = governed.statements
    assert "levenshtein(v.value, 'acme')" in sql.lower() and "score >= 0.5" in sql
    assert "rn = 1" in sql
    assert "v.role = 'name'" in sql


async def test_resolve_entity_explains_nothing_for_a_name_no_readable_domain_weighs():
    governed = _Governed([("entities.lei", [(_A1, "Acme Ltd", 1)])])
    answer = await _resolve(governed, _lei(), "acme ltd", weights={}, value="Acme Ltd")
    assert answer["matches"][0]["explanation"] is None


async def test_resolve_entity_refuses_similarity_on_an_engine_without_edit_distance():
    from provisa.entities.runner import FuzzyMatchUnavailable

    with (
        patch(
            "provisa.api._entity_tables.entity_store",
            return_value=SimpleNamespace(matches_fuzzy=False),
        ),
        pytest.raises(FuzzyMatchUnavailable, match="lei"),
    ):
        await _resolve(_Governed([]), _lei(), "a7", value="A7", min_score=0.5)


@pytest.mark.parametrize("bad", [0, -0.1, 1.5, True])
async def test_resolve_entity_refuses_a_score_outside_zero_to_one(bad):
    with pytest.raises(ValueError, match="min_score"):
        await _resolve(_Governed([]), _lei(), "a1", value="A1", min_score=bad)


async def test_resolve_entity_refuses_a_caller_outside_the_entities_domain():
    from provisa.api.errors import ApiError

    request = _request()
    with (
        patch(
            "provisa.api.admin.capabilities.allowed_domains_request",
            return_value=frozenset({"gleif"}),
        ),
        patch("provisa.api.admin.entities_router.require_active_org_id"),
        pytest.raises(ApiError, match="entities"),
    ):
        await entity_tools.resolve_entity(_state(), "analyst", request, "lei", "A1")


# --- entity_references ------------------------------------------------------------------------


def _link_row(entity, hub_key, table, raw, *, role="name", match="exact"):
    """A link-table row (``build.LINK_COLUMNS``): 15 columns."""
    return (
        entity,
        hub_key,
        f"{table}.lei",
        table,
        "lei",
        raw,
        raw.lower(),
        role,
        None,
        "row",
        1.0,
        match,
        "mention" if match == "mention" else "name",
        None,
        "2026-12-01 00:00:00",
    )


class _LinkStore(_SystemStore):
    """A system read of link tables holding :func:`_link_row` rows: a count answers the rows of the
    hub key named, as the statement's own predicate selects them."""

    async def read(self, statement) -> list[tuple]:
        import duckdb

        from provisa.entities.build import LINK_COLUMNS

        sql = statement.sql(dialect="postgres")
        self.reads.append(sql)
        [ref] = [r for r in self.rows_by_ref if r in sql]
        db = duckdb.connect()
        db.execute(f"CREATE TABLE t ({', '.join(f'{n} {k}' for n, k in LINK_COLUMNS)})")
        for row in self.rows_by_ref[ref]:
            db.execute(f"INSERT INTO t VALUES ({', '.join('?' * len(row))})", list(row))
        return db.execute(sql.replace(ref, "t")).fetchall()


_CRM_LINKS = [
    _link_row("lei", _A1, "accounts", "CRM-A1"),
    _link_row("lei", _B2, "accounts", "CRM-B2"),
    # An attribute or an unmatched row is no reference, and is not counted as one.
    _link_row("lei", _A1, "accounts", "London", role="attribute"),
    _link_row("lei", _A1, "accounts", "CRM-A1?", match="unmatched"),
    # A text mention of A1 in the CRM's notes (REQ-2282) is counted as one.
    _link_row("text:entity:lei", _A1, "notes", "Acme called", role="mention", match="mention"),
]


async def _references(allowed, disclosure: str = "count"):
    governed = _Governed(
        [
            (
                "text:entity:lei",
                [("filings", "body", "Acme Ltd filed its accounts", "acme ltd", 0.9)],
            ),
            (
                "gleif.gleif_entity_links",
                [
                    ("level1", "lei", "A1", _A1, 1.0, "identifier", "lei"),
                    ("level1", "lei", "a1 ", _A1, 1.0, "name", None),
                ],
            ),
        ]
    )
    system = _LinkStore(
        {
            _stored("links", "crm"): _CRM_LINKS,
            _stored("links", "gleif"): [_link_row("lei", _A1, "level1", "A1")],
        }
    )
    reader, allowed_patch = _readers(allowed)
    with (
        reader,
        allowed_patch,
        patch(
            "provisa.entities.store.get_entity",
            new=AsyncMock(return_value={"name": "lei", "disclosure": disclosure}),
        ),
        patch.object(entity_tools, "_built", return_value={"gleif", "crm"}),
        patch("provisa.api.admin.entities_router._input_judge", return_value=lambda d, t, c: True),
        patch("provisa.api._entity_tables.entity_store", return_value=system),
        patch.object(entity_tools, "_governed", new=governed),
        # REQ-2375: why each row belongs is tests/unit/test_entity_record_router.py's.
        patch(
            "provisa.api.admin.entity_record_router.why_rows", new=AsyncMock(return_value=([], []))
        ),
        patch("provisa.entities.groundings.entity_sources", new=AsyncMock(return_value=[])),
    ):
        answer = await entity_tools.entity_references(_state(), "analyst", _request(), "lei", _A1)
    return answer, governed, system


async def test_entity_references_groups_the_readable_links_and_counts_the_rest():
    answer, governed, system = await _references(frozenset({"entities", "gleif"}))
    assert answer["references"] == {
        "gleif": {
            "level1": {
                # REQ-2281 (amended 2026-12-04): each with the rung that resolved it.
                "lei": [
                    {
                        "raw_value": "A1",
                        "score": 1.0,
                        "rung": "identifier",
                        "rung_key_space": "lei",
                    },
                    {"raw_value": "a1 ", "score": 1.0, "rung": "name", "rung_key_space": None},
                ]
            }
        }
    }
    # CRM's link of A1 and its text mention of A1; its attribute and unmatched rows are no
    # references, and its link of B2 is another hub row's.
    assert answer["hidden_count"] == 2
    # The readable domain is read as the caller, for this hub key alone, by its domain's name.
    link_reads = [s for s in governed.statements if "text:entity:" not in s]
    [sql] = link_reads
    assert "gleif.gleif_entity_links" in sql and f"hub_key = '{_A1}'" in sql
    assert all("crm" not in s for s in governed.statements)
    assert [r for r in system.reads if r.startswith("SELECT COUNT(*)")] == system.reads
    assert "CRM-A1" not in str(answer) and "Acme called" not in str(answer)


async def test_entity_references_carries_the_hub_keys_text_mentions():
    answer, governed, _ = await _references(frozenset({"entities", "gleif"}))
    assert answer["mentions"] == {
        "gleif": {
            "filings": {
                "body": [
                    {"text": "Acme Ltd filed its accounts", "matched": "acme ltd", "score": 0.9}
                ]
            }
        }
    }
    [sql] = [s for s in governed.statements if "text:entity:" in s]
    assert "entity = 'text:entity:lei'" in sql and f"hub_key = '{_A1}'" in sql
    assert "gleif.gleif_entity_links" in sql


async def test_a_caller_without_a_domain_sees_its_references_as_a_count_not_values():
    answer, governed, _ = await _references(frozenset({"entities"}))
    assert answer["references"] == {} and answer["mentions"] == {}
    assert answer["hidden_count"] == 3
    assert governed.statements == []
    assert "CRM-A1" not in str(answer) and "level1" not in str(answer)


async def test_entity_references_hidden_disclosure_hides_the_count():
    answer, _, system = await _references(frozenset({"entities"}), disclosure="hidden")
    assert answer["hidden_count"] is None and answer["references"] == {}
    assert system.reads == []


# --- entity_neighbors -------------------------------------------------------------------------


async def _neighbors(allowed, disclosure: str = "count", **kw):
    governed = _Governed(
        [
            (
                "gleif.gleif_entity_edges",
                [(_B2, "PARENT_OF", _A1, 1.0, "level2"), (_C3, "PARENT_OF", _B2, 0.9, "level2")],
            ),
            ("entities.lei", [(_B2, "B2"), (_C3, "C3")]),
        ]
    )

    async def edges(sql: str, role: str) -> list[tuple]:
        # The governed edge read answers only the edges touching the keys it names.
        rows = await governed(sql, role)
        if "entity_edges" not in sql:
            return rows
        return [r for r in rows if f"'{r[0]}'" in sql or f"'{r[2]}'" in sql]

    system = _SystemStore(
        {
            _stored("edges", "crm"): [(_X9, "PARENT_OF", _A1)],
            _stored("edges", "gleif"): [(_B2, "PARENT_OF", _A1), (_C3, "PARENT_OF", _B2)],
        }
    )
    reader, allowed_patch = _readers(allowed)
    with (
        reader,
        allowed_patch,
        patch(
            "provisa.entities.store.get_entity",
            new=AsyncMock(return_value={"name": "lei", "disclosure": disclosure}),
        ),
        patch("provisa.entities.mention_edges.in_force", new=AsyncMock(return_value=[_PARENT_OF])),
        patch.object(entity_tools, "_built", return_value={"gleif", "crm"}),
        patch("provisa.api._entity_tables.entity_store", return_value=system),
        patch.object(entity_tools, "_governed", new=edges),
    ):
        answer = await entity_tools.entity_neighbors(
            _state(), "analyst", _request(), "lei", _A1, **kw
        )
    return answer, governed, system


async def test_entity_neighbors_walks_with_path_confidence_and_counts_hidden_edges():
    answer, governed, _ = await _neighbors(frozenset({"entities", "gleif"}), depth=2)
    assert [(n["hub_key"], n["display_name"], n["depth"]) for n in answer["neighbors"]] == [
        (_B2, "B2", 1),
        (_C3, "C3", 2),
    ]
    b2, c3 = answer["neighbors"]
    assert b2["confidence"] == 1.0 and c3["confidence"] == pytest.approx(0.9)
    # Walked backward along PARENT_OF: B2 is A1's parent, C3 is B2's. Inverse names are retired
    # (REQ-2281, 06a9b8609d): the step names the type and the way it was walked.
    assert [(s["from_key"], s["rel"], s["direction"], s["to_key"]) for s in c3["path"]] == [
        (_A1, "PARENT_OF", "in", _B2),
        (_B2, "PARENT_OF", "in", _C3),
    ]
    assert answer["hidden_edges"] == 1
    assert all("crm" not in s for s in governed.statements)
    assert _X9 not in str(answer)


async def test_entity_neighbors_puts_a_mentioned_record_under_the_entity_whose_hub_holds_it():
    # REQ-2281 rule 13: a document mentions records of several entities under the one type
    # MENTIONS, and an edge names its ends by hub key alone.
    types_in_force = [
        EdgeType("MENTIONS", "report", "person"),
        EdgeType("MENTIONS", "report", "lei"),
    ]
    governed = _Governed(
        [
            ("gleif.gleif_entity_edges", [(_X9, "MENTIONS", _B2, 0.9, "reports")]),
            ("entities.lei", [(_B2, "B2")]),
            ("entities.person", []),
        ]
    )
    reader, allowed_patch = _readers(frozenset({"entities", "gleif"}))
    with (
        reader,
        allowed_patch,
        patch(
            "provisa.entities.store.get_entity",
            new=AsyncMock(return_value={"name": "report", "disclosure": "count"}),
        ),
        patch(
            "provisa.entities.mention_edges.in_force", new=AsyncMock(return_value=types_in_force)
        ),
        patch.object(entity_tools, "_built", return_value={"gleif"}),
        patch(
            "provisa.api._entity_tables.entity_store",
            return_value=_SystemStore({_stored("edges", "gleif"): [(_X9, "MENTIONS", _B2)]}),
        ),
        patch.object(entity_tools, "_governed", new=governed),
    ):
        answer = await entity_tools.entity_neighbors(
            _state(), "analyst", _request(), "report", _X9, depth=1
        )
    assert [(n["entity"], n["hub_key"], n["display_name"]) for n in answer["neighbors"]] == [
        ("lei", _B2, "B2")
    ]


async def test_entity_neighbors_stops_at_the_given_depth():
    answer, _, _ = await _neighbors(frozenset({"entities", "gleif"}))
    assert [n["hub_key"] for n in answer["neighbors"]] == [_B2]


async def test_entity_neighbors_drops_a_path_below_min_score():
    answer, _, _ = await _neighbors(frozenset({"entities", "gleif"}), depth=2, min_score=0.95)
    assert [n["hub_key"] for n in answer["neighbors"]] == [_B2]


async def test_entity_neighbors_walks_one_type_by_its_name_both_ways():
    # REQ-2281 rule 3: a type is walked by its one name either way (inverse names retired by
    # 06a9b8609d, so CHILD_OF names no type).
    walked, _, _ = await _neighbors(frozenset({"entities", "gleif"}), rel_type="PARENT_OF")
    assert [n["hub_key"] for n in walked["neighbors"]] == [_B2]


async def test_a_caller_without_the_edges_domain_sees_counts_not_neighbors():
    answer, governed, _ = await _neighbors(frozenset({"entities"}), depth=2)
    assert answer["neighbors"] == [] and answer["hidden_edges"] == 2
    assert governed.statements == []


async def test_entity_neighbors_hidden_disclosure_hides_the_hidden_edge_count():
    answer, _, system = await _neighbors(frozenset({"entities"}), disclosure="hidden", depth=2)
    assert answer["neighbors"] == [] and answer["hidden_edges"] is None
    assert system.reads == []


async def test_entity_neighbors_refuses_a_type_not_on_the_list():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="no relationship type"):
        await _neighbors(None, rel_type="OWNS")


async def test_entity_neighbors_refuses_a_depth_below_one():
    with pytest.raises(ValueError, match="depth"):
        await _neighbors(None, depth=0)


# --- list_entities and describe_entity --------------------------------------------------------

_LISTED = {
    "name": "lei",
    "term_id": 7,
    "definition": "A Legal Entity Identifier",
    "normalization": {"name": ["trim"]},
    "canonical": [],
    "closed": False,
    "disclosure": "count",
    "survivorship": "preferred_source",
    "fuzzy_threshold": None,
    "owner": "steward",
    "created_at": None,
    "scan": {"state": "built"},
    "sources": [
        {
            "domain_id": "gleif",
            "table_id": 1,
            "table_name": "level1",
            "column_name": "lei",
            "term_id": 7,
            "role": "identifier",
            "key_space": "lei",
            "survivorship": None,
        }
    ],
    "hidden_sources": 1,
    "text_type": None,
}


@contextlib.contextmanager
def _stated(*types: EdgeType, unread: tuple[str, ...] = ()):
    """``types`` in force, each stated by one column of a table of its own; the caller is served
    every such column but those stating ``unread``."""
    rows = [
        {
            "edge_type": t.name,
            "from_entity": t.from_entity,
            "to_entity": t.to_entity,
            "table_id": i,
            "stated_columns": ("ref",),
        }
        for i, t in enumerate(types)
    ]
    hidden = {r["table_id"] for r in rows if r["edge_type"] in unread}
    reader = SimpleNamespace(column=lambda table_id, column: table_id not in hidden)
    with (
        patch("provisa.entities.mention_edges.in_force", new=AsyncMock(return_value=list(types))),
        patch("provisa.entities.mention_edges.stating", new=AsyncMock(return_value=rows)),
        patch("provisa.api.admin.read_rights.reader_for_request", return_value=reader),
    ):
        yield


async def test_a_relationship_type_the_caller_reads_no_edge_of_is_not_listed():
    owns = EdgeType("OWNS", "lei", "lei")
    listed = AsyncMock(return_value={"can_create": False, "entities": [_LISTED]})
    with (
        patch("provisa.api.admin.entities_router.list_entities", new=listed),
        _stated(_PARENT_OF, owns, unread=("OWNS",)),
    ):
        answer = await entity_tools.list_entities(_state(), "analyst", _request())
    assert [t["name"] for t in answer["entities"][0]["relationship_types"]] == ["PARENT_OF"]


async def test_list_entities_carries_definitions_rules_and_relationship_types():
    other = EdgeType("SUPPLIES", "duns", "duns")
    with (
        patch(
            "provisa.api.admin.entities_router.list_entities",
            new=AsyncMock(return_value={"can_create": False, "entities": [_LISTED]}),
        ),
        _stated(_PARENT_OF, other),
    ):
        answer = await entity_tools.list_entities(_state(), "analyst", _request())
    [lei] = answer["entities"]
    assert lei["definition"] == "A Legal Entity Identifier"
    assert lei["term_id"] == 7 and lei["normalization"] == {"name": ["trim"]}
    assert lei["sources"] == _LISTED["sources"] and lei["hidden_sources"] == 1
    assert [t["name"] for t in lei["relationship_types"]] == ["PARENT_OF"]
    assert lei["relationship_types"][0]["hierarchical"] is True
    assert "scan" not in lei


async def test_describe_entity_adds_its_relationship_types():
    found = {
        **_LISTED,
        "can_edit": False,
        "aliases": [],
        "exclusions": [],
        "groundings": [{"table_id": 1, "column_name": "lei", "role": "identifier"}],
        "hidden_groundings": 0,
    }
    with (
        patch(
            "provisa.api.admin.entities_router.get_entity", new=AsyncMock(return_value=found)
        ) as get,
        _stated(_PARENT_OF),
    ):
        answer = await entity_tools.describe_entity(_state(), "analyst", _request(), "lei")
    assert get.await_args.args[1] == "lei"
    assert answer["aliases"] == [] and answer["exclusions"] == []
    assert answer["groundings"] == found["groundings"]
    assert [t["name"] for t in answer["relationship_types"]] == ["PARENT_OF"]
    assert "can_edit" not in answer and "scan" not in answer


# --- the requests -----------------------------------------------------------------------------


async def test_request_entity_exclusion_raises_a_request_and_excludes_nothing():
    raise_request = AsyncMock(return_value=41)
    reader, allowed = _readers(None)
    with (
        reader,
        allowed,
        patch("provisa.entities.store.get_entity", new=AsyncMock(return_value={"name": "lei"})),
        patch("provisa.entities.store.exclude", new=AsyncMock()) as exclude,
        patch("provisa.api.admin.request_queue.raise_request", new=raise_request),
    ):
        answer = await entity_tools.request_entity_exclusion(
            _state(),
            "analyst",
            _request(),
            "lei",
            _A1,
            " wrong match ",
            domain_id="gleif",
            table_name="level1",
            column_name="lei",
            raw_value="A1",
            requested_by="ana",
        )
    assert answer["request_id"] == 41 and answer["status"] == "pending"
    exclude.assert_not_awaited()
    (_conn, kind, payload, by), _ = raise_request.await_args
    assert kind == "entity_exclusion" and by == "ana"
    assert payload == {
        "entity": "lei",
        "hub_key": _A1,
        "domain_id": "gleif",
        "table_name": "level1",
        "column_name": "lei",
        "raw_value": "A1",
        "reason": "wrong match",
    }


async def test_request_entity_exclusion_refuses_a_partly_named_link():
    reader, allowed = _readers(None)
    with reader, allowed, pytest.raises(ValueError, match="together"):
        await entity_tools.request_entity_exclusion(
            _state(),
            "analyst",
            _request(),
            "lei",
            _A1,
            "why",
            domain_id="gleif",
            requested_by="ana",
        )


async def test_request_entity_exclusion_of_a_link_in_an_unreadable_domain_is_refused():
    from provisa.api.errors import ApiError

    reader, allowed = _readers(frozenset({"entities"}))
    with reader, allowed, pytest.raises(ApiError, match="crm"):
        await entity_tools.request_entity_exclusion(
            _state(),
            "analyst",
            _request(),
            "lei",
            _A1,
            "why",
            domain_id="crm",
            table_name="accounts",
            column_name="lei",
            raw_value="CRM-A1",
            requested_by="ana",
        )


_TERM_LEI, _TERM_CODE = 7, 11


async def _ground(grounded_to: int | None, *, reached: bool = True, **kw):
    """Ask to ground column ``lei`` of table 3 (in domain gleif, grounded to term
    ``grounded_to``) to entity lei, whose term is :data:`_TERM_LEI`."""
    from provisa.api.errors import ApiError

    raise_request = AsyncMock(return_value=42)

    def reach(_request, domain):
        if not reached:
            raise ApiError(403, "auth.domain_denied", f"no reach of {domain}", domain=domain)

    with (
        patch(
            "provisa.entities.store.get_entity",
            new=AsyncMock(return_value={"name": "lei", "term_id": _TERM_LEI}),
        ),
        patch("provisa.api.admin.domain_guard.table_domain", new=AsyncMock(return_value="gleif")),
        patch("provisa.api.admin.capabilities.require_domain_request", new=reach),
        patch(
            "provisa.entities.groundings._grounded_term", new=AsyncMock(return_value=grounded_to)
        ),
        # The entity's groundings (its term's, its narrower terms' and its owned properties',
        # REQ-2281 amended 2026-12-04): the column is one only when grounded to the entity's term.
        patch(
            "provisa.entities.groundings.entity_groundings_of",
            new=AsyncMock(
                return_value=(
                    [{"table_id": 3, "column_name": "lei", "term_id": _TERM_LEI}]
                    if grounded_to == _TERM_LEI
                    else []
                )
            ),
        ),
        patch("provisa.entities.groundings.refuse_last_grounding", new=AsyncMock()) as last,
        patch("provisa.entities.groundings.confirm_role", new=AsyncMock()) as confirm,
        patch("provisa.core.repositories.glossary.move_ref", new=AsyncMock()) as move,
        patch("provisa.api.admin.request_queue.raise_request", new=raise_request),
    ):
        answer = await entity_tools.request_entity_grounding(
            _state(),
            "analyst",
            _request(),
            "lei",
            3,
            "lei",
            " it holds LEIs ",
            requested_by="ana",
            **kw,
        )
    # A request only: nothing is grounded or confirmed here.
    confirm.assert_not_awaited()
    move.assert_not_awaited()
    return answer, raise_request, last


async def test_request_entity_grounding_raises_an_entity_grounding_request():
    answer, raise_request, last = await _ground(
        _TERM_CODE, grounding_role="identifier", key_space="lei"
    )
    assert answer["request_id"] == 42 and answer["status"] == "pending"
    assert "create_relationship" in answer["message"] and "gleif" in answer["message"]
    (_conn, kind, payload, by), _ = raise_request.await_args
    assert kind == "entity_grounding" and by == "ana"
    # Grounded to another term: the request moves it to the entity's term and confirms its role,
    # as the Entities page's request does (entities_router.carry_out_request).
    assert payload == {
        "table_id": 3,
        "column_name": "lei",
        "to_term_id": _TERM_LEI,
        "role": "identifier",
        "key_space": "lei",
        "separator": None,
        "reason": "it holds LEIs",
    }
    last.assert_awaited_once()


async def test_request_entity_grounding_of_a_column_on_the_entitys_term_confirms_its_role():
    _, raise_request, last = await _ground(_TERM_LEI, grounding_role="name")
    (_conn, _kind, payload, _by), _ = raise_request.await_args
    assert "to_term_id" not in payload and payload["role"] == "name"
    last.assert_not_awaited()


async def test_request_entity_grounding_with_nothing_to_ask_is_refused():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="already"):
        await _ground(_TERM_LEI)


async def test_request_entity_grounding_of_an_ungrounded_column_is_refused_by_name():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="grounded to no term"):
        await _ground(None, grounding_role="name")


@pytest.mark.parametrize("role", ["name", "alias", "key"])
async def test_request_entity_grounding_refuses_a_role_that_does_not_fit(role):
    from provisa.api.errors import ApiError

    # REQ-2281: a name, an alias and an authoritative key (role ``key``) take no key space.
    with pytest.raises(
        ApiError, match="A name, an alias and an authoritative key have no key space"
    ):
        await _ground(_TERM_CODE, grounding_role=role, key_space="lei")


async def test_request_entity_grounding_needs_a_reach_of_the_columns_domain():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError, match="gleif"):
        await _ground(_TERM_CODE, reached=False)


async def test_an_approved_grounding_request_is_carried_out_by_the_entity_grounding_flow():
    from provisa.api.admin.request_queue import deciding_right

    assert deciding_right("entity_grounding") == "create_relationship"


async def test_an_approved_exclusion_request_is_carried_out_by_a_steward_only():
    from provisa.api.admin import entities_router

    payload = {
        "entity": "lei",
        "hub_key": _A1,
        "domain_id": None,
        "table_name": None,
        "column_name": None,
        "raw_value": None,
        "reason": "a duplicate",
    }
    pool = SimpleNamespace(acquire=_Acquire)
    with (
        patch.object(entities_router, "_pool", new=AsyncMock(return_value=pool)),
        patch("provisa.api.admin.capabilities.holds_right_in_domains", return_value=False),
        patch("provisa.entities.store.exclude", new=AsyncMock()) as exclude,
    ):
        refused = await entities_router.carry_out_exclusion_request(SimpleNamespace(), payload)
    assert not refused.success and refused.code == "auth.domain_denied"
    exclude.assert_not_awaited()
    with (
        patch.object(entities_router, "_pool", new=AsyncMock(return_value=pool)),
        patch("provisa.api.admin.capabilities.holds_right_in_domains", return_value=True),
        patch(
            "provisa.api.admin.capabilities._identity_from_info",
            return_value=SimpleNamespace(user_id="steward"),
        ),
        patch("provisa.entities.store.exclude", new=AsyncMock(return_value=9)) as exclude,
    ):
        done = await entities_router.carry_out_exclusion_request(SimpleNamespace(), payload)
    assert done.success and done.params == {"id": 9}
    assert exclude.await_args.args[1:] == ("lei", _A1)
    assert exclude.await_args.kwargs["domain_id"] is None
    assert exclude.await_args.kwargs["by"] == "steward"


async def test_an_exclusion_request_is_decided_by_the_entity_stewards_right():
    from provisa.api.admin.request_queue import deciding_right

    assert deciding_right("entity_exclusion") == "table_registration"


async def test_the_entity_tools_are_registered_in_their_group():
    from provisa.api.mcp.server import build_mcp_server
    from provisa.api.mcp.tool_groups import GROUP_OF

    names = {t.name for t in await build_mcp_server(SimpleNamespace()).list_tools()}
    tools = {
        "list_entities",
        "describe_entity",
        "resolve_entity",
        "entity_references",
        "entity_neighbors",
        "request_entity_exclusion",
        "request_entity_grounding",
    }
    assert tools <= names
    assert {GROUP_OF[t] for t in tools} == {"entities"}


def _duckdb_hub():
    import duckdb

    conn = duckdb.connect()
    conn.execute("CREATE SCHEMA entities")
    conn.execute(
        "CREATE TABLE entities.lei (hub_key VARCHAR, display_name VARCHAR, excluded BOOLEAN, "
        "retired BOOLEAN)"
    )
    conn.execute(
        "CREATE TABLE entities.lei__values (hub_key VARCHAR, role VARCHAR, key_space VARCHAR, "
        "value VARCHAR)"
    )
    conn.execute(
        "INSERT INTO entities.lei VALUES ('k1', 'Alpha Ltd', FALSE, FALSE), "
        "('k2', 'Beta', FALSE, FALSE), ('k3', 'Alpho Gone', TRUE, FALSE)"
    )
    conn.execute(
        "INSERT INTO entities.lei__values VALUES ('k1', 'name', NULL, 'alpha'), "
        "('k1', 'name', NULL, 'alpha holdings'), ('k1', 'identifier', 'lei', 'A1'), "
        "('k2', 'name', NULL, 'beta'), ('k3', 'name', NULL, 'alpho')"
    )
    return conn


async def test_resolve_sql_runs_on_duckdb_by_similarity_and_exactly():
    """REQ-2281, REQ-2372: the resolve read runs on DuckDB as the governed pipeline transpiles it.
    A similarity read ranks each hub row's names by their computed score: DuckDB refuses the
    transpiled similarity (a division guarded by a raise, so volatile) in a window's ORDER BY."""
    from provisa.transpiler.transpile import transpile_to_duckdb

    conn = _duckdb_hub()

    def run(sql: str) -> list[tuple]:
        return conn.execute(transpile_to_duckdb(sql, generated=True)).fetchall()

    near = run(entity_tools._resolve_sql("lei", "alpho", None, 0.75))
    assert [(k, dn, round(s, 6), v) for k, dn, s, v in near] == [("k1", "Alpha Ltd", 0.8, "alpha")]
    assert run(entity_tools._resolve_sql("lei", "alpha", None, None)) == [("k1", "Alpha Ltd", 1.0)]
    assert run(entity_tools._resolve_sql("lei", "A1", "lei", None)) == [("k1", "Alpha Ltd", 1.0)]
