# Copyright (c) 2026 Kenneth Stott
# Canary: e4022077-7f72-4930-9883-c00aa17d961e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Render SQL with every identifier quoted, as the SQL surfaces read it.

Used on the SQL Polly hands on (provisa/api/mcp/chat.py): a model writes reserved words as
column names (``order``, ``user``) unquoted, and the query then fails. Unquoted names are folded to
lower case first, as Postgres folds them, so quoting changes no name's meaning. A function's name
stays as written: a command is called by its own name, which the generator would write in capitals.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

_DIALECT = "postgres"


def quote_identifiers(sql: str) -> tuple[str, str | None]:
    """``sql`` with every identifier quoted, and None; or ``sql`` unchanged and the parse error.

    SQL that does not parse is never altered: the caller hands it on as written and says why.
    """
    try:
        statements = [s for s in sqlglot.parse(sql, read=_DIALECT) if s is not None]
    except ParseError as exc:
        return sql, str(exc)
    return (
        ";\n".join(
            normalize_identifiers(s, dialect=_DIALECT).sql(
                dialect=_DIALECT, identify=True, normalize_functions=False
            )
            for s in statements
        ),
        None,
    )


def is_sample(sql: str, total_rows: int) -> bool | None:
    """REQ-2434: whether the rows of ``sql``'s last statement are a sample of what it reads: it
    samples (TABLESAMPLE), or its outermost LIMIT was filled (``total_rows`` reached it). None when
    the statement does not parse: what bounds it is then not known here."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=_DIALECT) if s is not None]
    except ParseError:
        return None
    last = statements[-1]
    if last.find(exp.TableSample) is not None:
        return True
    own = last.args.get("limit") if isinstance(last, (exp.Select, exp.SetOperation)) else None
    value = own.expression if own is not None else None
    return isinstance(value, exp.Literal) and not value.is_string and total_rows >= int(value.name)
