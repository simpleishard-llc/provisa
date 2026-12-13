# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4b410359-268f-4116-89ff-1e8580300cc6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: the SQL validator compiled (scripts/build_sqlglot_compiled.py) decides every statement
as its Python source does: the same violations, in the same order, with the same text, or the same
error.

A generated set of statements is judged by the module the environment loads and by its source loaded
as Python beside it, in one process. On the compiled build the two are the compiled module and the
Python one; on the plain build they are one source, and what the run shows there is that the set
reaches every rule and that the comparison sees a rule that changed."""

# Requirements: REQ-039, REQ-603, REQ-2404

from __future__ import annotations

import dataclasses
import importlib.util
import pickle
import random
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError

from provisa.compiler import join_guard, sql_validator
from provisa.compiler.sql_types import (
    CompilationContext,
    JoinMeta,
    JunctionMeta,
    TableMeta,
    UnservedEnd,
    hole_column,
)
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire import governed_plan
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import parse_marked

_SOURCE = Path(__file__).resolve().parents[2] / "provisa" / "compiler" / "sql_validator.py"
_STATEMENTS = 1200


@contextmanager
def _as_python(changed: tuple[str, str] | None = None) -> Iterator[ModuleType]:
    """The validator's source loaded as Python under a name of its own, ``changed`` replaced in it;
    what loading it registers with sqlglot is put back."""
    name = "provisa.compiler.sql_validator_as_python"
    spec = importlib.util.spec_from_file_location(name, _SOURCE)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    source = _SOURCE.read_text()
    if changed is not None:
        assert source.count(changed[0]) == 1
        source = source.replace(*changed)
    dialects = dict(Dialect._classes)
    sys.modules[name] = module
    try:
        exec(compile(source, str(_SOURCE), "exec"), module.__dict__)  # noqa: S102 -- the product's own source
        yield module
    finally:
        del sys.modules[name]
        Dialect._classes.clear()
        Dialect._classes.update(dialects)


# --- the model ------------------------------------------------------------------------------------

#: name: (id, domain, source type, columns, the primary key)
_TABLES: dict[str, tuple[int, str, str, tuple[str, ...], tuple[str, ...]]] = {
    "orders": (
        1,
        "sales",
        "postgresql",
        ("id", "region", "customer_id", "amount", "note", "ssn", "email", "nick", "doc"),
        ("id",),
    ),
    "customers": (2, "sales", "postgresql", ("id", "region", "ssn", "email", "name"), ("id",)),
    "lines": (3, "sales", "postgresql", ("order_id", "region", "qty", "sku"), ("order_id", "sku")),
    "staff": (4, "hr", "postgresql", ("id", "name", "pay"), ("id",)),
    "published": (5, "hr", "postgresql", ("id", "name", "pay"), ("id",)),
    "tags": (6, "sales", "postgresql", ("id", "label"), ("id",)),
    "order_tags": (7, "sales", "postgresql", ("o_id", "t_id"), ("o_id", "t_id")),
    "registered_tables": (8, "meta", "postgresql", ("id", "table_name"), ("id",)),
    "far": (9, "sales", "postgresql", ("id", "owner_id"), ("id",)),
    "r_users": (10, "sales", "graphql_remote", ("id", "login"), ("id",)),
    "r_posts": (11, "sales", "graphql_remote", ("id", "user_id"), ("id",)),
    "sealed": (12, "sales", "postgresql", ("id", "v"), ("id",)),
}
_HIDDEN = {1: {"ssn"}, 2: {"ssn"}, 5: {"pay"}, 12: {"id", "v"}}


def _meta(name: str) -> TableMeta:
    table_id, domain, source_type, _columns, _key = _TABLES[name]
    return TableMeta(
        table_id=table_id,
        field_name=f"sa__{name}",
        type_name=name.title().replace("_", ""),
        source_id="remote" if source_type == "graphql_remote" else "pg",
        catalog_name="pg",
        schema_name=domain,
        table_name=name,
        domain_id=domain,
        source_type=source_type,
    )


def _join(source: str, target: str, **stated: Any) -> JoinMeta:
    return JoinMeta(
        source_column=source,
        target_column=stated.pop("target_column", "id"),
        source_column_type="integer",
        target_column_type="integer",
        target=_meta(target),
        cardinality="many-to-one",
        **stated,
    )


#: A junction key pair's two data types.
_INTEGERS = (("integer", "integer"),)


def _context() -> CompilationContext:
    ctx = CompilationContext(role_id="analyst")
    ctx.tables = {f"sa__{name}": _meta(name) for name in _TABLES}
    through = JunctionMeta(_meta("order_tags"), ("o_id",), ("t_id",), _INTEGERS, _INTEGERS)
    lowered = exp.Lower(this=hole_column("email"))
    ctx.joins = {
        ("Orders", "customer"): _join("customer_id", "customers"),
        ("Lines", "order"): _join("order_id,region", "orders", target_column="id,region"),
        ("Orders", "tags"): _join("id", "tags", via=through),
        ("Orders", "noted"): _join("doc", "customers", source_json_key="customer"),
        ("Customers", "same"): _join("email", "customers", source_expr=lowered),
        ("Tags", "first"): _join("id", "customers", source_constant=1),
        ("Customers", "west"): _join("id", "tags", source_constant="west", target_column="label"),
    }
    ctx.listed_only = {"sales.only_listed": "sales.only_listed"}
    ctx.missing_capability = {"ops.events": "ops"}
    ctx.unserved_ends = [
        UnservedEnd(
            {
                "source_table_id": 1,
                "target_table_id": 9,
                "source_column": "customer_id",
                "target_column": "owner_id",
            },
            {"id": 9, "domain_id": "sales", "table_name": "far"},
            "far",
        )
    ]
    return ctx


def _governance() -> GovernanceContext:
    gov = GovernanceContext(role_id="analyst")
    for name, (table_id, domain, _type, columns, _key) in _TABLES.items():
        gov.table_map |= {name: table_id, f"{domain}.{name}": table_id}
        gov.all_columns[table_id] = [(c, "text") for c in columns]
        gov.visible_columns[table_id] = frozenset(set(columns) - _HIDDEN.get(table_id, set()))
    gov.visible_columns[6] = None  # every column
    gov.public_tables = frozenset({5})
    gov.published = {1: {"notes": "note"}, 2: {"taxid": "ssn"}}
    gov.join_keys = {(1, 2, "customer_id", "id"), (2, 1, "id", "customer_id")}
    masked = MaskingRule(mask_type=MaskType.regex, pattern="^[^@]+", replace="***")
    gov.masking_rules = {
        (1, "email"): (masked, "text"),
        (2, "email"): (masked, "text"),
        (1, "nick"): (MaskingRule(mask_type=MaskType.fake, fake="name"), "text"),
    }
    return gov


_RAW_TABLES = [
    {
        "id": table_id,
        "columns": [{"column_name": c, "is_primary_key": c in key} for c in columns],
    }
    for table_id, _domain, _type, columns, key in _TABLES.values()
]
_COMMANDS = {
    "score": {
        "output_columns": [{"name": "id"}, {"name": "v"}],
        "arguments": [{"arg_kind": "table_ref", "columns": [{"name": "id"}, {"name": "ssn"}]}],
    }
}
_ROLES = [
    {"id": "analyst", "capabilities": [], "domain_access": ["sales"]},
    {"id": "analyst", "capabilities": [], "domain_access": ["*"]},
    {"id": "analyst", "capabilities": [], "domain_access": []},
    # A caller's role need not hold its domains as a list.
    {"id": "analyst", "capabilities": [], "domain_access": ("sales", "meta")},
    {"id": "analyst", "capabilities": [], "domain_access": None},
]


# --- the statements -------------------------------------------------------------------------------

_RELATIONS = [
    *(f"{domain}.{name}" for name, (_i, domain, *_rest) in _TABLES.items()),
    "orders",
    "sa__orders",
    "Sales.Orders",
    "sales.only_listed",
    "ops.events",
    "sales.nowhere",
    "w",
]
_FUNCTIONS_IN_FROM = [
    "generate_series(1, 3)",
    "unnest(ARRAY[1, 2])",
    "pg_catalog.unnest(ARRAY[1, 2])",
    "evil.unnest(ARRAY[1, 2])",
    "explode(ARRAY[1, 2])",
    "read_csv('/etc/passwd')",
    "json_each('{\"a\": 1}')",
    "string_to_array('a,b', ',')",
    "score('sales.orders')",
]
_ON = [
    "{a}.customer_id = {b}.id",
    "{b}.id = {a}.customer_id",
    "{a}.order_id = {b}.id",
    "{a}.order_id = {b}.id AND {a}.region = {b}.region",
    "{a}.id = {b}.id",
    "{a}.id = {b}.o_id",
    "{a}.customer_id = {b}.owner_id",
    "{a}.user_id = {b}.id",
    "lower({a}.email) = {b}.id",
    "{a}.id > {b}.id",
    "{a}.ssn = {b}.ssn",
    "'west' = {b}.label",
    "TRUE",
]
_COLUMNS = [
    *("id", "region", "customer_id", "amount", "note", "notes", "ssn", "taxid", "email"),
    *("nick", "name", "pay", "label", "qty", "_name_", "_domain_", "nothing", "table_name"),
]
_CALLS = [
    "lower({c})",
    "count(*)",
    "sum({c}) FILTER (WHERE {c} IS NOT NULL)",
    'pg_catalog."lower"({c})',
    'pg_catalog."cume_dist"({c}) WITHIN GROUP (ORDER BY {c})',
    "row_number() OVER (PARTITION BY {c} ORDER BY {c})",
    "to_jsonb({q}.*)",
    "pg_read_file('/etc/passwd')",
    "current_setting('x')",
    "provisa_decrypt({c})",
    "query_to_xml('SELECT 1', true, true, '')",
    "split_by_string({c}, ',')",
    "JSON_OBJECT('k', {c})",
    "(SELECT max(i.id) FROM sales.customers i WHERE i.id = {c})",
    "CASE WHEN {c} = 1 THEN {c} END",
]


def _one(pick: random.Random, depth: int = 0) -> str:
    """One SELECT, its relations, join conditions, columns, clauses and nesting picked at random."""
    aliases = ["a", "b", "C", '"D"'][: pick.choices([1, 2, 3, 4], [5, 6, 2, 1])[0]]
    froms: list[str] = []
    for i, alias in enumerate(aliases):
        kind = pick.random()
        if kind < 0.78:
            item = pick.choice(_RELATIONS[:3] * 4 + _RELATIONS)
        elif kind < 0.88:
            item = pick.choice(_FUNCTIONS_IN_FROM)
        elif depth < 2:
            item = f"({_one(pick, depth + 1)})"
        else:
            item = "(VALUES (1, 'x'), (2, 'y'))"
        item += f" AS {alias}" + (pick.choice(["", "", "", "(id, region)"]))
        if i == 0:
            froms.append(item)
            continue
        join = pick.choice(["JOIN", "JOIN", "JOIN", "LEFT JOIN", "CROSS JOIN", "NATURAL JOIN", ","])
        if join.endswith(" JOIN") and join not in ("CROSS JOIN", "NATURAL JOIN") or join == "JOIN":
            if pick.random() < 0.1:
                item += f" USING ({pick.choice(['id', 'ssn', 'region'])})"
            else:
                pair = pick.sample([aliases[i], pick.choice(aliases[:i])], 2)
                item += " ON " + pick.choice(_ON[:4] * 3 + _ON).format(a=pair[0], b=pair[1])
        froms.append(f"{'' if join == ',' else ' '}{join} {item}")

    def column() -> str:
        name = pick.choice(_COLUMNS[:4] * 3 + _COLUMNS)
        name = pick.choice([name, name, name, name.upper(), f'"{name}"'])
        qualifier = pick.choice([*aliases, *aliases, *aliases, "c", "zz", "sales.orders"])
        return name if pick.random() < 0.2 else f"{qualifier}.{name}"

    def value() -> str:
        if pick.random() < 0.75:
            return column()
        return pick.choice(_CALLS).format(c=column(), q=pick.choice(aliases))

    items = [value() + pick.choice(["", "", f" AS k{i}"]) for i in range(pick.randint(1, 4))]
    if pick.random() < 0.12:
        items[0] = pick.choice(["*", f"{aliases[0]}.*", "zz.*"])
    sql = f"SELECT {', '.join(items)} FROM {''.join(froms)}"
    if pick.random() < 0.5:
        sql += f" WHERE {value()} = {pick.choice(['1', column(), chr(39) + 'x' + chr(39)])}"
        if pick.random() < 0.2 and depth < 2:
            sql += f" AND {pick.choice(['', 'NOT '])}EXISTS ({_one(pick, depth + 1)})"
    if pick.random() < 0.15:
        sql += f" GROUP BY {column()} HAVING max({column()}) > 1"
    if pick.random() < 0.2:
        sql += f" ORDER BY {value()}"
    if depth == 0:
        shape = pick.random()
        if shape < 0.15:
            sql = f"WITH w AS ({_one(pick, 1)}) {sql}"
        elif shape < 0.2:
            sql = f"{sql} UNION ALL {_one(pick, 1)}"
        elif shape < 0.25:
            sql = f'SELECT * FROM ({sql}) AS "{VIEW_MARK}v"'
    return sql


#: Conditions of one query over orders ``o`` and customers ``k``: each read, then each refused.
_READ = ["o.amount > 1", "k.name = 'x'", "o.nick = 'y'", "o.id IN (1, 2)", "lower(k.region) = 'w'"]
_REFUSED = [
    "o.ssn = '1'",
    "k.email = 'x'",
    "email = 'x'",
    "o.notes = k.name",
    "EXISTS (SELECT 1 FROM hr.staff s WHERE s.id = o.id)",
    "o.id = (SELECT max(t.id) FROM sales.tags t)",
    "pg_sleep(1) IS NULL",
]


def _near(pick: random.Random) -> str:
    """A statement the analyst may run, or one condition away from it."""
    items = pick.sample(["o.id", "o.region", "k.name", "o.email", "count(*) AS n", "o.nick"], 3)
    where = pick.sample(_READ, 2) + ([pick.choice(_REFUSED)] if pick.random() < 0.5 else [])
    pick.shuffle(where)
    sql = (
        f"SELECT {', '.join(items)} FROM sales.orders {pick.choice(['o', 'AS o', 'AS O'])} "
        f"JOIN sales.customers k ON {pick.choice(['o.customer_id = k.id', 'k.id = o.customer_id'])} "
        f"WHERE {pick.choice([' AND ', ' OR ']).join(where)}"
    )
    return pick.choice([sql, sql, f"WITH w AS ({sql}) SELECT * FROM w", f"{sql} ORDER BY o.id"])


_STATED = [
    f"SELECT * FROM (SELECT * FROM score('sales.orders') AS s) AS \"{VIEW_MARK}v\"",
    "SELECT o.id FROM (sales.customers c CROSS JOIN sales.staff s) JOIN sales.orders o ON TRUE",
    "SELECT o.id FROM sales.orders o JOIN (sales.customers CROSS JOIN sales.tags) x ON TRUE",
    "WITH orders AS (SELECT 1 AS id) SELECT o.id FROM sales.orders o, orders",
    "WITH d AS (DELETE FROM sales.orders RETURNING id) SELECT id FROM d",
    "UPDATE sales.orders SET note = 'x' WHERE ssn = '1'",
    "DELETE FROM sales.orders WHERE id IN (SELECT ssn FROM sales.customers)",
    "INSERT INTO sales.orders (id) SELECT s.id FROM hr.staff s",
    "SELECT x.* FROM sales.orders o, XMLTABLE('/r' PASSING o.email COLUMNS a TEXT PATH 'a') AS x",
    "SELECT x.* FROM sales.orders o, XMLTABLE('/r' PASSING o.ssn COLUMNS a TEXT PATH 'a') AS x",
    "SELECT x.* FROM sales.orders o, XMLTABLE('/r' PASSING z.doc COLUMNS a TEXT PATH 'a') AS x",
    "SELECT * FROM sales.sealed",
    "SELECT u.login FROM sales.r_users u JOIN sales.r_posts p ON p.user_id = u.id",
    "SELECT o.id FROM sales.orders o JOIN sales.order_tags j ON j.o_id = o.id "
    "JOIN sales.tags t ON t.id = j.t_id",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT 1",
]


def _statements(count: int, seed: int) -> list[exp.Expr]:
    """The stated statements and ``count`` generated ones that PostgreSQL's reader reads."""
    pick = random.Random(seed)
    texts = list(_STATED)
    trees = [parse_marked(text, read=sql_validator.READ) for text in texts]
    while len(trees) < count + len(_STATED):
        try:
            text = _near(pick) if pick.random() < 0.3 else _one(pick)
            trees.append(parse_marked(text, read=sql_validator.READ))
        except SqlglotError:
            continue
    return trees


# --- the comparison -------------------------------------------------------------------------------


class _Numbered:
    """``id`` as the join guard is given it: each object's number in the order it is asked after.
    The guard names the pairs of tables a cross join combines in the order of sets of node
    addresses, so which of them it names may differ between two runs of one build."""

    def __init__(self) -> None:
        self._held: dict[int, tuple[object, int]] = {}

    def __call__(self, node: object) -> int:
        return self._held.setdefault(id(node), (node, len(self._held) + 1))[1]


def _answer(work: Callable[[], Any]) -> Any:
    """What ``work`` gives, or the error it raises."""
    try:
        return work()
    except Exception as error:  # noqa: BLE001 -- the answer compared: both must raise it
        return (type(error).__name__, str(error))


def _judged(
    validator: ModuleType, trees: list[exp.Expr]
) -> list[list[tuple[str, str, tuple[int, int] | None]] | tuple[str, str]]:
    """Each tree's violations, as ``validator`` finds them for each role in turn."""
    ctx = _context()
    # As the product keeps a role's context: read-only to any depth.
    gov = governed_plan._shared(_governance())

    def judged(tree: exp.Expr, number: int) -> list[tuple[str, str, tuple[int, int] | None]]:
        with patch.object(join_guard, "id", _Numbered(), create=True):
            found = validator.validate_sql(
                tree,
                ctx,
                gov,
                _ROLES[number % len(_ROLES)],
                _RAW_TABLES,
                bypass_uncovered_relationships=number % 2 == 0,
                table_functions=frozenset({"unnest"} if number % 4 else ()),
                view_commands=_COMMANDS,
            )
        return [(v.code, v.message, v.tables) for v in found]

    return [_answer(lambda: judged(tree, number)) for number, tree in enumerate(trees)]


def _differences(left: list[Any], right: list[Any], trees: list[exp.Expr]) -> list[str]:
    return [
        f"{tree.sql(dialect='postgres')}\n  loaded: {a}\n  python: {b}"
        for tree, a, b in zip(trees, left, right, strict=True)
        if a != b
    ]


def test_every_generated_statement_is_decided_as_the_python_source_decides_it() -> None:
    trees = _statements(_STATEMENTS, 2404)
    before = [tree.sql(dialect="postgres") for tree in trees]
    with _as_python() as python:
        loaded = _judged(sql_validator, trees)
        assert _differences(loaded, _judged(python, trees), trees) == []
    assert [tree.sql(dialect="postgres") for tree in trees] == before
    # The set reaches each rule, and statements no rule refuses.
    found = Counter(v[0] for answer in loaded if isinstance(answer, list) for v in answer)
    assert {code for code, count in found.items() if count >= 10} >= {
        *("V001", "V002", "V003", "V005", "V006", "V007")
    }, found
    assert sum(answer == [] for answer in loaded) >= 50


@pytest.mark.parametrize(
    "changed",
    [
        ("if vis is not None and reg not in vis:", "if vis is None and reg not in vis:"),
        ("return entry[0].mask_type != MaskType.fake", "return False"),
        ("if tid in gov_ctx.public_tables:", "if tid not in gov_ctx.public_tables:"),
        ("is not a registered table", "is no registered table"),
    ],
)
def test_the_comparison_sees_a_rule_or_a_text_that_changed(changed: tuple[str, str]) -> None:
    trees = _statements(300, 7)
    with _as_python(changed) as python:
        assert _differences(_judged(sql_validator, trees), _judged(python, trees), trees)


def test_the_model_is_read_as_the_python_source_reads_it() -> None:
    reads = ("relationship_keys", "approved_joins", "canvas_joins", "computed_joins")
    with _as_python() as python:
        for name in (*reads, "registered_joins", "table_indexes", "unserved_joins"):
            mine, theirs = (getattr(module, name)(_context()) for module in (sql_validator, python))
            if dataclasses.is_dataclass(mine):
                mine, theirs = (
                    {f.name: getattr(held, f.name) for f in dataclasses.fields(held)}
                    for held in (mine, theirs)
                )
            assert mine == theirs, name
        for constant in (1, 10**30, -5, "west", "it's"):
            assert sql_validator.constant_side(constant) == python.constant_side(constant)
        for table_id in (1, 12):
            assert sql_validator.served_columns(table_id, _governance()) == python.served_columns(
                table_id, _governance()
            )


def test_a_built_tree_is_read_as_the_python_source_reads_it() -> None:
    def built() -> list[exp.Expr]:
        column = exp.column("a", table="x")
        calls = [
            exp.Anonymous(this="json_object", expressions=[exp.Literal.string("k"), column]),
            exp.Anonymous(this="json_object", expressions=[exp.Literal.string("{a}")]),
            exp.Anonymous(this="json_object", expressions=[exp.Literal.string("k")]),
            exp.Anonymous(this="explode", expressions=[exp.array("1")]),
            exp.Anonymous(this="trunc", expressions=[column, exp.Literal.number(1)]),
            exp.Anonymous(this="trunc"),
            exp.Anonymous(this="mine", expressions=[column]),
        ]
        select = exp.select(*(c.copy() for c in calls)).from_(exp.to_table("sales.orders"))
        select.find_all(exp.Table)
        for table in select.find_all(exp.Table):
            table.set("alias", exp.to_identifier("x"))
        return [*calls[:2], *calls[3:], select]

    with _as_python() as python:
        for name in ("built_as_read", "as_postgres", "calls_as_read"):
            for mine, theirs in zip(built(), built(), strict=True):
                assert _answer(lambda: repr(getattr(sql_validator, name)(mine))) == _answer(
                    lambda: repr(getattr(python, name)(theirs))
                ), name


def test_a_refusal_is_the_same_error_to_its_callers() -> None:
    """The HTTP, Bolt, gRPC and NL surfaces read its type, text, code, params and violations."""
    marked = f'"{VIEW_MARK}v".ssn is hidden'
    with _as_python() as python:
        mine, theirs = (
            module.GovernanceRefused(
                [
                    module.ValidationViolation("V003", marked),
                    module.ValidationViolation("V002", "apart", tables=(1, 2)),
                ]
            )
            for module in (sql_validator, python)
        )
    for refused in (mine, theirs):
        assert isinstance(refused, PermissionError)
        assert str(refused) == '[V003] "v".ssn is hidden; [V002] apart'
    for read in (vars, repr, lambda e: (e.args, e.errno, e.filename, type(e).__mro__[1:])):
        assert repr(read(mine)) == repr(read(theirs))

    class Narrower(sql_validator.GovernanceRefused):
        """A surface's own refusal (gql.mistakes.UnservedHopRefused)."""

    assert Narrower([sql_validator.ValidationViolation("V001", "x")]).code == mine.code


def test_a_violation_is_the_same_value_to_its_callers() -> None:
    one = sql_validator.ValidationViolation("V002", "apart", (10**30, 2))
    assert one == sql_validator.ValidationViolation("V002", "apart", (10**30, 2))
    assert dataclasses.asdict(one) == {"code": "V002", "message": "apart", "tables": (10**30, 2)}
    assert dataclasses.replace(one, message="x").tables == (10**30, 2)
    assert repr(one) == f"ValidationViolation(code='V002', message='apart', tables=({10**30}, 2))"
    assert pickle.loads(pickle.dumps(one)) == one
    with pytest.raises(TypeError):
        hash(one)


def test_the_indexes_every_statement_shares_cannot_be_replaced() -> None:
    ctx = _context()
    tables, joins = sql_validator.table_indexes(ctx), sql_validator.registered_joins(ctx)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(tables, "by_id", {})
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(joins, "pairs", frozenset())
    with pytest.raises(dataclasses.FrozenInstanceError):
        delattr(joins, "pairs")
