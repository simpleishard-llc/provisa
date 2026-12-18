# Copyright (c) 2026 Kenneth Stott
# Canary: b1d83cf9-27d8-4815-8a42-109e598ff2ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Microsoft Fabric Warehouse / Azure Synapse direct source driver (T-SQL over TDS/ODBC, Azure AD).

Makes Fabric/Synapse first-class NAMED SOURCES reachable on ANY engine: Provisa reads the warehouse
directly then lands a replica. The connection is PER-SOURCE — the server (``host``), database, and the
Azure AD identity all come from the source config, so two Fabric sources from DIFFERENT ACCOUNTS
coexist without any shared env. A source pins its own identity via ``federation_hints`` service-
principal fields (``tenant_id`` / ``client_id`` / ``client_secret``); absent, it falls back to the
ambient credential (``az login`` / managed identity via DefaultAzureCredential).

The ODBC driver is the Microsoft ``ODBC Driver 18 for SQL Server`` (name, or a full dylib path via
``$PROVISA_MSSQL_ODBC_DRIVER`` on nonstandard installs). pyodbc/azure-identity imported lazily.
"""

from __future__ import annotations

import os
import struct
from typing import Any

from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.pooled import SingleStatementConnectionDriver, run_dbapi
from provisa.executor.drivers.row_load import BatchLimits, RowLoad
from provisa.executor.result import QueryResult
from provisa.security.redaction import note_live_credential
from provisa.transpiler.bind_style import QMARK, BoundStatement

_SQL_COPT_SS_ACCESS_TOKEN = 1256
_AAD_SCOPE = "https://database.windows.net/.default"


class MssqlWarehouseDriver(SingleStatementConnectionDriver):
    """pyodbc is DB-API ``threadsafety = 1``: a connection per statement, from the pool (see
    ``pooled``). Each connection opens with a fresh Azure AD token."""

    #: REQ-913: pyodbc's ``?`` by occurrence.
    bind_style = QMARK
    #: REQ-586: 2,100 parameters in one statement.
    load_limits = BatchLimits(rows=200, values=2000)

    def __init__(self) -> None:
        self._extra: dict[str, str] = {}

    def configure(self, extra: dict[str, str]) -> None:
        """Per-source Azure AD identity: a service principal (``tenant_id``/``client_id``/
        ``client_secret``) for THIS source's account; absent → the ambient credential."""
        self._extra = dict(extra)

    def _token(self) -> str:
        e = self._extra
        if e.get("tenant_id") and e.get("client_id") and e.get("client_secret"):
            from azure.identity import ClientSecretCredential

            cred: Any = ClientSecretCredential(e["tenant_id"], e["client_id"], e["client_secret"])
        else:
            from azure.identity import DefaultAzureCredential

            cred = DefaultAzureCredential()
        return note_live_credential(
            "cloud_token", cred.get_token(_AAD_SCOPE).token, holder=e.get("client_id", "ambient")
        )

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,
        port: int,  # pyright: ignore[reportUnusedParameter]
        database: str,
        user: str,  # pyright: ignore[reportUnusedParameter]
        password: str,  # pyright: ignore[reportUnusedParameter]
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        if not host or not database:
            raise ValueError("fabric/synapse source requires a server host and database")

        def _open() -> Any:
            import pyodbc

            raw = self._token().encode("utf-16-le")
            token_struct = struct.pack(f"<I{len(raw)}s", len(raw), raw)
            driver = os.environ.get("PROVISA_MSSQL_ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
            driver_clause = driver if driver.startswith("/") else f"{{{driver}}}"
            conn_str = f"DRIVER={driver_clause};SERVER={host};DATABASE={database};Encrypt=yes;"
            # connect(timeout=) is the LOGIN timeout; a serverless Synapse/Fabric pool can be slow
            # to resume from auto-pause, so honor PROVISA_MSSQL_LOGIN_TIMEOUT (seconds).
            login_timeout = int(os.environ.get("PROVISA_MSSQL_LOGIN_TIMEOUT", "120"))
            # autocommit=True: Fabric/Synapse Warehouses enforce SNAPSHOT isolation
            # unconditionally (cannot be disabled), which pins a query's read view to the
            # state at its transaction's first statement. Without autocommit, the first
            # statement on a long-lived pooled connection opens an implicit transaction that
            # is never committed, so every later query on that connection replays the same
            # stale snapshot forever — newly created tables/rows never become visible, no
            # matter how long a caller polls. This driver only ever runs governed reads (see
            # _run's own comment), so there is no write to lose by auto-committing each
            # statement.
            from provisa.executor.drivers.zoned import mssql_connection

            # REQ-2050: a datetimeoffset is read as the instant it is.
            return mssql_connection(
                pyodbc.connect(
                    conn_str,
                    attrs_before={_SQL_COPT_SS_ACCESS_TOKEN: token_struct},
                    timeout=login_timeout,
                    autocommit=True,
                )
            )

        self._open_pool(
            _open, min_pool=min_pool, max_pool=max_pool, name=f"mssql_warehouse:{host}/{database}"
        )

    def _run(self, conn: Any, statement: BoundStatement) -> QueryResult:
        return run_dbapi(conn, statement, self.bind_style, lambda cur: cur.cancel)

    # Async only for the DirectDriver awaitable contract; executes synchronously in-thread.
    async def load(self, load: RowLoad) -> None:  # REQ-586
        """The rows in INSERTs of many, in one transaction, each written as SELECTs under UNION
        ALL: a Synapse dedicated pool takes one row in a VALUES."""
        from provisa.executor.drivers.sqlserver import load_on_odbc

        if self._pool is None:
            raise RuntimeError(f"{type(self).__name__} is not connected")
        with self._pool.connection(is_broken=self._is_broken) as conn:
            load_on_odbc(conn, load.statements(self.load_limits, selects=True))

    def _is_broken(self, exc: BaseException) -> bool:
        import pyodbc

        # SQLSTATE 08xxx (connection) and HYT00/HYT01 (timeouts) surface as OperationalError.
        return isinstance(exc, (pyodbc.OperationalError, pyodbc.InterfaceError))
