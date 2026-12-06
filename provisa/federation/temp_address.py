# Copyright (c) 2026 Kenneth Stott
# Canary: d4c49311-e982-4e76-8760-5ea40c8cc337
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where the engine reads a session's temporary tables (REQ-615, REQ-1926, REQ-1942): the
session's own schema of the engine's store."""

# Requirements: REQ-615, REQ-1926, REQ-1942

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp

from provisa.compiler import temp_tables
from provisa.compiler.temp_tables import TempSession


def schema_of(session: TempSession) -> str:
    from provisa.core.request_context import current_env, require_current_org
    from provisa.federation.replica_address import temp_schema

    return temp_schema(require_current_org(), current_env.get(), session.id)


def quoted(*parts: str | None) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts if p)


def address(tree: exp.Expr, state: Any) -> bool:
    """``tree`` with each of the session's temporary tables named at its address in the engine's
    store, changed in place; whether it names one."""
    session = temp_tables.current()
    if session is None or not session.tables:
        return False
    named = [t for t in tree.find_all(exp.Table) if not t.db and t.name in session.tables]
    if not named:
        return False
    catalog = state.federation_engine.engine.backend.replica_read_catalog(state)
    schema = schema_of(session)
    for t in named:
        alias = t.alias or t.name  # its columns are still named by the table's own name
        t.set("db", exp.to_identifier(schema, quoted=True))
        if catalog:
            t.set("catalog", exp.to_identifier(catalog, quoted=True))
        t.set("alias", exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
    return True


def applies() -> bool:
    """Whether the current session holds a temporary table a statement may name (REQ-615)."""
    session = temp_tables.current()
    return session is not None and bool(session.tables)
