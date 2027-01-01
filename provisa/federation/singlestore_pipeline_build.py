# Copyright (c) 2026 Kenneth Stott
# Canary: af5a8be4-4e4a-43fb-a731-9937386ce07a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A whole-table replica built by a SingleStore PIPELINE (REQ-990, REQ-848 PIPELINE_LAND).

The store loads the file itself: the build table is created as for any build, a one-shot pipeline
loads the origin into it (``START PIPELINE … FOREGROUND``), the pipeline and its credential link are
dropped, and the build table is swapped in. No row passes through Provisa. A refresh does the same
with a new pipeline, because a pipeline remembers the files it has already loaded.

A pipeline that fails raises SingleStore's own error after its pipeline and link are dropped and the
build is abandoned; it is never retried through the relay.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Awaitable, Callable
from typing import Any

from provisa.federation import singlestore_pipeline as sp
from provisa.federation.data_replicator import BuildOutcome, Method, kept_on_no_rows

#: How much of a CSV file is read to find its header line.
_HEADER_PROBE_BYTES = 65_536


def csv_header(location: str, hints: dict) -> list[str]:
    """The header line of the CSV file at ``location`` (S3, GCS or Azure), read with the source's
    resolved credentials. Only the head of the file is read; the rows are loaded by the pipeline.
    GCS is read through its S3-compatible endpoint with the same HMAC keys the pipeline uses."""
    from pyarrow import fs as pafs

    store = sp.object_store(location)
    path = sp.store_path(location)
    if store == "AZURE":
        filesystem: Any = pafs.AzureFileSystem(
            account_name=hints.get("azure_account_name"),
            account_key=hints.get("azure_account_key"),
        )
    elif store == "GCS":
        filesystem = pafs.S3FileSystem(
            access_key=hints.get("gcs_access_id"),
            secret_key=hints.get("gcs_secret_key"),
            endpoint_override="https://storage.googleapis.com",
        )
    else:
        filesystem = pafs.S3FileSystem(
            access_key=hints.get("access_key_id"),
            secret_key=hints.get("secret_access_key"),
            region=hints.get("region"),
            endpoint_override=hints.get("endpoint") or None,
        )
    with filesystem.open_input_stream(path) as stream:
        head = stream.read(_HEADER_PROBE_BYTES).decode("utf-8-sig")
    first = head.splitlines()[0] if head else ""
    if not first:
        raise sp.PipelineRefused(f"{location} has no header line")
    return next(csv.reader(io.StringIO(first)))


async def build_by_pipeline(
    *,
    source: Any,
    origin: sp.LandOrigin,
    target: Any,
    columns: list[str],
    region_filter: str | None = None,
    still_wanted: Callable[[], Awaitable[None]],
    keep_if_empty: bool = False,
) -> BuildOutcome:
    """Build the replica ``target`` addresses from ``origin`` through a one-shot pipeline.

    ``target`` is the store's replica target (``SqlAlchemyStoreTarget``), replacing rows in one
    transaction from an unkeyed build table, so the pipeline needs no duplicate-key policy.
    ``columns`` are the replica's column names. The caller binds the org's vault (``org_vault``)
    so the source's secret references resolve. ``still_wanted`` is awaited before the replica is
    replaced: it raises when it is not to be. ``keep_if_empty``: a pipeline that lands no rows
    leaves the replica as it was (REQ-926, ``data_replicator.kept_on_no_rows``)."""
    from provisa.core.secrets import resolve_secrets_in_dict
    from provisa.federation.replica_target import ROWS_IN_TRANSACTION

    sp.refuse_region_filter(region_filter, table=f"{target.schema}.{target.table}")
    if target.replace_method != ROWS_IN_TRANSACTION:
        raise sp.PipelineRefused(
            f"a SingleStore pipeline loads an unkeyed build table; this store replaces by "
            f"{target.replace_method}"
        )
    hints = resolve_secrets_in_dict(dict(getattr(source, "federation_hints", None) or {}))
    schema = target.schema
    pipeline = sp.pipeline_name(schema, target.table)
    if origin.source_type == "iceberg":
        # REQ-990: only a workspace that enables Iceberg ingest takes the pipeline, and an Iceberg
        # pipeline takes no LINK (its credentials are inline, see iceberg_pipeline_ddl).
        if not await target.store_value(sp.ICEBERG_GATE_QUERY):
            raise sp.PipelineRefused(
                f"iceberg ({origin.location}) lands into SingleStore only on a workspace that "
                f"enables enable_iceberg_ingest; this workspace does not"
            )
        prepare = [
            sp.iceberg_pipeline_ddl(
                schema=schema,
                pipeline=pipeline,
                hints=hints,
                into_table=target.build_table_name,
                columns=columns,
            )
        ]
        finish = sp.teardown(schema, pipeline)
    else:
        link = sp.link_name(schema, target.table)
        header = csv_header(origin.location, hints) if origin.format == "csv" else None
        prepare = [
            sp.object_store_link_ddl(schema, link, origin.location, hints),
            sp.file_pipeline_ddl(
                schema=schema,
                pipeline=pipeline,
                link=link,
                origin=origin,
                into_table=target.build_table_name,
                columns=columns,
                csv_header=header,
            ),
        ]
        finish = sp.teardown(schema, pipeline, link=link)

    await target.begin()
    try:
        # A pipeline left by a build that died is dropped first (its name is the replica's); the
        # link is created OR REPLACED for the same reason.
        await target.run_on_build([finish[0], *prepare, sp.start_foreground(schema, pipeline)])
        rows = await target.build_row_count()
        await target.run_on_build(finish)
        if rows == 0 and keep_if_empty:
            # REQ-926: the source's empty answer is not believed this time; the copy stands.
            await target.abort()
            return kept_on_no_rows(Method.STORE_PIPELINE.value)
        await still_wanted()
    except BaseException:
        try:
            await target.run_on_build(finish, tolerate=(sp.NO_SUCH_LINK,))
        finally:
            await target.abort()
        raise
    await target.swap()
    return BuildOutcome(rows_copied=rows, method=Method.STORE_PIPELINE.value)
