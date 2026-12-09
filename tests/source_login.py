# Copyright (c) 2026 Kenneth Stott
# Canary: 0279da16-c063-43e6-ac82-1fa1522baf35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The source login the tests' PostgreSQL sources connect as (REQ-2387).

A source never signs in to the control plane's database as the control plane's own login
(provisa). db/source_login.sql creates provisa_source, with rights on the schemas the demo's and
the tests' sources read and write (public, analytics, pet_store) and on the tables the
control-plane login creates there later; its password is PROVISA_SOURCE_PG_PASSWORD, which the test instance sets with
its other store credentials (tests/store_credentials.py). A test YAML names the login as
``username: provisa_source`` and ``password: ${env:PROVISA_SOURCE_PG_PASSWORD}``; a source a test
registers in code takes :func:`credentials` or :func:`dsn`. A schema a test makes for its source
itself, as the control-plane login, is opened to the source login with :func:`grant_statements`.
"""

from __future__ import annotations

import os

#: The login db/source_login.sql creates for the sources.
USER = "provisa_source"
#: Where its password is: the test instance's (tests/store_credentials.py), or a deployment's.
PASSWORD_ENV = "PROVISA_SOURCE_PG_PASSWORD"
#: What a source may do with a table, sequence and function in a schema it is given.
_TABLE_RIGHTS = "SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
_SEQUENCE_RIGHTS = "USAGE, SELECT, UPDATE"


def password() -> str:
    """The source login's password (set before any test runs, tests/conftest.py)."""
    return os.environ[PASSWORD_ENV]


def credentials() -> dict[str, str]:
    """A PostgreSQL source's ``username`` and ``password`` as the source login."""
    return {"username": USER, "password": password()}


def dsn(host: str, port: int | str, database: str = "provisa") -> str:
    """A libpq URL signing in as the source login."""
    return f"postgresql://{USER}:{password()}@{host}:{port}/{database}"


def grant_statements(schema: str) -> list[str]:
    """What opens ``schema``, made by a test as the control-plane login, to the source login: its
    objects now and the ones that login creates in it later."""
    return [
        f'GRANT USAGE, CREATE ON SCHEMA "{schema}" TO {USER}',
        f'GRANT {_TABLE_RIGHTS} ON ALL TABLES IN SCHEMA "{schema}" TO {USER}',
        f'GRANT {_SEQUENCE_RIGHTS} ON ALL SEQUENCES IN SCHEMA "{schema}" TO {USER}',
        f'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA "{schema}" TO {USER}',
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT {_TABLE_RIGHTS} ON TABLES TO {USER}',
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" '
        f"GRANT {_SEQUENCE_RIGHTS} ON SEQUENCES TO {USER}",
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT EXECUTE ON FUNCTIONS TO {USER}',
    ]
