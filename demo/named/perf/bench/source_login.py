# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0b6f0e-5d2c-4b6e-9a53-3f6f2d1c8a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The source login a bench server's PostgreSQL sources connect as (REQ-2387).

A deployment's launcher generates ``PROVISA_SOURCE_PG_PASSWORD`` and ``db/source_login.sql`` creates
``provisa_source`` with it (scripts/install-host.sh, docker-compose.core.yml). A bench run takes the
password from the operator's environment, as the install does, and passes it to the server and to
the database that creates the role.
"""

from __future__ import annotations

import os

PASSWORD_ENV = "PROVISA_SOURCE_PG_PASSWORD"
#: The psql variable db/source_login.sql reads: the schemas db/init.sql makes for the sources
#: (docker-compose.core.yml's source-login-schemas).
SCHEMAS_VAR = "source_schemas=public,analytics,pet_store"


def password() -> str:
    """The source login's password, from the environment; a run without one is refused."""
    value = os.environ.get(PASSWORD_ENV)
    if not value:
        raise RuntimeError(
            f"{PASSWORD_ENV} is not set: the source login's password, which a bench run takes "
            "from the operator's environment as a deployment's launcher generates it (REQ-2387)"
        )
    return value
