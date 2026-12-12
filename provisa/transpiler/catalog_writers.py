# Copyright (c) 2026 Kenneth Stott
# Canary: b48c4d0c-90f6-4f75-9be6-1b7a34f42f4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Driver statements no engine writes in SQL, as writer nodes (REQ-913).

A driver's catalog read is authored in PostgreSQL SQL and lowered (``catalog_read``). What an
engine says only in its own statement is a node instead, its names identifier nodes, written once
at emission by the dialect's generator:

- Hive's listings: HiveServer2 has no information_schema, so its schemas and a schema's tables
  are listed by ``SHOW SCHEMAS`` and ``SHOW TABLES IN <schema>``. SQLGlot reads a Hive SHOW only as
  a Command and its Hive generator writes no ``Show`` node, so the Hive generator is given that
  writer here. Spark's catalog has no information_schema either, and Spark's generator is given
  the same writer (REQ-2272), which also lists a namespace's procedures (REQ-2275).
- A Snowflake object operation (:class:`ObjectOperation`): ``ALTER DYNAMIC TABLE <t> REFRESH``,
  ``EXECUTE TASK <t>`` and the like, which SQLGlot reads only as a Command.
- A Spark statement SQLGlot reads only as a Command (CALL, OPTIMIZE, VACUUM, RESTORE), as a
  ``DialectForm`` around its argument nodes (REQ-2275, ``executor.spark_objects``).

None holds a form to lower, so the one render writes it as built (:data:`UNLOWERED`).
"""

# Requirements: REQ-913, REQ-2272, REQ-2275

from __future__ import annotations

from typing import Any

import sqlglot.expressions as exp
from sqlglot.dialects.hive import Hive
from sqlglot.dialects.snowflake import Snowflake
from sqlglot.dialects.spark import Spark
from provisa.transpiler.sqlglot_nodes import DialectForm, ObjectOperation  # noqa: F401 -- REQ-2242

from provisa.transpiler import bind_style

#: The listings Hive's SHOW is written for.
_LISTED = frozenset({"SCHEMAS", "TABLES", "PROCEDURES"})


def _show_sql(self: Any, node: exp.Show) -> str:  # noqa: ANN401 -- the generator
    listed = node.name.upper()
    if listed not in _LISTED:
        raise ValueError(f"Hive's SHOW is written here only for {sorted(_LISTED)}, not {listed}")
    db = node.args.get("db")
    # REQ-913: writer -- Hive's SHOW, which SQLGlot's Hive generator cannot write, written once
    # at emission from its node, the schema an identifier node written by the generator.
    return f"SHOW {listed}" + (f" IN {self.sql(db)}" if db is not None else "")


bind_style.register_writer(Hive, exp.Show, _show_sql)
bind_style.register_writer(Spark, exp.Show, _show_sql)


#: A Snowflake object operation's statement around its object, by the operation's verb.
OBJECT_OPERATIONS: dict[str, tuple[str, str]] = {
    "refresh_dynamic_table": ("ALTER DYNAMIC TABLE", "REFRESH"),
    "suspend_dynamic_table": ("ALTER DYNAMIC TABLE", "SUSPEND"),
    "resume_dynamic_table": ("ALTER DYNAMIC TABLE", "RESUME"),
    "execute_task": ("EXECUTE TASK", ""),
    "suspend_task": ("ALTER TASK", "SUSPEND"),
    "resume_task": ("ALTER TASK", "RESUME"),
}


def _object_operation_sql(self: Any, node: ObjectOperation) -> str:  # noqa: ANN401
    before, after = OBJECT_OPERATIONS[node.text("verb")]
    # REQ-913: writer -- a Snowflake object operation, which SQLGlot reads only as a Command,
    # written once at emission around its object's table node.
    return " ".join(part for part in (before, self.sql(node, "this"), after) if part)


bind_style.register_writer(Snowflake, ObjectOperation, _object_operation_sql)

#: The nodes written as built: no PostgreSQL form of theirs to lower.
UNLOWERED: tuple[type[exp.Expr], ...] = (exp.Show, ObjectOperation, DialectForm)
