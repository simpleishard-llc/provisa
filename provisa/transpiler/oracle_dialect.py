# Copyright (c) 2026 Kenneth Stott
# Canary: 5db77539-cc3a-4dac-b1db-6437617e68cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa's Oracle dialect: sqlglot's, with Oracle's zoned timestamps read and written as Oracle
has them (REQ-2242, REQ-2050).

The class keeps sqlglot's name, so sqlglot's registry resolves ``"oracle"`` to it
(``Dialect.get_or_raise("oracle")``, ``read="oracle"``) and sqlglot's own Oracle classes are never
changed. Defined after sqlglot's Oracle module is imported (it is this class's base), so the
registry's entry is this class.

Two readings sqlglot's Oracle dialect gets wrong:

- TIMESTAMP WITH LOCAL TIME ZONE is written ``TIMESTAMPLTZ``, a type Oracle does not have
  (ORA-00902). It is written as Oracle spells it, its precision after TIMESTAMP as in
  ``TIMESTAMP(3) WITH LOCAL TIME ZONE``.
- A TIMESTAMP literal carrying a zone (``TIMESTAMP '2024-01-02 03:04:05 +02:00'``) is read as a
  TO_TIMESTAMP of its text, which drops the zone (or, in Oracle, refuses the text). It is read as
  the zoned timestamp it is: a string-to-time conversion whose format carries the zone, which
  Oracle writes as TO_TIMESTAMP_TZ with TZH:TZM (an offset) or TZR (a region)."""

# Requirements: REQ-2242, REQ-2050

from __future__ import annotations

import re
from typing import Any

from sqlglot import exp
from sqlglot.dialects.oracle import Oracle as _Oracle
from sqlglot.generators.oracle import OracleGenerator
from sqlglot.parsers.oracle import OracleParser

#: An Oracle TIMESTAMP literal's text with a zone: the date and time, a fraction of the second when
#: given, then an offset (``+02:00``) or a region name (``Europe/Paris``, ``UTC``).
_ZONED = re.compile(
    r"^(?P<stamp>\d{4}-\d{1,2}-\d{1,2} \d{1,2}:\d{1,2}:\d{1,2})(?P<fraction>\.\d+)?"
    r"(?P<gap>\s*)(?:(?P<offset>[+-]\d{1,2}:\d{2})|(?P<region>[A-Za-z][A-Za-z0-9_/+-]*))$"
)
#: The python format of the date and time (sqlglot's form of a format; Oracle's
#: ``YYYY-MM-DD HH24:MI:SS``).
_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
#: The python format codes of a zone in a format: Oracle's TZH:TZM and TZR.
_ZONE_CODES = ("%z", "%Z")


def _zoned_format(text: str) -> str | None:
    """The python format of ``text``, an Oracle TIMESTAMP literal's text, when it carries a zone;
    None when it carries none."""
    match = _ZONED.match(text)
    if match is None:
        return None
    fraction = ".%f" if match["fraction"] else ""
    zone = "%z" if match["offset"] else "%Z"
    return f"{_STAMP_FORMAT}{fraction}{match['gap']}{zone}"


def _timestamp_literal(self: OracleParser, this: exp.Expr, kind: exp.DataType) -> exp.Expr:
    """``TIMESTAMP '...'``: a zoned text as a string-to-time conversion carrying its zone, any
    other as sqlglot reads it."""
    zoned = _zoned_format(this.name) if this.is_string else None
    if zoned is None:
        return OracleParser.TYPE_LITERAL_PARSERS[exp.DType.TIMESTAMP](self, this, kind)
    return exp.StrToTime(this=this, format=exp.Literal.string(zoned))


class ProvisaOracleParser(OracleParser):
    """Oracle's parser, a TIMESTAMP literal with a zone read as a zoned timestamp."""

    TYPE_LITERAL_PARSERS = {
        **OracleParser.TYPE_LITERAL_PARSERS,
        exp.DType.TIMESTAMP: _timestamp_literal,
    }


def _str_to_time_sql(self: OracleGenerator, expression: exp.StrToTime) -> str:
    """A string-to-time conversion: TO_TIMESTAMP_TZ when its format carries a zone (Oracle's
    TO_TIMESTAMP refuses TZH, TZM and TZR), else as sqlglot writes it."""
    fmt = expression.args.get("format")
    if fmt is not None and fmt.is_string and any(code in fmt.name for code in _ZONE_CODES):
        return self.func(
            "TO_TIMESTAMP_TZ",
            expression.this,
            self.format_time(expression),
            expression.args.get("nlsparam"),
        )
    return OracleGenerator.TRANSFORMS[exp.StrToTime](self, expression)


class ProvisaOracleGenerator(OracleGenerator):
    """Oracle's generator, TIMESTAMP WITH LOCAL TIME ZONE and a zoned string-to-time written as
    Oracle has them."""

    TRANSFORMS: dict[type[exp.Expr], Any] = {
        **OracleGenerator.TRANSFORMS,
        exp.StrToTime: _str_to_time_sql,
    }

    def datatype_sql(self, expression: exp.DataType) -> str:
        if not expression.is_type(exp.DType.TIMESTAMPLTZ):
            return super().datatype_sql(expression)
        # Oracle's spelling: the precision after TIMESTAMP, the zone clause after it.
        plain = expression.copy()
        plain.set("this", exp.DType.TIMESTAMP)
        # REQ-913: writer -- the dialect generator writes Oracle's TIMESTAMP(p) WITH LOCAL TIME
        # ZONE once at emission from its type node; SQLGlot's Oracle generator writes
        # TIMESTAMPLTZ(p), and a type mapping would put the precision after the zone clause.
        return f"{super().datatype_sql(plain)} WITH LOCAL TIME ZONE"


class Oracle(_Oracle):
    """sqlglot's Oracle dialect under its own name, with Provisa's parser and generator."""

    #: Oracle's zone format elements, so a zoned format is read and written as Oracle has it.
    TIME_MAPPING = {**_Oracle.TIME_MAPPING, "TZH:TZM": "%z", "TZR": "%Z"}

    Parser = ProvisaOracleParser
    Generator = ProvisaOracleGenerator
