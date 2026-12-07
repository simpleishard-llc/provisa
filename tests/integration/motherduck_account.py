# Copyright (c) 2026 Kenneth Stott
# Canary: f9396426-8851-4e02-b4a1-9e251e0b02d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The MotherDuck test account the warehouse lane signs in to (MOTHERDUCK_API_TOKEN), and the
guard the MotherDuck e2es hold while the pinned DuckDB cannot load MotherDuck's extension
(REQ-1998, REQ-1999)."""

# Requirements: REQ-1998, REQ-1999

from __future__ import annotations

import base64
import json
import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

#: A MotherDuck token's region claim, ``aws-<region>`` (``mdRegion``: ``aws-us-east-1``).
_REGION = re.compile(r"^aws-([a-z]+-[a-z]+-\d+)$")


def token() -> str:
    return os.environ["MOTHERDUCK_API_TOKEN"]


def endpoint_host(md_token: str) -> str:
    """The Postgres endpoint of the account ``md_token`` signs in to:
    ``pg.<region>-aws.motherduck.com``, ``<region>`` from the token's own ``mdRegion`` claim (the
    region MotherDuck keeps the account in)."""
    payload = md_token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    match = _REGION.match(claims["mdRegion"])
    assert match is not None, f"unexpected MotherDuck region claim {claims['mdRegion']!r}"
    return f"pg.{match.group(1)}-aws.motherduck.com"


def pinned_duckdb_refusal() -> str:
    """Why MotherDuck's extension does not load on the DuckDB this install pins.

    Fails once the pinned DuckDB is one MotherDuck's extension loads on: the e2es that call it
    assert the land path and the refusal, and on such a DuckDB their attach assertions (in place
    through md:, one statement under dual execution, MotherDuck as the engine's store) come back,
    as they stood before fix/r517-motherduck-load (git show 1d77538936:<test file>)."""
    from provisa.core.engine_memory import motherduck_extension_limit

    limit = motherduck_extension_limit()
    assert limit is not None, (
        "MotherDuck's extension loads on this DuckDB: restore the attach assertions of the "
        "MotherDuck e2es (git show 1d77538936:<test file>) in place of the land-path ones"
    )
    return limit


_SCRATCH = re.compile(r"^provisa_it_(\d{14})_[0-9a-f]{8}$")
_STAMP = "%Y%m%d%H%M%S"


def _endpoint(md_token: str, database: str) -> Any:
    """A connection to the account's Postgres endpoint with every database attached, signed in
    as the land path signs in (motherduck_reader.connection_settings: verified TLS, the token)."""
    import psycopg

    from provisa.events.motherduck_reader import connection_settings

    source = SimpleNamespace(
        id="md-scratch", host=endpoint_host(md_token), port=0, database=database, password=md_token
    )
    settings = connection_settings(source)
    del settings["options"]  # every database of the account, to create and drop one
    return psycopg.connect(**settings)


def _databases(con: Any) -> list[str]:
    return [name for (name,) in con.execute("SELECT database_name FROM duckdb_databases()")]


@contextmanager
def scratch_database(md_token: str, create: list[str]) -> Iterator[str]:
    """A database of this run's own in the account, ``provisa_it_<UTC stamp>_<hex>``, made
    through the Postgres endpoint and filled by ``create`` (statements run in it, ``{db}`` naming
    it); dropped when the run ends and read back gone. One a run that died left is dropped by the
    next run once it is a day old (paid cloud resources are created, tested and destroyed per
    run)."""
    now = datetime.now(UTC)
    name = f"provisa_it_{now.strftime(_STAMP)}_{uuid.uuid4().hex[:8]}"
    with _endpoint(md_token, "my_db") as con:  # my_db: the database every account starts with
        for old in _databases(con):
            match = _SCRATCH.match(old)
            made = match and datetime.strptime(match.group(1), _STAMP).replace(tzinfo=UTC)
            if made and now - made > timedelta(days=1):
                con.execute(f'DROP DATABASE "{old}"')
        con.execute(f'CREATE DATABASE "{name}"')
        try:
            for statement in create:
                con.execute(statement.format(db=f'"{name}"'))
            yield name
        finally:
            con.execute(f'DROP DATABASE IF EXISTS "{name}"')
            assert name not in _databases(con), f"scratch database {name} is still in the account"
