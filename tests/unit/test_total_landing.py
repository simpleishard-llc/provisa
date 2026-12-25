# Copyright (c) 2026 Kenneth Stott
# Canary: f07a4a33-e437-466c-9788-e3afec881caa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2337 (REQ-2171, EXTENSIONS AND TOTAL LANDING): landing is total. A reader with no form
for a subtype reads the value as text, so no column is left out of a replica, the not-landed
refusal is gone, and a replica built without a column is rebuilt on deploy."""

# Requirements: REQ-2337

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.core.ir_types import _READ_AS_TEXT, SUBTYPES, landing_form

_REPO = Path(__file__).resolve().parents[2]

#: Every reader a landing can name: each SQL dialect with a text read, each reader a subtype
#: declares a form of its own for (adapter sources included), and an adapter type none names.
_READERS = sorted(
    {*_READ_AS_TEXT, *(r for sub in SUBTYPES.values() for r in sub.landing), "mongodb"}
)


@pytest.mark.parametrize("subtype", sorted(SUBTYPES))
@pytest.mark.parametrize("reader", _READERS)
def test_every_subtype_has_a_landing_form_on_every_reader(subtype, reader):
    form = landing_form(subtype, reader)
    assert isinstance(form, str) and "{col}" in form


def _source(dialect, kind="postgresql"):
    return SimpleNamespace(
        id="pg", type=SimpleNamespace(value=kind), dialect=dialect, change_signal="ttl"
    )


def _table(*columns):
    return SimpleNamespace(
        source_id="pg",
        schema_name="shop",
        table_name="ledger",
        change_signal=None,
        watermark_column=None,
        probe_type=None,
        landing_filter=None,
        live=None,
        columns=[
            SimpleNamespace(name=n, data_type=t, subtype=s, is_primary_key=False, embedding=False)
            for n, t, s in columns
        ],
    )


_PLATFORMS = ("duckdb", "trino", "clickhouse", "postgres", "snowflake", "bigquery", "databricks")


@pytest.mark.parametrize("platform", _PLATFORMS)
def test_every_subtyped_column_lands_on_every_engine(platform):
    from provisa.federation.residency import resolve_landing_args

    columns = [("id", "integer", None)] + [
        (f"c_{name}", SUBTYPES[name].base, name) for name in sorted(SUBTYPES)
    ]
    args = resolve_landing_args(_source("postgres"), _table(*columns), platform=platform)
    assert [name for name, _type in args.columns] == [name for name, _t, _s in columns]
    assert not hasattr(args, "not_landed")


def test_a_money_column_on_an_engine_without_money_is_read_from_its_replica():
    """The requirement's scenario: answered from its landing, never refused as not landed."""
    from provisa.federation.replica_address import ReplicaRoute, ReplicaRoutes
    from tests.helpers import addressed_sql as address_replicas
    from provisa.federation.residency import resolve_landing_args

    table = _table(("id", "integer", None), ("amount", "numeric(21,4)", "money"))
    args = resolve_landing_args(_source("postgres"), table, platform="duckdb")
    assert [name for name, _type in args.columns] == ["id", "amount"]

    key = ("pg", "shop", "ledger")
    routes = ReplicaRoutes(
        routes={
            key: ReplicaRoute(
                source_id="pg", table_name="ledger", target=("store", "replicas", "pg__ledger")
            )
        }
    )
    for sql in (
        'SELECT "l"."amount" FROM "pg"."shop"."ledger" AS "l"',
        'SELECT amount FROM "pg"."shop"."ledger"',
    ):
        addressed = address_replicas(sql, routes)
        assert '"replicas"."pg__ledger"' in addressed and "amount" in addressed


def test_no_not_landed_refusal_or_note_remains():
    """The refusal (and the build note that announced it) is removed, not merely unreachable."""
    found = subprocess.run(
        [
            "git",
            "-C",
            str(_REPO),
            "grep",
            "-n",
            "-E",
            "ColumnNotLanded|column_not_landed|COLUMN_NOT_LANDED|not_landed_notes",
            "--",
            "provisa",
            "provisa-ui/src",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode == 1, found.stdout


def test_a_replica_built_without_a_column_is_rebuilt_and_not_read():
    """A replica an older build left a column out of differs from the model's definition, so
    convergence asks for a rebuild (on deploy, when the model is built), and until it completes
    the standing replica is not read: it cannot answer the column."""
    from provisa.federation.replica_converge import definition_hash, still_answers

    source = SimpleNamespace(type="postgresql", host="h", port=5432, database="d", path=None)
    address = SimpleNamespace(schema="replicas", table="pg__ledger")
    whole = [("id", "integer"), ("amount", "numeric(21,4)")]
    built_without = [["id", "integer"]]

    wanted = definition_hash(source, address, whole, ["id"], landing_filter=None)
    old = definition_hash(
        source, address, [tuple(c) for c in built_without], ["id"], landing_filter=None
    )
    assert wanted != old
    assert not still_answers(old, built_without, whole, None)
    assert still_answers(wanted, [list(c) for c in whole], whole, None)
