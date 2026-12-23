# Copyright (c) 2026 Kenneth Stott
# Canary: 01f851fb-a7f6-4972-b8f1-2643187fccde
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared leaf helpers for the admin GraphQL schema.

Strawberry types, admin-context resolution, creation-request queueing, and the
source-management operations (pool/engine registration, view MV sync)
used by both the Query and Mutation resolvers. No dependency on those classes.
"""

# complexity-gate: allow-ble=1 reason="one genuine boundary, not grandfathering: _register_source_on_engine catches whatever the engine raises as it attaches a saved source, and reports it to the person saving and on the source (REQ-1914); the save itself stands, as at config_loader.attach_failures."

import logging
from typing import TYPE_CHECKING, Optional, cast

import strawberry
from sqlalchemy import select
from strawberry.types.info import Info as StrawberryInfo

from provisa.core.schema_org import (
    registered_tables,
    sources,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.mv.transform_view_rules import TableTypes

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.types import (
    MutationResult,
    SourceInput,
)

from provisa.api.admin.schema_helpers import (
    _get_pool,
)
from provisa.api.admin._table_ops import (
    _build_column_models,
    _ensure_view_column_types,
)
from provisa.api.engine_error_names import client_text, client_value
from provisa.core.view_builds import view_build_id
from provisa.federation.replica_address import view_table_name

# Public re-export surface: these underscore-prefixed helpers were relocated here in the
# god-file split and are imported by other modules/tests from schema_common. Listing them in
# __all__ marks them as intentional exports so linters do not flag them as unused.
__all__ = [
    "CreationRequestType",
    "_add_source_pool",
    "_analyze_source_on_engine",
    "_build_column_models",
    "_ensure_view_column_types",
    "_drop_source_on_engine",
    "_fire_catalog_indexing",
    "_queue_creation_request",
    "_rebuild_relationship_input",
    "_rebuild_table_input",
    "_register_source_on_engine",
    "_remove_view_mv",
    "_resolve_admin_context",
    "_sync_view_mv",
    "_upsert_source_with_domains",
    "_another_govdata_source",
    "_validate_govdata_api_key",
]


@strawberry.type
class CreationRequestType:  # REQ-434, REQ-063
    id: int
    request_type: str
    capability: str
    requested_by: Optional[str]
    status: str
    rejection_reason: Optional[str]
    payload_json: str


#: What an MCP proposal stores beside the proposed input (REQ-1792): why it was proposed, through
#: what, and as which role. They describe the request and are no part of the input it rebuilds.
PROPOSAL_NOTES = ("_proposed_reason", "_proposed_via", "_proposed_role")


def _proposed_input(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in PROPOSAL_NOTES}


def _rebuild_relationship_input(payload: dict):
    from provisa.api.admin.types import RelationshipInput

    return RelationshipInput(**payload)


def _rebuild_table_input(payload: dict):
    from provisa.api.admin.types import (
        ColumnInput,
        ComputedColumnInput,
        TableInput,
        UniqueConstraintInput,
    )

    data = _proposed_input(payload)
    data["columns"] = [ColumnInput(**c) for c in payload.get("columns", [])]
    if "unique_constraints" in payload:  # REQ-1792: an MCP-proposed table can declare these
        data["unique_constraints"] = [
            UniqueConstraintInput(**u) for u in payload["unique_constraints"]
        ]
    if isinstance(payload.get("computed_columns"), list):  # REQ-2378: unset or null stays so
        data["computed_columns"] = [ComputedColumnInput(**c) for c in payload["computed_columns"]]
    return TableInput(**data)


def _rebuild_source_input(payload: dict):  # REQ-1792
    from provisa.api.admin.types import SourceCdcConfigInput, SourceInput

    data = _proposed_input(payload)
    if data.get("cdc") is not None:
        data["cdc"] = SourceCdcConfigInput(**data["cdc"])
    return SourceInput(**data)


def request_payload(input) -> dict:  # REQ-434
    """A create's input as a stored creation request holds it. A field the caller left out, of the
    input or of one of its parts (UNSET — a table's region, REQ-1921), is left out of the request
    too, so its replay decides it as a fresh registration would."""
    import dataclasses

    import strawberry

    unset = type(strawberry.UNSET)

    def given(fields: list[tuple[str, object]]) -> dict:
        return {name: value for name, value in fields if not isinstance(value, unset)}

    return dataclasses.asdict(input, dict_factory=given)


async def _queue_creation_request(  # REQ-434, REQ-1327
    info, request_type: str, input
) -> MutationResult:
    """Persist a governed create the caller is not authorized to perform (REQ-434). The right
    that decides it is set by its type (request_queue.deciding_right)."""

    from provisa.api.admin.capabilities import _identity_from_info
    from provisa.api.admin.request_queue import deciding_right, raise_request
    from provisa.api.app import state
    from provisa.core.repositories import creation_request as cr_repo

    payload = request_payload(input)
    identity = _identity_from_info(info)
    requested_by = getattr(identity, "user_id", None) if identity is not None else None
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rid = await raise_request(
            cast("Connection", conn), request_type, payload, requested_by, state=state
        )
    if request_type in cr_repo.REQUIRED_APPROVALS:
        # REQ-1948: a relationship request is decided by the domains it touches.
        required = cr_repo.REQUIRED_APPROVALS[request_type]
        return MutationResult(
            success=True,
            message=(
                f"Queued as request #{rid}. It needs approvals from {required} different users "
                f"who may approve relationships, at least one reaching each domain it touches."
            ),
            code="schema.relationship_request_queued",
            params={"id": rid, "required": required},
        )
    capability = deciding_right(request_type)
    return MutationResult(
        success=True,
        message=(
            f"Queued as creation request #{rid} — awaiting a user holding "
            f"{capability!r} to execute or reject it."
        ),
        code="schema.creation_request_queued",
        params={"id": rid, "capability": capability},
    )


def _resolve_admin_context(info: StrawberryInfo) -> str:
    """The org the request acts in — raises when none is bound.

    It answers WHERE and nothing else. What the caller may do there is the resolver's own
    capability gate; no right widens a resolver's rows beyond the org it returns.
    """
    return require_active_org_id(info.context["request"])


async def _another_govdata_source(pool, input: SourceInput) -> Optional[MutationResult]:
    """Return a failure MutationResult if another AskAmerica source is already registered.

    REQ-540: an AskAmerica subscription reaches every table, and its server is the one
    installed bundle, so one such source is served; a second is refused at save naming the one
    that exists, not started beside it. A retired one is not counted (REQ-2248)."""
    from sqlalchemy import select

    async with pool.acquire() as conn:
        held = (
            await conn.execute_core(
                select(sources.c.id).where(
                    (sources.c.type == "govdata")
                    & (sources.c.id != input.id)
                    & sources.c.retired.is_(False)
                )
            )
        ).fetchone()
    if held is None:
        return None
    return MutationResult(
        success=False,
        message=(
            f"AskAmerica source {held[0]!r} already exists: one AskAmerica source is served, "
            "and its subscription reaches every table. Edit that source's subjects instead "
            "of adding another."
        ),
    )


async def _validate_govdata_api_key(input: SourceInput) -> Optional[MutationResult]:
    """Return a failure MutationResult if AskAmerica refuses the source's API key, else None.

    The key is presented where it is turned into the credentials its data is read with
    (``federation.askamerica.resolve_storage_credentials``); what comes back is discarded here —
    the source's server resolves its own when it starts. An API that answers neither with
    credentials nor a refusal (``AskAmericaUnavailable``) is raised as itself: it says nothing
    about the key."""
    import asyncio as _asyncio

    from provisa.federation.askamerica import (
        AskAmericaKeyMissing,
        AskAmericaKeyRefused,
        api_key,
        resolve_storage_credentials,
    )

    try:
        key = api_key(input)
    except AskAmericaKeyMissing:
        return MutationResult(
            success=False,
            message="AskAmerica API Key is required",
            code="schema.askamerica_key_required",
        )
    try:
        await _asyncio.to_thread(resolve_storage_credentials, key)
    except AskAmericaKeyRefused as refused:
        return MutationResult(
            success=False,
            message=f"Invalid AskAmerica API Key: {refused.detail}",
            code="schema.invalid_askamerica_key",
            params={"error": client_value(refused.detail)},
        )
    return None


async def _stage_kaggle_if_needed(input: SourceInput) -> Optional[MutationResult]:  # REQ-1819
    """The ONE place a Kaggle-derived source's actual files get downloaded — called from inside
    create_source itself, the single resolver every creation path (the admin form's own createSource
    call, MCP chat's create_source_now, and a queued propose_source request executed later on
    Requests-page approval) funnels through.

    Before this existed, staging was a separate step (stageKaggleDataset) a caller had to remember
    to run first and hand the resulting directory into `path` — reachable but not required, so a
    caller that skipped it (confirmed live: an MCP chat proposal) created a Source pointing at a
    directory nothing had ever populated. Centralizing it here means no caller's `path` is ever
    trusted for a Kaggle-hinted source: this always re-stages (stage_dataset is idempotent — it
    overwrites the same directory) and OVERWRITES `input.path` with the real result, so skipping
    the old separate step is no longer possible from any path, present or future.

    Detected by federation_hints_json carrying kaggle_owner/kaggle_ref (stashed by
    KaggleFormSection.tsx at creation, or set the same way by an MCP proposal) — not by
    input.type, since a caller could set anything there.

    The token is the source's own credential field (``password``), as the operator entered it --
    a value, or a reference they typed -- resolved here, and again at each refresh. Must run
    inside `bound_to_request_org()`: a reference resolves against whichever org's vault is bound."""
    import json as _json

    hints = _json.loads(input.federation_hints_json or "{}")
    owner, ref = hints.get("kaggle_owner"), hints.get("kaggle_ref")
    if not owner or not ref:
        return None

    from provisa.core.secrets import resolve_secrets
    from provisa.kaggle.downloader import UnsupportedKaggleDataset, stage_dataset

    if not input.password:
        return MutationResult(
            success=False,
            message=f"Kaggle dataset {owner}/{ref}: the source holds no Kaggle API token; "
            "add it on the Sources form, where its token is entered",
            code="schema.kaggle_token_missing",
            params={"owner": owner, "ref": ref},
        )
    token = resolve_secrets(input.password, credential=True)
    try:
        staged_root = await stage_dataset(token, owner, ref)
    except UnsupportedKaggleDataset as exc:
        return MutationResult(
            success=False,
            message=f"Kaggle dataset {owner}/{ref}: {exc}",
            code="schema.kaggle_stage_failed",
            params={"owner": owner, "ref": ref},
        )
    except Exception as exc:
        logging.getLogger(__name__).exception(
            "_stage_kaggle_if_needed: staging failed for %s/%s", owner, ref
        )
        return MutationResult(
            success=False,
            message=f"Kaggle dataset {owner}/{ref} could not be staged: {exc}",
            code="schema.kaggle_stage_failed",
            params={"owner": owner, "ref": ref, "error": client_text(str(exc))},
        )
    input.path = str(staged_root)
    return None


def google_workspace_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-1923
    """Why a Google Workspace source's settings cannot be a source, in the setup's own terms,
    or None: for another source type, and for settings that can. The settings are the source's
    mapping, read by the one module that also reads them to fetch the mail."""
    import json as _json

    from provisa.google_workspace import SOURCE_TYPE
    from provisa.google_workspace.settings import InvalidGoogleWorkspaceSource, parse

    if input.type != SOURCE_TYPE:
        return None
    try:
        parse(_json.loads(input.mapping_json or "{}"))
    except InvalidGoogleWorkspaceSource as exc:
        return MutationResult(
            success=False,
            message=f"Google Workspace source {input.id!r}: {exc}",
            code="schema.google_workspace_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    return None


def jdbc_source_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-2191
    """Why a JDBC source's settings cannot be a source, or None: for another source type,
    and for settings that can. The settings are the source's federation hints
    (provisa.jdbc_source.settings); its URL is checked as it will be connected to
    (provisa.jdbc_source.url), so a file it names is held to the org's folder (REQ-1997)."""
    import json as _json

    from provisa.jdbc_source import SOURCE_TYPE
    from provisa.jdbc_source.settings import InvalidJdbcSource, parse
    from provisa.jdbc_source.jdbc import JdbcRefused
    from provisa.jdbc_source.url import DriverOptionsRefused, FileUrlRefused, check

    if input.type != SOURCE_TYPE:
        return None
    try:
        settings = parse(_json.loads(input.federation_hints_json or "{}"))
        check(settings.url)
    except FileUrlRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.jdbc_file_refused",
            params={"source": input.id, "path": exc.path, "error": client_text(str(exc))},
        )
    except JdbcRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.jdbc_driver_refused",
            params={"source": input.id},
        )
    except DriverOptionsRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.jdbc_options_refused",
            params={"source": input.id, "options": ", ".join(exc.options)},
        )
    except InvalidJdbcSource as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.jdbc_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    # Attach turned on is kept: the source attaches as the built-in type its URL names where the
    # engine has that type's attach, and lands where it has not (provisa.jdbc_source.attach).
    return None


def spark_source_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-2272
    """Why a Spark source's own cluster (its ``cluster`` hint) cannot be kept, or None: for another
    source type, and for a cluster left unset (the organisation's default) or one that can. It is a
    Spark Connect address whose token, if any, is a ``${secret:NAME}`` reference, never a value."""
    import json as _json

    from provisa.core.spark_cluster import SparkClusterRefused, own_cluster
    from provisa.executor.drivers.spark_connect import CLUSTER_HINT, SOURCE_TYPE

    if input.type != SOURCE_TYPE:
        return None
    hints = _json.loads(input.federation_hints_json or "{}")
    try:
        own_cluster(hints.get(CLUSTER_HINT))
    except SparkClusterRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.spark_cluster_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    return None


def file_source_path(input: SourceInput) -> Optional[MutationResult]:  # REQ-1997
    """A file-based source's path as it is kept, or why it cannot be. The maintainer's ruling:
    "all uploaded file paths must be relative to the org path (in saas in particular we don't
    want to reveal the physical location of the file)". So a path inside the organization's
    folder is kept written with its token ({files}/... or {org}/...) -- an absolute one, such as
    an upload saved before, is rewritten so -- and a token path that leaves the folder is
    refused by name. A remote location (https, s3, gs, az) stands.

    In a held organization (a sandbox org; any org but the deployment's own on a server of many
    organizations) every place on the server's own disk a source of any type names -- its path,
    an OpenAPI specification, a proto file, a credentials or certificate file, a sentinel marker
    -- is refused by name unless it is inside the organization's folder or is its demo's own
    (source_uploads.require_own_disk)."""
    import json as _json

    from provisa.core import org_files
    from provisa.core.source_uploads import (
        UPLOAD_TYPES,
        LocalPathRefused,
        require_source_own_disk,
    )
    from provisa.federation.connector_duckdb import location_kind

    def _held_refusal() -> Optional[MutationResult]:
        fields = {
            "path": input.path,
            "sentinel_path": input.sentinel_path,
            "mapping": _json.loads(input.mapping_json) if input.mapping_json else None,
            "federation_hints": (
                _json.loads(input.federation_hints_json) if input.federation_hints_json else None
            ),
        }
        try:
            require_source_own_disk(input.type, fields)
        except LocalPathRefused as refused:
            return MutationResult(
                success=False,
                message=f"Source {input.id!r}: {refused}",
                code=refused.code,
                params={"source": input.id, **refused.params},
            )
        return None

    refusal = _held_refusal()
    if refusal is not None:
        return refusal
    if input.type not in UPLOAD_TYPES or not input.path or location_kind(input.path) is not None:
        return None
    try:
        if org_files.is_org_path(input.path):
            org_files.resolve_path(input.path)
            return None
        rewritten = org_files.token_path(input.path)
    except org_files.OrgPathRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.file_path_leaves_org",
            params={"source": input.id, "path": input.path},
        )
    if org_files.is_org_path(rewritten):
        input.path = rewritten
    return None


async def download_source_file(input: SourceInput) -> Optional[MutationResult]:  # REQ-2113
    """A CSV or Parquet source given its file by download: the file at ``download_from`` is
    copied into the org's folder through the upload path, and ``path`` names the copy
    ({files}/<id>/<name>) from here on. Refused by name for another source type, and for an
    address it may not be copied from (source_downloads); None when there is nothing to fetch.
    Runs inside ``bound_to_request_org()``: the copy goes to the bound org's folder."""
    import json as _json

    from provisa.core import org_files
    from provisa.core.source_downloads import DOWNLOAD_TYPES, download
    from provisa.core.source_uploads import UploadRefused

    if not input.download_from:
        return None
    if input.type not in DOWNLOAD_TYPES:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: only a CSV or Parquet source is given its file by download",
            code="schema.file_download_refused",
            params={
                "source": input.id,
                "reason": f"a {input.type} source reads no downloaded file",
            },
        )
    hints = _json.loads(input.federation_hints_json or "{}")
    try:
        path, _size = await download(input.id, input.download_from, hints=hints)
    except UploadRefused as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code="schema.file_download_refused",
            params={"source": input.id, "reason": str(exc)},
        )
    input.path = org_files.token_path(str(path))
    return None


def logs_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-1996
    """Why a Logs source's settings cannot be a source, or None: for another source type, and
    for settings that can. Its glob must resolve inside the directories log files may be read
    from, and no server of many organizations reads a log file of its own: refused by name."""
    import json as _json

    from provisa.logs import SOURCE_TYPE
    from provisa.logs.roots import LogPathRefused, checked_glob
    from provisa.logs.settings import InvalidLogsSource, parse

    if input.type != SOURCE_TYPE:
        return None
    try:
        checked_glob(parse(_json.loads(input.mapping_json or "{}")).glob)
    except InvalidLogsSource as exc:
        return MutationResult(
            success=False,
            message=f"Logs source {input.id!r}: {exc}",
            code="schema.logs_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    except LogPathRefused as exc:
        return MutationResult(
            success=False,
            message=f"Logs source {input.id!r}: {exc}",
            code="schema.logs_path_refused",
            params={"source": input.id, "reason": str(exc)},
        )
    return None


def excel_hints_refusal(input: SourceInput) -> Optional[MutationResult]:
    """Why a files source's Excel hints cannot be taken, naming the hint, or None: for another
    source type, and for hints the reader takes."""
    import json as _json

    from provisa.file_source.excel_hints import InvalidExcelHints, excel_hints_operand

    if input.type != "files":
        return None
    try:
        excel_hints_operand(input.id, _json.loads(input.mapping_json or "{}"))
    except InvalidExcelHints as exc:
        return MutationResult(
            success=False,
            message=str(exc),
            code="schema.excel_hints_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    return None


def files_source_glob_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-788
    """Why a files source's path cannot be saved, naming its glob, or None: a path that is a
    glob matching no file. The source's glob decides its files, so a glob that matches none
    leaves the source with nothing to offer. A source that declares a crawl is not checked: its
    files land in the directory after the save (REQ-1960)."""
    import json as _json

    from provisa.core import org_files
    from provisa.core.secrets import resolve_secrets
    from provisa.file_source.files_glob import SourceGlobMatchesNothing, require_source_glob_matches

    if input.type != "files" or not input.path:
        return None
    mapping = _json.loads(input.mapping_json or "{}")
    if mapping.get("crawl") is not None:
        return None
    from provisa.file_source.cloud_drive import drive_storage_options

    # REQ-2280: a onedrive:// or gdrive:// glob is listed with the source's own sign-in.
    storage_options = drive_storage_options(
        {
            "id": input.id,
            "path": input.path,
            "database": input.database,
            "username": input.username,
            "password": input.password,
            "mapping": mapping,
        }
    )
    try:
        require_source_glob_matches(
            org_files.resolve_path(resolve_secrets(input.path)), storage_options
        )
    except SourceGlobMatchesNothing as exc:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {exc}",
            code=exc.code,
            params={"source": input.id, **exc.params},
        )
    return None


def microsoft_365_refusal(input: SourceInput) -> Optional[MutationResult]:  # REQ-1923
    """Why a Microsoft 365 source's settings cannot be a source, in the setup's own terms, or
    None: for another source type, and for settings that can. The settings are the source's
    mapping, read by the one module that also reads them to fetch the mail."""
    import json as _json

    from provisa.microsoft365 import SOURCE_TYPE
    from provisa.microsoft365.settings import InvalidMicrosoft365Source, parse

    if input.type != SOURCE_TYPE:
        return None
    try:
        parse(_json.loads(input.mapping_json or "{}"))
    except InvalidMicrosoft365Source as exc:
        return MutationResult(
            success=False,
            message=f"Microsoft 365 source {input.id!r}: {exc}",
            code="schema.microsoft_365_invalid",
            params={"source": input.id, "error": client_text(str(exc))},
        )
    return None


async def microsoft_365_organisation_refusal(
    input: SourceInput,
) -> Optional[MutationResult]:  # REQ-1923
    """Why a Microsoft 365 source of the ORGANISATION's mailboxes cannot be saved, or None: for
    another source type, for a source of one mailbox, and when the organisation's administrator
    has allowed such sources. Asked again where a build asks for its token."""
    import json as _json

    from provisa.api.app import state
    from provisa.core import mail_platforms
    from provisa.core.request_context import require_current_org
    from provisa.microsoft365 import SOURCE_TYPE
    from provisa.microsoft365.settings import parse

    if input.type != SOURCE_TYPE or not parse(_json.loads(input.mapping_json or "{}")).organisation:
        return None
    assert state.admin_db is not None  # set before any request is served
    try:
        await mail_platforms.require_organisation(
            state.admin_db, require_current_org(), SOURCE_TYPE
        )
    except mail_platforms.MailPlatformRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=dict(refused.params)
        )
    return None


async def google_workspace_organisation_refusal(
    input: SourceInput,
) -> Optional[MutationResult]:  # REQ-1923
    """Why a Google Workspace source of the ORGANISATION's mailboxes cannot be saved, or None:
    for another source type, for a source of one mailbox, and when the organisation's
    administrator has allowed such sources. Asked again where a build asks for its credential."""
    import json as _json

    from provisa.api.app import state
    from provisa.core import mail_platforms
    from provisa.core.request_context import require_current_org
    from provisa.google_workspace import SOURCE_TYPE
    from provisa.google_workspace.settings import parse

    if input.type != SOURCE_TYPE or not parse(_json.loads(input.mapping_json or "{}")).organisation:
        return None
    assert state.admin_db is not None  # set before any request is served
    try:
        await mail_platforms.require_organisation(
            state.admin_db, require_current_org(), SOURCE_TYPE
        )
    except mail_platforms.MailPlatformRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=dict(refused.params)
        )
    return None


def _expand_wikipedia_if_needed(input: SourceInput) -> Optional[MutationResult]:  # REQ-1960
    """The ONE place a Wikipedia source becomes the ``files`` source that carries it -- called
    from inside create_source, as Kaggle staging is, so every creation path gets the same crawl.

    Detected by federation_hints_json carrying ``brand: wikipedia`` (set by the Sources form,
    or the same way by any other caller), with what the operator chose under ``wikipedia``. The
    crawl is written into the source's mapping in full, so the row says exactly what is crawled;
    its files land in the source's own directory under the data directory unless the operator
    named one (a directory the engine's file connector can write)."""
    import json as _json
    from importlib.metadata import version

    from provisa.file_source import wikipedia
    from provisa.file_source.crawl import crawl_landing_directory

    hints = _json.loads(input.federation_hints_json or "{}")
    if hints.get("brand") != wikipedia.BRAND:
        return None
    try:
        crawl = wikipedia.crawl_settings(hints.get(wikipedia.BRAND) or {}, version("provisa"))
    except wikipedia.InvalidWikipediaSource as exc:
        return MutationResult(
            success=False,
            message=f"Wikipedia source {input.id!r}: {exc}",
            code=exc.code,
            params=exc.params,
        )
    mapping = _json.loads(input.mapping_json or "{}")
    mapping["crawl"] = crawl
    input.mapping_json = _json.dumps(mapping)
    if not input.path:
        directory = crawl_landing_directory(input.id)
        directory.mkdir(parents=True, exist_ok=True)
        input.path = str(directory)
    return None


def _preset_wikidata_if_needed(input: SourceInput) -> Optional[MutationResult]:  # REQ-1923
    """The ONE place a Wikidata source takes its preset -- the query service endpoint, no
    credential, scheduled replication unless chosen otherwise (provisa.sparql.wikidata) --
    called from inside create_source and update_source, as the Wikipedia crawl is."""
    from provisa.sparql import wikidata

    try:
        wikidata.apply_preset(input)
    except wikidata.InvalidWikidataSource as exc:
        return MutationResult(
            success=False,
            message=f"Wikidata source {input.id!r}: {exc}",
            code=exc.code,
            params=exc.params,
        )
    return None


def _preset_odata_brand_if_needed(input: SourceInput) -> Optional[MutationResult]:  # REQ-1923
    """The ONE place an OData source whose hints name a brand (SAP) takes it (REQ-2192): the brand
    kept in its mapping, where the save writes its code from, and the brand's settings checked by
    name (provisa.odata_source.brands) -- called from inside create_source and update_source, as
    the Wikidata preset is."""
    import json as _json

    from provisa.odata_source import brands

    mapping = _json.loads(input.mapping_json or "{}")
    try:
        if not brands.apply_preset(
            input.type, _json.loads(input.federation_hints_json or "{}"), mapping
        ):
            return None
    except brands.BrandRefused as exc:
        return MutationResult(
            success=False,
            message=f"OData source {input.id!r}: {exc}",
            code="odata.brand_refused",
            params={"source": input.id, "reason": str(exc)},
        )
    input.mapping_json = _json.dumps(mapping)
    return None


async def _upsert_source_with_domains(
    pool, model, input: SourceInput, *, create: bool = False
) -> int:
    """Write the source model -- a new one (``create``: refused when its id was taken meanwhile,
    ``SourceIdTaken``) or a replacement -- and its allowed_domains. The ``model`` stamp it is
    stored at."""
    from provisa.core import config_stamp
    from provisa.core.repositories import source as source_repo

    async with pool.acquire() as conn:
        if create:
            await source_repo.create(conn, model)
        else:
            await source_repo.upsert(conn, model)
        _domains = [d for d in (input.allowed_domains or []) if d.strip()]
        if _domains:
            from provisa.core.repositories import source as source_repo

            await source_repo.update_values(conn, input.id, {"allowed_domains": _domains})
        return (await config_stamp.read_on(conn))[config_stamp.MODEL]


def sandbox_destination_refusal(input: SourceInput) -> "MutationResult | None":
    """REQ-2006: the refusal of a sandbox org's source that names a destination its demo does not
    declare and that is not public (provisa.security.sandbox_egress), or None."""
    import json

    from provisa.security.sandbox_egress import (
        PrivateDestinationRefused,
        UnpinnableDestinationRefused,
        require_connectable,
    )
    from provisa.core.source_uploads import LocalPathRefused

    fields = {
        "host": input.host,
        "port": input.port,
        "path": input.path,
        "sentinel_path": input.sentinel_path,
        "mapping": json.loads(input.mapping_json) if input.mapping_json else None,
        "federation_hints": (
            json.loads(input.federation_hints_json) if input.federation_hints_json else None
        ),
    }
    try:
        require_connectable(fields, input.type, source_id=input.id)
    except (PrivateDestinationRefused, UnpinnableDestinationRefused, LocalPathRefused) as refused:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {refused}",
            code=refused.code,
            params={"source": input.id, **refused.params},
        )
    return None


async def _add_source_pool(state, input: SourceInput) -> None:
    """Register a direct connection pool for the source if a driver exists."""
    from provisa.executor.drivers.registry import has_driver
    from provisa.core.secrets import resolve_secret_fields, resolve_secrets

    if not has_driver(input.type):
        return
    # REQ-012: a failed direct connection must surface (no silent swallow), so the
    # caller can reject registration instead of persisting a dead source.
    # Warehouse connection extras (Databricks http_path, Snowflake account/warehouse, …) the standard
    # args can't carry (REQ-986/987/988). The admin input carries them as federationHintsJson; a
    # config-built input object passes the already-parsed dict.
    from provisa.api.admin._row_mappers import _federation_hints_from_input

    hints = getattr(input, "federation_hints", None) or _federation_hints_from_input(input)
    # REQ-1726: a file-embedded source (sqlite today) has no host of its own — the Sources form
    # writes its file path into `path`, never `host`/`database`. SQLAlchemy's sqlite dialect takes
    # the file path as the URL's "database" segment and must have NO host component at all
    # (sqlalchemy_driver.py's URL.create renders a bare host as an extra path segment before the
    # file path, e.g. "sqlite://localhost/./demo/files/x.sqlite"), so the "localhost" default below
    # — sensible for every network-addressed type — actively breaks a file-embedded one. `path` is
    # never set for a source type that already carries host/database, so branching on it changes
    # nothing for them.
    file_path = getattr(input, "path", None)
    await state.source_pools.add(
        source_id=input.id,
        source_type=input.type,
        host="" if file_path else (resolve_secrets(input.host) if input.host else "localhost"),
        port=input.port,
        database=file_path or input.database,
        user=input.username,
        password=resolve_secrets(input.password, credential=True),
        extra=resolve_secret_fields(hints),
        made_at=0,  # REQ-1914: not stored yet; it serves no statement until it is (``stored``)
    )


async def _synthesize_mapping_dsl_tables(pool, model) -> None:  # REQ-1730
    """Fill in ``model.mapping["tables"]`` entries a redis source's UI-registered tables never got.

    REQ-250/251's Trino table-description files are written from ``source.mapping.tables`` — a
    config-declared source populates it at provisioning, but the UI's Register Table flow never
    writes back to it (DuckDB needs no static description file; it introspects redis directly via
    ``redis/fetch.py``). Reprovisioning such a source on Trino (REQ-1730's cross-engine swap, or
    any engine change that (re)provisions an existing source) then produces an EMPTY description
    file and every one of its tables 404s as TABLE_NOT_FOUND, even though DuckDB serves it fine.
    Synthesize the same entry ``redis/fetch.py``'s own fallback convention already assumes for an
    undeclared table (``required_key_pattern``, key column "key", hash values) from what IS
    already known — ``registered_tables``/``table_columns`` — for any table not already declared.

    Prometheus deliberately gets none of this: its Trino connector has no table-description
    mechanism at all (only ``prometheus.uri``/``prometheus.http.additional-headers``/
    ``prometheus.read-timeout`` are real catalog properties — verified directly against a live
    coordinator, which rejects a ``prometheus.table-description-dir`` property outright) and
    exposes a FIXED per-metric schema (``labels MAP(VARCHAR,VARCHAR), timestamp, value``) with no
    per-label flat columns under any configuration. A registered label column (e.g. "job") is only
    reachable there as ``labels['job']`` — a physical-SQL rewrite the compiler would have to make,
    not something a table-description entry (which ``provisa.prometheus.source.
    generate_table_definitions`` produces but nothing ever wires to a real Trino property) can fix.
    """
    if model.type.value != "redis":
        return
    from provisa.core.schema_org import table_columns
    from provisa.redis.fetch import KEY_COLUMN
    from provisa.redis.source import DEFAULT_SCHEMA, ValueType, required_key_pattern

    declared = {t.get("name") for t in model.mapping.get("tables", [])}
    async with pool.acquire() as conn:
        res = await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.table_name).where(
                registered_tables.c.source_id == model.id
            )
        )
        rows = res.fetchall()
        for row in rows:
            if row.table_name in declared:
                continue
            cols_res = await conn.execute_core(
                select(table_columns.c.column_name, table_columns.c.data_type).where(
                    table_columns.c.table_id == row.id
                )
            )
            cols = [
                {"name": c.column_name, "data_type": c.data_type or "VARCHAR"}
                for c in cols_res.fetchall()
                if c.column_name != KEY_COLUMN
            ]
            model.mapping.setdefault("tables", []).append(
                {
                    "name": row.table_name,
                    "key_pattern": required_key_pattern(row.table_name, DEFAULT_SCHEMA),
                    "key_column": KEY_COLUMN,
                    "value_type": ValueType.HASH,
                    "columns": cols,
                }
            )


async def _cache_prometheus_label_columns(pool, state, model) -> None:  # REQ-1730
    """Record which registered columns of a prometheus table are labels, keyed by the physical
    (catalog, table) Trino queries address it as.

    Trino's prometheus connector has no table-description mechanism (see
    ``_synthesize_mapping_dsl_tables``'s docstring) and exposes a FIXED per-metric schema —
    ``labels MAP(VARCHAR,VARCHAR), timestamp, value`` — so a registered label column (e.g. "job")
    is only reachable there as ``labels['job']``. ``TrinoBackend.transpile_physical`` reads this
    cache to rewrite a bare label reference for exactly the (catalog, table) pairs known to be
    prometheus; DuckDB needs no rewrite (it introspects prometheus directly and already exposes the
    label as a flat column)."""
    if model.type.value != "prometheus":
        return
    from provisa.core.schema_org import table_columns

    catalog = state.source_catalogs.get(model.id, model.id)
    cache: dict[tuple[str, str], set[str]] = getattr(state, "prometheus_label_columns", None) or {}
    async with pool.acquire() as conn:
        res = await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.table_name).where(
                registered_tables.c.source_id == model.id
            )
        )
        for row in res.fetchall():
            cols_res = await conn.execute_core(
                select(table_columns.c.column_name).where(table_columns.c.table_id == row.id)
            )
            labels = {
                c.column_name
                for c in cols_res.fetchall()
                if c.column_name not in ("timestamp", "value")
            }
            cache[(catalog, row.table_name)] = labels
    state.prometheus_label_columns = cache


def engine_unreachable(state, source_id: str, source_type: str) -> MutationResult | None:
    """A source no reader in this deployment can read, shown when it is added, never at its first
    query, naming what is missing (REQ-1142, NOT ATTACHABLE MEANS REPLICA; REQ-1998). A source the
    engine cannot read in place but Provisa lands is a replica and is added."""
    runtime = getattr(state, "federation_engine", None)
    engine = getattr(runtime, "engine", None)
    if engine is None:
        return None
    why = engine.unreachable_reason(source_type)
    if why is None:
        return None
    return MutationResult(
        success=False,
        message=f"Source {source_id!r} is unreachable on the {engine.name!r} engine: {why}",
        code="schema.source_unreachable",
        params={"source": source_id, "type": source_type, "missing": why},
    )


def _register_source_on_engine(
    state, model, input: SourceInput, made_at: int
) -> MutationResult | None:
    """Provision the source on the bound engine (mirrors config_loader path). ``made_at``: the
    ``model`` stamp the save was stored at (REQ-1914).

    REQ-1914: an attach that fails is told to the person saving, as the result returned (the save
    itself stands), and on the source (``SourceType.engine_unattached``); None when it attached.
    Every worker, this one too, makes the catalog again from the saved rows at its next build
    while it is not (``model_reload``)."""
    from provisa.api.model_reload import record_unattached
    from provisa.core.secrets import resolve_secrets

    try:
        state.federation_engine.register_source(
            model,
            # REQ-1695: the model's password is the PERSISTED reference, so the engine is handed
            # the same credential every later reader of this source resolves. Reading it off the
            # raw form input instead would register the literal the operator typed and leave the
            # engine holding a value the control-plane row does not name.
            resolve_secrets(model.password, credential=True) if model.password else "",
            # REQ-1266: the physical catalog the caller just published for this source. Registering
            # under the bare name put a non-default org's source at a catalog its own queries — which
            # address the org-prefixed name — could not find.
            catalog_name=state.source_catalogs[input.id],
            made_at=made_at,
        )
    except Exception as err:
        why = str(err) or type(err).__name__
        logging.getLogger(__name__).exception("the engine did not attach source %r", input.id)
        record_unattached(state, input.id, why)
        return MutationResult(
            success=False,
            message=f"Source {input.id!r} was saved, but the engine could not attach it: {why}",
            code="schema.source_unreachable",
            params={"source": input.id, "type": model.type.value, "missing": why},
        )
    record_unattached(state, input.id, None)
    return None


def _drop_source_on_engine(state, source_id: str) -> None:
    """Deprovision a source's dynamic catalog on the bound engine — the exact mirror of
    ``_register_source_on_engine`` for deletion, which ``delete_source`` never had at all (REQ-1730).
    Confirmed live: a deleted source's Trino catalog was NEVER dropped, so every ephemeral e2e
    source ever created (this reboot-harness's own tests, hundreds of runs) accumulated forever in
    Trino's persistent dynamic-catalog store — reproduced directly via ``docker logs
    provisa-trino-1``, which showed dozens of long-orphaned per-source catalogs (many pointing at
    containers that no longer exist, spamming `Connection refused`) still being reloaded on every
    coordinator restart, and `docker inspect`'s RestartCount at 42. Best-effort and non-fatal, the
    same posture as registration: a source with no catalog (never provisioned, or already gone)
    just no-ops (``DROP CATALOG IF EXISTS``, core/catalog.py's own `drop_catalog`)."""
    try:
        state.federation_engine.drop_source(
            source_id, catalog_name=state.source_catalogs.get(source_id)
        )
    except Exception as _cat_err:
        logging.getLogger(__name__).warning(
            "engine source deprovisioning for %r failed: %s", source_id, _cat_err
        )
    # REQ-1690 (Amended 2026-09-19, delete-time stop): a pgwire-replica source (files/sharepoint/
    # splunk) keeps its Calcite server running in pgwire_replica._ENDPOINTS, keyed by this same
    # source_id, for the life of this process — untouched by drop_source above (that's the
    # Trino/dynamic-catalog seam, not this one). Confirmed live: a `files` source deleted and
    # recreated under the same id kept serving the FIRST server's model.json, so the "new" source
    # never picked up a changed path or format. No-ops when no server was ever started.
    # REQ-1824: a stop that fails is logged by the source's name at error level: the server may
    # still be running.
    from provisa.federation.pgwire_replica import stop_endpoint

    try:
        stop_endpoint(source_id)
    except Exception as _pgwire_err:
        logging.getLogger(__name__).error(
            "pgwire server of deleted source %r was not stopped: %s", source_id, _pgwire_err
        )


async def _analyze_source_on_engine(state, pool, model, input: SourceInput) -> None:
    """Fire engine ANALYZE on all registered tables for this source (errors swallowed). Each
    table carries its columns: ANALYZE leaves out a table whose metadata states required
    parameters (REQ-1986)."""
    from provisa.core.schema_org import table_columns

    class _TblRef:
        def __init__(
            self, source_id: str, schema_name: str, table_name: str, columns: list[dict]
        ) -> None:
            self.source_id = source_id
            self.schema_name = schema_name
            self.table_name = table_name
            self.columns = columns

    async with pool.acquire() as _conn:
        _res = await _conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
            ).where(registered_tables.c.source_id == input.id)
        )
        rows = _res.fetchall()
        _cols = await _conn.execute_core(
            select(
                table_columns.c.table_id,
                table_columns.c.column_name,
                table_columns.c.native_filter_type,
                table_columns.c.native_filter_required,
                table_columns.c.required_by_steward,
            ).where(table_columns.c.table_id.in_([r.id for r in rows]))
        )
        columns: dict[int, list[dict]] = {r.id: [] for r in rows}
        for c in _cols.fetchall():
            columns[c.table_id].append(dict(c._mapping))
    table_refs = [_TblRef(input.id, r.schema_name, r.table_name, columns[r.id]) for r in rows]
    if table_refs:
        # REQ-1266: analyze the catalog the source is registered at, not the bare name.
        state.federation_engine.analyze(
            model, table_refs, catalog_name=state.source_catalogs[input.id]
        )


def _fire_catalog_indexing(state, pool, input: SourceInput) -> None:
    """Schedule background catalog indexing for NL table search (REQ-464)."""
    from provisa.discovery.catalog_cache import index_source as _index_source, index_task_name

    from provisa.core.connection_loop import spawn_background

    # REQ-1882: background worker, not the request's loop (see _prime above).
    spawn_background(
        _index_source(
            input.id,
            pool,
            state.federation_engine,
            state.source_pools.now("the catalog index"),
            state.source_types,
            state,
        ),
        name=index_task_name("index", input.id),
    )


def check_view_mv(
    table_name: str,
    view_sql: str,
    *,
    consistency: str,
    preprocess: str | None,
    business_key: list[str] | None,
    persist: str,
) -> None:
    """The rules a materialized view's definition is held to, raising ValueError, by name, for one
    it breaks. Run inside a table save's transaction (REQ-2109: a refusal leaves nothing saved)
    and again where the view is registered for building."""
    # REQ-879: consistency tier is a closed set — reject anything else loudly (no silent default).
    if consistency not in ("shared", "distributed"):
        raise ValueError(
            f"invalid MV consistency {consistency!r}: expected 'shared' or 'distributed'"
        )
    from provisa.api.app import state
    from provisa.mv.determinism import check_view_determinism  # REQ-964
    from provisa.mv.preprocess import validate_preprocess  # REQ-957

    # REQ-1162: a bitemporal MV manages its own append-only persistence (refresh.py routes it to
    # _refresh_bitemporal ahead of the persist dispatch, ignoring `persist` entirely) — reject a
    # non-default `persist` here instead of silently dropping it, so a declaration never implies
    # replace/upsert semantics the MV will not actually get.
    if business_key and persist != "replace":
        raise ValueError(
            f"MV {table_name!r}: persist={persist!r} is incompatible with a declared business_key "
            "— a view keeping every version is append-only by construction; omit "
            "persist (or leave it at its default) instead of declaring append/upsert"
        )
    # REQ-957/964: a preprocess hook must be deterministic + safe — purity-checked here so a bad hook
    # is rejected at registration, never wired into the loop where it would ripple non-determinism.
    validate_preprocess(preprocess)
    # REQ-964 (proof obligation 1): an MV's SQL must be deterministic — recompute-to-current
    # and replay demand it. Reject volatile SQL (now()/random/…) at registration; the engine's
    # dialect parses the check (None → sqlglot default parse, still catches volatile funcs).
    dialect = getattr(getattr(state, "engine", None), "dialect", None)
    ok, reason = check_view_determinism(view_sql, dialect)
    if not ok:
        raise ValueError(f"non-deterministic MV {table_name!r}: {reason}")
    from provisa.executor.source_operation import refuse_writes_in_definition

    refuse_writes_in_definition(
        view_sql, getattr(state, "tracked_functions", None) or {}, f"MV {table_name!r}"
    )
    check_view_calls(table_name, view_sql)


def _registered_column_types(state) -> dict[str, "TableTypes"]:
    """Each registered table's columns' declared types (``state.tables``), by each name a view
    reads the table by (``table_spellings.row_spellings``, and its semantic name in the model last
    built), lower-cased, and by each column's name and the name that model publishes it under. A
    name of several tables is none's: a view reading it is refused as ambiguous
    (``readable_inputs``)."""
    from provisa.compiler.computed_expand import expanded
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import published_columns, semantic_table_name
    from provisa.compiler.table_spellings import row_spellings
    from provisa.mv.transform_view_rules import TableTypes

    # Before the first model is built no table or column has another name.
    model = state.view_context
    published = {} if model is None else published_columns(model)
    semantic: dict[int, set[str]] = {}
    for meta in model.tables.values() if model is not None else []:
        name = semantic_table_name(meta)
        semantic.setdefault(meta.table_id, set()).update(
            (name, f"{domain_to_sql_name(meta.domain_id)}.{name}")
        )
    found: dict[str, TableTypes] = {}
    shared: set[str] = set()
    for table in state.tables:
        columns = table.get("columns", [])
        if not columns:
            continue  # its columns are not held yet: a call of one is judged when it is read
        declared: dict[str, str] = {c["column_name"]: c.get("data_type") or "" for c in columns}
        served = {c["column_name"] for c in columns if not c.get("native_filter_type")}
        said = published.get(table["id"], {})
        types = declared | {name: declared[held] for name, held in said.items() if held in declared}
        exposed: dict[str, str] = {held: name for name, held in said.items()}
        computed = table.get("computed_columns")
        held = TableTypes(
            types,
            [exposed.get(name, name) for name in declared if name in served],
            dict(expanded(table["table_name"], computed, sorted(served))) if computed else {},
        )
        # A view's table is read by its last two parts: schema or domain, and name.
        names = {".".join(parts) for parts in row_spellings(table, None) if len(parts) < 3}
        for name in {name.lower() for name in names | semantic.get(table["id"], set())}:
            if name in found:
                shared.add(name)
            found[name] = held
    for name in shared:
        del found[name]
    return found


def check_view_calls(table_name: str, view_sql: str) -> None:
    """REQ-2131 (amended 2026-12-22, THE NATIVE SQL IS ALWAYS CORRECTLY EXPRESSED), REQ-2236,
    REQ-1318: a view, materialized or plain, whose definition calls what the build engine cannot
    express is refused when it is defined, raising ValueError naming the call. Its
    ``metric('name')`` references are expanded first, as every load expands them
    (``config_loader._expand_view_metrics``): a reference no registered metric answers is
    refused here, so no saved view stops an org's load. Then a definition whose outputs cannot be
    traced to what they are computed from (``transform_view_rules.untraced_definition``): read as
    it is written, since a rendering of it may leave a clause out. Then a call that resolves, by name,
    arity and argument types, to none of PostgreSQL's own once Provisa's polyfills are expanded,
    nor is a registered transform's (a code command is run only as a relation); or one the
    build engine's dialect has no form of (its lowering's refusal)."""
    import sqlglot
    import sqlglot.errors

    from provisa.api.app import state
    from provisa.compiler.metric_expand import expand_metric_calls_in_sql
    from provisa.mv.transform_view_rules import unexpressed_calls, untraced_definition
    from provisa.transpiler import are_re2, pg_type_literals, to_char
    from provisa.transpiler.polyfill import notation

    expanded, _ = expand_metric_calls_in_sql(view_sql, state.metrics)
    try:
        columns = _registered_column_types(state)
        for said in (view_sql, expanded):
            untraced = untraced_definition(
                said, state.column_transforms, state.tracked_functions, columns
            )
            if untraced is not None:
                raise ValueError(
                    f"view {table_name!r} {untraced}: what its outputs are computed from cannot "
                    "be traced"
                )
        unexpressed = unexpressed_calls(
            expanded, state.column_transforms, state.tracked_functions, columns
        )
        if not unexpressed:
            # REQ-913: admin-rule the view definition an administrator submitted, read where it
            # is saved; the tree is this check's own, lowered through the build engine's one
            # seam (its polyfills and forms, function_macros.inline among them), never written.
            state.federation_engine.physical_tree(
                sqlglot.parse_one(expanded, read="postgres"), generated=False
            )
    except (
        sqlglot.errors.ParseError,
        notation.Refused,
        to_char.ElementRefused,
        pg_type_literals.Refused,
        are_re2.NoForm,
    ) as refused:
        # Each refusal of the reading or the lowering, as the save reports a refusal.
        raise ValueError(f"view {table_name!r} cannot be expressed: {refused}") from refused
    if unexpressed:
        raise ValueError(
            f"view {table_name!r} calls {unexpressed[0]}, which is none of PostgreSQL's own "
            "functions for the arguments it is given, no polyfill, and no registered transform: "
            "the build engine cannot express it"
        )


async def _sync_view_mv(
    table_name: str,
    view_sql: str,
    refresh_interval: int,
    change_signal: str | None = None,
    *,
    schema_name: str,  # with table_name, the view's identity: which view the build answers
    debounce_quiet: float = 0.0,
    debounce_max_delay: float | None = None,
    consistency: str = "shared",  # REQ-879
    preprocess: str | None = None,  # REQ-957
    hold_on_failing_checks: bool = False,  # REQ-2133
    table_id: int | None = None,  # REQ-2133: the view table this build is of
    product_ids: list[str] | None = None,  # REQ-2133, REQ-1634: that table's data products
    business_key: list[str] | None = None,  # REQ-2109: declared with valid and recorded time
    valid_time: str | None = None,  # REQ-2109: the column its reads travel on
    recorded_time: str | None = None,  # REQ-2109: the column its versions are cut on as recorded
    persist: str = "replace",  # REQ-965: replace | append | upsert
    primary_key: list[str] | None = None,  # REQ-970: row identity
    incremental: bool = False,  # REQ-969: incremental maintenance
    rebuild_every: int | None = None,  # REQ-2249: whole rebuild interval of a view kept by @change
    calendar: str | None = None,  # REQ-962: periodic-snapshot calendar (None = not periodic)
    grain: str | None = None,  # REQ-962/1168: nesting grain or nth-weekday spec
    allowed_lateness: float = 0.0,  # REQ-961: seal-deadline slack (s)
    expected_events: list[str] | None = None,  # REQ-961: preflight freshness contract
    business_day_grain: bool = False,  # REQ-962: gate windows to business days
    withdrawn: bool,  # REQ-1921: checked as saved, registered for building only once put back
    region: str | None,  # REQ-1921: the region the view names (None: none), where it is built
    bitemporal_columns: list[str],  # the view's declared columns: a snapshot view's read compares
) -> None:
    """Register or update an MVDefinition for a materialized user-defined view. A withdrawn view
    is held to every rule a saved view is, and is not registered: nothing builds it."""
    check_view_mv(
        table_name,
        view_sql,
        consistency=consistency,
        preprocess=preprocess,
        business_key=business_key,
        persist=persist,
    )
    from provisa.api.app import state
    from provisa.compiler.view_expand import view_key
    from provisa.mv.bitemporal import declared_spec  # REQ-1162, REQ-2109
    from provisa.mv.bitemporal_inherit import inherited_spec  # REQ-2109
    from provisa.mv.models import MVDefinition, MVStatus
    from provisa.mv.readable_inputs import read_table_names
    from provisa.core.change_signal import resolve, to_freshness_mode  # REQ-932

    # REQ-1162, REQ-2109: a view declaring its business key keeps every version; the
    # declaration's all-three-or-none rule is the Table model's. One declaring none may inherit
    # its versions from the one versioned table it groups, judged against the model as last built
    # -- the schema rebuild every save runs next judges it again against the rows it loads
    # (app_rebuild._register_user_views_in_state). None = ordinary MV.
    if business_key:
        assert valid_time is not None and recorded_time is not None  # the Table model's rule
        bitemporal = declared_spec(business_key, valid_time, recorded_time, bitemporal_columns)
    else:
        bitemporal = inherited_spec(view_sql, state.tables)

    mv_id = view_build_id(schema_name, table_name)
    existing = state.mv_registry.get(mv_id)
    # REQ-932: derive the refresh gate from change_signal. A user view has no backing source, so
    # resolve falls to the global default. Push signals return None → keep ttl until CDC-apply.
    freshness = to_freshness_mode(resolve(change_signal, None)) or "ttl"
    # Target the store the ACTIVE engine actually materializes into — a DuckDB engine attaches its
    # store as ``mat_store``, not ``postgresql``. Hardcoding the latter fails the refresh with
    # "Catalog with name postgresql does not exist".
    target_catalog, target_schema = state.federation_engine.materialize_store_target(
        state.active_org_id
    )
    # What is stored answers this view only when it was built for it, as it is defined now.
    held = (
        existing
        if existing is not None and existing.holds(view_key(schema_name, table_name), view_sql)
        else None
    )
    mv = MVDefinition(
        id=mv_id,
        source_tables=[],
        target_catalog=target_catalog,
        target_schema=target_schema,
        target_catalog_qualified=state.federation_engine.engine.catalog_qualified,
        target_table=view_table_name(schema_name, table_name),
        view_schema=schema_name,
        view_table=table_name,  # REQ-1918: the view it builds
        refresh_interval=refresh_interval,
        enabled=True,
        sql=view_sql,
        semantic_sql=view_sql,  # REQ-1921/1922
        region=region,  # REQ-1921
        read_tables=read_table_names(view_sql, state.tracked_functions),
        expose_in_sdl=False,
        status=held.status if held is not None else MVStatus.STALE,
        through=held.through if held is not None else None,
        # What the rows stored are of, whatever the view is now: a build of it keeps none of them.
        built=existing.built if existing is not None else None,
        recorded=existing.recorded if existing is not None else None,
        settled=held.settled if held is not None else None,
        freshness_mode=freshness,
        debounce_quiet=debounce_quiet,  # REQ-963
        debounce_max_delay=debounce_max_delay,  # REQ-963
        consistency=consistency,  # REQ-879
        preprocess=preprocess,  # REQ-957
        hold_on_failing_checks=hold_on_failing_checks,  # REQ-2133
        table_id=table_id,  # REQ-2133
        product_ids=list(product_ids or []),  # REQ-2133, REQ-1634
        bitemporal=bitemporal,  # REQ-1162
        persist=persist,  # REQ-965
        primary_key=list(primary_key or []),  # REQ-970
        incremental=incremental,  # REQ-969
        rebuild_every=rebuild_every,  # REQ-2249
        calendar=calendar,  # REQ-962
        grain=grain,  # REQ-962/1168
        allowed_lateness=allowed_lateness,  # REQ-961
        expected_events=expected_events,  # REQ-961
        business_day_grain=business_day_grain,  # REQ-962
    )
    # Refused, and nothing registered, when the view reads an input the engine cannot read whole.
    from provisa.mv.readable_inputs import register_view, require_readable_inputs

    if withdrawn:
        await require_readable_inputs(mv, state)
        return
    await register_view(state, mv)


def _remove_view_mv(schema_name: str, table_name: str) -> None:
    """Remove a materialized view definition when materialize is toggled off."""
    from provisa.api.app import state

    state.mv_registry.unregister(view_build_id(schema_name, table_name))


async def activate_view_mv(schema_name: str, table_name: str) -> None:
    """Bring a freshly-created materialized view online WITHOUT a restart. Call AFTER the MV is
    registered and the schemas are rebuilt (so ``mv.sql`` is compiled to a physical plan):

      1. Materialize it immediately — a first refresh, so it lands FRESH with rows instead of sitting
         STALE/never until something else triggers it.
      2. (Re)register its event-loop poll job — ``wire_event_loop`` otherwise runs only at boot, so a
         runtime-created MV would have no refresh cadence until the next restart. Re-wired with
         ``seed=False`` (idempotent, replace_existing) so it does NOT re-land every source.

    Both callees own their own failure handling — ``refresh_mv`` marks the MV failed (never raises)
    and ``wire_event_loop`` is best-effort (never raises into its caller) — so a failure here leaves
    the MV STALE with the manual Refresh still available, without swallowing errors at this layer."""
    import logging as _logging

    from provisa.api.app import state
    from provisa.mv.view_rebuild import rebuild

    _log = _logging.getLogger(__name__)
    mv = state.mv_registry.get(view_build_id(schema_name, table_name))
    if mv is None:
        return
    # refresh_mv catches its own exceptions and marks the MV refresh-failed — no guard needed here.
    # REQ-879: pass the shared control-plane catalog so a fleet coordinates the refresh (atomic claim).
    # The schema build that went before may have started it already: that one is waited for.
    await rebuild(state, mv.id)

    scheduler = getattr(state, "_scheduler", None)
    if scheduler is not None:
        from provisa.events.app_wiring import wire_event_loop

        # wire_event_loop is best-effort and never raises into its caller.
        await wire_event_loop(scheduler, state=state, log=_log, seed=False)


# -- a source's credentials --------------------------------------------------------------------
#
# A credential field of a source -- its password, and each credential its type keeps in its
# mapping or its CDC block -- holds exactly what the operator entered: the value itself, or a
# ``${secret:NAME}`` / ``${env:NAME}`` reference they typed. It is kept in the source's own row
# as entered, and resolved where it is used by the one resolver (``core.secrets.resolve_secrets``:
# a value that is no reference is used as it is). Nothing here writes a secret store, and no name
# is made up for one.


def remote_source_counts(
    registered_tables: int, available_tables: int, available_mutations: int
) -> dict[str, int]:
    """What adding or refreshing a remote source (GraphQL, gRPC, OpenAPI) reports, one shape for
    all of them: the tables it registered or brought up to date, and what it offers. Adding a
    source registers no command, so ``mutations`` is always 0 (REQ-308, REQ-316, REQ-322)."""
    return {
        "tables": registered_tables,
        "available_tables": available_tables,
        "mutations": 0,
        "available_mutations": available_mutations,
    }


async def restart_source_server(model) -> None:
    """Stop the source's bundled Calcite pgwire server, so its next use starts it again from the
    source as it now stands: its edited settings, or the tables now registered from it
    (REQ-1954). A server started when its source is saved, or one that takes the source's writes,
    is started again here; any other starts on its next use. A statement reading through the
    server while it is stopped fails.

    REQ-1690: a pgwire-replica source keeps its server running in pgwire_replica._ENDPOINTS, keyed
    by its id, for the life of this process; without the stop, an edit kept serving whatever
    schema the first attach saw (confirmed live: a `files` source's path edited to a real
    directory still resolved zero tables). No-ops when no server was ever started for this id."""
    from provisa.federation.pgwire_replica import (
        STARTED_WHEN_SAVED,
        _source_type,
        start_when_saved,
        stop_endpoint,
    )

    try:
        stop_endpoint(model.id)
    except Exception as _pgwire_err:
        logging.getLogger(__name__).warning(
            "pgwire endpoint teardown for %r failed: %s", model.id, _pgwire_err
        )
    stype = _source_type(model)
    # REQ-1946: the write pool was connected to the server just stopped; the server is started
    # again from the source, and the next write opens its pool on it.
    from provisa.executor.writable import has_pgwire_server_write

    if has_pgwire_server_write(stype):
        from provisa.api.app import state as _state
        from provisa.api.data.pgwire_write import start_write_server
        from provisa.core.secrets_store import bound_to_request_org as _bound

        await _state.source_pools.remove(model.id)
        async with _bound():
            start_write_server(model)
    if stype in STARTED_WHEN_SAVED:
        from provisa.core.secrets_store import bound_to_request_org as _bound_for_start

        async with _bound_for_start():
            start_when_saved(model)


async def _view_products(table_id: int | None) -> list[str]:  # REQ-2133, REQ-1634
    """The data products the view table ``table_id`` is a member of (none for no table): what its
    build's preflight relates each checker to."""
    if table_id is None:
        return []
    from provisa.core.repositories import data_product as data_product_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        return await data_product_repo.products_of_table(cast("Connection", conn), table_id)
