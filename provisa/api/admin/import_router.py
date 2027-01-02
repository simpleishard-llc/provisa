# Copyright (c) 2026 Kenneth Stott
# Canary: 6f2c9a41-70de-4b53-9c8a-1de3b0a77c25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Interactive Hasura v2 / DDN import for the acting org's semantic layer (REQ-1483).

The CLIs (``python -m provisa.hasura_v2``, ``python -m provisa.ddn``) convert a project directory
to a config file someone then loads. These two endpoints are the same conversion, driven from the
admin UI, split so nothing lands in the org until an administrator has read what the conversion
produced:

  POST /admin/import/hasura/preview — convert an upload, return the YAML, warnings and a summary
  POST /admin/import/hasura/apply   — load a previewed config into the acting org

Preview never touches the tenant database. Apply takes the YAML the administrator approved, not a
server-side stash of the preview, so what is applied is exactly what was reviewed and edited.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import logging
from typing import Any

import yaml
from fastapi import APIRouter, Request
from pydantic import BaseModel

from provisa.agents.contract import AgentContract, AgentSetting, LayoutBlock
from provisa.agents.skills import Skill
from provisa.api.admin.agents_admin import require_agents_importable
from provisa.api.admin._import_as_edited import QueuedView, judge_import, queue_views
from provisa.api.admin._platform_guard import (
    is_anonymous,
    platform_rights,
    refuse_token_for_another_env,
    request_identity,
)
from provisa.api.admin.capabilities import has_capability_request
from provisa.api.admin.contract_right import request_contract_right
from provisa.api.admin.roles_router import require_roles_definable
from provisa.api.errors import ApiError
from provisa.core.freshness_contract import ContractRight
from provisa.core.models import ProvisaConfig, Table
from provisa.security.rights import PLATFORM_RIGHTS, Capability, tag_right
from provisa.import_shared.document import config_document
from provisa.import_shared.refused import ImportRefused
from provisa.import_shared.upload import DDN, HASURA_V2, UploadError, staged_upload
from provisa.import_shared.warnings import WarningCollector, in_report_order

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/import/hasura", tags=["admin", "import"])

# REQ-1327: an import writes objects of several layers, so it asks, for each kind of object the
# config declares, the right that object's own admin edit asks -- never one right for all of
# them. One entry per model section an apply writes (store_config.MODEL_SECTIONS), plus the
# ``naming`` block, whose keys are the org's settings (REQ-1919), and the rules held inside it.
_C = Capability
SECTION_RIGHTS: dict[str, tuple[str, ...]] = {
    # The platform's: where the org's data may live and in which stores (require_deployment_settings).
    "stores": (_C.PLATFORM_SETTINGS.value, _C.CROSS_ORG.value),
    "regions": (_C.PLATFORM_SETTINGS.value, _C.CROSS_ORG.value),
    "sources": (_C.SOURCE_REGISTRATION.value,),
    "kafka_sources": (_C.SOURCE_REGISTRATION.value,),
    "connectors": (_C.SOURCE_REGISTRATION.value,),  # REQ-2221
    "domains": (_C.ORG_SETTINGS.value,),
    "roles": (_C.USER_MANAGEMENT.value,),
    "data_products": (_C.DATA_PRODUCT_RW.value,),
    "glossary_terms": (_C.GLOSSARY_RW.value,),
    "calendars": (_C.TABLE_REGISTRATION.value,),
    "tables": (_C.TABLE_REGISTRATION.value,),
    "relationships": (_C.CREATE_RELATIONSHIP.value,),
    "metrics": (_C.TABLE_REGISTRATION.value,),
    "agents": (_C.AGENT_RW.value,),  # REQ-2465
    "tags": (_C.TABLE_REGISTRATION.value,),
    # What a tag on an object of the table registry asks; each tag asks its own object's right
    # (_section_rights).
    "tag_assignments": (_C.TABLE_REGISTRATION.value,),
    "rls_rules": (_C.MASKING_CONFIG.value,),
    # REQ-2278: a hide rule exercises column_grant and a mask rule masking_config.
    "column_rules": (_C.MASKING_CONFIG.value, _C.COLUMN_GRANT.value),
    "functions": (_C.TABLE_REGISTRATION.value,),
    "webhooks": (_C.TABLE_REGISTRATION.value,),
    "scheduled_triggers": (_C.QUERY_DEVELOPMENT.value,),  # REQ-1327
    "naming": (_C.ORG_SETTINGS.value,),
    "naming.rules": (_C.TABLE_REGISTRATION.value,),
}

#: The rights that open the Import page and its preview: any one of the org's object rights.
#: The platform's pair is not among them -- the platform holds no data capability -- and the UI's
#: route and nav entry name this same list (navGroups.ts IMPORT_RIGHTS).
IMPORT_RIGHTS: tuple[str, ...] = tuple(
    sorted(
        {r for rights in SECTION_RIGHTS.values() for r in rights}
        - {
            _C.PLATFORM_SETTINGS.value,
            _C.CROSS_ORG.value,
        }
    )
)


def _declared_sections(config: ProvisaConfig) -> list[str]:
    """The sections of ``config`` that declare at least one object, in SECTION_RIGHTS order."""
    naming = config.naming.model_fields_set if "naming" in config.model_fields_set else None
    held = {"naming": naming, "naming.rules": config.naming.rules}
    return [s for s in SECTION_RIGHTS if (held[s] if s in held else getattr(config, s))]


def _section_rights(declared: list[str], tagged: list[Any]) -> dict[str, tuple[str, ...]]:
    """The rights each section of ``declared`` asks. Its tags ask the right of each object they
    are on, as the tag forms do: ``tagged`` is the object type each names."""
    rights = {section: SECTION_RIGHTS[section] for section in declared}
    if "tag_assignments" in rights:
        rights["tag_assignments"] = tuple(sorted({tag_right(kind) for kind in tagged}))
    return rights


def _require_an_import_right(request: Request) -> None:
    if any(has_capability_request(request, right) for right in IMPORT_RIGHTS):
        return
    raise ApiError(
        403,
        "import.right_required",
        f"importing needs one of {', '.join(IMPORT_RIGHTS)}",
        rights=", ".join(IMPORT_RIGHTS),
    )


def _require_section_rights(request: Request, config: ProvisaConfig) -> None:
    """Refuse an apply declaring an object whose own right the caller lacks, naming each."""
    tagged = [a.object_type for a in config.tag_assignments]
    _require_rights_of(request, _section_rights(_declared_sections(config), tagged))


def _require_section_rights_as_written(request: Request, raw: dict) -> None:
    """REQ-1557: the same refusal, asked of the document as written, before anything in it is
    resolved: its sections as the loader will read them (``config_loader.sections_as_written``)."""
    from provisa.core.config_loader import sections_as_written

    written = sections_as_written(raw)
    written["naming.rules"] = (written.get("naming") or {}).get("rules")
    assigned = written.get("tag_assignments")
    # What is no list of assignments is refused when the document is parsed.
    entries = assigned if isinstance(assigned, list) else [assigned]
    tagged = [a.get("object_type") if isinstance(a, dict) else None for a in entries]
    declared = [section for section in SECTION_RIGHTS if written.get(section)]
    _require_rights_of(request, _section_rights(declared, tagged))


def _has_import_right(
    request: Request, right: str, held_platform: set[str]
) -> bool:  # REQ-1327, REQ-1337
    """Whether the caller holds ``right`` for an import check.

    Platform rights (``platform_settings``, ``cross_org``) are read from the DEPLOYMENT org's role
    definitions via :func:`platform_rights` — never from the bound org's (``state.roles``), which
    would 500 when no org is bound (a platform administrator importing stores or regions acts on
    the platform plane, not an org's). Org-scoped rights use the standard
    :func:`has_capability_request` path. Anonymous callers (dev mode) hold every right.
    """
    if is_anonymous(request):
        return True
    if right in PLATFORM_RIGHTS:
        return right in held_platform
    return has_capability_request(request, right)


def _require_rights_of(request: Request, declared: dict[str, tuple[str, ...]]) -> None:
    """Refuse the caller who lacks a right of ``declared``, section -> the rights it asks."""
    if any(PLATFORM_RIGHTS.intersection(rights) for rights in declared.values()):
        refuse_token_for_another_env(request)  # REQ-1503: as require_deployment_settings does
    held_platform = (
        platform_rights(request_identity(request)) if not is_anonymous(request) else set()
    )
    missing = sorted(
        {
            r
            for rights in declared.values()
            for r in rights
            if not _has_import_right(request, r, held_platform)
        }
    )
    if not missing:
        return
    lacking = [s for s, rights in declared.items() if any(r in missing for r in rights)]
    raise ApiError(
        403,
        "import.rights_required",
        f"this import declares {', '.join(lacking)}, which need {', '.join(missing)}",
        sections=", ".join(lacking),
        rights=", ".join(missing),
    )


class ImportPreviewRequest(BaseModel):
    filename: str
    # The upload is base64 in a JSON body rather than multipart: the archive is binary and every
    # other admin surface speaks JSON, so the whole admin API keeps one content type.
    content_b64: str
    flavor: str = "auto"  # "auto" | "hasura_v2" | "ddn"
    domain_map: dict[str, str] = {}
    source_overrides: dict[str, Any] = {}


class ImportSummary(BaseModel):
    """What the conversion produced, for the approval step."""

    sources: int
    domains: int
    tables: int
    columns: int
    roles: int
    relationships: int
    rls_rules: int
    source_ids: list[str]
    domain_ids: list[str]
    role_ids: list[str]


class ImportWarningOut(BaseModel):
    category: str
    message: str
    source_path: str = ""


class ImportReportItemOut(BaseModel):  # REQ-417
    """What one object of the upload became: what it is carried as, or the Provisa feature it
    was mapped to and why."""

    category: str
    item: str
    detail: str


# REQ-1687: the source kinds whose connection the administrator supplies as an override.
_CONNECTION_KINDS = {"postgresql", "mysql"}


class DiscoveredSource(BaseModel):  # REQ-1687
    """A converted source whose connection the export could not know: what the conversion guessed,
    for the administrator to correct before converting again. Never carries a password."""

    id: str
    type: str
    host: str
    port: int
    database: str
    username: str


class ImportPreviewResponse(BaseModel):
    flavor: str
    config_yaml: str
    # The report: what converts as it is, what a Provisa feature does better (each saying why),
    # and, as warnings, what has no Provisa equivalent and is redone by hand (each saying what).
    carried: list[ImportReportItemOut] = []
    mapped: list[ImportReportItemOut] = []
    warnings: list[ImportWarningOut]
    summary: ImportSummary
    # The schema (v2) or subgraph (DDN) names the upload carries — and, for v2, the remote schema
    # names, which map to a domain the same way (REQ-1681) — so the UI can offer one mapping row per
    # name instead of asking the administrator to type them from memory.
    discovered_domains: list[str]
    # REQ-1687: the SQL sources the upload carries, with the connection the conversion guessed.
    discovered_sources: list[DiscoveredSource] = []


class ImportApplyRequest(BaseModel):
    # An import is always a merge into what the org already has (REQ-1919): what the imported
    # model does not mention is not the import's to remove.
    config_yaml: str
    # REQ-2222: run the whole model build, report what it would change, and save nothing.
    dry_run: bool = False


class ImportSectionChanges(BaseModel):  # REQ-2222
    add: list[str]
    change: list[dict[str, Any]]  # {item, fields}: field names only, a value may be a credential
    remove: list[str]


class ImportAgentText(BaseModel):  # REQ-2465
    """The text of an agent an import carries, all of which reaches a model or the person
    chatting: shown in full before the import saves it."""

    name: str
    domain_id: str
    purpose: str | None
    instructions: str | None
    update_when: str | None
    skills: list[Skill]  # each file's text
    opening_message: str | None
    suggested_questions: list[str]
    contract: AgentContract | None
    settings: list[AgentSetting]  # their defaults
    layout: list[LayoutBlock]  # its page's text


class ImportDryRunReport(BaseModel):  # REQ-2222
    """What an apply of this config would do, read from the store before the rollback."""

    changes: bool
    unchanged: int
    sections: dict[str, ImportSectionChanges]
    unreachable_change_feeds: list[str]
    agents: list[ImportAgentText]  # REQ-2465
    # What an apply does beyond the model build that a dry run does not exercise.
    not_run: list[str]


class ImportTextProposal(BaseModel):  # REQ-2282
    """What the sample of one table an apply registered proposes for its text."""

    source_id: str
    schema_name: str
    table_name: str
    # The proposal every registration is answered (types.TextProposalType), by its field names.
    proposal: dict[str, Any]


class ImportQueuedView(BaseModel):  # REQ-1327
    """A view the importer may not author: it was not saved, and is asked for instead."""

    view: str
    reason: str
    # What raising the request answered; None in a dry run, which raises none.
    request: str | None = None


class ImportApplyResponse(BaseModel):
    summary: ImportSummary
    queued_views: list[ImportQueuedView] = []
    # REQ-2282: one for each table the apply registered for the first time. Nothing is tagged by
    # it: the config's tag_assignments state what is.
    text_proposals: list[ImportTextProposal] = []
    dry_run: ImportDryRunReport | None = None  # REQ-2222: set by a dry run, which saved nothing


def _decode(content_b64: str) -> bytes:
    try:
        return base64.b64decode(content_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApiError(
            400, "import.bad_encoding", f"uploaded content is not valid base64: {exc}"
        ) from exc


def _summarize(config: ProvisaConfig) -> ImportSummary:
    columns = sum(len(t.columns) for t in config.tables)
    relationships = len(config.relationships)
    rls_rules = len(config.rls_rules)
    return ImportSummary(
        sources=len(config.sources),
        domains=len(config.domains),
        tables=len(config.tables),
        columns=columns,
        roles=len(config.roles),
        relationships=relationships,
        rls_rules=rls_rules,
        source_ids=[s.id for s in config.sources],
        domain_ids=[d.id for d in config.domains],
        role_ids=[r.id for r in config.roles],
    )


def _convert(req: ImportPreviewRequest) -> tuple[str, ProvisaConfig, WarningCollector, list[str]]:
    """Run the same parser+mapper pair the matching CLI runs, over the staged upload.

    The fourth element is what the upload itself names — DDN subgraphs, v2 schemas — before any
    mapping is applied. It is the left-hand side of the domain map, which the administrator cannot
    know until the file has been parsed.
    """
    collector = WarningCollector()
    data = _decode(req.content_b64)
    with staged_upload(req.filename, data, req.flavor) as staged:
        if staged.flavor == DDN:
            from provisa.ddn.mapper import convert_hml
            from provisa.ddn.parser import parse_hml_dir

            assert staged.root is not None, "a DDN upload always stages to a directory"
            metadata = parse_hml_dir(staged.root, collector)
            config = convert_hml(
                metadata,
                collector=collector,
                domain_map=req.domain_map,
                source_overrides=req.source_overrides,
            )
            return DDN, config, collector, sorted(metadata.subgraphs)

        from provisa.hasura_v2.mapper import convert_metadata
        from provisa.hasura_v2.parser import parse_metadata_dir, parse_metadata_document

        if staged.document is not None:
            v2_metadata = parse_metadata_document(staged.document, collector)
        else:
            assert staged.root is not None, "a v2 upload stages to a directory or a document"
            v2_metadata = parse_metadata_dir(staged.root, collector)
        config = convert_metadata(
            v2_metadata,
            collector=collector,
            domain_map=req.domain_map,
            source_overrides=req.source_overrides,
        )
        schemas = sorted({t.schema_name for s in v2_metadata.sources for t in s.tables})
        # REQ-1681/REQ-1687: a remote schema's name is a domain-map key too.
        return (
            HASURA_V2,
            config,
            collector,
            schemas + sorted(rs.name for rs in v2_metadata.remote_schemas),
        )


@router.post("/preview", response_model=ImportPreviewResponse)
async def preview_import(req: ImportPreviewRequest, request: Request) -> ImportPreviewResponse:
    """Convert an upload and return the config for review. Writes nothing."""
    _require_an_import_right(request)  # REQ-1327: preview writes nothing
    try:
        flavor, config, collector, discovered = _convert(req)
    except UploadError as exc:
        raise ApiError(400, "import.bad_upload", str(exc)) from exc
    except ImportRefused as exc:
        # A file outside the upload, or a permission filter value with no SQL literal: by name.
        refused = ApiError(400, exc.code, str(exc))
        refused.params = dict(exc.params)
        raise refused from exc
    except ValueError as exc:
        # A malformed metadata document is the administrator's input, not a server fault.
        raise ApiError(400, "import.conversion_failed", f"conversion failed: {exc}") from exc

    # REQ-1691: preview is design time — type the columns from the sources the overrides reach.
    from provisa.api.admin.import_typing import type_imported_columns

    await type_imported_columns(config, collector)

    data = config_document(config)
    return ImportPreviewResponse(
        flavor=flavor,
        config_yaml=yaml.dump(data, default_flow_style=False, sort_keys=False),
        carried=[
            ImportReportItemOut(category=i.category, item=i.item, detail=i.detail)
            for i in in_report_order(collector.carried)
        ],
        mapped=[
            ImportReportItemOut(category=i.category, item=i.item, detail=i.detail)
            for i in in_report_order(collector.mapped)
        ],
        warnings=[
            ImportWarningOut(category=w.category, message=w.message, source_path=w.source_path)
            for w in in_report_order(collector.warnings)
        ],
        summary=_summarize(config),
        discovered_domains=discovered,
        discovered_sources=[
            DiscoveredSource(
                id=s.id,
                type=s.type.value,
                host=s.host or "",
                port=int(s.port or 0),
                database=s.database or "",
                username=s.username or "",
            )
            for s in config.sources
            if s.type.value in _CONNECTION_KINDS
        ],
    )


async def _require_residency_of_import(request: Request, conn, config: ProvisaConfig) -> None:
    """Refuse an import that sets, changes or removes a source's or a table's region beyond the
    caller's data_residency grant (REQ-1921) — the same rule as an edit in the admin, judged
    against what the org holds now (an object it does not hold yet is created)."""
    from sqlalchemy import select

    from provisa.api.admin.capabilities import require_residency_change_request
    from provisa.core.schema_org import registered_tables, sources
    from provisa.security.residency import CREATED, ResidencyRefused

    held_sources = {
        r.id: r.region
        for r in await conn.execute_core(
            select(sources.c.id, sources.c.region).where(sources.c.retired.is_(False))  # REQ-2248
        )
    }
    t = registered_tables
    held_tables = {
        (r.source_id, r.schema_name, r.table_name): r.region
        for r in await conn.execute_core(
            select(t.c.source_id, t.c.schema_name, t.c.table_name, t.c.region)
        )
    }
    try:
        for s in config.sources:
            before = held_sources[s.id] if s.id in held_sources else CREATED
            require_residency_change_request(request, f"source {s.id}", before, s.region)
        for tbl in config.tables:
            key = (tbl.source_id, tbl.schema_name, tbl.table_name)
            before = held_tables[key] if key in held_tables else CREATED
            require_residency_change_request(
                request,
                f"table {tbl.source_id}/{tbl.schema_name}.{tbl.table_name}",
                before,
                tbl.region,
            )
    except ResidencyRefused as refused:
        raise ApiError(
            403,
            refused.code,
            str(refused),
            object=refused.params["object"],
            value=refused.params["value"],
        ) from refused


async def _require_tables_as_edited(request: Request, config: ProvisaConfig) -> list[QueuedView]:
    """Refuse an import holding a table, view or row rule its caller could not save itself
    (REQ-1327, REQ-1531, REQ-1944), naming each and why. Returns the views to queue, taken out of
    ``config``."""
    from provisa.api.app import state

    try:
        judged = await judge_import(request, state.model_db, config)
    except ValueError as exc:
        raise ApiError(400, "import.invalid_config", f"config is not valid: {exc}") from exc
    if judged.refused:
        objects = [f"{name}: {why}" for name, why in judged.refused]
        raise ApiError(
            403,
            "import.refused",
            "nothing was imported; you may not save " + "; ".join(objects),
            refusal="ObjectsRefused",
            objects=objects,
        )
    return judged.queued


async def _dry_run_report(
    config: ProvisaConfig, contract_right: ContractRight | None = None
) -> ImportDryRunReport:  # REQ-2222
    """The dry run's report, or the model's refusal by name: a build's refusals are ValueErrors
    (a contract's is its own type), and a constraint the store holds names itself."""
    from sqlalchemy.exc import IntegrityError

    from provisa.api.apply_dry_run import NOT_RUN, dry_run_configuration
    from provisa.dq.contract import ContractError

    from provisa.core.domain_policy import TableDomainRequired, TablesOutsideDefaultDomain
    from provisa.core.repositories.key_size import KeyColumnUnsized

    try:
        outcome = await dry_run_configuration(config, contract_right=contract_right)
    except TableDomainRequired as refused:  # REQ-1531: refused by name, with its own code
        raise ApiError(422, refused.code, str(refused), table=refused.table) from refused
    except KeyColumnUnsized as refused:  # REQ-826: a key column declares its size
        raise ApiError(400, refused.code, str(refused), **refused.params) from refused
    except (ValueError, ContractError, TablesOutsideDefaultDomain) as refused:
        raise ApiError(
            400, "import.refused", str(refused), refusal=type(refused).__name__
        ) from refused
    except IntegrityError as refused:
        # The driver's own message: the statement's parameters, which may be credentials, are not.
        raise ApiError(
            400, "import.refused", str(refused.orig), refusal=type(refused).__name__
        ) from refused
    return ImportDryRunReport(
        **outcome.changes,
        unreachable_change_feeds=outcome.unreachable_change_feeds,
        agents=[
            ImportAgentText(**a.model_dump(include=set(ImportAgentText.model_fields)))
            for a in config.agents
        ],
        not_run=list(NOT_RUN),
    )


#: REQ-2282: how many tables of one apply are sampled at once. The samples run together, so a
#: large import is answered after its slowest few rather than the sum of them all; the bound is
#: below a source's pool size (``SOURCE_POOL_MAX``), since every table of one source reads
#: through that one pool.
SAMPLES_AT_ONCE = 8


async def text_proposals_of(tables: list[Table]) -> list[ImportTextProposal]:  # REQ-2282
    """The proposal of each of ``tables``, in their order, read :data:`SAMPLES_AT_ONCE` at a
    time. A sample that cannot be read is answered as failed, with why, beside the others: the
    tables are registered by now. The answer of every apply of a configuration: the import's and
    ``PUT /admin/config``'s."""
    from provisa.api.admin import _text_proposal
    from provisa.api.admin.types import ColumnInput, TableInput, TextProposalType

    slots = asyncio.Semaphore(SAMPLES_AT_ONCE)

    async def _proposal(tbl: Table) -> TextProposalType:
        if tbl.withdrawn:  # REQ-1921: nothing reads a withdrawn table
            return TextProposalType(status=_text_proposal.NOT_READ)
        async with slots:
            return await _text_proposal.registered_proposal(
                TableInput(
                    source_id=tbl.source_id,
                    domain_id=tbl.domain_id,
                    schema_name=tbl.schema_name,
                    table_name=tbl.table_name,
                    columns=[
                        ColumnInput(
                            name=c.name, visible_to=c.visible_to, is_primary_key=c.is_primary_key
                        )
                        for c in tbl.columns
                    ],
                )
            )

    proposals = await asyncio.gather(*(_proposal(tbl) for tbl in tables))
    return [
        ImportTextProposal(
            source_id=tbl.source_id,
            schema_name=tbl.schema_name,
            table_name=tbl.table_name,
            proposal=dataclasses.asdict(proposal),
        )
        for tbl, proposal in zip(tables, proposals, strict=True)
    ]


@router.post("/apply", response_model=ImportApplyResponse)
async def apply_import(req: ImportApplyRequest, request: Request) -> ImportApplyResponse:
    """Apply the approved config to the acting org as an explicit one-time seed: it adds and
    updates what the config declares, its naming keys into the org's settings, and removes nothing
    (REQ-1919). The settled config→org sequence (``app_loaders.apply_configuration``), not a
    second loader. With ``dry_run`` the same rights are asked and the same build runs, in a
    transaction rolled back (REQ-2222). An apply is answered what the text of each table it
    registered for the first time proposes (REQ-2282); a dry run registers none and samples none."""
    _require_an_import_right(request)  # REQ-1327
    from provisa.api.app import state
    from provisa.api.app_loaders import apply_configuration
    from provisa.core.config_loader import parse_config_dict

    try:
        raw = yaml.safe_load(req.config_yaml)
    except yaml.YAMLError as exc:
        raise ApiError(400, "import.bad_yaml", f"config is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ApiError(400, "import.bad_yaml", "config must be a YAML mapping")
    # REQ-1557: the caller's rights, then the document's references, before anything in it is
    # resolved.
    from provisa.core.config_loader import invalid_text
    from provisa.core.env_reference_guard import refuse_entered

    try:
        _require_section_rights_as_written(request, raw)
        refuse_entered(raw)
        config = parse_config_dict(raw)
    except ValueError as exc:
        raise ApiError(
            400, "import.invalid_config", f"config is not valid: {invalid_text(exc, raw)}"
        ) from exc
    except KeyError as exc:
        # A reference the deployment cannot resolve, such as a handler URL's environment variable
        # the report named to set before applying (REQ-417): the administrator's to supply.
        raise ApiError(400, "import.invalid_config", f"config is not valid: {exc.args[0]}") from exc

    if state.model_db is None:
        raise ApiError(
            409, "import.no_active_org", "no org is bound to this request; sign in to an org first"
        )

    _require_section_rights(request, config)  # REQ-1327: each object's own right
    from provisa.security.sensitive import SENSITIVE_DATA, config_changes, refusal

    if not has_capability_request(request, SENSITIVE_DATA):  # REQ-1943
        async with state.model_db.acquire() as conn:
            changes = await config_changes(conn, config)
        if changes:
            raise ApiError(403, "import.sensitive_data_required", refusal(changes))

    from provisa.api.admin.materialize_right import config_refusal

    async with state.model_db.acquire() as conn:
        try:
            unheld = await config_refusal(
                conn, getattr(request.state, "identity", None), state, config
            )
        except ValueError as exc:  # its metrics do not compile, so applying it is refused too
            raise ApiError(400, "import.invalid_config", f"config is not valid: {exc}") from exc
        if unheld is not None:
            raise ApiError(  # REQ-2516
                403,
                "import.materialize_view_required",
                unheld.message,
                views=unheld.views,
                domains=unheld.domains,
            )
        # REQ-1327/REQ-1337: an imported role passes what the role forms ask, and carries only
        # rights its importer holds.
        await require_roles_definable(conn, request, config)
        await _require_residency_of_import(request, conn, config)  # REQ-1921
        await require_agents_importable(conn, request, config)  # REQ-2465
    views = await _require_tables_as_edited(request, config)
    if req.dry_run:  # REQ-2222
        return ImportApplyResponse(
            summary=_summarize(config),
            queued_views=[ImportQueuedView(view=v.name, reason=v.reason) for v in views],
            dry_run=await _dry_run_report(config, request_contract_right(request)),
        )
    from provisa.compiler.metric_expand import MetricNotCompiled
    from provisa.compiler.rls_validate import RowRuleRefused
    from provisa.core.config_loader import first_registered, registered_identities
    from provisa.core.domain_policy import (
        PlacedOutsideOneDomain,
        TableDomainRequired,
        TablesOutsideDefaultDomain,
    )
    from provisa.core.repositories.key_size import KeyColumnUnsized
    from provisa.core.repositories.relationship import ColumnNotRegistered
    from provisa.file_source.files_glob import (
        FileColumnsDiffer,
        FileGlobMatchesNothing,
        FileOutsideSourceGlob,
        FileTypesDiffer,
    )

    async with state.model_db.acquire() as conn:
        held = await registered_identities(conn, config)
    try:
        identity = getattr(request.state, "identity", None)
        await apply_configuration(
            config,
            applied_by=getattr(identity, "user_id", "anonymous"),
            contract_right=request_contract_right(request),
        )
    except TableDomainRequired as refused:  # REQ-1531: every imported table names its domain
        raise ApiError(422, refused.code, str(refused), table=refused.table) from refused
    except KeyColumnUnsized as refused:  # REQ-826: a key column declares its size
        raise ApiError(400, refused.code, str(refused), **refused.params) from refused
    # Refused by name, as its dry run refuses it: the file turns domains off over tables outside
    # the default domain, or states no domain mode and places a table outside the one domain of an
    # org with domains off (REQ-1919), or relates a column that is not registered (REQ-2400), or
    # carries a row rule or write grant the model does not answer (REQ-1676), or a file pattern
    # that is no table of its source (REQ-788).
    except (
        PlacedOutsideOneDomain,
        TablesOutsideDefaultDomain,
        ColumnNotRegistered,
        RowRuleRefused,
        MetricNotCompiled,  # REQ-2438
        FileColumnsDiffer,
        FileGlobMatchesNothing,
        FileOutsideSourceGlob,
        FileTypesDiffer,
    ) as refused:
        raise ApiError(
            400, "import.refused", str(refused), refusal=type(refused).__name__
        ) from refused

    log.info(
        "hasura import applied: %d sources, %d tables, %d roles",
        len(config.sources),
        len(config.tables),
        len(config.roles),
    )
    # REQ-1327: once the rest is stored, so that an import refused above asks for nothing.
    requests = await queue_views(request, views)
    return ImportApplyResponse(
        summary=_summarize(config),
        queued_views=[
            ImportQueuedView(view=v.name, reason=v.reason, request=said)
            for v, said in zip(views, requests, strict=True)
        ],
        text_proposals=await text_proposals_of(first_registered(config, held)),
    )
