# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1a9f43-2c85-4e17-9b06-3e7f2a4c8d51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1140: a materialized view may publish only over approved relationships.

Covers the pure gate: join-dependency extraction from view_sql, approved-relationship matching
(either orientation), and the evaluate_gate resolution that reports the missing relationships the
caller must auto-create or queue for approval.
"""

from __future__ import annotations

import pytest

from provisa.mv.relationship_gate import (
    JoinDep,
    evaluate_gate,
    extract_join_deps,
    relationship_present,
)
from tests.unit.table_ids import table_id


# ------------------------------------------------------- extract_join_deps


async def _unregistered(_name):
    """No table is registered: only what the SQL says is known."""
    return None


async def test_extract_simple_join_with_aliases():
    deps = await extract_join_deps(
        "SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id", _unregistered
    )
    assert deps == [JoinDep("orders", "cust_id", "customers", "id")]


async def test_extract_multiple_joins():
    sql = (
        "SELECT * FROM orders o "
        "JOIN customers c ON o.cust_id = c.id "
        "JOIN regions r ON c.region_id = r.id"
    )
    deps = await extract_join_deps(sql, _unregistered)
    assert JoinDep("orders", "cust_id", "customers", "id") in deps
    assert JoinDep("customers", "region_id", "regions", "id") in deps
    assert len(deps) == 2


async def test_extract_ignores_literal_join_predicate():
    # a JOIN whose ON is not a column=column equality contributes no relationship dependency
    deps = await extract_join_deps("SELECT * FROM a JOIN b ON b.flag = true", _unregistered)
    assert deps == []


async def test_extract_no_joins():
    assert await extract_join_deps("SELECT * FROM orders", _unregistered) == []


async def test_extract_unparseable_is_empty_not_raise():
    assert await extract_join_deps("this is not sql !!!", _unregistered) == []


async def test_extract_dedupes():
    sql = "SELECT * FROM a JOIN b ON a.x = b.y AND a.x = b.y"
    assert await extract_join_deps(sql, _unregistered) == [JoinDep("a", "x", "b", "y")]


# A name is what its scope says it is: a CTE, a derived table or a lateral is never a registered
# table, and its column is the base table's column it plainly passes through.


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        pytest.param(
            "WITH orders AS (SELECT buyer AS b FROM sales) "
            "SELECT * FROM orders o JOIN customers c ON o.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-named-like-a-registered-table",
        ),
        pytest.param(
            "WITH customers AS (SELECT region AS id, count(*) AS n FROM stores GROUP BY region) "
            "SELECT * FROM orders o JOIN customers c ON o.total = c.n",
            [],
            id="cte-computed-column",
        ),
        pytest.param(
            "WITH Orders AS (SELECT buyer AS b FROM sales) "
            "SELECT * FROM orders o JOIN customers c ON O.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-name-in-another-case",
        ),
        pytest.param(
            "WITH orders AS (SELECT * FROM orders WHERE total > 0) "
            "SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id",
            [JoinDep("orders", "cust_id", "customers", "id")],
            id="cte-over-the-table-it-is-named-like",
        ),
        pytest.param(
            "WITH orders AS (SELECT buyer FROM sales) "
            "SELECT * FROM shop.orders o JOIN customers c ON o.cust_id = c.id",
            [JoinDep("orders", "cust_id", "customers", "id")],
            id="schema-qualified-table-is-no-cte",
        ),
        pytest.param(
            "WITH orders AS (SELECT s.* FROM sales s) "
            "SELECT * FROM orders JOIN customers ON orders.buyer = customers.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-qualified-star",
        ),
        pytest.param(
            "WITH orders AS (SELECT s.*, t.* FROM sales s CROSS JOIN t) "
            "SELECT * FROM orders JOIN customers ON orders.buyer = customers.id",
            [],
            id="cte-two-stars-cannot-say-whose",
        ),
        pytest.param(
            "WITH orders(a, b) AS (SELECT total, buyer FROM sales) "
            "SELECT * FROM orders o JOIN customers c ON o.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-column-list",
        ),
        pytest.param(
            "WITH orders AS (SELECT total, buyer FROM sales) "
            "SELECT * FROM orders AS o(a, b) JOIN customers c ON o.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-renamed-where-it-is-read",
        ),
        pytest.param(
            "WITH a AS (SELECT buyer AS x FROM sales), orders AS (SELECT (x) AS y FROM a) "
            "SELECT * FROM orders o JOIN customers c ON o.y = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-over-a-cte",
        ),
        pytest.param(
            "WITH orders AS (SELECT buyer AS b FROM sales UNION ALL SELECT payer FROM refunds) "
            "SELECT * FROM orders o JOIN customers c ON o.b = c.id",
            [
                JoinDep("sales", "buyer", "customers", "id"),
                JoinDep("refunds", "payer", "customers", "id"),
            ],
            id="cte-of-a-union-by-position",
        ),
        pytest.param(
            "WITH orders AS (SELECT buyer AS b FROM sales UNION ALL VALUES (1)) "
            "SELECT * FROM orders o JOIN customers c ON o.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="cte-of-a-union-with-values",
        ),
        pytest.param(
            "WITH RECURSIVE orders(id, up) AS (SELECT key, parent FROM nodes UNION ALL "
            "SELECT e.child, e.parent FROM edges e JOIN orders o ON e.parent = o.id) "
            "SELECT * FROM orders",
            [JoinDep("edges", "parent", "nodes", "key")],
            id="recursive-cte",
        ),
        pytest.param(
            "SELECT * FROM (SELECT buyer AS b FROM sales) orders "
            "JOIN customers c ON orders.b = c.id",
            [JoinDep("sales", "buyer", "customers", "id")],
            id="derived-table",
        ),
        pytest.param(
            "SELECT * FROM (SELECT max(buyer) AS cust_id FROM sales) orders "
            "JOIN customers c ON orders.cust_id = c.id",
            [],
            id="derived-table-computed-column",
        ),
        pytest.param(
            "SELECT * FROM customers c JOIN LATERAL "
            "(SELECT s.buyer AS b, c.region AS r FROM sales s) orders ON orders.b = c.id "
            "JOIN regions g ON orders.r = g.id",
            [
                JoinDep("sales", "buyer", "customers", "id"),
                JoinDep("customers", "region", "regions", "id"),
            ],
            id="lateral",
        ),
        pytest.param(
            "SELECT * FROM customers c CROSS JOIN UNNEST(c.tags) AS orders(id) "
            "JOIN regions g ON orders.id = g.id",
            [],
            id="unnest",
        ),
        pytest.param(
            "SELECT * FROM regions g JOIN (sales s JOIN stores t ON s.store = t.id) AS orders "
            "ON orders.region = g.id",
            [JoinDep("sales", "store", "stores", "id")],
            id="aliased-group-of-joins",
        ),
        pytest.param(
            "SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id WHERE o.id IN "
            "(SELECT o.id FROM sales o JOIN regions c ON o.region = c.id)",
            [
                JoinDep("orders", "cust_id", "customers", "id"),
                JoinDep("sales", "region", "regions", "id"),
            ],
            id="an-alias-used-again-in-a-subquery",
        ),
    ],
)
async def test_extract_resolves_names_by_scope(sql, expected):
    assert await extract_join_deps(sql, _unregistered) == expected


# ------------------------------------------------------- relationship_present


def _rel(sid, scol, tid, tcol):
    return {
        "source_table_id": sid,
        "source_column": scol,
        "target_table_id": tid,
        "target_column": tcol,
    }


def test_relationship_present_forward():
    rels = [_rel(1, "cust_id", 2, "id")]
    assert relationship_present(rels, 1, "cust_id", 2, "id")


def test_a_relationship_through_a_junction_is_present_on_its_two_joins_alone():
    """Issue 466: pets are related to vets through pet_visits, never on their own ids."""
    rel = {
        "source_table_id": 1,
        "source_column": "id",
        "target_table_id": 2,
        "target_column": "id",
        "via_table_id": 3,
        "via_source_column": "pet_id",
        "via_target_column": "vet_id",
    }
    assert relationship_present([rel], 1, "id", 3, "pet_id")
    assert relationship_present([rel], 2, "id", 3, "vet_id")
    assert not relationship_present([rel], 1, "id", 2, "id")


def test_relationship_present_reverse_orientation():
    rels = [_rel(2, "id", 1, "cust_id")]
    assert relationship_present(rels, 1, "cust_id", 2, "id")


def test_relationship_absent():
    rels = [_rel(1, "cust_id", 3, "id")]
    assert not relationship_present(rels, 1, "cust_id", 2, "id")


def test_relationship_function_target_never_matches():
    rels = [
        {"source_table_id": 1, "source_column": "x", "target_table_id": None, "target_column": None}
    ]
    assert not relationship_present(rels, 1, "x", 2, "y")


# ------------------------------------------------------- evaluate_gate


def _resolver(mapping):
    async def _r(name):
        return mapping.get(name)

    return _r


async def _columns_of(table_id):
    """The registered columns of orders (1) and customers (2)."""
    return {1: [("id", None), ("cust_id", None)], 2: [("id", None)]}[table_id]


@pytest.mark.asyncio
async def test_gate_satisfied_when_relationship_exists():
    decision = await evaluate_gate(
        view_sql="SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id",
        dialect=None,
        relationships=[_rel(1, "cust_id", 2, "id")],
        resolve_table_id=_resolver({"orders": 1, "customers": 2}),
        columns_of=_columns_of,
    )
    assert decision.satisfied
    assert decision.missing == []


@pytest.mark.asyncio
async def test_gate_reports_missing_relationship():
    decision = await evaluate_gate(
        view_sql="SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id",
        dialect=None,
        relationships=[],
        resolve_table_id=_resolver({"orders": 1, "customers": 2}),
        columns_of=_columns_of,
    )
    assert not decision.satisfied
    assert len(decision.missing) == 1
    m = decision.missing[0]
    assert (m.left_table_id, m.right_table_id) == (1, 2)
    assert m.dep == JoinDep("orders", "cust_id", "customers", "id")


@pytest.mark.asyncio
async def test_gate_skips_unresolvable_table():
    # a join over a derived/unknown alias is not a tracked relationship — it does not gate
    decision = await evaluate_gate(
        view_sql="SELECT * FROM orders o JOIN sub s ON o.x = s.y",
        dialect=None,
        relationships=[],
        resolve_table_id=_resolver({"orders": 1}),  # 'sub' unresolved
        columns_of=_columns_of,
    )
    assert decision.satisfied


@pytest.mark.asyncio
@pytest.mark.parametrize("column", ["b", "cust_id"])
async def test_gate_leaves_out_a_computed_column_of_a_cte_named_like_a_table(column):
    # neither refused for a column orders lacks, nor proposed as orders.cust_id -> customers.id
    decision = await evaluate_gate(
        view_sql=f"WITH orders AS (SELECT max(buyer) AS {column} FROM sales) "
        f"SELECT * FROM orders o JOIN customers c ON o.{column} = c.id",
        dialect=None,
        relationships=[],
        resolve_table_id=_resolver({"orders": 1, "customers": 2}),
        columns_of=_columns_of,
    )
    assert decision.deps == []
    assert decision.satisfied


@pytest.mark.asyncio
async def test_gate_reports_the_base_table_a_cte_passes_through():
    decision = await evaluate_gate(
        view_sql="WITH customers AS (SELECT cust_id AS c FROM orders) "
        "SELECT * FROM customers x JOIN shop.customers y ON x.c = y.id",
        dialect=None,
        relationships=[],
        resolve_table_id=_resolver({"orders": 1, "customers": 2}),
        columns_of=_columns_of,
    )
    assert [m.dep for m in decision.missing] == [JoinDep("orders", "cust_id", "customers", "id")]


# An unqualified column is the column of the one source in scope that has it registered.

_SHOP = {
    "orders": [("id", None), ("cust_id", None), ("regionCode", None), ("store", None)],
    "customers": [("id", None), ("region", None), ("ref", "buyer_ref")],
    "stores": [("id", None), ("area", None), ("cust_id", None)],
    "regions": [("code", None), ("label", None)],
    "areas": [("code", None), ("zone", None)],
}


async def _shop_gate(view_sql):
    ids = {name: at for at, name in enumerate(_SHOP, start=1)}

    async def _columns(table_id):
        return _SHOP[list(_SHOP)[table_id - 1]]

    return await evaluate_gate(
        view_sql=view_sql,
        dialect=None,
        relationships=[],
        resolve_table_id=_resolver(ids),
        columns_of=_columns,
    )


_ORDER_CUSTOMER = JoinDep("orders", "cust_id", "customers", "id")
_ORDERS_REGIONS = "orders o CROSS JOIN regions r"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        pytest.param(
            f"WITH x AS (SELECT cust_id AS c FROM {_ORDERS_REGIONS}) "
            "SELECT * FROM x JOIN customers k ON x.c = k.id",
            [_ORDER_CUSTOMER],
            id="cte-of-two-sources",
        ),
        pytest.param(
            f"SELECT * FROM (SELECT cust_id AS c FROM {_ORDERS_REGIONS}) x "
            "JOIN customers k ON x.c = k.id",
            [_ORDER_CUSTOMER],
            id="derived-table-of-two-sources",
        ),
        pytest.param(
            f"WITH x AS (SELECT * FROM {_ORDERS_REGIONS}) "
            "SELECT * FROM x JOIN customers k ON x.cust_id = k.id",
            [_ORDER_CUSTOMER],
            id="star-of-two-sources",
        ),
        pytest.param(
            f"WITH x AS (SELECT r.*, o.* FROM {_ORDERS_REGIONS}) "
            "SELECT * FROM x JOIN customers k ON x.cust_id = k.id",
            [_ORDER_CUSTOMER],
            id="two-stars",
        ),
        pytest.param(
            "SELECT * FROM orders JOIN customers k ON cust_id = k.id",
            [_ORDER_CUSTOMER],
            id="in-the-join-itself",
        ),
        pytest.param(
            f"WITH x AS (SELECT region_code AS c FROM {_ORDERS_REGIONS}) "
            "SELECT * FROM x JOIN customers k ON x.c = buyer_ref",
            [JoinDep("orders", "regionCode", "customers", "ref")],
            id="by-a-published-name-and-an-alias",
        ),
        pytest.param(
            "WITH o AS (SELECT cust_id AS c FROM orders), "
            "x AS (SELECT c FROM o CROSS JOIN regions) "
            "SELECT * FROM x JOIN customers k ON c = k.id",
            [_ORDER_CUSTOMER],
            id="through-a-cte-of-a-cte",
        ),
        pytest.param(
            "SELECT * FROM orders o JOIN customers k ON cust_id = k.id "
            "JOIN stores s ON o.store = s.id",
            [_ORDER_CUSTOMER, JoinDep("orders", "store", "stores", "id")],
            id="a-table-joined-later-is-not-in-scope",
        ),
        pytest.param(
            "WITH x AS (SELECT code AS c FROM regions JOIN areas USING (code)) "
            "SELECT * FROM x JOIN customers k ON x.c = k.region",
            [JoinDep("regions", "code", "customers", "region")],
            id="using-makes-one-column",
        ),
        pytest.param(
            "WITH x AS (SELECT code AS c FROM regions NATURAL RIGHT JOIN areas) "
            "SELECT * FROM x JOIN customers k ON x.c = k.region",
            [JoinDep("areas", "code", "customers", "region")],
            id="natural-right-join",
        ),
        pytest.param(
            "WITH x AS (SELECT code AS c FROM regions FULL JOIN areas USING (code)) "
            "SELECT * FROM x JOIN customers k ON x.c = k.region",
            [
                JoinDep("regions", "code", "customers", "region"),
                JoinDep("areas", "code", "customers", "region"),
            ],
            id="full-join-using-is-either-column",
        ),
        pytest.param(
            "SELECT * FROM regions r JOIN (orders o CROSS JOIN areas a) AS g ON g.cust_id = label",
            [JoinDep("orders", "cust_id", "regions", "label")],
            id="aliased-group-of-joins",
        ),
        pytest.param(
            "SELECT * FROM regions r JOIN (orders o JOIN customers k ON cust_id = k.id) "
            "ON region = label",
            [JoinDep("customers", "region", "regions", "label"), _ORDER_CUSTOMER],
            id="group-of-joins",
        ),
        pytest.param(
            "SELECT * FROM orders o JOIN LATERAL (SELECT cust_id AS c FROM regions, areas) x "
            "ON true JOIN customers k ON c = k.id",
            [_ORDER_CUSTOMER],
            id="lateral-reads-what-is-before-it",
        ),
        pytest.param(
            "SELECT * FROM orders o WHERE EXISTS (SELECT 1 FROM regions r "
            "JOIN areas a ON cust_id = zone)",
            [JoinDep("orders", "cust_id", "areas", "zone")],
            id="correlated-subquery",
        ),
        pytest.param(
            "WITH x AS (SELECT cust_id AS c FROM orders CROSS JOIN elsewhere) "
            "SELECT * FROM x JOIN customers k ON x.c = k.id",
            [_ORDER_CUSTOMER],
            id="beside-an-unregistered-table",
        ),
        pytest.param(
            "WITH x AS (SELECT foreign_col AS c FROM orders CROSS JOIN elsewhere) "
            "SELECT * FROM x JOIN customers k ON x.c = k.id",
            [],
            id="of-an-unregistered-table",
        ),
        pytest.param(
            "WITH t AS (SELECT max(id) AS top FROM orders) "
            "SELECT * FROM customers k JOIN t ON buyer_ref = top",
            [],
            id="a-computed-column",
        ),
        pytest.param(
            "SELECT * FROM regions r CROSS JOIN UNNEST(r.tags) AS u(tag) "
            "JOIN customers k ON tag = k.id",
            [],
            id="a-table-function-s-column",
        ),
    ],
)
async def test_gate_places_an_unqualified_column_by_the_registered_columns(sql, expected):
    decision = await _shop_gate(sql)
    assert [m.dep for m in decision.missing] == expected


@pytest.mark.parametrize(
    ("sql", "named"),
    [
        pytest.param(
            "WITH x AS (SELECT cust_id AS c FROM orders o CROSS JOIN stores s) "
            "SELECT * FROM x JOIN customers k ON x.c = k.id",
            "'cust_id'.*o, s",
            id="cte",
        ),
        pytest.param(
            "SELECT * FROM (SELECT cust_id AS c FROM orders o CROSS JOIN stores s) x "
            "JOIN customers k ON x.c = k.id",
            "'cust_id'.*o, s",
            id="derived-table",
        ),
        pytest.param(
            "WITH x AS (SELECT * FROM orders o CROSS JOIN stores s) "
            "SELECT * FROM x JOIN customers k ON x.cust_id = k.id",
            "'cust_id'.*o, s",
            id="star",
        ),
        pytest.param(
            "WITH x AS (SELECT o.*, s.* FROM orders o CROSS JOIN stores s) "
            "SELECT * FROM x JOIN customers k ON x.cust_id = k.id",
            r"'cust_id'.*o\.\*, s\.\*",
            id="two-stars",
        ),
        pytest.param(
            "SELECT * FROM orders o JOIN customers k ON o.cust_id = id",
            "'id'.*o, k",
            id="in-the-join-itself",
        ),
        pytest.param(
            "WITH x AS (SELECT cust_id AS c, area FROM stores) "
            "SELECT * FROM orders o CROSS JOIN x JOIN regions r ON cust_id = r.code "
            "JOIN stores s ON cust_id = s.id",
            "'cust_id'.*o, s",
            id="two-of-three-sources",
        ),
    ],
)
async def test_gate_refuses_by_name_a_column_more_than_one_source_has(sql, named):
    with pytest.raises(ValueError, match=f"joins on column {named}"):
        await _shop_gate(sql)


@pytest.mark.parametrize(
    "sql",
    [
        f"WITH x AS (SELECT absent AS c FROM {_ORDERS_REGIONS}) "
        "SELECT * FROM x JOIN customers k ON x.c = k.id",
        f"WITH x AS (SELECT o.*, r.* FROM {_ORDERS_REGIONS}) "
        "SELECT * FROM x JOIN customers k ON x.absent = k.id",
        "SELECT * FROM orders o JOIN customers k ON absent = k.id",
        # a derived table does not see the table it is joined to
        f"SELECT * FROM stores JOIN (SELECT area AS absent FROM {_ORDERS_REGIONS}) x "
        "ON x.absent = stores.id",
    ],
    ids=["cte", "two-stars", "in-the-join-itself", "derived-table-beside-the-one-that-has-it"],
)
async def test_gate_refuses_by_name_a_column_no_source_has(sql):
    with pytest.raises(ValueError, match="'(absent|area)'.*registered"):
        await _shop_gate(sql)


async def test_gate_names_the_one_table_read_without_the_column():
    """Left to the relationship's own check, which names the table (REQ-2400)."""
    decision = await _shop_gate(
        "WITH x AS (SELECT absent AS c FROM orders) SELECT * FROM x JOIN customers k ON x.c = k.id"
    )
    assert [m.dep for m in decision.missing] == [JoinDep("orders", "absent", "customers", "id")]


# ------------------------------------------------------- register_table orchestration


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        conn = self._conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Ctx()


@pytest.fixture
def _gate_env(monkeypatch):
    """Patch register_table's collaborators; return a dict recording queued/created effects."""
    from types import SimpleNamespace

    import provisa.api.admin.capabilities as caps
    import provisa.api.admin.schema_mutation_ops as ops
    import provisa.core.repositories.relationship as rel_repo
    import provisa.core.repositories.table as table_repo

    rec: dict = {"created": [], "queued": []}

    monkeypatch.setattr("provisa.api.app.state.model_db", _FakePool(object()))
    monkeypatch.setattr(rel_repo, "list_all", lambda conn: _async([]))
    monkeypatch.setattr(
        table_repo, "find_by_table_name", lambda conn, name: _async({"id": table_id(name)})
    )

    monkeypatch.setattr(
        table_repo,
        "load_columns",
        lambda conn, _id: _async(
            [{"column_name": "id", "alias": None}, {"column_name": "cust_id", "alias": None}]
        ),
    )

    async def _upsert(conn, rel):
        rec["created"].append(rel.id)

    monkeypatch.setattr(rel_repo, "upsert", _upsert)
    # The columns are the store's to check (test_config_relationship_unregistered_column.py).
    monkeypatch.setattr(rel_repo, "require_registered_columns", lambda conn, rel: _async(None))
    # As are their sizes (test_key_column_declares_size.py).
    monkeypatch.setattr(ops, "require_relationship_keys_sized", lambda conn, ends: _async(None))

    async def _queue(info, rtype, inp, _notes=None):
        rec["queued"].append((rtype, getattr(inp, "id", getattr(inp, "table_name", "?"))))
        from provisa.api.admin.types import MutationResult

        return MutationResult(success=True, message=f"queued {rtype}")

    monkeypatch.setattr(ops, "_queue_creation_request", _queue)
    monkeypatch.setattr(caps, "_identity_from_info", lambda info: SimpleNamespace(user_id="u1"))
    return rec, caps, ops


def _async(value):
    async def _coro():
        return value

    return _coro()


def _view_input():
    from types import SimpleNamespace

    return SimpleNamespace(
        view_sql="SELECT * FROM orders o JOIN customers c ON o.cust_id = c.id",
        materialize=True,
        table_name="order_summary",
    )


@pytest.mark.asyncio
async def test_orchestration_auto_creates_with_rights(_gate_env, monkeypatch):
    rec, caps, ops = _gate_env
    monkeypatch.setattr(caps, "has_capability", lambda info, c: True)

    result = await ops._apply_mv_relationship_gate(info=None, input=_view_input())

    assert result is None  # proceed
    assert len(rec["created"]) == 1  # relationship auto-created + approved
    assert rec["queued"] == []


@pytest.mark.asyncio
async def test_orchestration_queues_and_blocks_without_rights(_gate_env, monkeypatch):
    rec, caps, ops = _gate_env
    monkeypatch.setattr(caps, "has_capability", lambda info, c: False)

    result = await ops._apply_mv_relationship_gate(info=None, input=_view_input())

    assert result is not None  # blocked, queued result returned
    assert rec["created"] == []
    # both a relationship request and the view request are queued
    kinds = [k for k, _ in rec["queued"]]
    assert "relationship" in kinds
    assert "view" in kinds


@pytest.mark.asyncio
async def test_orchestration_noop_for_non_materialized_view(_gate_env):
    from types import SimpleNamespace

    rec, caps, ops = _gate_env
    inp = SimpleNamespace(view_sql="SELECT 1", materialize=False, table_name="v")
    assert await ops._apply_mv_relationship_gate(info=None, input=inp) is None
    assert rec["created"] == [] and rec["queued"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("may_create", [True, False], ids=["auto-creates", "queues"])
async def test_a_view_over_an_entitys_values_and_hub_joins_over_the_generated_relationship(
    _gate_env, monkeypatch, may_create
):
    """REQ-1140, REQ-2281: a golden record view joins an entity's values view to its hub on
    ``hub_key``, which the relationship the entities generate (``entity-values:<entity>``) already
    joins. The gate counts it as approved: nothing is created or queued, since a stored
    relationship on the same columns would take the generated one's field and the schema build
    would refuse the model (run 50559333286, test_entity_party_e2e)."""
    from types import SimpleNamespace

    import provisa.api.app as appmod
    import provisa.core.repositories.table as table_repo
    import provisa.entities.groundings as groundings
    import provisa.entities.mention_edges as mention_edges
    import provisa.entities.store as entity_store
    from provisa.api import _entity_tables
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.golden import record_sql
    from provisa.entities.served import hub_table, values_table

    rec, caps, ops = _gate_env
    monkeypatch.setattr(caps, "has_capability", lambda info, c: may_create)
    hub, values = hub_table("party"), values_table("party")
    ids = {hub.alias: 101, values.alias: 102}
    monkeypatch.setattr(
        appmod.state,
        "tables",
        [
            {
                "id": ids[view.alias],
                "source_id": DERIVED_SOURCE_ID,
                "schema_name": view.schema_name,
                "table_name": view.table_name,
                "alias": view.alias,
                "domain_id": view.domain_id,
            }
            for view in (hub, values)
        ],
        raising=False,
    )
    monkeypatch.setattr(
        table_repo, "find_by_table_name", lambda conn, name: _async({"id": ids[name]})
    )
    monkeypatch.setattr(
        table_repo,
        "load_columns",
        lambda conn, _id: _async(
            [{"column_name": "hub_key", "alias": None}, {"column_name": "value", "alias": None}]
        ),
    )
    monkeypatch.setattr(table_repo, "naming_rules", lambda conn: _async([]))
    monkeypatch.setattr(entity_store, "list_entities", lambda conn: _async([{"name": "party"}]))
    monkeypatch.setattr(_entity_tables, "_adopted", lambda conn, tables: _async([]))
    monkeypatch.setattr(groundings, "entity_sources", lambda conn: _async([]))
    monkeypatch.setattr(mention_edges, "stating", lambda conn: _async([]))
    monkeypatch.setattr(mention_edges, "text_mentions", lambda conn: _async([]))

    golden = SimpleNamespace(
        view_sql=record_sql("party", []),
        materialize=True,
        table_name="golden_party",
    )
    assert await ops._apply_mv_relationship_gate(info=None, input=golden) is None
    assert rec["created"] == [] and rec["queued"] == []
