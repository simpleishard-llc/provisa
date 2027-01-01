# Copyright (c) 2026 Kenneth Stott
# Canary: 4833a5e0-76f7-4d48-8001-4a63e5e870b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A materialized view's columns start with their sources' masks and hidden roles, stored as the
view's own, and stay as its owner leaves them (REQ-1922)."""

# Requirements: REQ-1922, REQ-2059, REQ-2180, REQ-2278, REQ-2281, REQ-2378

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables, sources, table_columns
from tests.unit.test_rebuild_overtaken import _ask, state  # noqa: F401

pytestmark = pytest.mark.unit

PARTIAL = {"type": "regex", "pattern": "^(.).*$", "replace": "$1***"}
LAST = {"type": "regex", "pattern": "^.*(.)$", "replace": "***$1"}
BOTH = ["reader", "steward"]


def _masked(mask: dict, *roles: str) -> list[dict]:
    return [{"to": list(roles or ("reader",)), "mask": mask}, {"mask": None}]


def _column(name: str, masks: list[dict] | None = None, readers=BOTH, **more: Any) -> dict:
    return {
        "name": name,
        "data_type": more.pop("data_type", "varchar"),
        "visible_to": list(readers),
        "masks": masks or [],
        **more,
    }


def _table(name: str, *columns: dict, **more: Any) -> dict:
    return {
        "source_id": "crm",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": list(columns),
        **more,
    }


def _view(name: str, sql: str, *columns: dict, materialize: bool = True) -> dict:
    return {
        "id": name,
        "sql": sql,
        "domain_id": "sales",
        "materialize": materialize,
        "columns": list(columns),
    }


def _raw(tables: list[dict], views: list[dict], **more: Any) -> dict[str, Any]:
    role = {"capabilities": ["usage"], "domain_access": ["sales"], "description": "Reads."}
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}, {"id": "hr"}],
        "roles": [{"id": "reader", **role}, {"id": "steward", **role}],
        "tables": tables,
        "views": views,
        **more,
    }


@pytest.fixture
async def conn(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    async with control_plane.org().acquire() as held:
        # Seeded in every org: the source a view is a table of.
        await held.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        yield held


async def _load(conn, raw: dict[str, Any]) -> None:
    from provisa.core.config_loader import apply_config, parse_config_dict

    await apply_config(parse_config_dict(raw), conn)


def _named(view: str):
    """A view of the file is registered as view_<its id>."""
    return registered_tables.c.table_name.in_([view, f"view_{view}"])


async def _held(conn, view: str) -> dict[str, tuple[list[dict], list[str]]]:
    rows = await conn.execute_core(
        select(table_columns.c.column_name, table_columns.c.masks, table_columns.c.visible_to)
        .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
        .where(_named(view), table_columns.c.retired.is_(False))
    )
    return {r.column_name: (r.masks, r.visible_to) for r in rows.fetchall()}


async def _reads(conn, view: str, column: str, role: str, data_type: str = "varchar") -> Any:
    """What ``role`` reads "abc" of the view's own column as."""
    from provisa.security.masking import apply_mask_to_value, resolve

    rule = resolve((await _held(conn, view))[column][0], [role], data_type)
    return "abc" if rule is None else apply_mask_to_value(rule, "abc", data_type)


CUSTOMERS = _table("customers", _column("id"), _column("email", _masked(PARTIAL)))


async def test_each_column_starts_with_the_mask_of_the_column_it_comes_from(conn):
    sql = "SELECT c.id, c.email AS contact FROM sales.customers c"
    await _load(conn, _raw([CUSTOMERS], [_view("mail", sql, _column("id"), _column("contact"))]))
    assert await _reads(conn, "mail", "contact", "reader") == "a***"
    assert await _reads(conn, "mail", "contact", "steward") == "abc"
    assert (await _held(conn, "mail"))["id"][0] == []


async def test_a_plain_view_is_given_none(conn):
    sql = "SELECT email FROM sales.customers"
    view = _view("mail", sql, _column("email"), materialize=False)
    await _load(conn, _raw([CUSTOMERS], [view]))
    assert (await _held(conn, "mail"))["email"][0] == []


async def test_a_mask_is_followed_through_a_plain_view_and_a_materialized_one(conn):
    views = [
        _view("last", "SELECT email FROM sales.view_mid", _column("email")),
        _view("mid", "SELECT email FROM sales.view_plain", _column("email")),
        _view("plain", "SELECT * FROM sales.customers", _column("id"), _column("email"),
              materialize=False),
    ]  # fmt: skip
    await _load(conn, _raw([CUSTOMERS], views))
    for view in ("mid", "last"):
        assert await _reads(conn, view, "email", "reader") == "a***"
        assert await _reads(conn, view, "email", "steward") == "abc"


async def test_a_column_computed_from_a_masked_one_is_masked_completely(conn):
    sql = "SELECT upper(email) AS shout, max(id) AS top FROM sales.customers GROUP BY 1"
    await _load(conn, _raw([CUSTOMERS], [_view("mail", sql, _column("shout"), _column("top"))]))
    assert await _reads(conn, "mail", "shout", "reader") == "****"
    assert await _reads(conn, "mail", "shout", "steward") == "abc"
    assert (await _held(conn, "mail"))["top"][0] == []


@pytest.mark.parametrize(("other", "read"), [(PARTIAL, "a***"), (LAST, "****")])
async def test_a_column_of_two_sources_is_masked_by_both(conn, other, read):
    leads = _table("leads", _column("mail", _masked(other)))
    sql = "SELECT email FROM sales.customers UNION ALL SELECT mail FROM sales.leads"
    await _load(conn, _raw([CUSTOMERS, leads], [_view("mail", sql, _column("email"))]))
    assert await _reads(conn, "mail", "email", "reader") == read
    assert await _reads(conn, "mail", "email", "steward") == "abc"


async def test_a_tag_rule_reaching_a_source_is_written_out_on_the_view(conn):
    """REQ-2278: the source holds no mask itself; the rule and the view are in one file."""
    raw = _raw(
        [_table("customers", _column("email", tags=["pii"]))],
        [_view("mail", "SELECT email FROM sales.customers", _column("email"))],
        column_rules=[{"tag_id": "pii", "role_id": "reader", "action": "mask", "mask": PARTIAL}],
    )
    raw["tables"][0]["columns"][0].pop("tags")
    raw["tag_assignments"] = [
        {
            "tag_id": "pii",
            "object_type": "column",
            "table_ref": "crm.public.customers",
            "column_name": "email",
        }
    ]
    await _load(conn, raw)
    assert await _reads(conn, "mail", "email", "reader") == "a***"
    assert await _reads(conn, "mail", "email", "steward") == "abc"


@pytest.mark.parametrize("expression", ["region", "email", "upper(region)"])
async def test_a_role_offered_synthetic_data_of_a_source_starts_completely_masked(conn, expression):
    """REQ-2180: the offer's role reads no real value of the source, whatever the column's own
    masks give it; every other role reads the column as its own list says."""
    from provisa.core import model_change
    from provisa.core.models import DataProduct
    from provisa.core.repositories import data_product as product_repo
    from provisa.core.schema_org import data_product_offers, data_product_tables

    source = _table("customers", _column("region"), _column("email", _masked(PARTIAL)))
    await _load(conn, _raw([source], []))
    customers = select(registered_tables.c.id).where(registered_tables.c.table_name == "customers")
    table_id = (await conn.execute_core(customers)).scalar_one()
    async with model_change.scope("test"):
        product = DataProduct(id="c360", domain_id="sales", name="C360", created_by="o1")
        await product_repo.upsert(conn, product)
        await conn.execute_core(
            insert(data_product_tables).values(product_id="c360", table_id=table_id)
        )
        await conn.execute_core(
            update(data_product_offers)
            .where(data_product_offers.c.product_id == "c360")
            .values(data_level="synthetic", role_id="reader")
        )
    view = _view("mail", f"SELECT {expression} AS x FROM sales.customers", _column("x"))
    await _load(conn, _raw([source], [view]))
    assert await _reads(conn, "mail", "x", "reader") == "****"
    assert await _reads(conn, "mail", "x", "steward") == "abc"


async def test_a_computed_source_column_passes_its_inputs_masks_on(conn):
    """REQ-2378."""
    source = {**CUSTOMERS, "computed_columns": [{"name": "loud", "expression": "upper(email)"}]}
    sql = "SELECT loud FROM sales.customers"
    await _load(conn, _raw([source], [_view("mail", sql, _column("loud"))]))
    assert await _reads(conn, "mail", "loud", "reader") == "****"
    assert await _reads(conn, "mail", "loud", "steward") == "abc"


async def test_a_role_hidden_a_source_column_is_not_granted_the_views(conn):
    source = _table("customers", _column("id"), _column("email", readers=["steward"]))
    sql = "SELECT id, email FROM sales.customers"
    await _load(conn, _raw([source], [_view("mail", sql, _column("id"), _column("email"))]))
    held = await _held(conn, "mail")
    assert held["id"][1] == BOTH
    assert held["email"][1] == ["steward"]


NULL_MASK = {"type": "constant", "value": None}


@pytest.mark.parametrize(
    ("data_type", "mask"),
    [
        ("integer", NULL_MASK),
        ("varchar", NULL_MASK),
        # A mask that fits the source's text and not the view's number would mask it completely.
        ("integer", PARTIAL),
    ],
)
async def test_a_role_masked_a_key_as_null_is_not_granted_the_views_key(conn, data_type, mask):
    """REQ-1922, REQ-742: a NULL mask may be saved on a NOT NULL column, yet a view's primary key
    copied from a column read as NULL is hidden from that reader, never stored masked as NULL."""
    of_source = "varchar" if mask is PARTIAL else data_type
    source = _table(
        "customers", _column("id", _masked(mask), data_type=of_source), _column("email")
    )
    key = _column("id", data_type=data_type, is_primary_key=True)
    sql = "SELECT id, email FROM sales.customers"
    await _load(conn, _raw([source], [_view("mail", sql, key, _column("email"))]))
    held = await _held(conn, "mail")
    assert held["id"] == ([], ["steward"])
    assert held["email"] == ([], BOTH)


async def test_a_view_key_masked_by_a_value_is_read_through_its_mask(conn):
    source = _table("customers", _column("id", _masked(PARTIAL)))
    key = _column("id", is_primary_key=True)
    await _load(conn, _raw([source], [_view("mail", "SELECT id FROM sales.customers", key)]))
    assert (await _held(conn, "mail"))["id"][1] == BOTH
    assert await _reads(conn, "mail", "id", "reader") == "a***"


async def test_a_view_column_that_is_no_key_is_masked_as_null(conn):
    source = _table("customers", _column("id", _masked(NULL_MASK), data_type="integer"))
    column = _column("id", data_type="integer")
    await _load(conn, _raw([source], [_view("mail", "SELECT id FROM sales.customers", column)]))
    assert (await _held(conn, "mail"))["id"][1] == BOTH
    assert await _reads(conn, "mail", "id", "reader", "integer") is None


async def test_a_role_served_nothing_of_a_source_its_domain_gives_it_is_restricted(conn):
    """Its domains reach the table: what keeps it from the column is the column's own readers."""
    source = _table("customers", _column("email", readers=["steward"]))
    view = _view("mail", "SELECT email FROM sales.customers", _column("email"))
    await _load(conn, _raw([source], [view]))
    assert (await _held(conn, "mail"))["email"][1] == ["steward"]


async def test_a_role_only_the_domain_of_a_source_stops_is_not_restricted_by_it(conn):
    """Only role restrictions are copied: not the reach of the source's domain."""
    source = {**_table("customers", _column("email", readers=["steward"])), "domain_id": "hr"}
    view = _view("mail", "SELECT email FROM hr.customers", _column("email"))
    await _load(conn, _raw([source], [view]))
    assert (await _held(conn, "mail"))["email"][1] == BOTH


_PLATFORM = {
    "regions": [
        {"id": r, "description": f"The {r} region", "purposes": ["residency"]} for r in ("eu", "us")
    ]
}


@pytest.fixture
def _in_region_eu():
    """A platform of regions, this node in eu."""
    from provisa.core import process_region
    from tests.region_launch import kept_launch

    with kept_launch():
        process_region.bind_launch(_PLATFORM, requested="eu")
        yield


def _homed(source: dict, *columns: dict, sql: str) -> dict[str, Any]:
    """A file that homes the view mail, made by ``sql``, in region eu."""
    raw = _raw([source], [{**_view("mail", sql, *columns), "region": "eu"}])
    stores = [
        {"id": "db", "url": "postgresql://h/d", "kind": "pg"},
        {"id": "cache", "url": "redis://h"},
    ]
    held = {
        **dict.fromkeys(("engine", "replicas", "views", "state", "record"), "db"),
        "cache": "cache",
    }
    regions = [{"id": r, **held} for r in ("eu", "us")]
    return raw | {"platform": _PLATFORM, "stores": stores, "regions": regions}


HIDDEN = _table("customers", _column("id", readers=["steward"]),
                _column("email", _masked(PARTIAL), ["steward"]))  # fmt: skip


@pytest.mark.usefixtures("_in_region_eu")
async def test_the_readers_a_file_names_on_a_view_of_a_region_stand(conn):
    """REQ-1921: what the other regions read of a view a file homes in one is its author's to say.
    Its sources' masks are still its start."""
    raw = _homed(
        HIDDEN, _column("id"), _column("email"), sql="SELECT id, email FROM sales.customers"
    )
    for _load_again in range(2):
        await _load(conn, raw)
        held = await _held(conn, "mail")
        assert [held[c][1] for c in ("id", "email")] == [BOTH, BOTH]
        assert await _reads(conn, "mail", "email", "reader") == "a***"
    record = await conn.execute_core(
        select(table_columns.c.rules_from)
        .join(registered_tables, registered_tables.c.id == table_columns.c.table_id)
        .where(_named("mail"), table_columns.c.column_name == "id")
    )
    assert record.scalar_one()["readers"] == []  # none was taken from its readers


@pytest.mark.usefixtures("_in_region_eu")
async def test_a_view_of_a_region_that_is_saved_starts_with_its_sources_readers(conn):
    """A view made in the admin starts in the region it is made in: no one chose it."""
    from provisa.core import model_change
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_rules import copy_source_rules, stored_rules

    raw = _homed(HIDDEN, _column("id"), sql="SELECT id FROM sales.customers")
    await _load(conn, {**raw, "views": []})
    view = next(t for t in parse_config_dict(raw).tables if t.table_name == "view_mail")
    assert view.region == "eu"
    async with model_change.scope("test"), conn.transaction():
        before = await stored_rules(conn)
        table_id = await table_repo.upsert(conn, view)
        await copy_source_rules(conn, before, only=table_id)
    assert (await _held(conn, "mail"))["id"][1] == ["steward"]


async def _set(conn, view: str, **values: Any) -> None:
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo

    async with model_change.scope("test"):
        async with conn.transaction():
            found = select(registered_tables.c.id).where(_named(view))
            table_id = (await conn.execute_core(found)).scalar_one()
            await table_repo.update_column_values(conn, table_id, "email", values)


async def test_what_the_owner_changes_stays_when_the_file_is_loaded_again(conn):
    source = _table("customers", _column("id"), _column("email", _masked(PARTIAL), ["reader"]))
    sql = "SELECT id, email FROM sales.customers"
    raw = _raw([source], [_view("mail", sql, _column("id"), _column("email"))])
    await _load(conn, raw)
    first = (await _held(conn, "mail"))["email"]
    assert first[1] == ["reader"] and first[0]
    await _load(conn, raw)  # the file states neither: what it was given is not lost
    assert (await _held(conn, "mail"))["email"] == first
    await _set(conn, "mail", masks=[], visible_to=BOTH)
    await _load(conn, raw)
    assert (await _held(conn, "mail"))["email"] == ([], BOTH)


async def test_a_change_at_a_source_does_not_follow(conn):
    sql = "SELECT email FROM sales.customers"
    view = _view("mail", sql, _column("email"))
    await _load(conn, _raw([_table("customers", _column("id"), _column("email"))], [view]))
    await _load(conn, _raw([CUSTOMERS], [view]))
    assert (await _held(conn, "mail"))["email"][0] == []


async def test_a_stricter_mask_the_registration_states_is_kept_as_stated(conn):
    own = [{"mask": {"type": "constant", "value": "gone"}}]
    view = _view("mail", "SELECT email FROM sales.customers", _column("email", own))
    await _load(conn, _raw([_table("customers", _column("email"))], [view]))
    assert await _reads(conn, "mail", "email", "steward") == "gone"


async def test_a_mask_the_registration_states_stands_on_a_computed_column(conn):
    own = [{"to": ["reader"], "mask": {"type": "constant", "value": "withheld"}}, {"mask": None}]
    sql = "SELECT upper(email) AS shout FROM sales.customers"
    await _load(conn, _raw([CUSTOMERS], [_view("mail", sql, _column("shout", own))]))
    assert await _reads(conn, "mail", "shout", "reader") == "withheld"
    assert await _reads(conn, "mail", "shout", "steward") == "abc"


async def test_a_column_that_cannot_be_placed_takes_the_masks_of_every_table_read(conn):
    sql = "SELECT x.* FROM sales.customers c, unnest(some_function(c)) AS x"
    await _load(conn, _raw([CUSTOMERS], [_view("mail", sql, _column("whatever"))]))
    assert await _reads(conn, "mail", "whatever", "reader") == "****"


async def test_a_versions_times_start_with_the_rules_of_the_times_they_are_read_from(conn):
    """REQ-2064: the view answers them beside its definition's columns."""
    times = {"data_type": "timestamp"}
    source = _table(
        "orders",
        _column("id"),
        _column("email", _masked(PARTIAL)),
        _column("placed", _masked({"type": "constant", "value": None}), **times),
        _column("landed", **times),
    )
    view = {
        **_view(
            "kept",
            "SELECT id, email, placed, landed FROM sales.orders",
            _column("id"),
            _column("email"),
            _column("placed", **times),
            _column("landed", **times),
        ),
        "business_key": ["id"],
        "valid_time": "placed",
        "recorded_time": "landed",
    }
    await _load(conn, _raw([source], [view]))
    held = await _held(conn, "kept")
    masked = {name for name, (masks, _readers) in held.items() if masks}
    assert masked == {"email", "placed", "source_from", "source_to"}
    assert "recorded_at" in held


async def test_saving_copies_only_for_the_columns_the_save_adds(conn):
    from provisa.core import model_change
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_rules import copy_source_rules, stored_rules

    sql = "SELECT email FROM sales.customers"
    await _load(conn, _raw([CUSTOMERS], [_view("mail", sql, _column("email"))]))
    await _set(conn, "mail", masks=[])
    wider = _view(
        "mail", "SELECT email, email AS again FROM sales.customers", _column("email"),
        _column("again"),
    )  # fmt: skip
    config = parse_config_dict(_raw([CUSTOMERS], [wider]))
    model = next(t for t in config.tables if t.view_sql)
    async with model_change.scope("test"):
        async with conn.transaction():
            before = await stored_rules(conn)
            table_id = await table_repo.upsert(conn, model)
            assert table_id is not None
            await copy_source_rules(conn, before, only=table_id)
    assert (await _held(conn, "mail"))["email"][0] == []
    assert await _reads(conn, "mail", "again", "reader") == "a***"


ANIMALS = (
    [
        ("id", "integer"),
        ("animal_name", "varchar"),
        ("color", "varchar"),
        ("born", "date"),
        ("chip", "varchar"),
        ("breeder", "varchar"),
    ],
    [],
)
YEAR = {"type": "truncate", "precision": "year"}


@pytest.fixture
async def golden_animal(control_plane):
    """Entity animal and its views registered, its name, chip and birth date masked for reader and
    its breeder hidden from it; and a function registering its adopted golden record."""
    from provisa.core import model_change
    from provisa.core.models import Column, GoldenRecord, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import roles
    from provisa.entities import golden, groundings, store, views
    from provisa.mv.source_rules import copy_source_rules, stored_rules
    from tests.unit.test_entity_attributes_from_term import _ref, _table as _source, _term

    async with control_plane.org().acquire() as conn:
        for role in BOTH:
            await conn.execute_core(insert(roles).values(id=role, capabilities=[]))
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        animal = await _term(conn, "animal")
        table = await _source(conn, "animals", ANIMALS, cls=animal)
        for column, role, space in (
            ("animal_name", "name", None),
            ("chip", "identifier", "email_address"),
        ):
            await _ref(conn, animal, table, column)
            await groundings.confirm_role(conn, table, column, role=role, key_space=space, by="s")
        for column, masks, readers in (
            ("id", [], BOTH),
            ("animal_name", _masked(PARTIAL), BOTH),
            ("color", [], BOTH),
            ("born", _masked(YEAR), BOTH),
            ("chip", _masked(LAST), BOTH),
            ("breeder", [], ["steward"]),
        ):
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == table, table_columns.c.column_name == column)
                .values(masks=masks, visible_to=readers)
            )
        async with model_change.scope("test"):
            await store.create_entity(conn, animal, by="s")
            await views.sync(conn)

        async def adopt(sql: str | None = None, *, left_out: tuple[str, ...] = ()) -> None:
            columns = golden.record_columns(
                "animal", await groundings.entity_sources(conn, "animal")
            )
            async with model_change.scope("test"):
                before = await stored_rules(conn)
                table_id = await table_repo.upsert(
                    conn,
                    Table(
                        source_id=DERIVED_SOURCE_ID,
                        domain_id="crm",
                        schema_name="views",
                        table_name="golden_animal",
                        view_sql=sql or golden.record_sql("animal", columns),
                        materialize=True,
                        golden_record=GoldenRecord(
                            entity="animal",
                            columns=golden.column_names(columns) if left_out else None,
                        ),
                        columns=[
                            Column(name=n, data_type="varchar", visible_to=BOTH)
                            for n in golden.column_names(columns)
                            if n not in left_out
                        ],
                    ),
                )
                assert table_id is not None
                await copy_source_rules(conn, before, only=table_id)

        yield conn, adopt


async def _source_rules(conn, table: str, masks: dict[str, list[dict]]) -> None:
    """Every column of ``table`` read by both roles, through ``masks`` alone."""
    of_table = select(registered_tables.c.id).where(registered_tables.c.table_name == table)
    table_id = (await conn.execute_core(of_table)).scalar_one()
    names = select(table_columns.c.column_name).where(table_columns.c.table_id == table_id)
    for name in (await conn.execute_core(names)).scalars().all():
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == table_id, table_columns.c.column_name == name)
            .values(masks=masks.get(name, []), visible_to=BOTH)
        )


async def test_each_column_of_a_golden_record_starts_with_its_own_sources_rules(golden_animal):
    """REQ-2281: its definition folds every value out of one column; the masks are told apart."""
    conn, adopt = golden_animal
    await adopt()
    held = await _held(conn, "golden_animal")
    assert held["hub_key"] == held["color"] == ([], BOTH)
    read = {c: await _reads(conn, "golden_animal", c, "reader") for c in held}
    assert read == {
        "hub_key": "abc",
        "display_name": "a***",
        "aliases": "****",
        "sources": "****",
        "email_address": "***c",
        "born": "****",  # a year of a date is no mask of its text
        "breeder": "abc",
        "color": "abc",
    }
    assert {c: await _reads(conn, "golden_animal", c, "steward") for c in held} == dict.fromkeys(
        held, "abc"
    )
    # The sources are told by every column of their rows, the hidden breeder among them.
    hidden = {"breeder", "sources"}
    assert {c for c, (_masks, readers) in held.items() if readers == ["steward"]} == hidden
    assert all(readers == BOTH for c, (_masks, readers) in held.items() if c not in hidden)


@pytest.mark.parametrize("column", ["animal_name", "chip", "color"])
async def test_a_role_reading_a_source_column_masked_starts_with_the_sources_masked(
    golden_animal, column
):
    """REQ-1922, REQ-2281: whichever of a name, an identifier and an attribute it reads masked."""
    conn, adopt = golden_animal
    await _source_rules(conn, "animals", {column: _masked(PARTIAL)})
    await adopt()
    assert await _reads(conn, "golden_animal", "sources", "reader") == "****"
    assert await _reads(conn, "golden_animal", "sources", "steward") == "abc"
    assert (await _held(conn, "golden_animal"))["sources"][1] == BOTH


async def test_a_lookups_mask_is_on_the_value_looked_up_and_not_on_the_sources(golden_animal):
    """REQ-2281: a table only looked up in is no source of the record; the column of the source
    that refers to it is one the source is told by."""
    from provisa.core.schema_org import relationships
    from tests.unit.test_entity_attributes_from_term import _table as _source

    conn, adopt = golden_animal
    shades = await _source(conn, "shades", ([("code", "varchar"), ("label", "varchar")], []))
    animals = select(registered_tables.c.id).where(registered_tables.c.table_name == "animals")
    await conn.execute_core(
        insert(relationships).values(
            id="animal_shade",
            relation_kind="lookup",
            relation_kind_confirmed=True,
            source_table_id=(await conn.execute_core(animals)).scalar_one(),
            source_column="color",
            target_table_id=shades,
            target_column="code",
            cardinality="many-to-one",
        )
    )
    await _source_rules(conn, "animals", {})
    await _source_rules(conn, "shades", {"label": _masked(PARTIAL)})
    await adopt()
    assert await _reads(conn, "golden_animal", "shades_label", "reader") == "a***"
    assert (await _held(conn, "golden_animal"))["sources"] == ([], BOTH)


async def test_a_golden_record_starts_with_a_mask_set_on_the_entitys_own_table(golden_animal):
    conn, adopt = golden_animal
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo
    from provisa.entities.served import values_table

    table_id = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                registered_tables.c.table_name == values_table("animal").table_name
            )
        )
    ).scalar_one()
    async with model_change.scope("test"):
        await table_repo.update_column_values(
            conn, table_id, "value", {"masks": _masked(PARTIAL, "steward")}
        )
    await adopt()
    assert await _reads(conn, "golden_animal", "color", "steward") == "a***"
    assert await _reads(conn, "golden_animal", "display_name", "steward") == "abc"


async def _ground_chip_two(conn) -> None:
    """A second table of animals, its chip hidden from reader: another source of the record's
    email_address, whose definition stays as it was."""
    from provisa.entities import groundings
    from provisa.core.schema_org import glossary_terms
    from tests.unit.test_entity_attributes_from_term import _ref, _table as _source

    animal = (
        await conn.execute_core(
            select(glossary_terms.c.id).where(glossary_terms.c.name == "animal")
        )
    ).scalar_one()
    table = await _source(
        conn, "strays", ([("id", "integer"), ("chip", "varchar")], []), cls=animal
    )
    await _ref(conn, animal, table, "chip")
    await groundings.confirm_role(
        conn, table, "chip", role="identifier", key_space="email_address", by="s"
    )
    for column, readers in (("id", BOTH), ("chip", ["steward"])):
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == table, table_columns.c.column_name == column)
            .values(visible_to=readers)
        )


async def _owner_opens(conn, view: str) -> None:
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo

    found = select(registered_tables.c.id).where(_named(view))
    table_id = (await conn.execute_core(found)).scalar_one()
    async with model_change.scope("test"):
        for name in await _held(conn, view):
            await table_repo.update_column_values(
                conn, table_id, name, {"masks": [], "visible_to": BOTH}
            )


async def test_a_golden_record_whose_entity_gains_a_source_is_given_its_rules_once(golden_animal):
    """REQ-1922, REQ-2281: only the columns that source feeds; the others stay as their owner made
    them."""
    conn, adopt = golden_animal
    await adopt()
    await _owner_opens(conn, "golden_animal")
    await _ground_chip_two(conn)
    await adopt()
    held = await _held(conn, "golden_animal")
    narrowed = {c for c, (_masks, readers) in held.items() if readers == ["steward"]}
    assert narrowed == {"email_address", "sources"}
    assert all(masks == [] for masks, _readers in held.values())
    await _owner_opens(conn, "golden_animal")
    await adopt()
    assert set(map(str, (await _held(conn, "golden_animal")).values())) == {str(([], BOTH))}


async def test_a_golden_record_its_owner_edits_gains_no_source_by_it(golden_animal):
    """REQ-1922: every value of the entity is held in one column, which each column still reads."""
    from provisa.entities import golden, groundings

    conn, adopt = golden_animal
    await adopt()
    before = await _held(conn, "golden_animal")
    columns = golden.record_columns("animal", await groundings.entity_sources(conn, "animal"))
    edited = golden.record_sql("animal", columns) + " AND h.display_name <> 'Rex'"
    await adopt(edited)
    after = await _held(conn, "golden_animal")
    assert after["color"] == before["color"] == ([], BOTH)
    for name in before:
        read = [await _reads(conn, "golden_animal", name, r) for r in BOTH]
        assert read[1] == "abc", name
    await _owner_opens(conn, "golden_animal")
    await adopt(edited + " AND h.display_name <> 'Tom'")
    assert set(map(str, (await _held(conn, "golden_animal")).values())) == {str(([], BOTH))}


async def test_a_metric_saved_over_another_column_gives_its_views_that_ones_rules(conn):
    """REQ-1318: saving a metric writes the definition of each view declared from it again."""
    from provisa.api.admin._metric_views import compile_view_metrics_sql, regenerate_metric_views
    from provisa.core import model_change
    from provisa.core.models import Column, Metric, Table, ViewMetricsSpec
    from provisa.core.repositories import metric as metric_repo
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_rules import copy_source_rules, stored_rules

    customers = _table(
        "customers", _column("region"), _column("id"), _column("email", _masked(PARTIAL))
    )
    await _load(conn, _raw([customers], []))
    spec = ViewMetricsSpec(metrics=["last_one"], dimensions=["region"])

    async def metric(expression: str) -> None:
        await metric_repo.upsert(conn, Metric(name="last_one", expression=expression))

    async with model_change.scope("test"):
        await metric("MAX(customers.id)")
        before = await stored_rules(conn)
        table_id = await table_repo.upsert(
            conn,
            Table(
                source_id=DERIVED_SOURCE_ID,
                domain_id="sales",
                schema_name="views",
                table_name="tops",
                view_sql=await compile_view_metrics_sql(conn, spec),
                materialize=True,
                columns=[
                    Column(name=n, data_type="varchar", visible_to=BOTH)
                    for n in ("region", "last_one")
                ],
            ),
        )
        assert table_id is not None
        await table_repo.update_values(conn, table_id, {"view_metrics": spec.model_dump()})
        await copy_source_rules(conn, before, only=table_id)
        assert await _held(conn, "tops") == dict.fromkeys(("region", "last_one"), ([], BOTH))
        await metric("MAX(customers.id || customers.email)")
        assert await regenerate_metric_views(conn, "last_one", identity=None) == ["tops"]
    assert (await _held(conn, "tops"))["region"] == ([], BOTH)
    assert await _reads(conn, "tops", "last_one", "reader") == "****"
    assert await _reads(conn, "tops", "last_one", "steward") == "abc"


async def test_a_golden_record_its_owner_edited_is_given_the_rules_of_a_source_gained(
    golden_animal,
):
    """REQ-1922, REQ-2281: once, and to the columns that source feeds alone."""
    from provisa.entities import golden, groundings

    conn, adopt = golden_animal
    await adopt()
    columns = golden.record_columns("animal", await groundings.entity_sources(conn, "animal"))
    edited = golden.record_sql("animal", columns) + " AND h.display_name <> 'Rex'"
    await adopt(edited)
    await _owner_opens(conn, "golden_animal")
    await _ground_chip_two(conn)
    await adopt(edited)
    held = await _held(conn, "golden_animal")
    narrowed = {c for c, (_masks, readers) in held.items() if readers == ["steward"]}
    assert narrowed == {"email_address", "sources"}
    assert all(masks == [] for masks, _readers in held.values())
    await _owner_opens(conn, "golden_animal")
    await adopt(edited)
    assert set(map(str, (await _held(conn, "golden_animal")).values())) == {str(([], BOTH))}


def _with_party(*views: dict, declared: bool = True) -> dict[str, Any]:
    """A file declaring entity party, named by the customers' full name, which reader reads
    masked, with ``views`` over it; without ``declared``, the term alone and no entity."""
    customers = _table(
        "customers",
        _column("id", data_type="integer", is_primary_key=True),
        _column("full_name", _masked(PARTIAL)),
        class_term="customer",
    )
    name = {"table": "customers", "column": "full_name", "role": "name", "term": "customer"}
    party = {"name": "party", "definition": "Someone we deal with", "domains": ["entities"]}
    customer = {
        "name": "customer",
        "definition": "A party who buys from us",
        "domains": ["sales"],
        "edges": [{"to": "party", "rel_type": "KIND_OF"}],
    }
    entity = {"entity": {"groundings": [name]}} if declared else {}
    return _raw([customers, *views], [], glossary_terms=[customer, {**party, **entity}])


def _over_party(name: str, sql: str, *columns: str, **more: Any) -> dict:
    made = {"source_id": DERIVED_SOURCE_ID, "schema": "views", "view_sql": sql}
    return {**_table(name, *map(_column, columns)), **made, "materialize": True, **more}


def _golden_party(edit: str = "") -> dict:
    from provisa.entities import golden

    sql = golden.record_sql("party", []) + edit
    return _over_party(
        "golden_party", sql, *golden.column_names([]), golden_record={"entity": "party"}
    )


async def _entity_table(conn, view) -> int:
    of = select(registered_tables.c.id).where(registered_tables.c.table_name == view.table_name)
    return (await conn.execute_core(of)).scalar_one()


async def test_a_view_over_an_entity_the_same_file_declares_starts_with_its_masks(conn):
    """REQ-2281: a file declares an entity and what reads its hub together, and the first load of
    it is the one that gives the view its rules."""
    view = _over_party("names", "SELECT display_name FROM entities.party", "display_name")
    await _load(conn, _with_party(view))
    assert await _reads(conn, "names", "display_name", "reader") == "a***"
    assert await _reads(conn, "names", "display_name", "steward") == "abc"


@pytest.mark.parametrize("edit", ["", " AND h.display_name <> 'Rex'"])
async def test_a_golden_record_loaded_with_its_entity_starts_with_its_masks_and_no_later_one(
    conn, edit
):
    """REQ-1922, REQ-2281: the entity's own tables are among what it was given the rules of, so a
    mask a steward sets on one since does not follow when the file is loaded again."""
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo
    from provisa.entities.served import hub_table

    raw = _with_party(_golden_party(edit))
    await _load(conn, raw)
    first = await _held(conn, "golden_party")
    assert await _reads(conn, "golden_party", "display_name", "reader") != "abc"
    assert await _reads(conn, "golden_party", "display_name", "steward") == "abc"
    hub = await _entity_table(conn, hub_table("party"))
    async with model_change.scope("test"):
        await table_repo.update_column_values(
            conn, hub, "display_name", {"masks": _masked(PARTIAL, "steward")}
        )
    await _load(conn, raw)
    assert await _held(conn, "golden_party") == first


async def test_a_golden_record_of_an_entity_not_in_service_is_given_none(conn):
    """REQ-2281: no table holds its values, so there is nothing to give it the rules of; and it is
    not taken for one that was given its own."""
    from provisa.mv.source_rules import judged_by_their_own

    await _load(conn, _with_party(_golden_party(), declared=False))
    held = await _held(conn, "golden_party")
    assert held and set(map(str, held.values())) == {str(([], BOTH))}
    assert await judged_by_their_own(conn) == set()
    # Its entity declared, it gains what feeds it.
    await _load(conn, _with_party(_golden_party()))
    assert await _reads(conn, "golden_party", "display_name", "reader") == "a***"


# --- a golden record loaded while its entity is not in service: what each role reads of it ---

EDITED = " AND h.display_name <> 'Rex'"


@pytest.fixture
async def org(state, monkeypatch, tmp_path):  # noqa: F811
    from provisa.federation import native_backend

    # Imported here: it reads this module's own helpers as it is imported.
    from tests.unit.test_view_rules_through_sql import _attach_nothing, _Org

    monkeypatch.setenv("PROVISA_MATERIALIZE_URL", f"duckdb:///{tmp_path}/store.duckdb")
    monkeypatch.setattr(native_backend.NativeEngineBackend, "_attach_registered", _attach_nothing)
    async with state.model_db.acquire() as held:
        await held.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    return _Org(state)


async def _told(column: str = "display_name", view: str = "golden_party") -> list[str]:
    """The governed SQL reader and steward each get of ``column``."""
    return [await _ask(role, f"SELECT {column} FROM sales.{view}") for role in BOTH]


async def _refused_to_both(column: str = "display_name") -> None:
    told = await _told(column)
    assert all(t.startswith("refused") for t in told), told


async def _masked_for_reader_alone(column: str = "display_name", view: str = "golden_party"):
    reader, steward = await _told(column, view)
    assert "$1***" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


async def _open_to_both(column: str = "display_name") -> None:
    told = await _told(column)
    assert not any(t.startswith("refused") or "***" in t for t in told), told


async def _party_declared(org, raw: dict[str, Any]) -> None:
    """Entity party declared by itself, as the admin does, and no load that names its record."""
    from provisa.core import model_change
    from provisa.core.config_loader import parse_config_dict
    from provisa.entities.declared import declare
    from provisa.entities.views import sync

    term = next(g for g in parse_config_dict(_with_party()).glossary_terms if g.entity is not None)
    async with org.state.model_db.acquire() as held, model_change.scope("test"):
        await declare(held, term.name, term.entity)
        await sync(held)
    await org.build(raw)


async def _party_in_service(org, raw: dict[str, Any], in_service: bool) -> None:
    from provisa.core import model_change
    from provisa.core.schema_org import entities
    from provisa.entities.store import restore_entity
    from provisa.entities.views import sync

    async with org.state.model_db.acquire() as held, model_change.scope("test"):
        if in_service:
            await restore_entity(held, "party", by=None)
        else:
            await held.execute_core(
                update(entities).where(entities.c.name == "party").values(retired=True)
            )
        await sync(held)
    await org.build(raw)


def _party_read_as(*columns: str) -> dict:
    """A view its author writes over what the golden record reads: ``columns`` of what that folds.
    It adopts nothing, so its SQL is its author's (REQ-2281: an adopted one follows its entity)."""
    from provisa.entities import golden

    sql = f"SELECT {', '.join(columns)} FROM ({golden.record_sql('party', [])}) AS g"
    names = [c.rsplit(" AS ", 1)[-1].removeprefix("g.") for c in columns]
    return _over_party("golden_party", sql, *names)


async def _owner_opens_in(org, raw: dict[str, Any]) -> None:
    async with org.state.model_db.acquire() as held:
        await _owner_opens(held, "golden_party")
    await org.build(raw)


@pytest.mark.parametrize("edit", ["", EDITED])
async def test_a_golden_record_loaded_before_its_entity_is_not_opened_by_it(org, edit):
    """REQ-1922, REQ-2281: it is judged by its sources until a load gives it its rules."""
    raw = _with_party(_golden_party(edit), declared=False)
    await org.load(raw)
    await _refused_to_both()
    await _party_declared(org, raw)
    await _refused_to_both()
    await org.load(_with_party(_golden_party(edit)))
    await _masked_for_reader_alone()


@pytest.mark.parametrize("edit", ["", EDITED])
async def test_an_older_golden_record_loaded_while_its_entity_is_out_is_not_opened(org, edit):
    """One of before a view had rules of its own (REQ-1922)."""
    raw = _with_party(_golden_party(edit))
    await org.load(raw)
    async with org.state.model_db.acquire() as held:
        table_id = select(registered_tables.c.id).where(_named("golden_party"))
        await held.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id.in_(table_id))
            .values(rules_from=None, masks=[])
        )
    await _party_in_service(org, raw, False)
    await _refused_to_both()
    out = _with_party(_golden_party(edit), declared=False)
    await org.load(out)
    await _refused_to_both()
    await _party_in_service(org, out, True)
    await _refused_to_both()
    await org.load(out)
    await _masked_for_reader_alone()


async def test_a_column_renamed_in_a_golden_record_loaded_before_its_entity_is_masked(org):
    record = _party_read_as("g.hub_key", "g.display_name AS contact")
    await org.load(_with_party(record, declared=False))
    await _refused_to_both("contact")
    await org.load(_with_party(record))
    await _masked_for_reader_alone("contact")


@pytest.mark.parametrize("how", ["load", "save"])
async def test_a_column_added_to_a_golden_record_while_its_entity_is_out_is_not_opened(org, how):
    """REQ-1922: the record has rules of its own, and what its owner made of them stays; the
    column has none until it is loaded or saved with its entity in service."""
    raw = _with_party(_party_read_as("g.hub_key", "g.display_name"))
    await org.load(raw)
    await _masked_for_reader_alone()
    await _owner_opens_in(org, raw)
    await _party_in_service(org, raw, False)
    await _open_to_both()

    wider = _party_read_as("g.hub_key", "g.display_name", "g.display_name AS contact")
    out = _with_party(wider, declared=False)

    async def change() -> None:
        await (org.load(out) if how == "load" else org.save(out, "golden_party"))

    await change()
    await _refused_to_both("contact")
    await _party_in_service(org, out, True)
    await _refused_to_both("contact")
    # A view made over that column meanwhile is given the rules of what it comes from.
    over = _over_party("names", "SELECT contact FROM sales.golden_party", "contact")
    await org.save(_with_party(wider, over, declared=False), "names")
    await _masked_for_reader_alone("contact", "names")
    await change()
    await _masked_for_reader_alone("contact")
    await _open_to_both()


async def test_a_golden_record_keeps_its_rules_through_a_load_while_its_entity_is_out(org):
    raw = _with_party(_golden_party())
    await org.load(raw)
    await _party_in_service(org, raw, False)
    await org.load(_with_party(_golden_party(), declared=False))
    await _masked_for_reader_alone()


async def test_a_golden_record_gains_a_masked_source_while_its_entity_is_out(org):
    """REQ-1922: a table the owner's edit adds is in service, whatever its entity is."""

    def raw(*columns: str, declared: bool = True) -> dict[str, Any]:
        made = _with_party(_party_read_as(*columns), declared=declared)
        made["tables"][0]["columns"].append(_column("ssn", _masked(PARTIAL)))
        return made

    first = raw("g.hub_key", "g.display_name")
    await org.load(first)
    await _owner_opens_in(org, first)
    await _party_in_service(org, first, False)
    fed = "(SELECT max(c.ssn) FROM sales.customers c) AS display_name"
    await org.load(raw("g.hub_key", fed, declared=False))
    reader, steward = await _told()
    assert "****" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


def _party_read_within(*columns: str) -> dict:
    """:func:`_party_read_as`, the columns named in a query it reads from."""
    made = _party_read_as(*columns)
    names = ", ".join(f"r.{c['name']}" for c in made["columns"])
    return {**made, "view_sql": f"SELECT {names} FROM ({made['view_sql']}) AS r"}


@pytest.mark.parametrize("how", ["load", "save"])
@pytest.mark.parametrize(
    "read, fed",
    [
        (_party_read_as, "g.display_name AS hub_key"),
        (_party_read_as, "upper(g.display_name) AS hub_key"),
        (_party_read_as, "(SELECT max(p.display_name) FROM entities.party p) AS hub_key"),
        (_party_read_within, "g.display_name AS hub_key"),
    ],
    ids=["named", "computed", "queried", "within"],
)
async def test_a_column_defined_anew_while_its_entity_is_out_waits_for_its_rules(
    org, how, read, fed
):
    """REQ-1922, REQ-2281: as a column added then does; one whose definition stays keeps what its
    owner made of it."""
    raw = _with_party(read("g.hub_key", "g.display_name", "g.sources"))
    await org.load(raw)
    await _open_to_both("hub_key")
    await _masked_for_reader_alone()
    await _party_in_service(org, raw, False)

    out = _with_party(read(fed, "g.display_name", "g.sources"), declared=False)

    async def change() -> None:
        await (org.load(out) if how == "load" else org.save(out, "golden_party"))

    await change()
    await _refused_to_both("hub_key")
    await change()
    await _refused_to_both("hub_key")
    await _party_in_service(org, out, True)
    await _refused_to_both("hub_key")
    await change()
    reader, steward = await _told("hub_key")
    assert "***" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


@pytest.mark.parametrize("how", ["load", "save"])
async def test_a_column_defined_anew_leaves_the_others_as_their_owner_made_them(org, how):
    raw = _with_party(_party_read_as("g.hub_key", "g.display_name"))
    await org.load(raw)
    await _owner_opens_in(org, raw)
    await _party_in_service(org, raw, False)
    moved = _party_read_as("g.display_name AS hub_key", "g.display_name")
    if how == "save":  # the admin saves the masks it shows
        moved["columns"][1]["masks"] = []
    out = _with_party(moved, declared=False)
    for in_service in (False, True):
        if in_service:
            await _party_in_service(org, out, True)
        await (org.load(out) if how == "load" else org.save(out, "golden_party"))
    await _masked_for_reader_alone("hub_key")
    await _open_to_both()


async def test_a_column_defined_anew_by_its_entity_and_a_table_in_service_waits(org):
    """REQ-1922: the table's rules alone are not all of its rules."""

    def raw(*columns: str, declared: bool = True) -> dict[str, Any]:
        made = _with_party(_party_read_as(*columns), declared=declared)
        made["tables"][0]["columns"].append(_column("ssn"))
        return made

    first = raw("g.hub_key", "g.display_name")
    await org.load(first)
    await _party_in_service(org, first, False)
    fed = "g.display_name || (SELECT max(c.ssn) FROM sales.customers c) AS hub_key"
    out = raw(fed, "g.display_name", declared=False)
    await org.load(out)
    await _refused_to_both("hub_key")
    await _party_in_service(org, out, True)
    await org.load(out)
    reader, steward = await _told("hub_key")
    assert "***" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


@pytest.mark.parametrize("within", [False, True], ids=["as adopted", "within the owner's"])
async def test_an_attribute_added_while_its_entity_is_out_leaves_the_others_rules(org, within):
    """REQ-1922: it is added to the query the record joins too, which the others are read beside."""
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo
    from provisa.entities import golden

    def record(*more: golden.RecordColumn) -> dict:
        sql, names = golden.record_sql("party", more), golden.column_names(more)
        if within:
            sql = f"SELECT {', '.join(f'g.{n}' for n in names)} FROM ({sql}) AS g"
        adopted = {} if within else {"golden_record": {"entity": "party"}}
        return _over_party("golden_party", sql, *names, **adopted)

    raw = _with_party(record())
    await org.load(raw)
    async with org.state.model_db.acquire() as held, model_change.scope("test"):
        of = select(registered_tables.c.id).where(_named("golden_party"))
        table_id = (await held.execute_core(of)).scalar_one()
        mine = {"masks": [{"mask": {"type": "constant", "value": "MINE"}}]}
        await table_repo.update_column_values(held, table_id, "display_name", mine)
    await org.build(raw)
    await _party_in_service(org, raw, False)
    colour = golden.RecordColumn("colour", "attribute", "colour")
    out = _with_party(record(colour), declared=False)
    await org.load(out)
    await _refused_to_both("colour")
    await _party_in_service(org, out, True)
    await org.load(out)
    assert all("MINE" in told for told in await _told())


async def test_a_filter_edited_while_its_entity_is_out_leaves_a_golden_records_rules(org):
    raw = _with_party(_golden_party())
    await org.load(raw)
    await _party_in_service(org, raw, False)
    await org.load(_with_party(_golden_party(EDITED), declared=False))
    await _masked_for_reader_alone()


@pytest.mark.parametrize(
    "now, changed",
    [
        ("SELECT a, b FROM t", set()),
        ("SELECT a, b FROM t WHERE a > 1", set()),
        ("SELECT b, a FROM t", set()),
        ("SELECT a, b, c FROM t", {"c"}),
        ("SELECT b AS a, b FROM t", {"a"}),
        ("SELECT a, b FROM u", {"a", "b", "c"}),
        ("SELECT a, b FROM (SELECT b AS a, b FROM t) t", {"a", "b", "c"}),
        ("SELECT a, b FROM t UNION ALL SELECT b, a FROM t", {"a", "b", "c"}),
        ("SELECT *, b FROM t", {"a", "b", "c"}),
        ("SELECT a, b, d AS a FROM t", {"a", "c"}),
    ],
)
def test_the_columns_a_changed_definition_gives_otherwise(now, changed):
    """REQ-1922: by what each is written as, and by all they are read from."""
    from provisa.mv.source_rules import Defined

    before = Defined("SELECT a, b FROM t", [], None, None)
    names = {"a", "b", "c"} if "c" in changed else {"a", "b"}
    assert Defined(now, [], None, None).given_anew(before, names) == changed


def test_a_column_written_by_the_name_of_one_defined_anew_is_too():
    """An engine may read another item of the SELECT by its name."""
    from provisa.mv.source_rules import Defined

    before = Defined("SELECT t.x AS a, upper(a) AS b, t.y AS c FROM t", [], None, None)
    now = Defined("SELECT t.z AS a, upper(a) AS b, t.y AS c FROM t", [], None, None)
    assert now.given_anew(before, {"a", "b", "c"}) == {"a", "b"}


_JOINED = "SELECT h.a, v.b, v.c FROM t AS h LEFT JOIN (SELECT k, b, c FROM u) AS v ON v.k = h.k"


@pytest.mark.parametrize(
    "old, new, changed",
    [
        ("k, b, c FROM u", "k, b, c, d FROM u", set()),
        ("k, b, c FROM u", "k, b, a AS c FROM u", {"c"}),
        ("k, b, c FROM u", "a AS k, b, c FROM u", {"a", "b", "c"}),
        ("k, b, c FROM u", "k, b, c FROM w", {"a", "b", "c"}),
        ("k, b, c FROM u) AS v", "k, b, c, d FROM u) AS v(k, c, b)", {"a", "b", "c"}),
        ("h.a, v.b", "h.b AS a, v.b", {"a"}),
    ],
)
def test_the_columns_a_changed_query_read_from_gives_otherwise(old, new, changed):
    from provisa.mv.source_rules import Defined

    before = Defined(_JOINED, [], None, None)
    now = Defined(_JOINED.replace(old, new), [], None, None)
    assert now.given_anew(before, {"a", "b", "c"}) == changed


def test_a_whole_row_of_a_changed_query_is_given_otherwise():
    from provisa.mv.source_rules import Defined

    before = Defined("SELECT v AS a, v.b FROM (SELECT b, c FROM t) AS v", [], None, None)
    now = Defined("SELECT v AS a, v.b FROM (SELECT b, d AS c FROM t) AS v", [], None, None)
    assert now.given_anew(before, {"a", "b"}) == {"a"}


# --- a view made before what feeds it is registered ---


@pytest.fixture(params=[False, True], ids=["sales", "sales and entities"])
def reaching_entities(request, monkeypatch) -> bool:
    """Whether the roles of the files loaded reach the entities' domain as well as their own."""
    made = _raw

    def raw(*args: Any, **more: Any) -> dict[str, Any]:
        out = made(*args, **more)
        for role in out["roles"]:
            role["domain_access"] = ["sales", "entities"]
        return out

    if request.param:
        monkeypatch.setitem(globals(), "_raw", raw)
    return request.param


async def _judged_by_its_sources(column: str, view: str, reaching: bool, traced: bool) -> None:
    """What each role reads of ``view`` while it waits: nothing, where a table it reads is not
    registered or is of a domain the role does not reach; else as its sources' rules say."""
    reader, steward = await _told(column, view)
    if reaching and traced:
        withheld = 'CAST(NULL AS VARCHAR) AS "display_name"'
        assert withheld in reader, reader
        assert not steward.startswith("refused") and withheld not in steward, steward
    else:
        assert reader.startswith("refused") and steward.startswith("refused"), (reader, steward)


async def _waits(org, *views: str) -> None:
    """None of ``views`` is taken for one that was given its own rules."""
    from provisa.mv.source_rules import judged_by_their_own

    async with org.state.model_db.acquire() as held:
        own = await judged_by_their_own(held)
        rows = await held.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name.in_(views))
        )
        found = set(rows.scalars().all())
    assert len(found) == len(views) and not own & found


@pytest.mark.parametrize("columns", [("hub_key",), ("hub_key", "display_name")])
@pytest.mark.parametrize("when", ["same load", "later load", "later save"])
async def test_a_view_over_a_record_that_waits_waits_too(org, reaching_entities, when, columns):
    """REQ-1922, REQ-2281: what it would copy is not there yet."""
    over = _over_party("names", f"SELECT {', '.join(columns)} FROM sales.golden_party", *columns)
    raw = _with_party(_party_read_as("g.hub_key", "g.display_name"))
    moved = _party_read_as("g.display_name AS hub_key", "g.display_name")
    await org.load(raw)
    await _party_in_service(org, raw, False)
    both = _with_party(moved, over, declared=False)
    if when != "same load":
        await org.load(_with_party(moved, declared=False))
    await (org.save(both, "names") if when == "later save" else org.load(both))
    await _waits(org, "names", "golden_party")
    await _judged_by_its_sources("hub_key", "names", reaching_entities, traced=False)
    await _party_in_service(org, both, True)
    await _waits(org, "names", "golden_party")
    await _judged_by_its_sources("hub_key", "names", reaching_entities, traced=True)
    await org.load(both)
    for column in columns:
        await _masked_for_reader_alone(column, "names")


@pytest.mark.parametrize("over", ["entities.party", "sales.golden_party"])
async def test_a_view_loaded_before_its_entity_is_declared_waits(org, reaching_entities, over):
    view = _over_party("names", f"SELECT display_name FROM {over}", "display_name")
    views = [view] if over == "entities.party" else [_golden_party(), view]
    raw = _with_party(*views, declared=False)
    await org.load(raw)
    await _waits(org, "names")
    await _judged_by_its_sources("display_name", "names", reaching_entities, traced=False)
    await _party_declared(org, raw)
    await _waits(org, "names")
    await _judged_by_its_sources("display_name", "names", reaching_entities, traced=True)
    await org.load(_with_party(*views))
    await _masked_for_reader_alone("display_name", "names")


async def test_a_view_over_a_hub_made_while_its_entity_is_out_waits(org, reaching_entities):
    view = _over_party("names", "SELECT display_name FROM entities.party", "display_name")
    raw = _with_party(_golden_party())
    await org.load(raw)
    await _party_in_service(org, raw, False)
    out = _with_party(_golden_party(), view, declared=False)
    await org.load(out)
    await _waits(org, "names")
    await _judged_by_its_sources("display_name", "names", reaching_entities, traced=False)
    await _party_in_service(org, out, True)
    await _waits(org, "names")
    await _judged_by_its_sources("display_name", "names", reaching_entities, traced=True)
    await org.load(out)
    await _masked_for_reader_alone("display_name", "names")


async def test_a_view_a_record_and_their_entity_of_one_load_have_their_own_rules(org):
    """What is registered with the view is no reason to wait."""
    from provisa.mv.source_rules import judged_by_their_own

    view = _over_party("names", "SELECT display_name FROM sales.golden_party", "display_name")
    await org.load(_with_party(_golden_party(), view))
    async with org.state.model_db.acquire() as held:
        assert len(await judged_by_their_own(held)) == 2
    await _masked_for_reader_alone("display_name", "names")


NO_EMAIL = _table("customers", _column("id"))


@pytest.mark.parametrize(
    "sql, before",
    [
        ("SELECT email FROM sales.customers", []),
        ("SELECT upper(email) AS email FROM sales.customers", []),
        ("SELECT c.email FROM sales.leads l JOIN sales.customers c ON c.id = l.id", []),
        ("SELECT email FROM sales.leads JOIN sales.customers USING (id)", []),
        ("SELECT email FROM (SELECT * FROM sales.customers) AS s", []),
        ("SELECT (SELECT max(c.email) FROM sales.customers c) AS email FROM sales.leads", []),
        ("SELECT email FROM sales.customers", [NO_EMAIL]),
        ("SELECT c.email FROM sales.customers c", [NO_EMAIL]),
        ("SELECT * FROM sales.customers", [NO_EMAIL]),
        ("SELECT s.email FROM (SELECT * FROM sales.customers) AS s", [NO_EMAIL]),
        ("WITH c AS (SELECT * FROM sales.customers) SELECT c.email FROM c", [NO_EMAIL]),
        ("SELECT upper(email) AS email FROM sales.customers", [NO_EMAIL]),
    ],
    ids=[
        "read",
        "computed",
        "joined",
        "unqualified",
        "within",
        "queried",
        "no column",
        "no c.column",
        "no column of a star",
        "no column of a star within",
        "no column of a named query's star",
        "no column computed",
    ],
)
async def test_a_view_loaded_before_a_table_it_reads_waits(org, sql, before):
    """REQ-1922: no entity need be involved."""
    leads = _table("leads", _column("id"))
    view = _view("mail", sql, _column("email"))
    await org.load(_raw([leads, *before], [view]))
    await _waits(org, "view_mail")
    if not before:
        assert all(t.startswith("refused") for t in await _told("email", "view_mail"))
    await org.load(_raw([leads, CUSTOMERS], [view]))
    reader, steward = await _told("email", "view_mail")
    assert "***" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) AS n, n * 2 AS twice FROM sales.customers",
        "SELECT s.n, twice FROM (SELECT count(*) AS n, 2 AS twice FROM sales.customers) AS s",
        "SELECT n, twice FROM generate_series(1, 3) AS g(n), (VALUES (1)) AS v(twice)",
        "SELECT c.id AS n, x AS twice FROM sales.customers c, unnest(some_function(c)) AS x",
        "SELECT c.id AS n, x AS twice FROM sales.customers c, jsonb_array_elements(c.id) AS x",
    ],
)
async def test_a_view_of_values_no_table_gives_does_not_wait(conn, sql):
    """REQ-1922: what is known to come of no table is no reason to."""
    from provisa.mv.source_rules import judged_by_their_own

    raw = _raw([CUSTOMERS], [_view("mail", sql, _column("n"), _column("twice"))])
    for _load_again in range(2):
        await _load(conn, raw)
        assert len(await judged_by_their_own(conn)) == 1


async def test_a_view_over_one_that_waits_waits_with_it(org):
    """Whichever of the two the file names first."""
    over = _view("again", "SELECT email FROM sales.view_mail", _column("email"))
    view = _view("mail", "SELECT email FROM sales.customers", _column("email"))
    await org.load(_raw([], [over, view]))
    await _waits(org, "view_mail", "view_again")
    await org.load(_raw([CUSTOMERS], [over, view]))
    for name in ("view_mail", "view_again"):
        await _masked_for_reader_alone("email", name)


@pytest.mark.parametrize("read", ["email", "*", "p.email", "loud"])
async def test_a_view_over_a_plain_one_of_a_star_waits_for_the_column_it_lacks(org, read):
    """The plain view is registered with a column its star does not give yet; ``loud`` is
    computed from it (REQ-2378)."""
    loud = {"computed_columns": [{"name": "loud", "expression": "upper(email)"}]}
    star = "SELECT * FROM sales.customers"
    more = loud if read == "loud" else {}
    plain = _over_party("plain", star, "id", "email", **{"materialize": False, **more})
    names = {"*": ["id", "email"], "loud": ["loud"]}.get(read, ["email"])
    mail = _view("mail", f"SELECT {read} FROM sales.plain p", *map(_column, names))
    await org.load(_raw([NO_EMAIL, plain], [mail]))
    await _waits(org, "view_mail")
    await org.load(_raw([CUSTOMERS, plain], [mail]))
    reader, steward = await _told(names[-1], "view_mail")
    assert "***" in reader, reader
    assert not steward.startswith("refused") and "***" not in steward, steward


async def test_a_view_over_a_plain_one_of_a_star_does_not_wait(conn):
    from provisa.mv.source_rules import judged_by_their_own

    plain = _view("plain", "SELECT * FROM sales.customers", _column("id"), _column("email"))
    plain |= {"materialize": False}
    mail = _view("mail", "SELECT * FROM sales.view_plain", _column("id"), _column("email"))
    await _load(conn, _raw([CUSTOMERS], [mail, plain]))
    assert len(await judged_by_their_own(conn)) == 1


async def test_a_column_added_before_the_table_it_reads_waits_and_the_others_stay(org):
    sql = "SELECT id FROM sales.leads"
    leads = _table("leads", _column("id", _masked(PARTIAL)))
    await org.load(_raw([leads], [_view("mail", sql, _column("id"))]))
    wider = "SELECT l.id, c.email FROM sales.leads l JOIN sales.customers c ON c.id = l.id"
    view = _view("mail", wider, _column("id"), _column("email"))
    await org.load(_raw([leads], [view]))
    await _waits(org, "view_mail")
    await org.load(_raw([leads, CUSTOMERS], [view]))
    for name in ("id", "email"):
        reader, steward = await _told(name, "view_mail")
        assert "***" in reader and "***" not in steward, (reader, steward)


async def test_the_times_of_a_views_versions_wait_with_the_time_they_are_read_from(conn):
    """REQ-2064."""
    times = {"data_type": "timestamp"}
    names = {"id": {}, "placed": times, "landed": times}
    sql = "SELECT id, placed, landed FROM sales.orders"
    view = {
        **_view("kept", sql, *(_column(n, **more) for n, more in names.items())),
        "business_key": ["id"],
        "valid_time": "placed",
        "recorded_time": "landed",
    }
    hidden = {"placed": _masked({"type": "constant", "value": None})}
    source = _table("orders", *(_column(n, hidden.get(n), **more) for n, more in names.items()))
    await _load(conn, _raw([], [view]))
    await _load(conn, _raw([source], [view]))
    masked = {name for name, (masks, _readers) in (await _held(conn, "kept")).items() if masks}
    assert masked == {"placed", "source_from", "source_to"}


# --- an adopted view that follows its entity (REQ-2281) ---


async def _synced(conn) -> bool:
    from provisa.core import model_change
    from provisa.entities.views import sync

    async with model_change.scope("test"):
        return await sync(conn)


async def test_a_source_the_entity_gains_gives_its_rules_once(golden_animal):
    """The view's SQL is as it was: the column had a value from another source already."""
    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    await _owner_opens(conn, "golden_animal")
    await _ground_chip_two(conn)
    assert await _synced(conn)
    held = await _held(conn, "golden_animal")
    narrowed = {c for c, (_masks, readers) in held.items() if readers == ["steward"]}
    assert narrowed == {"email_address", "sources"}
    # The owner's edit stays, whatever is synced after it.
    await _owner_opens(conn, "golden_animal")
    assert not await _synced(conn)
    assert set(map(str, (await _held(conn, "golden_animal")).values())) == {str(([], BOTH))}


async def _breed(conn, *, of_animal: bool) -> None:
    """A table of animals whose tag number reader reads masked, or the same one no more of them."""
    from provisa.core.schema_org import glossary_terms
    from tests.unit.test_entity_attributes_from_term import _table as _source

    named = registered_tables.c.table_name == "herds"
    animal = (
        await conn.execute_core(
            select(glossary_terms.c.id).where(glossary_terms.c.name == "animal")
        )
    ).scalar_one()
    if (await conn.execute_core(select(registered_tables.c.id).where(named))).first() is None:
        columns = ([("id", "integer"), ("tag_number", "varchar")], [])
        await _source(conn, "herds", columns, cls=animal)
        await _source_rules(conn, "herds", {"tag_number": _masked(PARTIAL)})
    await conn.execute_core(
        update(registered_tables).where(named).values(class_term_id=animal if of_animal else None)
    )


async def test_a_column_the_entity_gains_starts_with_its_sources_mask(golden_animal):
    from provisa.mv.source_rules import _bare, judged_by_their_own

    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    alone = await judged_by_their_own(conn)
    assert alone
    await _breed(conn, of_animal=True)
    assert await _synced(conn)
    assert await _reads(conn, "golden_animal", "tag_number", "reader") == "a***"
    assert await _reads(conn, "golden_animal", "tag_number", "steward") == "abc"
    assert await judged_by_their_own(conn) == alone
    started, _readers = (await _held(conn, "golden_animal"))["tag_number"]
    assert not await _synced(conn)
    # Lost with its source, and found again: the same column, with the rules it was given.
    await _breed(conn, of_animal=False)
    assert await _synced(conn)
    assert "tag_number" not in await _held(conn, "golden_animal")
    await _breed(conn, of_animal=True)
    assert await _synced(conn)
    masks, _readers = (await _held(conn, "golden_animal"))["tag_number"]
    assert _bare(masks) == _bare(started)


async def test_a_column_that_returns_keeps_what_its_owner_made_of_its_rules(golden_animal):
    """It is not new: its source's mask, which its owner took off, is not given it again."""
    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    await _breed(conn, of_animal=True)
    await _synced(conn)
    await _owner_opens(conn, "golden_animal")
    await _breed(conn, of_animal=False)
    await _synced(conn)
    assert "tag_number" not in await _held(conn, "golden_animal")
    await _breed(conn, of_animal=True)
    assert await _synced(conn)
    assert (await _held(conn, "golden_animal"))["tag_number"] == ([], BOTH)
    assert await _reads(conn, "golden_animal", "tag_number", "reader") == "abc"
    assert not await _synced(conn)


# --- one a configuration declares ---


def _file(*more: str) -> dict:
    golden_party = _golden_party()
    golden_party["columns"] += [
        _column(name, _masked({"type": "constant", "value": "x"}, "steward")) for name in more
    ]
    return _with_party(golden_party)


async def test_a_file_loaded_again_leaves_a_followed_view_as_it_is(conn):
    async def as_stored() -> tuple:
        row = (
            await conn.execute_core(select(registered_tables).where(_named("golden_party")))
        ).one()
        return row.view_sql, row.golden_record, await _held(conn, "golden_party")

    await _load(conn, _file())
    await _synced(conn)
    first = await as_stored()
    assert first[1]["columns"] == ["hub_key", "display_name", "aliases", "sources"]
    await _load(conn, _file())
    assert not await _synced(conn)
    assert await as_stored() == first


async def test_a_column_a_file_states_before_its_source_is_registered_stays(conn, caplog):
    """What feeds it may come later in the first load of an org: its mask is not dropped."""
    import logging

    raw = _file("fax")
    raw["tables"][-1]["golden_record"]["columns"] = ["hub_key", "display_name", "fax"]
    with caplog.at_level(logging.INFO, logger="provisa.entities.adopted"):
        await _load(conn, raw)
        await _synced(conn)
    held = await _held(conn, "golden_party")
    assert [m["mask"]["type"] for m in held["fax"][0] if m["mask"]] == ["constant"]
    assert any("fax" in r.getMessage() for r in caplog.records)


async def test_a_view_that_left_a_column_out_is_given_a_gained_sources_rules(golden_animal):
    """Its SQL gives the whole record, so what feeds each column it has is still told apart."""
    conn, adopt = golden_animal
    await adopt(left_out=("color",))
    await _synced(conn)
    assert "color" not in await _held(conn, "golden_animal")
    await _owner_opens(conn, "golden_animal")
    await _ground_chip_two(conn)
    assert await _synced(conn)
    held = await _held(conn, "golden_animal")
    narrowed = {c for c, (_masks, readers) in held.items() if readers == ["steward"]}
    assert narrowed == {"email_address", "sources"}
    assert "color" not in held


async def test_a_column_gained_in_the_load_that_first_gives_a_view_its_rules_has_them(
    golden_animal,
):
    """A view made before a view had rules of its own is given them when its file is loaded; what
    its entity gains in that load is given them with the rest, and leaves none waiting."""
    from provisa.core import model_change
    from provisa.core.models import Column, GoldenRecord, Table
    from provisa.core.repositories import table as table_repo
    from provisa.entities.adopted import with_own_record
    from provisa.mv.source_rules import copy_source_rules, judged_by_their_own, stored_rules

    conn, adopt = golden_animal
    await adopt()
    await _synced(conn)
    row = (await conn.execute_core(select(registered_tables).where(_named("golden_animal")))).one()
    await conn.execute_core(
        update(table_columns)
        .where(table_columns.c.table_id == row.id)
        .values(rules_from=None, masks=[])
    )
    await _breed(conn, of_animal=True)
    stated = Table(
        source_id=DERIVED_SOURCE_ID,
        domain_id="crm",
        schema_name="views",
        table_name="golden_animal",
        view_sql=row.view_sql,
        materialize=True,
        golden_record=GoldenRecord(entity="animal"),
        columns=[
            Column(name=n, data_type="varchar", visible_to=BOTH)
            for n in await _held(conn, "golden_animal")
        ],
    )
    async with model_change.scope("test"):
        before = await stored_rules(conn)
        await table_repo.upsert(conn, await with_own_record(conn, stated))
        await copy_source_rules(conn, before, declared=[stated])
    assert await _reads(conn, "golden_animal", "tag_number", "reader") == "a***"
    assert await _reads(conn, "golden_animal", "display_name", "reader") != "abc"
    assert row.id in await judged_by_their_own(conn)


@pytest.mark.parametrize("in_service", [True, False])
async def test_an_adopted_views_sql_a_file_edits_is_its_entitys_again(org, in_service):
    """REQ-2281: a generated view's SQL is not edited. Its columns keep their rules throughout."""
    from provisa.entities import golden

    raw = _with_party(_golden_party())
    await org.load(raw)
    if not in_service:
        await _party_in_service(org, raw, False)
    out = _with_party(_golden_party(EDITED), declared=in_service)
    await org.load(out)
    await _masked_for_reader_alone()
    await _party_in_service(org, out, True)
    async with org.state.model_db.acquire() as held:
        sql = select(registered_tables.c.view_sql).where(_named("golden_party"))
        assert (await held.execute_core(sql)).scalar_one() == golden.record_sql("party", [])
    await _masked_for_reader_alone()
