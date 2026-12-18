# Copyright (c) 2026 Kenneth Stott
# Canary: d3570533-3cf3-41dd-8c32-93e15ef0d2cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Alation adapter (REQ-2330).

Alation seats every table in a *data source*, so each Provisa source becomes one **virtual** data
source (metadata only: Alation never connects to it), titled ``Provisa/<org>/<source>``, with the
source's schemas, tables and columns under it. The calls are those of Alation's public API
reference: the Datasources API (v1), the Relational Integration API (v2), the Dataflow API (v2),
the Tags API and the bulk-metadata job status.

* Creating and updating are separate calls. A POST "acts as a POST and not a PATCH": a field it
  leaves out takes its default, which on a live object would erase what a steward wrote. So the
  live objects are listed first, only absent ones are POSTed, and a live one is PATCHed with the
  fields Provisa authors (title where it has an alias, description, type, key) -- custom fields
  and every other field stand (REQ-1389). Nothing is deleted for being absent from a snapshot.
* Those calls answer with a job. Each is followed to its end, up to ``timeout_seconds``, and
  every object the job refused is reported; a job reads ``successful`` with refusals inside it.
* An Alation key is the object's identity and cannot be changed, so an asset re-addressed since an
  earlier publish is published as a new object and the old one's description names its successor.
* Governance signals, registry tags and the environment's name and stage are Alation tags named
  ``provisa_*``. Provisa adds and removes only those, on the objects it publishes (REQ-1071).
* Column lineage is one dataflow per derived table, replaced by its external id on each publish.
* Alation's Terms API files a term in a glossary and has no call that creates one, so there is no
  Provisa-owned glossary to publish into (REQ-1387, ownership). A column's description names its
  grounded term and definition instead, as it does for Unity Catalog (REQ-2238).

Data products are not published here: Alation's Data Products App is REQ-2329.
"""

# Requirements: REQ-2330, REQ-1071, REQ-1389

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from provisa.api.metadata_export.model import term_note
from provisa.api.metadata_export.provider import (
    AssetError,
    AssetRefStub,
    MetadataExport,
    MetadataExportNotConfiguredError,
    PublishResult,
)
from provisa.api.metadata_export.registry import register_provider
from provisa.core.http_failure import describe_http_failure
from provisa.security import sandbox_egress  # REQ-2006: held to public destinations
from provisa.security.redaction import note_live_credential

if TYPE_CHECKING:
    from collections.abc import Hashable

    from provisa.api.metadata_export.model import (
        AssetRef,
        ColumnAsset,
        MetadataSnapshot,
        SourceAsset,
        TableAsset,
    )

DATASOURCE_PATH = "/integration/v1/datasource/"
SCHEMA_PATH = "/integration/v2/schema/"
TABLE_PATH = "/integration/v2/table/"
COLUMN_PATH = "/integration/v2/column/"
DATAFLOW_PATH = "/integration/v2/dataflow/"
TAG_PATH = "/integration/tag/"
JOB_PATH = "/api/v1/bulk_metadata/job/"
ACCESS_TOKEN_PATH = "/integration/v1/createAPIAccessToken/"

# Provisa serves its tables over the PostgreSQL protocol, which is one of the types Alation certifies.
DB_TYPE = "postgresql"
TAG_PREFIX = "provisa_"
# Alation's object types, as its Tags API names them: a column is an "attribute" there.
SOURCE_OTYPE = "data"
TABLE_OTYPE = "table"
COLUMN_OTYPE = "attribute"
# The most objects one call may carry (schemas and tables; columns allow more).
BATCH = 1000
PAGE = 1000


def data_source_title(org_id: str, source_id: str) -> str:
    """The title of the virtual data source holding one Provisa source's tables."""
    return f"Provisa/{org_id}/{source_id}"


def _key_part(name: str) -> str:
    """One name inside an Alation key: a double quote is escaped, and a name with a period in it is
    quoted, since the period is the key's own separator."""
    escaped = name.replace('"', '\\"')
    return f'"{escaped}"' if "." in name else escaped


def object_key(data_source: str, *names: str) -> str:
    """An object's key: ``<data source id>.<schema>[.<table>[.<column>]]``."""
    return ".".join((data_source, *(_key_part(name) for name in names)))


@dataclass(frozen=True)
class _Object:
    """One table or column as it is sent: how Alation's listing identifies it, and the
    fields Provisa authors."""

    asset: AssetRef
    uri: str
    identity: Hashable
    key: str
    fields: dict[str, Any]


def table_object(table: TableAsset, data_source: str) -> _Object:
    schema, name = table.ref.parts[1], table.ref.parts[2]
    fields: dict[str, Any] = {
        "description": table.description,
        "table_type": "VIEW" if table.is_view else "TABLE",
    }
    if table.aliases:
        fields["title"] = table.aliases[0]
    return _Object(
        asset=table.ref,
        uri=table.semantic_uri,
        identity=(schema, name),
        key=object_key(data_source, schema, name),
        fields=fields,
    )


def column_object(
    table: TableAsset, column: ColumnAsset, note: str, data_source: str, table_id: str
) -> _Object:
    fields: dict[str, Any] = {
        "column_type": column.data_type,
        "description": "\n\n".join(part for part in (column.description, note) if part),
        "index": {"isPrimaryKey": column.name in table.primary_key},
    }
    if column.aliases:
        fields["title"] = column.aliases[0]
    return _Object(
        asset=column.ref,
        uri=column.semantic_uri,
        identity=(table_id, column.name),
        key=object_key(data_source, *table.ref.parts[1:3], column.name),
        fields=fields,
    )


def dataflows(snapshot: MetadataSnapshot, column_keys: dict[str, str]) -> dict[str, list[Any]]:
    """The snapshot's column lineage as Alation's dataflow payload: one dataflow per derived table,
    naming the transforms, and one path per derived column through it. ``column_keys`` is the
    Alation key of each column the catalog holds, by the column's fqn; an edge naming any other is
    left out, its column already reported."""
    by_table: dict[str, dict[str, list[Any]]] = {}
    for edge in snapshot.lineage:
        if edge.upstream.fqn() in column_keys and edge.downstream.fqn() in column_keys:
            table = ".".join(edge.downstream.parts[:3])
            by_table.setdefault(table, {}).setdefault(edge.downstream.fqn(), []).append(edge)
    objects: list[Any] = []
    paths: list[Any] = []
    for table, columns in by_table.items():
        external_id = f"api/provisa/{snapshot.org_id}/{table}"
        lines = []
        for column, edges in columns.items():
            transforms = dict.fromkeys(t for edge in edges for t in edge.transforms)
            upstream = ", ".join(edge.upstream.fqn() for edge in edges)
            lines.append(f"{column} <- {upstream}" + "".join(f"; {t}" for t in transforms))
            paths.append(
                [
                    [{"otype": "column", "key": column_keys[e.upstream.fqn()]} for e in edges],
                    [{"otype": "dataflow", "key": external_id}],
                    [{"otype": "column", "key": column_keys[column]}],
                ]
            )
        objects.append(
            {
                "external_id": external_id,
                "title": table,
                "description": "Column lineage Provisa derives from the view's compiled query.",
                "content": "\n".join(lines),
            }
        )
    return {"dataflow_objects": objects, "paths": paths}


def wanted_tags(
    snapshot: MetadataSnapshot, objects: dict[str, tuple[str, str]]
) -> dict[str, set[tuple[str, str]]]:
    """Each ``provisa_*`` tag with the objects that carry it, as (otype, id). ``objects`` is the
    Alation object of each published asset, by the asset's fqn."""
    wanted: dict[str, set[tuple[str, str]]] = {}

    def add(name: str, fqn: str) -> None:
        if fqn in objects:
            wanted.setdefault(f"{TAG_PREFIX}{name}", set()).add(objects[fqn])

    for tag in snapshot.governance_tags:
        add(tag.signal.value, tag.asset.fqn())
    for assigned in snapshot.model_tags:
        if assigned.asset is not None:
            add(assigned.tag_id, assigned.asset.fqn())
    if snapshot.environment is not None:  # REQ-2261: tells production assets from others
        for table in snapshot.tables:
            add(f"environment:{snapshot.environment.name}", table.ref.fqn())
            add(f"stage:{snapshot.environment.stage}", table.ref.fqn())
    return wanted


@register_provider
class AlationExport(MetadataExport):  # REQ-2330
    """Publish a snapshot to Alation as virtual data sources.

    Two sign-ins (``auth_mode``): ``basic`` pairs an Alation user id (``username``) with that
    user's refresh token and makes an API access token from it at each publish; ``api_key`` sends an
    API access token as it is, which Alation expires (after a day by default)."""

    provider_name = "alation"
    # No live Alation instance has run its end-to-end test yet.
    beta = True

    #: How long to wait between two reads of a job's status.
    poll_seconds = 1.0

    def _url(self, path: str) -> str:
        return f"{self._config.endpoint.rstrip('/')}{path}"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        )

    async def _sign_in(self, client: httpx.AsyncClient) -> None:
        """Put the API access token on every later request of ``client``."""
        if self._config.auth_mode == "basic":
            if not self._config.username.isdecimal():
                raise MetadataExportNotConfiguredError(
                    f"catalog {self._config.id!r}: the username of an Alation sign-in is the "
                    f"user's numeric id, not {self._config.username!r}"
                )
            response = await client.post(
                self._url(ACCESS_TOKEN_PATH),
                json={
                    "refresh_token": self._config.token.get_secret_value(),
                    "user_id": int(self._config.username),
                },
            )
            response.raise_for_status()
            token = note_live_credential(
                "catalog_token",
                response.json()["api_access_token"],
                holder=f"export {self._config.id}",
            )
        else:
            token = self._config.api_key.get_secret_value()
        client.headers["TOKEN"] = token

    async def _listed(
        self, client: httpx.AsyncClient, path: str, params: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """Every item of a paged listing: pages are read until an empty one."""
        items: list[dict[str, Any]] = []
        while True:
            response = await client.get(
                self._url(path),
                params={**(params or {}), "limit": str(PAGE), "skip": str(len(items))},
            )
            response.raise_for_status()
            page = response.json()
            if not page:
                return items
            items.extend(page)

    async def _finish_job(
        self, client: httpx.AsyncClient, response: httpx.Response, what: str, result: PublishResult
    ) -> None:
        """Follow the job ``response`` started to its end, reporting every refusal it holds."""
        response.raise_for_status()
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + self._config.timeout_seconds
        while True:
            polled = await client.get(self._url(JOB_PATH), params={"id": str(job_id)})
            polled.raise_for_status()
            job = polled.json()
            if job["status"] != "running":
                break
            if time.monotonic() >= deadline:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(what),
                        message=f"job {job_id} did not finish in {self._config.timeout_seconds}s",
                    )
                )
                return
            await asyncio.sleep(self.poll_seconds)
        if job["status"] != "successful":
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(what),
                    message=f"job {job_id} {job['status']}: {job['msg']} {job.get('result')}",
                )
            )
            return
        # The job's result is a JSON document inside a string.
        for refusal in json.loads(job["result"])["error_objects"]:
            result.errors.append(AssetError(asset=AssetRefStub(what), message=str(refusal)))

    async def _send(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        data_source: str,
        objects: list[dict[str, Any]],
        what: str,
        result: PublishResult,
    ) -> None:
        for start in range(0, len(objects), BATCH):
            response = await client.request(
                method,
                self._url(path),
                params={"ds_id": data_source},
                json=objects[start : start + BATCH],
            )
            await self._finish_job(client, response, what, result)

    async def _data_source(
        self,
        client: httpx.AsyncClient,
        org_id: str,
        source: SourceAsset,
        live: list[dict[str, Any]],
        result: PublishResult,
    ) -> str | None:
        """The id of the source's virtual data source: the one an earlier publish made, else the
        virtual one of its title, else a new one. None when its title names more than one."""
        title = data_source_title(org_id, source.id)
        bound = self._bindings.get(source.semantic_uri)
        found = [d for d in live if bound is not None and str(d["id"]) == bound[0]] or [
            d for d in live if d.get("is_virtual") and d["title"] == title
        ]
        if len(found) > 1:
            result.errors.append(
                AssetError(
                    asset=source.ref,
                    message=(
                        f"Alation has {len(found)} virtual data sources titled {title!r} "
                        f"(ids {', '.join(str(d['id']) for d in found)}); remove all but one"
                    ),
                )
            )
            return None
        if found:
            data_source = str(found[0]["id"])
            if found[0].get("description") != source.description:
                response = await client.put(
                    self._url(f"{DATASOURCE_PATH}{data_source}/"),
                    json={"description": source.description},
                )
                response.raise_for_status()
        else:
            response = await client.post(
                self._url(DATASOURCE_PATH),
                json={
                    "dbtype": DB_TYPE,
                    "is_virtual": True,
                    "title": title,
                    "description": source.description,
                },
            )
            response.raise_for_status()
            data_source = str(response.json()["id"])
        result.bindings[source.semantic_uri] = (data_source, title)
        result.published["source"] = result.published.get("source", 0) + 1
        return data_source

    async def _upsert(
        self,
        client: httpx.AsyncClient,
        kind: str,
        path: str,
        data_source: str,
        wanted: list[_Object],
        result: PublishResult,
    ) -> dict[str, str]:
        """Create the objects Alation lacks and update the ones it has; the id of each one it then
        holds, by the asset's fqn. One it still lacks is reported by name."""

        async def live_ids() -> dict[Hashable, str]:
            rows = await self._listed(client, path, {"ds_id": data_source})
            if kind == "table":
                return {(row["schema_name"], row["name"]): str(row["id"]) for row in rows}
            return {(str(row["table_id"]), row["name"]): str(row["id"]) for row in rows}

        ids = await live_ids()
        absent = [o for o in wanted if o.identity not in ids]
        present = [o for o in wanted if o.identity in ids]
        what = f"{kind}s of data source {data_source}"
        await self._send(
            client,
            "POST",
            path,
            data_source,
            [{"key": o.key, **o.fields} for o in absent],
            what,
            result,
        )
        await self._send(
            client,
            "PATCH",
            path,
            data_source,
            [{"id": int(ids[o.identity]), **o.fields} for o in present],
            what,
            result,
        )
        if absent:
            ids = await live_ids()
        held: dict[str, str] = {}
        for item in wanted:
            if item.identity not in ids:
                result.errors.append(
                    AssetError(
                        asset=item.asset,
                        message=f"Alation holds no {kind} {item.key} after its job finished",
                    )
                )
                continue
            held[item.asset.fqn()] = ids[item.identity]
            result.bindings[item.uri] = (ids[item.identity], item.key)
            result.published[kind] = result.published.get(kind, 0) + 1
        return held

    async def _supersede(
        self,
        client: httpx.AsyncClient,
        path: str,
        sent: list[_Object],
        data_sources: set[str],
        result: PublishResult,
    ) -> None:
        """Say on each object an earlier publish made under another key which object took its place
        (REQ-1389). One in a data source Alation no longer has is gone with it."""
        keys = {o.key for o in sent}
        old: dict[str, list[dict[str, Any]]] = {}
        for item in sent:
            before = self._bindings.get(item.uri)
            if before is None or item.uri not in result.bindings or before[1] in keys:
                continue
            data_source = before[1].split(".", 1)[0]
            if data_source in data_sources:
                note = f"Superseded by {item.key} ({item.uri})."
                old.setdefault(data_source, []).append({"id": int(before[0]), "description": note})
        for data_source, objects in old.items():
            what = f"superseded objects of data source {data_source}"
            await self._send(client, "PATCH", path, data_source, objects, what, result)

    async def _sync_tags(
        self,
        client: httpx.AsyncClient,
        wanted: dict[str, set[tuple[str, str]]],
        published: set[tuple[str, str]],
        result: PublishResult,
    ) -> None:
        """Make the ``provisa_*`` tags on the published objects exactly ``wanted``. Any other tag,
        and a ``provisa_*`` tag on an object this publish did not send, is left alone."""
        live: dict[str, set[tuple[str, str]]] = {}
        for tag in await self._listed(client, TAG_PATH):
            name = str(tag["name"])
            if name.startswith(TAG_PREFIX):
                rows = await self._listed(client, self._tag_subjects(name))
                live[name] = {(r["subject"]["otype"], str(r["subject"]["id"])) for r in rows}
        for name in sorted({*wanted, *live}):
            have = live.get(name, set()) & published
            want = wanted.get(name, set())
            for otype, oid in sorted(want - have):
                response = await client.post(
                    self._url(self._tag_subjects(name)), json={"oid": int(oid), "otype": otype}
                )
                response.raise_for_status()
                result.published["tag"] = result.published.get("tag", 0) + 1
            for otype, oid in sorted(have - want):
                response = await client.delete(
                    self._url(f"{self._tag_subjects(name)}{otype}/{oid}/")
                )
                response.raise_for_status()

    @staticmethod
    def _tag_subjects(name: str) -> str:
        return f"{TAG_PATH}{quote(name, safe='')}/subject/"

    async def publish(self, snapshot: MetadataSnapshot) -> PublishResult:
        result = PublishResult(provider_name=self.provider_name)
        notes = {fqn: term_note(term) for fqn, term in snapshot.column_terms().items()}
        tables: list[_Object] = []
        columns: list[_Object] = []
        objects: dict[str, tuple[str, str]] = {}
        column_keys: dict[str, str] = {}
        async with self._client() as client:
            try:
                await self._sign_in(client)
            except MetadataExportNotConfiguredError as error:
                result.errors.append(
                    AssetError(asset=AssetRefStub(self._config.id), message=str(error))
                )
                return result
            listed = await client.get(
                self._url(DATASOURCE_PATH),
                params={"include_undeployed": "true", "include_hidden": "true"},
            )
            listed.raise_for_status()
            live = listed.json()
            data_sources = {str(d["id"]) for d in live}
            for source in snapshot.container_sources():
                try:
                    data_source = await self._data_source(
                        client, snapshot.org_id, source, live, result
                    )
                    if data_source is None:
                        continue
                    data_sources.add(data_source)
                    objects[source.ref.fqn()] = (SOURCE_OTYPE, data_source)
                    members = [t for t in snapshot.tables if t.ref.parts[0] == source.id]
                    await self._create_schemas(client, data_source, members, result)
                    sent = [table_object(t, data_source) for t in members]
                    ids = await self._upsert(client, "table", TABLE_PATH, data_source, sent, result)
                    objects.update({fqn: (TABLE_OTYPE, oid) for fqn, oid in ids.items()})
                    tables.extend(sent)
                    sent = [
                        column_object(
                            t, c, notes.get(c.ref.fqn(), ""), data_source, ids[t.ref.fqn()]
                        )
                        for t in members
                        if t.ref.fqn() in ids
                        for c in t.columns
                    ]
                    ids = await self._upsert(
                        client, "column", COLUMN_PATH, data_source, sent, result
                    )
                    objects.update({fqn: (COLUMN_OTYPE, oid) for fqn, oid in ids.items()})
                    column_keys.update({o.asset.fqn(): o.key for o in sent if o.asset.fqn() in ids})
                    columns.extend(sent)
                except httpx.HTTPError as error:
                    # The sources are independent: one Alation refuses does not withhold the rest.
                    result.errors.append(AssetError(asset=source.ref, message=_failure(error)))
            try:
                await self._supersede(client, TABLE_PATH, tables, data_sources, result)
                await self._supersede(client, COLUMN_PATH, columns, data_sources, result)
            except httpx.HTTPError as error:
                result.errors.append(
                    AssetError(asset=AssetRefStub("superseded objects"), message=_failure(error))
                )
            try:
                await self._sync_tags(
                    client, wanted_tags(snapshot, objects), set(objects.values()), result
                )
            except httpx.HTTPError as error:
                result.errors.append(
                    AssetError(asset=AssetRefStub("tags"), message=_failure(error))
                )
            lineage = dataflows(snapshot, column_keys)
            if lineage["paths"]:
                try:
                    response = await client.post(self._url(DATAFLOW_PATH), json=lineage)
                    await self._finish_job(client, response, "lineage", result)
                    result.published["lineage"] = len(lineage["paths"])
                except httpx.HTTPError as error:
                    result.errors.append(
                        AssetError(asset=AssetRefStub("lineage"), message=_failure(error))
                    )
        return result

    async def _create_schemas(
        self,
        client: httpx.AsyncClient,
        data_source: str,
        tables: list[TableAsset],
        result: PublishResult,
    ) -> None:
        """Create the schemas the tables are in that Alation lacks. Provisa states nothing about a
        schema, so one that is there is left as it is."""
        rows = await self._listed(client, SCHEMA_PATH, {"ds_id": data_source})
        held = {row["name"] for row in rows}
        absent = sorted({t.ref.parts[1] for t in tables} - held)
        objects = [{"key": object_key(data_source, name)} for name in absent]
        what = f"schemas of data source {data_source}"
        await self._send(client, "POST", SCHEMA_PATH, data_source, objects, what, result)

    async def health(self) -> None:
        async with self._client() as client:
            await self._sign_in(client)
            response = await client.get(self._url(DATASOURCE_PATH), params={"fields": "id"})
        response.raise_for_status()


def _failure(error: httpx.HTTPError) -> str:
    """What went wrong, with the catalog's own answer when it gave one."""
    if isinstance(error, httpx.HTTPStatusError):
        request, response = error.request, error.response
        return f"{request.method} {request.url}: HTTP {response.status_code}: {response.text[:500]}"
    return describe_http_failure(error)
