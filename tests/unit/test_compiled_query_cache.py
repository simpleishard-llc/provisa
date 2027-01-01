# Copyright (c) 2026 Kenneth Stott
# Canary: 2d6e9f4a-8b3c-4a1e-9f7d-3c5b8a2e6d10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1877: the in-memory, TTL-evicted compiled-query-outcome cache.

Covers the cache class itself (`CompiledQueryCache`) and the key builder
(`compiled_query_cache_key`) in isolation: hit/miss, TTL expiry, key differentiation by
role/person/schema generation/relationship-guard-bypass, and shape-hash literal-independence
(the addendum's core correctness requirement — a raw-text key would miss on every bind-parameter
repeat, since pgwire inlines `$1`/`$2` before the compile stage ever sees the SQL).

Pipeline wiring (`_govern_and_route_planned` in provisa/pgwire/_pipeline.py) is covered
end-to-end by the existing pipeline regression suites (test_high_security_relationship_guard.py,
test_govern_and_route_nf_args.py, test_raw_sql_column_governance.py, etc.), which all still pass
with the cache wired in — this file does not re-run the whole pipeline.
"""

from __future__ import annotations

import time

import pytest
import sqlglot

from provisa.compiler.compiled_query_cache import (
    CompiledOutcome,
    CompiledQueryCache,
    compiled_query_cache_key,
    source_constants,
    sql_shape_digest,
)


def _key(sql: str, *args, constants: frozenset[str] = frozenset(), **kwargs) -> str:
    """The key of the statement ``sql`` states, on a model whose registered relationships have the
    source constants ``constants``."""
    return compiled_query_cache_key(
        sqlglot.parse_one(sql, read="postgres"), constants, *args, **kwargs
    )


def test_miss_then_hit():
    cache = CompiledQueryCache(ttl_seconds=60)
    key = _key("SELECT * FROM sales.orders WHERE id = 1", "analyst", "u1", "boot-1", 1, False)
    assert cache.get(key) is None
    cache.put(key, CompiledOutcome())
    hit = cache.get(key)
    assert hit is not None
    assert hit.validated is True


def test_ttl_expiry():
    cache = CompiledQueryCache(ttl_seconds=0.01)
    key = _key("SELECT 1", "analyst", "u1", "boot-1", 1, False)
    cache.put(key, CompiledOutcome())
    assert cache.get(key) is not None
    time.sleep(0.03)
    assert cache.get(key) is None
    # An expired entry is evicted on read, not just masked.
    assert len(cache) == 0


@pytest.mark.parametrize(
    "kwargs_a,kwargs_b",
    [
        ({"role_id": "analyst"}, {"role_id": "modeler"}),
        ({"person_id": "u1"}, {"person_id": "u2"}),
        ({"person_id": "u1"}, {"person_id": None}),
        ({"schema_boot_id": "boot-1"}, {"schema_boot_id": "boot-2"}),
        ({"schema_version": 1}, {"schema_version": 2}),
        ({"bypass_relationship_guard": False}, {"bypass_relationship_guard": True}),
        # REQ-1620: a set of held roles acts as its meta-role, which is another role id
        ({"role_id": "analyst"}, {"role_id": "meta:analyst+sales_reader"}),
    ],
)
def test_key_differentiates_by_component(kwargs_a, kwargs_b):
    base = dict(
        sql="SELECT * FROM sales.orders",
        role_id="analyst",
        person_id="u1",
        schema_boot_id="boot-1",
        schema_version=1,
        bypass_relationship_guard=False,
    )
    key_a = _key(**{**base, **kwargs_a})
    key_b = _key(**{**base, **kwargs_b})
    assert key_a != key_b


def test_schema_version_bump_invalidates_before_ttl():
    """A schema mutation bumps state.schema_version; a plan cached under the old generation must
    not be served for the new one, even well inside the TTL window (REQ-1877's invalidation hook,
    same generation pair provisa.compiler.prepared already uses)."""
    cache = CompiledQueryCache(ttl_seconds=3600)
    old_key = _key("SELECT 1", "analyst", "u1", "boot-1", 1, False)
    new_key = _key("SELECT 1", "analyst", "u1", "boot-1", 2, False)
    cache.put(old_key, CompiledOutcome())
    assert cache.get(old_key) is not None
    # The schema rebuild bumped schema_version; the pipeline now looks up under the new
    # generation's key and correctly misses, even though the TTL has not elapsed.
    assert cache.get(new_key) is None


def test_schema_boot_id_change_invalidates():
    """A process restart (new schema_boot_id) must not serve a plan cached under the old boot."""
    cache = CompiledQueryCache(ttl_seconds=3600)
    old_key = _key("SELECT 1", "analyst", "u1", "boot-A", 1, False)
    new_key = _key("SELECT 1", "analyst", "u1", "boot-B", 1, False)
    cache.put(old_key, CompiledOutcome())
    assert cache.get(new_key) is None
    assert cache.get(old_key) is not None


def test_clear_drops_every_entry():
    cache = CompiledQueryCache(ttl_seconds=60)
    key = _key("SELECT 1", "analyst", "u1", "boot-1", 1, False)
    cache.put(key, CompiledOutcome())
    assert len(cache) == 1
    cache.clear()
    assert len(cache) == 0
    assert cache.get(key) is None


def _digest(sql: str) -> str:
    return sql_shape_digest(sql, sqlglot.parse_one(sql, read="postgres"))


def test_shape_digest_is_literal_independent():
    """The addendum's core correctness requirement: two SQL texts differing only in a literal
    value hash identically, so a repeated shape with a different bind-parameter value still hits
    the cache (pgwire inlines $1/$2 into literal SQL text before the compile stage ever runs —
    provisa/pgwire/server.py's _substitute_params — so a raw-text key would defeat the whole
    point for bind-parameter-using clients)."""
    a = _digest("SELECT * FROM sales.orders WHERE id = 1")
    b = _digest("SELECT * FROM sales.orders WHERE id = 999999")
    assert a == b


def test_shape_digest_keeps_whether_a_literal_is_text_or_a_number():
    """REQ-1660: a SQLite file answers text as the engine does, and leaves it a number."""
    text, other, number = (
        _digest(f"SELECT id, {v} AS v FROM sales.orders") for v in ("'a'", "'b'", "1.5")
    )
    assert text == other != number


def test_shape_digest_differs_by_structure():
    a = _digest("SELECT * FROM sales.orders WHERE id = 1")
    b = _digest("SELECT * FROM sales.customers WHERE id = 1")
    assert a != b


def test_key_uses_shape_not_raw_text():
    key_a = _key("SELECT * FROM sales.orders WHERE id = 1", "analyst", "u1", "boot-1", 1, False)
    key_b = _key("SELECT * FROM sales.orders WHERE id = 42", "analyst", "u1", "boot-1", 1, False)
    assert key_a == key_b


def test_default_ttl_from_env(monkeypatch):
    monkeypatch.setenv("PROVISA_COMPILED_QUERY_CACHE_TTL_SECONDS", "5")
    import importlib

    import provisa.compiler.compiled_query_cache as mod

    importlib.reload(mod)
    try:
        cache = mod.CompiledQueryCache()
        assert cache._ttl == 5
    finally:
        monkeypatch.delenv("PROVISA_COMPILED_QUERY_CACHE_TTL_SECONDS", raising=False)
        importlib.reload(mod)


def test_max_entries_bound_evicts_rather_than_grows_unbounded():
    cache = CompiledQueryCache(ttl_seconds=3600)
    from provisa.compiler import compiled_query_cache as mod

    original_max = mod._MAX_ENTRIES
    mod._MAX_ENTRIES = 4
    try:
        for i in range(10):
            key = _key(f"SELECT {i}", "analyst", "u1", "boot-1", 1, False)
            cache.put(key, CompiledOutcome())
        assert len(cache) <= mod._MAX_ENTRIES
    finally:
        mod._MAX_ENTRIES = original_max


_AS = ("analyst", "u1", "boot-1", 1, False)


@pytest.mark.parametrize(
    "statement, one, other",
    [
        # a registered relationship's constant, and any other value
        ("SELECT 1 FROM s.a, s.b WHERE b.id = %s", "1", "2"),
        ("SELECT 1 FROM s.a, s.b WHERE (%s) = b.id", "1", "'1'"),
        # a computed relationship's side is compared whole
        ("SELECT 1 FROM s.a JOIN s.b ON SUBSTRING(a.c FROM 1 FOR %s) = b.c", "3", "2"),
        ("SELECT 1 FROM s.a JOIN s.b ON a.doc ->> %s = b.c", "'k'", "'j'"),
        ("SELECT 1 FROM s.a JOIN s.b ON CAST(a.c AS VARCHAR(%s)) = b.c", "3", "2"),
        # a graph walk's trail check is known by its whole text
        ("SELECT 1 FROM w JOIN s.b ON STRPOS(w.t, CONCAT('|', b.id)) = %s", "0", "1"),
        ("SELECT 1 FROM w JOIN s.b ON STRPOS(w.t, CONCAT(%s, b.id)) = 0", "'|'", "'x'"),
        ("SELECT 1 FROM w JOIN s.b ON w.h < %s OR STRPOS(w.t, CONCAT('|', b.id)) = 0", "1", "99"),
        ("SELECT 1 FROM w JOIN s.b ON STRPOS(w.t, b.k) = 0 OR (b.h > 1 AND w.h < %s)", "1", "99"),
        # a code command's arguments name the tables it reads
        ("SELECT * FROM (SELECT * FROM score(%s)) AS v", "'s.a'", "'s.b'"),
    ],
)
def test_a_literal_a_rule_reads_stays_in_the_key(statement, one, other):
    constants = frozenset({"1"})
    assert _key(statement % one, *_AS, constants=constants) != _key(
        statement % other, *_AS, constants=constants
    )


@pytest.mark.parametrize(
    "statement, one, other",
    [
        ("SELECT 1 FROM s.b WHERE b.id = %s", "2", "3"),  # neither is a constant of the model
        ("SELECT 1 FROM s.b WHERE b.id > %s LIMIT 5", "1", "2"),
        ("SELECT 1 FROM s.b WHERE b.name IN ('x', %s)", "'y'", "'z'"),
        ("SELECT 1 FROM s.b LIMIT %s", "1", "50"),
        ("SELECT 1 FROM s.b WHERE b.id = (SELECT MAX(c.id) FROM s.c WHERE c.n < %s)", "4", "5"),
        ("SELECT g FROM GENERATE_SERIES(1, %s) AS t(g)", "3", "9"),
    ],
)
def test_a_literal_no_rule_reads_is_not_in_the_key(statement, one, other):
    constants = frozenset({"1"})
    assert _key(statement % one, *_AS, constants=constants) == _key(
        statement % other, *_AS, constants=constants
    )


def test_building_the_key_leaves_the_statement_as_it_was():
    judged = sqlglot.parse_one("SELECT 1 FROM s.b WHERE b.id = 7 LIMIT 5", read="postgres")
    written = judged.sql(dialect="postgres")
    compiled_query_cache_key(judged, frozenset(), *_AS)
    assert judged.sql(dialect="postgres") == written


def test_the_constants_are_those_the_relationship_guard_compares():
    from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta

    target = TableMeta(
        table_id=2, field_name="b", type_name="B", source_id="pg", catalog_name="pg",
        schema_name="s", table_name="b", domain_id="s",
    )  # fmt: skip
    plain = dict(
        source_column="id", target_column="id", source_column_type="integer",
        target_column_type="integer", target=target, cardinality="many-to-one",
    )  # fmt: skip
    ctx = CompilationContext()
    ctx.joins = {
        ("A", "one"): JoinMeta(**plain, source_constant=1),
        ("A", "named"): JoinMeta(**plain, source_constant="it's"),
        ("A", "keyed"): JoinMeta(**plain),
    }
    assert source_constants(ctx) == {"1", "'it''s'"}
