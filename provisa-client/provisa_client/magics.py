# Copyright (c) 2026 Kenneth Stott
# Canary: f506e966-94cd-4eb7-9dff-696ae03fad1b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""IPython cell magics that read from Provisa: ``%load_ext provisa_client.magics``.

    %%sql [name] [--role ROLE] [--parquet FILE [--replace]]
    SELECT ...

``%%graphql``, ``%%cypher`` and ``%%sparql`` take the same arguments. The cell is answered by
:func:`provisa_client.query` as a pandas DataFrame, which is the cell's result; ``name`` also
binds it in the notebook's namespace. The server detects the statement's language, so the magic's
name says what the cell holds and changes nothing about how it is read.

``--parquet`` writes the rows to a file as they arrive, by :func:`provisa_client.query_to_parquet`,
in place of a DataFrame: the cell's result is the file's path, row count and size. A file already
there is refused without ``--replace``.

JupySQL (``%load_ext sql``) defines a ``%%sql`` too. With both loaded, ``%%sql`` is the one
whose extension was loaded last. This one adds ``--role`` and, on a desktop Python, reads over
Arrow Flight.
"""

from __future__ import annotations

from typing import Any

from IPython.core.error import UsageError
from IPython.core.magic import Magics, cell_magic, magics_class
from IPython.core.magic_arguments import argument, magic_arguments, parse_argstring

from provisa_client.reader import query, query_to_parquet


def _file(text: str) -> str:
    """A file's name as it was meant: IPython leaves the quotes on a quoted argument."""
    quoted = len(text) > 1 and text[0] == text[-1] and text[0] in "'\""
    return text[1:-1] if quoted else text


@magics_class
class ProvisaMagics(Magics):
    def _read(self, magic: Any, line: str, cell: str):
        args = parse_argstring(magic, line)
        if args.replace and args.parquet is None:
            raise UsageError("--replace says to replace the file --parquet names; name one")
        if args.parquet is None:
            result = query(cell, role=args.role)
        else:
            result = query_to_parquet(cell, args.parquet, role=args.role, replace=args.replace)
        if args.name:
            self.shell.user_ns[args.name] = result  # pyright: ignore[reportOptionalMemberAccess]
        return result

    @magic_arguments()
    @argument("name", nargs="?", help="the variable the result is also bound to")
    @argument("--role", help="the role to act as, in place of the connection's")
    @argument("--parquet", type=_file, metavar="FILE", help="write the rows to this Parquet file")
    @argument("--replace", action="store_true", help="replace the --parquet file if it exists")
    @cell_magic
    def sql(self, line: str, cell: str):
        """A SQL statement, read from Provisa as a DataFrame."""
        return self._read(self.sql, line, cell)

    @magic_arguments()
    @argument("name", nargs="?", help="the variable the result is also bound to")
    @argument("--role", help="the role to act as, in place of the connection's")
    @argument("--parquet", type=_file, metavar="FILE", help="write the rows to this Parquet file")
    @argument("--replace", action="store_true", help="replace the --parquet file if it exists")
    @cell_magic
    def graphql(self, line: str, cell: str):
        """A GraphQL query, read from Provisa as a DataFrame (its one root field's rows)."""
        return self._read(self.graphql, line, cell)

    @magic_arguments()
    @argument("name", nargs="?", help="the variable the result is also bound to")
    @argument("--role", help="the role to act as, in place of the connection's")
    @argument("--parquet", type=_file, metavar="FILE", help="write the rows to this Parquet file")
    @argument("--replace", action="store_true", help="replace the --parquet file if it exists")
    @cell_magic
    def cypher(self, line: str, cell: str):
        """A Cypher query, read from Provisa as a DataFrame."""
        return self._read(self.cypher, line, cell)

    @magic_arguments()
    @argument("name", nargs="?", help="the variable the result is also bound to")
    @argument("--role", help="the role to act as, in place of the connection's")
    @argument("--parquet", type=_file, metavar="FILE", help="write the rows to this Parquet file")
    @argument("--replace", action="store_true", help="replace the --parquet file if it exists")
    @cell_magic
    def sparql(self, line: str, cell: str):  # REQ-2070
        """A SPARQL SELECT, read from Provisa as a DataFrame: one row per solution, one column
        per projected variable."""
        return self._read(self.sparql, line, cell)


def load_ipython_extension(ipython: Any) -> None:
    ipython.register_magics(ProvisaMagics)
