# Copyright (c) 2026 Kenneth Stott
# Canary: 9792cde5-ba4b-45e1-8a2f-1e6a6acd96b0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The declaration of a source's stored procedure as a command (REQ-205, amended 2026-11-19).

A ``source_procedure`` command calls a function of its source as ``SELECT * FROM f(...)``. One whose
binding names ``procedure`` calls a stored procedure instead, in its source's own form
(:mod:`provisa.transpiler.procedure_call`). The binding lists the procedure's parameters in their
declared order, as the source's catalog has them: ``{"procedure": [{"name", "mode", "type"}]}``,
``mode`` one of in, out and inout, ``type`` the source's own type. A command registered in the
admin gets it from the catalog; one in a configuration file writes it.
"""

# Requirements: REQ-205

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass

#: The binding's key that makes a source_procedure command a stored procedure's.
BINDING_KEY = "procedure"

IN, OUT, INOUT = "in", "out", "inout"
_MODES = frozenset({IN, OUT, INOUT})


#: The exact decimal types as PostgreSQL, MySQL, Db2, SQL Server, Sybase and Oracle name them.
_EXACT_TYPES = frozenset({"number", "numeric", "decimal", "dec", "decfloat", "money", "smallmoney"})


@dataclass(frozen=True)
class ProcedureParameter:
    """One parameter of a stored procedure, its type as its source names it."""

    name: str
    mode: str
    type: str

    @property
    def takes_value(self) -> bool:
        return self.mode != OUT

    @property
    def exact(self) -> bool:
        """Whether it holds an exact decimal number."""
        return self.type.lower().split("(")[0].strip() in _EXACT_TYPES

    @property
    def gives_value(self) -> bool:
        return self.mode != IN


#: The schemas that hold each database's own routines, in lower case. Some of those take SQL as an
#: argument (sp_executesql, execute_prepared_stmt, ADMIN_CMD), so a command calls none of them.
_OWN_SCHEMAS = {
    "postgres": frozenset({"information_schema"}),
    "mysql": frozenset({"mysql", "sys", "information_schema", "performance_schema"}),
    "tsql": frozenset({"sys", "information_schema"}),
    "db2": frozenset({"sqlj"}),
    "oracle": frozenset(
        "appqossys audsys ctxsys dbsfwuser dbsnmp dvf dvsys ggsys gsmadmin_internal gsmcatuser "
        "gsmrootuser gsmuser lbacsys mdsys ojvmsys olapsys orddata ordplugins ordsys outln "
        "remote_scheduler_agent si_informtn_schema sys system wmsys xdb".split()
    ),
}
#: The prefixes each database keeps for its own schemas. A package named in a schema's place
#: (DBMS_UTILITY) is Oracle's own under its public synonym.
_OWN_PREFIXES = {
    "postgres": ("pg_",),
    "db2": ("sys",),
    "oracle": ("apex_", "dbms_", "flows_", "sys.", "sys$", "utl_"),
}


def is_the_databases_own(dialect: str, schema: str) -> bool:
    """Whether ``schema`` holds the routines a database of ``dialect`` ships with."""
    name = schema.strip().lower()
    return name in _OWN_SCHEMAS.get(dialect, ()) or name.startswith(_OWN_PREFIXES.get(dialect, ()))


def procedure_binding(parameters: Iterable[ProcedureParameter]) -> dict:
    """The binding of a command calling a procedure with ``parameters``."""
    return {BINDING_KEY: [asdict(p) for p in parameters]}


def parameters_of(command: str, binding: Mapping) -> tuple[ProcedureParameter, ...] | None:
    """The parameters of the procedure the command ``command`` calls; None when its binding names
    no procedure: it calls a function."""
    if BINDING_KEY not in binding:
        return None
    declared = binding[BINDING_KEY]
    if not isinstance(declared, list):
        raise ValueError(f"command {command!r}: binding 'procedure' is the list of its parameters")
    parameters = []
    for given in declared:
        if not isinstance(given, Mapping) or set(given) != {"name", "mode", "type"}:
            raise ValueError(
                f"command {command!r}: a procedure's parameter is its name, mode and type, not "
                f"{given!r}"
            )
        if given["mode"] not in _MODES:
            raise ValueError(
                f"command {command!r}: parameter {given['name']!r} has mode {given['mode']!r}; a "
                "mode is in, out or inout"
            )
        parameters.append(ProcedureParameter(**given))
    return tuple(parameters)


def check(command: str, binding: Mapping, kind: str, arguments: Iterable[str]) -> None:
    """A command calling a procedure is a mutation, and its arguments are the procedure's that
    take a value: every ``in`` one, and any ``inout`` one (left out, it starts NULL)."""
    parameters = parameters_of(command, binding)
    if parameters is None:
        return
    if kind != "mutation":
        raise ValueError(f"command {command!r}: a stored procedure is a mutation, not a {kind}")
    given = set(arguments)
    unknown = given - {p.name for p in parameters if p.takes_value}
    missing = {p.name for p in parameters if p.mode == IN} - given
    if unknown or missing:
        raise ValueError(
            f"command {command!r}: its arguments are its procedure's input parameters; "
            f"not among them: {sorted(unknown)}, left out: {sorted(missing)}"
        )
