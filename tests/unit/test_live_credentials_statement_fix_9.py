# Copyright (c) 2026 Kenneth Stott
# Canary: a994a397-371c-497c-bd19-e235c044aef8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an audit row keeps of a SQL statement (REQ-2087, amended 2026-12-15): MySQL's hash after
IDENTIFIED WITH plugin AS is hidden, and the words a statement names itself by are no field."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Typedpw99x"


@pytest.fixture(autouse=True)
def _org():
    redaction.reset()
    redaction.set_org("acme", [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _kept(sql: str) -> str:
    return redaction.redact_statement(sql, "acme", "sql")


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE USER u IDENTIFIED WITH mysql_native_password AS '*{TYPED}'",
        f"ALTER USER u IDENTIFIED WITH caching_sha2_password AS {TYPED}",
        f'CREATE USER u IDENTIFIED WITH "sha256_password" AS "{TYPED}"',
    ],
)
def test_the_hash_after_identified_with_plugin_as_is_replaced(sql):
    """MySQL's IDENTIFIED WITH plugin AS 'hash' sets the stored hash, which a guess is checked
    against as well as the password."""
    out = _kept(sql)
    assert TYPED not in out, out


def test_a_secret_named_secret_keeps_its_name_and_hides_its_value():
    out = _kept(f"CREATE SECRET IF NOT EXISTS secret (TYPE s3, TOKEN {TYPED})")
    assert TYPED not in out, out
    assert out.startswith("CREATE SECRET IF NOT EXISTS secret (TYPE s3, TOKEN "), out


def test_a_role_named_password_keeps_its_name():
    out = _kept("ALTER ROLE password PASSWORD 'abc'")
    assert out.startswith("ALTER ROLE password PASSWORD '"), out
    assert "'abc'" not in out, out
