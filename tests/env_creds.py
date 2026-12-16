# Copyright (c) 2026 Kenneth Stott
# Canary: 1ad78d3b-3ec1-4100-821f-75b3c989ab1e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Load live external-provider credentials from .env into the pytest process.

This lives in pytest, NOT in scripts/test-all, because the cloud-DW e2es gate on
`os.environ` inside module-level `@pytest.mark.skipif` conditions that are evaluated at
COLLECTION time. When only the bash wrapper loaded .env, any other invocation -- a bare
`pytest tests/integration`, an IDE run, a single-file rerun -- collected those tests
credential-less and reported them as skipped. The credentials were sitting in .env the
whole time; the run just never saw them, so a full green suite silently hid 20 unexecuted
cloud tests. Loading here means every invocation uses the creds that exist.

Whitelist, not a whole-file source: .env also holds POSTGRES_HOST / PG_* /
PROVISA_REDIRECT_* / PROVISA_ENGINE*, which would repoint the isolated Docker stack at
the developer's dev environment and break the config-default tests. Only external-SaaS
provider prefixes load. An already-exported value always wins, so a caller can override.
"""

import json
import os
import re
from pathlib import Path

from tests.store_credentials import STORE_ENV

_REPO_ROOT = Path(__file__).resolve().parent.parent


def env_file(repo_root: Path = _REPO_ROOT) -> Path | None:
    """The .env this checkout's tests read credentials from, or None when there is none.

    ``PROVISA_ENV_FILE`` names it explicitly. Otherwise it is the checkout's own ``.env``; and a
    linked git worktree, which never carries one (a .env in a worktree publishes the canary site
    from its post-commit hook), reads the primary checkout's -- the worktree's ``.git`` file
    points into the primary's ``.git/worktrees/<name>``. Without this every worktree run
    collected the credentialed tests credential-less."""
    named = os.environ.get("PROVISA_ENV_FILE")
    if named:
        return Path(named)
    own = repo_root / ".env"
    if own.is_file():
        return own
    pointer = repo_root / ".git"
    if pointer.is_file():
        gitdir = Path(pointer.read_text().split("gitdir:", 1)[1].strip())
        primary = gitdir.parent.parent.parent  # <primary>/.git/worktrees/<name>
        candidate = primary / ".env"
        if candidate.is_file():
            return candidate
    return None


# External-SaaS provider prefixes only. Anything naming a host/port/URL of the local stack
# is deliberately absent -- see the module docstring.
_CRED_PREFIXES = (
    "SNOWFLAKE_",
    "DATABRICKS_",
    "GOOGLE_",
    "BIGQUERY_",
    "FABRIC_",
    "SYNAPSE_",
    "CLICKHOUSE_",
    "SP_",
    "SF_",  # the Salesforce connected app (REQ-1946)
    "ATHENA_",  # the Amazon Athena test account (REQ-1981)
    "SERVICENOW_",  # the ServiceNow instance (REQ-1954)
    "M365_",  # the Microsoft 365 tenant, client and test mailboxes (REQ-1923)
    "GWS_",  # the Google Workspace service account key file, administrator and mailboxes
    "CLOUDOPS_",  # the cloud inventory source's clouds (REQ-1947)
    "QUICKBOOKS_",  # the QuickBooks Online sandbox company and its Intuit app (REQ-2197)
    "SHOPIFY_",  # the Shopify dev store and its Admin API token (REQ-1923)
    "REDSHIFT_",
    # R2 object staging (Cloudflare S3-compatible). The Databricks bulk COPY-INTO, Databricks
    # external-link, and Fabric OPENROWSET tests gate on AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY /
    # AWS_ENDPOINT_OVERRIDE / CLOUDFLARE_ACCOUNT_ID. These do NOT repoint the local stack: the
    # isolated MinIO is addressed through MINIO_ENDPOINT / PROVISA_OTEL_S3_ENDPOINT, and govdata
    # source registration overwrites AWS_* from its own registered credential
    # (provisa/api/admin/schema_common.py::_configure_govdata_env).
    "AWS_",
    "CLOUDFLARE_",
    # The SingleStore store/engine e2e (REQ-990) reach the .env's live shared-tier workspace.
    "SINGLESTORE_",
    # The gsheets e2e READS a durable fixture sheet rather than creating one -- the service account
    # has zero Drive quota and cannot self-seed. Its id is the external prerequisite.
    "GSHEETS_",
    # The MotherDuck account the DuckDB engine's md: attach e2e signs in to (REQ-1998).
    "MOTHERDUCK_",
    # The SAP Business Accelerator Hub sandbox's API key, read only (REQ-2192).
    "PROVISA_SAP_SANDBOX_",
)


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        if not key.upper().startswith(_CRED_PREFIXES):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def _bridge_sharepoint_names(relative_to: Path) -> list[str]:
    """Give the SharePoint tests the names they read. The Azure AD app is authored under the SP_
    prefix -- in .env and as the warehouse lane's secrets -- and the SharePoint e2e reads
    SHAREPOINT_*. Wherever the SP_ values came from, a credential that IS present is used rather
    than reported absent on a name mismatch: with no .env (the CI lane) the bridge was not run at
    all, and six tests did not run for want of names that were set under the other prefix.

    The certificate path may be authored relative (./sharepoint.pfx) to the .env that names it;
    it is resolved against ``relative_to`` so the test works from any cwd and from a worktree
    reading the primary checkout's .env."""
    bridged: list[str] = []
    for sp_key, sharepoint_key in (
        ("SP_SITE_URL", "SHAREPOINT_SITE_URL"),
        ("SP_TENANT_ID", "SHAREPOINT_TENANT_ID"),
        ("SP_CLIENT_ID", "SHAREPOINT_CLIENT_ID"),
        ("SP_CLIENT_SECRET", "SHAREPOINT_CLIENT_SECRET"),
        ("SP_CERT_PASSWORD", "SHAREPOINT_CERT_PASSWORD"),
    ):
        value = os.environ.get(sp_key)
        if value and not os.environ.get(sharepoint_key):
            os.environ[sharepoint_key] = value
            bridged.append(sharepoint_key)
    cert = os.environ.get("SP_CERT_PATH")
    if cert and not os.environ.get("SHAREPOINT_CERT_PATH"):
        os.environ["SHAREPOINT_CERT_PATH"] = str((relative_to / cert).resolve())
        bridged.append("SHAREPOINT_CERT_PATH")
    return bridged


def load_provider_creds(path: Path | None = None) -> list[str]:
    """Export external-provider creds from ``path`` (default: :func:`env_file`). Returns the
    names it set. With no .env to read nothing is exported from a file; the SharePoint names are
    still bridged from what the environment already holds (:func:`_bridge_sharepoint_names`).

    Called at import of tests/conftest.py so the values are present before any module-level
    skipif condition is evaluated.
    """
    source = path if path is not None else env_file()
    loaded: list[str] = []
    for key, value in (_parse_env_file(source) if source is not None else {}).items():
        if not value:
            continue  # an empty value is as good as unset -- never export it as a half credential
        if key in os.environ:
            continue  # a caller-exported value always wins -- an exported empty one too
        os.environ[key] = value
        loaded.append(key)
    loaded += _bridge_sharepoint_names(source.parent if source is not None else Path.cwd())
    if source is None:
        return loaded

    # The Google Sheets API is enabled for the credentialed project and the key_file secret
    # works, so the live DuckDB gsheets read must RUN whenever those creds loaded rather than
    # phantom-skip on its own opt-in flag.
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not os.environ.get(
        "PROVISA_GSHEETS_LIVE"
    ):
        os.environ["PROVISA_GSHEETS_LIVE"] = "1"
        loaded.append("PROVISA_GSHEETS_LIVE")

    return loaded


# The providers whose credentials a CI lane exports under names .env does not use.
_LANE_PREFIXES = (
    "AZURE_",
    "ANTHROPIC_",
    "ASKAMERICA_",
    "ATHENA_",
    "OPENROUTER_",
    "PROVISA_E2E_DATAZONE_",
    "SHAREPOINT_",
    "SPLUNKBASE_",
)
_CREDENTIAL_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|API_KEY|CONSUMER_KEY")
# Each names a Google credential file: a service account's key, or a person's own sign-in.
_KEY_FILE_NAMES = (
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GWS_SERVICE_ACCOUNT_KEY_FILE",
    "CLOUDOPS_GCP_CREDENTIALS_PATH",
)
_KEY_FILE_SECRETS = ("private_key", "refresh_token", "client_secret")
# A shorter value (a local store's "test") is a word of ordinary failure text.
_LEAST_CREDENTIAL = 8


def credential_values() -> list[str]:
    """Every external provider's password, secret and token in this process's environment. The
    test instance's own store credentials (tests/store_credentials.py) are no secret and are not
    among them."""
    own = set(STORE_ENV.values())
    return [
        value
        for name, value in os.environ.items()
        if name.startswith((*_CRED_PREFIXES, *_LANE_PREFIXES))
        and _CREDENTIAL_NAME.search(name)
        and len(value) >= _LEAST_CREDENTIAL
        and value not in own
    ]


def key_file_secrets() -> list[str]:
    """What is secret in each Google credential file this run is given. The runner masks the
    file's own text, the repository secret, and not the key a client parses out of it."""
    keys: list[str] = []
    for name in _KEY_FILE_NAMES:
        path = Path(os.environ.get(name, "")).expanduser()
        if path.is_file():
            held = json.loads(path.read_text())
            keys += [held[field] for field in _KEY_FILE_SECRETS if field in held]
    return keys


def unset(*names: str) -> str:
    """Which of ``names`` are not set, comma-separated: a warehouse test's skip reason names
    exactly what is missing (a skipped warehouse test is reported as a failure)."""
    return ", ".join(n for n in names if not os.environ.get(n))
