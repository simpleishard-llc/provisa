# Copyright (c) 2026 Kenneth Stott
# Canary: 4e5d63fc-ddbc-401f-b25a-e138d3b5c3d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source's connection pool holds 10 connections per worker unless the source says otherwise.

REQ-1882 (amended 2026-12-14): five held one worker to about 4.7 of PostgreSQL's CPUs. The default
is one definition, ``provisa.core.source_pool_size.SOURCE_POOL_MAX``; the hand-written schema and
the docs are held to it here. A size set on a source stays as set."""

# Requirements: REQ-1882

from __future__ import annotations

import ast
import contextlib
import inspect
import re
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from sqlalchemy import DefaultClause, update

from provisa.api.admin.types import SourceInput
from provisa.core.models import Source, SourceType
from provisa.core.schema_org import sources
from provisa.executor.pool import SourcePool
from tests.unit.test_landing_ttl_admin import _db, _mutation

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT = 10


def _source(**given) -> Source:
    return Source(id="s", type=SourceType.postgresql, **given)


def test_a_source_that_sets_no_size_gets_ten():
    assert _source().pool_max == _DEFAULT
    assert inspect.signature(SourcePool.add).parameters["max_size"].default == _DEFAULT


def test_the_store_gives_a_row_with_no_size_the_same_default():
    assert cast(DefaultClause, sources.c.pool_max.server_default).arg == str(_DEFAULT)
    written = re.findall(
        r"\bpool_max\s+INTEGER NOT NULL DEFAULT (\d+)",
        (_ROOT / "provisa" / "core" / "schema.sql").read_text(),
    )
    assert written == [str(_DEFAULT)] * 2  # CREATE TABLE's and ADD COLUMN's


def test_no_driver_writes_a_default_of_its_own():
    """A driver's ``max_pool`` default is the one constant, never a number beside it."""
    own = []
    for path in sorted((_ROOT / "provisa").rglob("*.py")):
        text = path.read_text()
        if "max_pool" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            positional = [*node.args.posonlyargs, *node.args.args]
            given = node.args.defaults
            pairs = [
                *zip(positional[len(positional) - len(given) :], given, strict=True),
                *zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True),
            ]
            own += [
                f"{path.relative_to(_ROOT)}:{arg.lineno}"
                for arg, default in pairs
                if arg.arg == "max_pool" and isinstance(default, ast.Constant)
            ]
    assert not own, own


def test_a_size_set_on_a_source_stays_in_its_configuration():
    """Five, the default before, is a size like any other: written out, and read back."""
    dumped = _source(pool_max=5).model_dump(mode="json", by_alias=True, exclude_defaults=True)
    assert dumped["pool_max"] == 5
    assert Source.model_validate(dumped).pool_max == 5


class _Pools:
    def __init__(self) -> None:
        self.added: list[dict] = []

    async def remove(self, source_id: str) -> None:
        del source_id

    async def add(self, **kwargs) -> None:
        self.added.append(kwargs)


@pytest.mark.asyncio
async def test_an_edited_source_keeps_the_size_set_on_it(control_plane):
    """The form has no pool size, so saving it reopens the pool at the stored one. It was reopened
    at the default, until the next start."""
    import provisa.api.app as app_mod

    pools = _Pools()

    @contextlib.asynccontextmanager
    async def _bound():
        yield

    async with _db(control_plane, source_type="postgresql", source_ttl=60) as db:
        async with db.acquire() as conn:
            await conn.execute_core(
                update(sources).where(sources.c.id == "s").values(pool_min=2, pool_max=4)
            )
        m, p = _mutation(db)
        with (
            p,
            patch("provisa.api.admin.capabilities.require_capability", return_value=None),
            patch("provisa.core.secrets_store.bound_to_request_org", _bound),
            patch.object(type(app_mod.state), "source_pools", PropertyMock(return_value=pools)),
        ):
            result = await m.update_source(
                MagicMock(),
                SourceInput(
                    id="s",
                    type="postgresql",
                    host="h",
                    port=5432,
                    database="d",
                    username="u",
                    password="",
                    change_signal="ttl",
                    cache_ttl=60,
                ),
            )
        assert result.success is True, result.message
        assert [(a["min_size"], a["max_size"]) for a in pools.added] == [(2, 4)]


def test_the_docs_state_the_default_in_every_language():
    """``configuration.md`` and ``sources.md`` give the default in a table, English at the root and
    each translation in its own folder."""
    pages = sorted(
        page
        for name in ("configuration.md", "sources.md")
        for page in (_ROOT / "docs" / name, *(_ROOT / "docs").glob(f"*/{name}"))
    )
    rows = {
        str(page.relative_to(_ROOT)): [
            line for line in page.read_text().splitlines() if line.startswith("| `pool_m")
        ]
        for page in pages
    }
    assert len(rows) >= 20
    wrong = {page: found for page, found in rows.items() if f"`{_DEFAULT}` |" not in found[-1]}
    assert not wrong, wrong
