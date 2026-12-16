# Copyright (c) 2026 Kenneth Stott
# Canary: 14174e77-008b-4271-8a0d-c80892ade4cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Ephemeral Azure Synapse serverless lane: provision -> test -> destroy.

Why this exists
---------------
Synapse is Azure-only and billable, so unlike every self-provisioning source (cassandra, exasol,
clickhouse) it cannot live in docker-compose and must not be left standing between runs. This module
provisions the whole lane on demand and destroys it in a ``finally``, so nothing accrues charges
while no test is running. A serverless SQL pool is what makes that affordable: the pool bills per TB
scanned rather than by wall clock, the workspace itself is free, and the only clock-billed resource
is the ADLS account holding one ~2 KB Parquet -- so a run costs a fraction of a cent.

Everything is created inside ``FABRIC_RESOURCE_GROUP`` (the CI principal holds rights on that group
only) under one stamp -- a workspace and an ADLS account -- and teardown deletes what that stamp
names, never the group. The stamp means a resource leaked by an aborted run is never reused by the
next one (reuse would also mean querying its stale seed data).

Auth
----
There is no secret to configure. ``MssqlWarehouseRuntime`` authenticates with
``DefaultAzureCredential``: a developer's ``az login``, or in CI the service principal provisa-ci
(``AZURE_CLIENT_ID`` / ``AZURE_CLIENT_SECRET`` / ``AZURE_TENANT_ID``). Serverless ``OPENROWSET``
without an explicit DATA_SOURCE reads storage as the *calling* AAD identity, which is why the
signed-in principal is granted Storage Blob Data Contributor on the account it creates.

Admission
---------
A workspace created by a USER admits that user, so a developer's run connects as itself. One created
by a service principal never admits it: setting the service principal itself as the workspace's
Microsoft Entra admin did not admit it at the serverless endpoint (18456; commit 1d6ddcba32), and
Synapse's CREATE LOGIN grammar has no form by which the workspace's SQL admin login can admit a
service principal (https://learn.microsoft.com/en-us/sql/t-sql/statements/create-login-transact-sql?view=azure-sqldw-latest).

So every run sets a standing Entra security group, of which the CI service principal provisa-ci is a
member, as the new workspace's Entra admin (``_set_entra_admin``). An Entra admin may be a group,
and every member of that group is then admitted as an administrator of the workspace's SQL pools
(https://learn.microsoft.com/en-us/azure/synapse-analytics/sql/active-directory-authentication,
https://learn.microsoft.com/en-us/cli/azure/synapse/sql/ad-admin).
That admits no service principal either (run 47938742368: the group recorded as admin with the
token's tenant, its member provisa-ci refused 18456 until the bound). The endpoint matches an
application's token by its application id, while the login it keeps for the workspace's creator,
a Synapse Administrator, carries provisa-ci's object id. So the lane also assigns Synapse
Administrator with the APPLICATION id as the principal id (``_admit_application``), giving the
endpoint a login keyed the way the token is matched. The service principal then connects with its
own token and creates the database (``_create_database``). The group is named by ``SYNAPSE_CI_ADMIN_GROUP_ID`` (its object id) and
``SYNAPSE_CI_ADMIN_GROUP_NAME``, both required (maintainer 2026-12-07). A security group bills
nothing, so it may stand between runs; the lane never deletes it.

The standing workspace is gone (maintainer 2026-11-10, "Paid cloud resources": no test relies on a
standing paid resource); every run creates its own, tagged with the run
(tests/integration/cloud_run_tag.py), and deletes it, each resource read back gone.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from tests.integration.cloud_run_tag import az_tag_args
from tests.workflow_log import masked

# Regions tried, in order, when SYNAPSE_AZ_LOCATION is unset. US-first for round-trip latency from
# the developer host; the European entries exist so a US-wide capacity block cannot strand the lane.
_LOCATION_CANDIDATES = (
    "eastus",
    "eastus2",
    "centralus",
    "westus2",
    "westus3",
    "westeurope",
    "northeurope",
)
_FILESYSTEM = "synapsefs"
_DATABASE = "provisa_syn"
_PARQUET_PATH = "provisa_ext/orders.parquet"
_BLOB_ROLE = "Storage Blob Data Contributor"

_AZ_TIMEOUT_S = 1800  # workspace create is the long pole (~5 min); RG delete can reach ~15 min
_RBAC_TIMEOUT_S = 600  # AAD role assignments are eventually consistent -- minutes, not seconds
_AZ_TRANSIENT_MARKERS = (
    "read timed out",
    "connection aborted",
    "connection reset",
    "remote end closed connection",
)
_AZ_TRANSIENT_RETRIES = 4


def _az(*args: str, timeout: int = _AZ_TIMEOUT_S) -> str:
    # az CLI's own HTTP client to management.azure.com has a fixed ~300s read timeout that is
    # shorter than our subprocess budget, so a single slow ARM control-plane response fails the
    # call well before `timeout` is reached -- retry those transient transport failures here.
    for attempt in range(_AZ_TRANSIENT_RETRIES + 1):
        proc = subprocess.run(
            ["az", *args], capture_output=True, text=True, timeout=timeout, check=False
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
        stderr = proc.stderr.strip()
        if attempt == _AZ_TRANSIENT_RETRIES or not any(
            m in stderr.lower() for m in _AZ_TRANSIENT_MARKERS
        ):
            raise RuntimeError(f"az {' '.join(args)} failed ({proc.returncode}): {stderr}")
        time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def cli_ready() -> str | None:
    """``None`` when the lane can provision; otherwise the reason it cannot."""
    try:
        _az("account", "show", "-o", "none", timeout=60)
    except FileNotFoundError:
        return "az CLI not installed"
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        return f"az CLI not logged in ({exc})"
    return None


def _sql_password() -> str:
    """A T-SQL-legal admin password. Workspace create demands one; AAD token auth is what the
    runtime uses, so it connects only to say why an AAD login is refused (``_who_is_refused``).
    A weak literal would be a standing account."""
    body = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(24))
    return masked(f"Pv{body}9x")


def _seed_parquet(directory: Path) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = directory / "orders.parquet"
    pq.write_table(
        pa.table(
            {
                "order_id": pa.array([1, 2, 3], pa.int64()),
                "customer": pa.array(["ada", "grace", "alan"], pa.string()),
                "amount": pa.array([10.5, 20.25, 30.0], pa.float64()),
            }
        ),
        path,
    )
    return path


def _resolve_location() -> str:
    """The region this subscription may currently create a SQL server in.

    A Synapse workspace carries a Windows Azure SQL Database server, and Azure gates the creation of
    new ones per subscription AND region — a blocked region fails workspace create with
    ``SqlServerRegionDoesNotAllowProvisioning`` after several minutes of provisioning. Which regions
    are open changes over time and differs per subscription, so it is asked rather than assumed: the
    Microsoft.Sql capabilities endpoint reports ``Available`` for a region that will accept a new
    server and ``Visible`` for one that only lists in the portal. An explicit ``SYNAPSE_AZ_LOCATION``
    is used as given and never probed — pinning a region is a deliberate choice, and silently moving
    the lane elsewhere would hide a data-residency decision.
    """
    pinned = os.environ.get("SYNAPSE_AZ_LOCATION")
    if pinned:
        return pinned
    subscription = _az("account", "show", "--query", "id", "-o", "tsv", timeout=60)
    for location in _LOCATION_CANDIDATES:
        status = _az(
            "rest",
            "--method",
            "get",
            "--url",
            f"https://management.azure.com/subscriptions/{subscription}"
            f"/providers/Microsoft.Sql/locations/{location}/capabilities?api-version=2021-11-01",
            "--query",
            "status",
            "-o",
            "tsv",
            timeout=120,
        )
        if status == "Available":
            return location
    raise RuntimeError(
        "no candidate Azure region accepts new SQL server creation for this subscription "
        f"({', '.join(_LOCATION_CANDIDATES)}); set SYNAPSE_AZ_LOCATION to one that does"
    )


def _register_provider() -> None:
    state = _az(
        "provider", "show", "-n", "Microsoft.Synapse", "--query", "registrationState", "-o", "tsv"
    )
    if state != "Registered":
        _az("provider", "register", "-n", "Microsoft.Synapse", "--wait")


def _wait_for_openrowset(server: str, adls_url: str) -> None:
    """Block until the blob role assignment is live.

    The RBAC grant is eventually consistent, so the first OPENROWSET after ``role assignment create``
    routinely fails with an authorization error that resolves itself minutes later. Polling here
    means that latency surfaces as provisioning time rather than as a test failure.
    """
    import pyodbc

    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    deadline = time.monotonic() + _RBAC_TIMEOUT_S
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            rt = MssqlWarehouseRuntime(server=server, database=_DATABASE, engine_name="synapse")
            try:
                cur = rt.connection.cursor()
                try:
                    cur.execute(
                        f"SELECT TOP 1 * FROM OPENROWSET(BULK '{adls_url}', FORMAT = 'PARQUET') AS r"
                    )
                    cur.fetchall()
                    return
                finally:
                    cur.close()
            finally:
                rt.close()
        except pyodbc.Error as exc:
            last = exc
            time.sleep(15)
    raise RuntimeError(
        f"OPENROWSET on {adls_url} never became readable within {_RBAC_TIMEOUT_S}s: {last}"
    )


def _who_is_refused(
    workspace: str,
    resource_group: str,
    group_id: str,
    app_id: str | None,
    sql_server: str,
    sql_password: str,
) -> str:
    """Why a member of the group the lane has just made the workspace's Entra admin may still be
    refused: the admin the workspace records (login, sid, tenant) beside the identifying claims of
    the token the runtime presents (object id, application id, tenant, audience, identity type).
    These are identifiers, not credentials. The lane's runner masks the ones that are also its
    secrets, so whether they match is said in so many words; and the endpoint is asked, as the
    workspace's SQL admin, which Entra principals it admits."""
    import base64

    import pyodbc
    from azure.identity import DefaultAzureCredential

    admin = _az(
        "synapse", "sql", "ad-admin", "show",
        "--workspace-name", workspace, "-g", resource_group,
        "--query", "{login:login, sid:sid, tenantId:tenantId, type:administratorType}", "-o", "json",
    )  # fmt: skip
    token = masked(
        DefaultAzureCredential().get_token("https://database.windows.net/.default").token
    )
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    shown = {k: claims.get(k) for k in ("oid", "appid", "azp", "tid", "aud", "idtyp", "sub")}
    recorded = json.loads(admin)
    matches = {
        "recorded sid is SYNAPSE_CI_ADMIN_GROUP_ID": recorded["sid"] == group_id,
        "recorded tenant is the token's tid": recorded["tenantId"] == claims.get("tid"),
    }
    driver = os.environ.get("PROVISA_MSSQL_ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
    driver_clause = driver if driver.startswith("/") else f"{{{driver}}}"
    try:
        con = pyodbc.connect(
            f"DRIVER={driver_clause};SERVER={sql_server};DATABASE=master;UID=provisaadmin;"
            f"PWD={sql_password};Encrypt=yes;TrustServerCertificate=no;",
            timeout=120,
        )
    except pyodbc.Error as exc:
        endpoint = f"the SQL admin login was refused too: {exc}"
    else:
        try:
            rows = (
                con.cursor()
                .execute(
                    "SELECT name, type_desc, CONVERT(varchar(100), sid, 1) FROM sys.server_principals"
                    " WHERE type IN ('E', 'X')"
                )
                .fetchall()
            )
        finally:
            con.close()
        # The application id is the runner's AZURE_CLIENT_ID secret: the login keyed by it is
        # named, not printed, and whether it exists said in so many words.
        app_sid = "0x" + uuid.UUID(app_id).bytes_le.hex().upper() if app_id else None
        shown_rows = [
            ("<login keyed by the token's appid>",) if r[2] == app_sid else tuple(r) for r in rows
        ]
        endpoint = (
            f"the SQL admin login is admitted; Azure AD principals: {shown_rows}; "
            f"a login keyed by the token's appid exists: {app_sid in {r[2] for r in rows}}"
        )
    return (
        "a member of the workspace's Entra admin group was still refused at the serverless "
        f"endpoint after the bound (18456).\n  group the lane assigned: {group_id}\n"
        f"  admin the workspace records: {admin}\n  token presented: {json.dumps(shown)}\n"
        f"  {json.dumps(matches)}\n  {endpoint}"
    )


def _create_database(server: str) -> None:
    """Serverless objects must live in a user database -- ``master`` rejects view creation.

    ``CREATE DATABASE`` cannot run inside a transaction, so the connection is switched to autocommit;
    pyodbc opens one implicitly otherwise.
    """
    import pyodbc

    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    # Error 1807 ("Could not obtain exclusive lock on database 'model'") is SQL Server's documented
    # transient for CREATE DATABASE: every new database copies `model`, and a freshly provisioned
    # serverless pool is still touching it. Retry that one error, bounded, the same way the
    # OPENROWSET readiness wait above polls the new workspace; any other error, or 1807 persisting
    # past the bound, fails the lane.
    #
    # Error 18456 ("Login failed for user '<token-identified principal>'") on the FIRST connection
    # is the same freshness: the workspace's Entra admin was assigned a moment ago (_provision)
    # and the serverless endpoint does not admit that login until the assignment has reached it
    # (warehouse run 37777052154 failed here, on its first connect). The login is retried under the
    # same bound; one still refused when the bound passes fails the lane with that error. The
    # bound is 600 s: the Synapse Administrator assignment made with the application id
    # (_admit_application) reaches the endpoint as a login asynchronously.
    deadline = time.monotonic() + 600
    while True:
        try:
            rt = MssqlWarehouseRuntime(server=server, database="master", engine_name="synapse")
        except pyodbc.InterfaceError as exc:
            if "(18456)" not in str(exc) or time.monotonic() >= deadline:
                raise
            print(f"the workspace's Entra admin is not admitted yet; retrying: {exc}", flush=True)
            time.sleep(15)
            continue
        try:
            rt.connection.autocommit = True
            cur = rt.connection.cursor()
            try:
                cur.execute(f"CREATE DATABASE [{_DATABASE}]")
                return
            finally:
                cur.close()
        except pyodbc.ProgrammingError as exc:
            if "(1807)" not in str(exc) or time.monotonic() >= deadline:
                raise
            print(f"CREATE DATABASE hit transient 1807; retrying: {exc}", flush=True)
            time.sleep(15)
        finally:
            rt.close()


def _gone(exc: Exception) -> bool:
    """Whether az answered that what it was asked about does not exist."""
    return "NotFound" in str(exc) or "Not Found" in str(exc)


def _az_delete(*args: str) -> None:
    """A delete of what may be gone already (an earlier teardown got that far): the caller reads
    back whether it is. Any other refusal is raised."""
    try:
        _az(*args)
    except RuntimeError as exc:
        if not _gone(exc):
            raise


def _wait_gone(workspace: str, group: str) -> None:
    """Block until the workspace no longer exists (its delete is long-running), bounded."""
    deadline = time.monotonic() + _AZ_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            _az(
                "synapse",
                "workspace",
                "show",
                "-n",
                workspace,
                "-g",
                group,
                "-o",
                "none",
                timeout=120,
            )
        except RuntimeError as exc:
            if _gone(exc):
                return
            raise
        time.sleep(15)
    raise RuntimeError(f"workspace {workspace} still exists {_AZ_TIMEOUT_S}s after its delete")


def _teardown(lane: dict[str, str]) -> None:
    """Delete what ``_provision`` created inside the resource group: the workspace, then the
    storage account's role assignments and the account, each read back gone. The group itself is
    not this lane's. Every step is attempted and every failure raised together (REQ-254): a
    workspace or account left behind bills, so a failed delete fails the lane rather than being
    logged away."""
    from tests.integration.live_teardown import run_every

    group, workspace, storage = lane["resource_group"], lane["workspace"], lane["storage"]
    print(f"== teardown: {workspace} + {storage} in {group} ==", flush=True)

    def delete_workspace() -> None:
        # --no-wait, then poll the workspace itself: az's own wait reads the operation's status at
        # subscription scope, which the CI principal (rights on the group only) may not, so the
        # delete went through while the step reported a failure.
        _az_delete(
            "synapse", "workspace", "delete", "-n", workspace, "-g", group, "--yes", "--no-wait"
        )
        _wait_gone(workspace, group)

    def delete_storage() -> None:
        _az_delete("storage", "account", "delete", "-n", storage, "-g", group, "--yes")
        _storage_gone(storage, group)

    steps = [(f"delete workspace {workspace}", delete_workspace)]
    if lane.get("storage_scope"):
        # Provisioning that stopped before the account had an id made no role assignment on it.
        steps.append(
            (
                f"delete role assignments on {storage}",
                lambda: _az_delete(
                    "role", "assignment", "delete", "--scope", lane["storage_scope"]
                ),
            )
        )
    steps.append((f"delete storage account {storage}", delete_storage))
    run_every(steps)
    print(f"== teardown done: {workspace} + {storage} ==", flush=True)


def _storage_gone(storage: str, group: str) -> None:
    """Raise unless the storage account no longer exists."""
    try:
        _az("storage", "account", "show", "-n", storage, "-g", group, "-o", "none", timeout=120)
    except RuntimeError as exc:
        if _gone(exc):
            return
        raise
    raise RuntimeError(f"storage account {storage} still exists after its delete")


def _signed_in_principal() -> tuple[str, str, str | None]:
    """The object id, role-assignment principal type and application (client) id of whoever the
    Azure CLI is logged in as: a developer (``az login``; no application id) or the CI lane's
    service principal (``az login --service-principal``), for which ``az ad signed-in-user show``
    is refused (it is a delegated-flow call)."""
    kind = _az("account", "show", "--query", "user.type", "-o", "tsv")
    if kind == "servicePrincipal":
        app_id = _az("account", "show", "--query", "user.name", "-o", "tsv")
        oid = _az("ad", "sp", "show", "--id", app_id, "--query", "id", "-o", "tsv", timeout=120)
        return oid, "ServicePrincipal", app_id
    oid = _az("ad", "signed-in-user", "show", "--query", "id", "-o", "tsv", timeout=120)
    return oid, "User", None


def _admit_application(workspace: str, app_id: str) -> None:
    """Admit the CI service principal at the serverless endpoint by a Synapse Administrator
    assignment whose principal id is its APPLICATION id.

    The serverless endpoint keeps a login for each Synapse Administrator, its SID the assignment's
    principal id: the workspace creator's login (sys.server_principals) carries provisa-ci's
    OBJECT id. An application's token is matched by its application id (``appid``), never its
    ``oid``, so that login never admits it (18456), nor does an Entra admin, user or group
    (run 47938742368: the group recorded, its member's token refused). An assignment made with the
    application id gives the endpoint a login whose SID is the one the token is matched by.
    ``--assignee-object-id`` with a principal type skips the Graph lookup that would map the id
    back to the object id.

    The call goes to the workspace's dev endpoint, behind the firewall rule ``_open_firewall`` has
    just created; the rule reaches that endpoint asynchronously, so ``ClientIpAddressNotAuthorized``
    is waited out, bounded (warehouse run 47960385880 was refused this way seconds after the rule
    was created). Any other error, or that one past the bound, fails the lane."""
    deadline = time.monotonic() + 300
    while True:
        try:
            _az(
                "synapse", "role", "assignment", "create",
                "--workspace-name", workspace, "--role", "Synapse Administrator",
                "--assignee-object-id", app_id, "--assignee-principal-type", "ServicePrincipal",
                "-o", "none",
            )  # fmt: skip
            return
        except RuntimeError as exc:
            if "ClientIpAddressNotAuthorized" not in str(exc) or time.monotonic() >= deadline:
                raise
            print("the workspace firewall has not admitted this host yet; retrying", flush=True)
            time.sleep(15)


def _admin_group() -> tuple[str, str]:
    """The object id and display name of the standing Entra security group made each workspace's
    Entra admin (module doc, "Admission"). Both are required: a run without them cannot admit the
    CI principal, so a missing one fails the lane by name."""
    missing = [
        name
        for name in ("SYNAPSE_CI_ADMIN_GROUP_ID", "SYNAPSE_CI_ADMIN_GROUP_NAME")
        if not os.environ.get(name)
    ]
    if missing:
        raise RuntimeError(
            f"the Synapse lane needs {' and '.join(missing)} (the Entra group made each "
            "workspace's Entra admin; GitHub Actions repository variables of the same names)"
        )
    return os.environ["SYNAPSE_CI_ADMIN_GROUP_ID"], os.environ["SYNAPSE_CI_ADMIN_GROUP_NAME"]


def _set_entra_admin(workspace: str, resource_group: str, group_id: str, group_name: str) -> None:
    """Make the group the workspace's Entra admin, admitting its members, provisa-ci among them,
    at the serverless SQL endpoint."""
    _az(
        "synapse", "sql", "ad-admin", "create",
        "--workspace-name", workspace, "-g", resource_group,
        "--object-id", group_id, "--display-name", group_name, "-o", "none",
    )  # fmt: skip


def _provision() -> tuple[dict[str, str], str, str, str]:
    """Create a stamped lane inside the existing resource group ``FABRIC_RESOURCE_GROUP`` and
    return ``(lane, sql_server, database, adls_url)``, ``lane`` naming what ``_teardown`` deletes.
    The CI principal holds rights on that group only, not on the subscription, so the lane creates
    no resource group of its own. Split out of ``synapse_lane`` so a caller outside one pytest
    generator's lifetime -- ``scripts/synapse_e2e.py``'s CLI bridge, mirroring ``redshift_e2e.py``'s
    split of ``redshift_cluster.py`` -- can provision in one process and tear down in another,
    persisting ``lane`` to a state file in between."""
    stamp = datetime.now(timezone.utc).strftime("%y%m%d%H%M%S")
    resource_group = os.environ["FABRIC_RESOURCE_GROUP"]
    workspace = f"provisa-syn-e2e-{stamp}"
    storage = f"provisasyn{stamp}"  # 22 chars, lowercase alnum -- the storage naming rule

    _register_provider()
    location = _resolve_location()
    group_id, group_name = _admin_group()
    user_oid, principal_type, app_id = _signed_in_principal()
    sql_password = _sql_password()

    lane = {"resource_group": resource_group, "workspace": workspace, "storage": storage}
    print(f"== provisioning {workspace} in {resource_group} ({location}) ==", flush=True)
    try:
        # Hierarchical namespace is not optional: Synapse requires ADLS Gen2 for its primary account.
        _az(
            "storage",
            "account",
            "create",
            "-n",
            storage,
            "-g",
            resource_group,
            "-l",
            location,
            "--sku",
            "Standard_LRS",
            "--kind",
            "StorageV2",
            "--enable-hierarchical-namespace",
            "true",
            "--tags",
            *az_tag_args(),
            "-o",
            "none",
        )
        key = masked(
            _az(
                "storage",
                "account",
                "keys",
                "list",
                "-n",
                storage,
                "-g",
                resource_group,
                "--query",
                "[0].value",
                "-o",
                "tsv",
            )
        )
        # The account key -- not --auth-mode login -- for the filesystem and upload: those run
        # seconds after the role assignment, well inside its propagation window. The key never
        # leaves this process and dies with the account.
        _az(
            "storage",
            "fs",
            "create",
            "-n",
            _FILESYSTEM,
            "--account-name",
            storage,
            "--account-key",
            key,
            "-o",
            "none",
        )
        with tempfile.TemporaryDirectory() as tmp:
            local = _seed_parquet(Path(tmp))
            _az(
                "storage",
                "fs",
                "file",
                "upload",
                "-f",
                _FILESYSTEM,
                "-s",
                str(local),
                "-p",
                _PARQUET_PATH,
                "--account-name",
                storage,
                "--account-key",
                key,
                "--overwrite",
                "-o",
                "none",
            )

        storage_scope = _az(
            "storage",
            "account",
            "show",
            "-n",
            storage,
            "-g",
            resource_group,
            "--query",
            "id",
            "-o",
            "tsv",
        )
        lane["storage_scope"] = storage_scope
        # Granted before the workspace is created so the ~5 minutes of workspace provisioning double
        # as RBAC propagation time.
        _az(
            "role",
            "assignment",
            "create",
            "--role",
            _BLOB_ROLE,
            "--assignee-object-id",
            user_oid,
            "--assignee-principal-type",
            principal_type,
            "--scope",
            storage_scope,
            "-o",
            "none",
        )

        print(f"== provisioning workspace {workspace} ==", flush=True)
        _az(
            "synapse",
            "workspace",
            "create",
            "-n",
            workspace,
            "-g",
            resource_group,
            "-l",
            location,
            "--storage-account",
            storage,
            "--file-system",
            _FILESYSTEM,
            "--sql-admin-login-user",
            "provisaadmin",
            "--sql-admin-login-password",
            sql_password,
            "--tags",
            *az_tag_args(),
            "-o",
            "none",
        )
        # The serverless SQL endpoint admits Entra logins only for its Entra admin and the logins
        # that admin creates; a service principal that created the workspace is not admitted, so
        # the CI group it is a member of is made the admin.
        _set_entra_admin(workspace, resource_group, group_id, group_name)
        msi = _az(
            "synapse",
            "workspace",
            "show",
            "-n",
            workspace,
            "-g",
            resource_group,
            "--query",
            "identity.principalId",
            "-o",
            "tsv",
        )
        _az(
            "role",
            "assignment",
            "create",
            "--role",
            _BLOB_ROLE,
            "--assignee-object-id",
            msi,
            "--assignee-principal-type",
            "ServicePrincipal",
            "--scope",
            storage_scope,
            "-o",
            "none",
        )
        _open_firewall(workspace, resource_group, "provisa-e2e-client")
        if app_id is not None:
            # A data-plane call (the workspace's dev endpoint), so after the firewall admits us.
            _admit_application(workspace, app_id)

        sql_server = f"{workspace}-ondemand.sql.azuresynapse.net"
        adls_url = f"https://{storage}.dfs.core.windows.net/{_FILESYSTEM}/{_PARQUET_PATH}"
        try:
            _create_database(sql_server)
        except Exception as exc:
            if "(18456)" not in str(exc):
                raise
            # The login was still refused when the bound passed, so it is not the assignment
            # reaching the endpoint (warehouse run 37806460400: twenty refusals over 300 s). Say
            # who the workspace's admin is recorded as and who the token says is logging in.
            raise AssertionError(
                _who_is_refused(
                    workspace, resource_group, group_id, app_id, sql_server, sql_password
                )
            ) from exc
        _wait_for_openrowset(sql_server, adls_url)
        print(f"== synapse lane ready: {sql_server} ==", flush=True)
    except Exception:
        # A partial-provisioning failure must not leak -- there is no caller yet to hold a
        # lane for a later `down` (the CLI bridge only learns it from THIS call's return, which
        # an exception never produces), so this is the only place that can free it.
        _teardown(lane)
        raise
    return lane, sql_server, _DATABASE, adls_url


def _open_firewall(workspace: str, resource_group: str, rule: str) -> None:
    """Admit this host's egress address at the workspace's SQL endpoints, which deny every client
    address by default. Scoped to the one address: a 0.0.0.0-255.255.255.255 rule leaves a public SQL
    endpoint open to the internet for as long as the workspace stands."""
    egress = _az(
        "rest",
        "--method",
        "get",
        "--url",
        "https://api.ipify.org?format=json",
        "--skip-authorization-header",
        "--query",
        "ip",
        "-o",
        "tsv",
        timeout=120,
    )
    _az(
        "synapse",
        "workspace",
        "firewall-rule",
        "create",
        "-n",
        rule,
        "--workspace-name",
        workspace,
        "-g",
        resource_group,
        "--start-ip-address",
        egress,
        "--end-ip-address",
        egress,
        "-o",
        "none",
    )


@contextmanager
def synapse_lane():
    """Yield ``(sql_server, database, adls_url)`` of a workspace made for this run, destroying
    every resource it made on exit, each read back gone (``_teardown``)."""
    lane, sql_server, database, adls_url = _provision()
    try:
        yield sql_server, database, adls_url
    finally:
        _teardown(lane)
