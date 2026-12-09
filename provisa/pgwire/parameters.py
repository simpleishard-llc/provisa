# Copyright (c) 2026 Kenneth Stott
# Canary: 77a7af5f-9554-4975-8360-5b5ba611bc4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The types of a statement's ``$N`` placeholders, as pgwire's ParameterDescription answers them
when the client declared none: by the statement's own cast of the placeholder (``$1::int``),
else a bigint. Flight SQL's prepared statements answer the same (REQ-2175)."""

# Requirements: REQ-2175, REQ-913

from __future__ import annotations

import re
from collections.abc import Callable, Container

import sqlglot.expressions as exp

from provisa.pgwire.client_statement import ClientStatement, kept_per_text

_DType = exp.DataType.Type
#: A cast's type as the PostgreSQL type oid a placeholder takes from it; any other type is text.
_CAST_OID = {
    _DType.TEXT: 25,
    _DType.VARCHAR: 25,
    _DType.INT: 23,
    _DType.BIGINT: 20,
    _DType.BOOLEAN: 16,
    _DType.DOUBLE: 701,
}
#: A placeholder the statement casts nowhere: a bigint.
_UNCAST_OID = 20
_TEXT_OID = 25
_VARCHAR_OID = 1043

#: What ``spaced_placeholders`` reads past, then a ``$N`` with a character straight before it.
_JOINED_PLACEHOLDER = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|\$(?P<tag>[A-Za-z_]\w*)?\$.*?\$(?P=tag)?\$|(?<=[^\s(])\$\d+""",
    re.DOTALL,
)


def spaced_placeholders(sql: str) -> str:
    """``sql`` with a space before each ``$N`` a character is joined to. sqlglot reads ``$1,$`` as
    the start of a dollar quote, whose tag PostgreSQL does not let start with a digit. A string, a
    quoted name and a dollar quote are left as written."""
    # REQ-913: client-statement -- the client's bytes, spaced before their one read: sqlglot's
    # tokenizer reads ``$1,$`` as a dollar quote's start, so nothing can be read before this step
    return _JOINED_PLACEHOLDER.sub(
        lambda m: f" {m[0]}" if m[0][1:].isdigit() else m[0],
        sql,
    )


def placeholder_indices(tree: exp.Expr | None) -> set[int]:
    """The N of each ``$N`` placeholder of the statement ``tree`` (a ``$1`` in a string literal,
    ``'$10'::money``, is its text); none for a statement that could not be read."""
    if tree is None:
        return set()
    return {int(p.name) for p in tree.find_all(exp.Parameter) if p.name.isdigit()}


@kept_per_text
def placeholder_count(statement: ClientStatement) -> int:
    """The highest ``$N`` ``statement`` names, read on its tree: the parameters it takes. Kept per
    text: asked at every Bind."""
    return max(placeholder_indices(statement.tree()), default=0)


@kept_per_text
def _placeholder_oids(statement: ClientStatement) -> tuple[int, ...]:
    tree = statement.tree()
    indices = placeholder_indices(tree)
    if tree is None or not indices:
        return ()
    cast: dict[int, int] = {}
    for param in tree.find_all(exp.Parameter):
        parent = param.parent
        if isinstance(parent, exp.Cast) and parent.this is param and param.name.isdigit():
            cast[int(param.name)] = _CAST_OID.get(parent.to.this, _TEXT_OID)
    return tuple(cast.get(i, _UNCAST_OID) for i in range(1, max(indices) + 1))


def placeholder_oids(statement: ClientStatement) -> list[int]:
    """The type oid of each placeholder ``$1`` .. ``$n`` of ``statement`` (none when it has none),
    read on its tree: a placeholder's cast (``$1::int``) is its type. Each caller its own list."""
    return list(_placeholder_oids(statement))


def resolved_oids(
    oids: list[int], types: dict[int, str], oid_of: Callable[[str], int], bindable: Container[int]
) -> list[int]:
    """``oids`` with each placeholder the compiler typed (``types``, $N to its type) as that type,
    as PostgreSQL resolves it: a varchar has no operators of its own, so what meets one is text.
    A type Bind has no decoder of is text: its value is sent in its text form."""
    resolved = list(oids)
    for index, spelled in types.items():
        oid = oid_of(spelled)
        known = oid if oid in bindable and oid != _VARCHAR_OID else _TEXT_OID
        if index <= len(resolved):
            resolved[index - 1] = known
    return resolved
