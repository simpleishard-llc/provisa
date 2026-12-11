# Copyright (c) 2026 Kenneth Stott
# Canary: 6be9b6ff-94e1-4b85-bba5-6914c352f23d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered column's PostgreSQL type as a SQLGlot type node.

A source column may be of any PostgreSQL type: a built-in one SQLGlot knows (integer, numeric(10,2),
int4range), a built-in one it does not (tsvector, pg_lsn, txid_snapshot, int2vector, oidvector,
bit varying(3), interval(3)), or one the source defines (an enum, domain, composite or range, and
arrays of any of them). A type SQLGlot reads exactly is its node; every other is a user-defined
type spelled as registered, so a cast to it is written as PostgreSQL reads it.

``exp.DataType.build`` alone is not enough: it raises on a name it does not know, and it reads a
spelling it knows only the start of as that start (``bit varying(3)`` as ``BIT``, ``oid[]`` as
``OID``, ``interval(3)`` as ``INTERVAL 3``), a cast to another type.
"""

from __future__ import annotations

from sqlglot import exp, parse_one
from sqlglot.errors import ErrorLevel, ParseError


def _read(spelled: str) -> exp.DataType:
    """``spelled`` read as a type, every token of it; raises ParseError where it is not one."""
    return parse_one(spelled, read="postgres", into=exp.DataType, error_level=ErrorLevel.IMMEDIATE)


def pg_data_type(spelled: str) -> exp.DataType:
    """The type node of the PostgreSQL type ``spelled``: SQLGlot's own node where it reads the
    whole spelling and writes it back as the same type, else the user-defined type ``spelled``."""
    try:
        read = _read(spelled)
        if _read(read.sql(dialect="postgres")) == read:
            return read
    except ParseError:
        pass  # not a type SQLGlot reads: one PostgreSQL resolves by its name (module docstring)
    return exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=spelled)
