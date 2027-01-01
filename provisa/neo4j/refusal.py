# Copyright (c) 2026 Kenneth Stott
# Canary: 0d1211b2-e068-411b-93e5-1eb167b72e7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is told of the errors Neo4j's transaction API answers a statement with (REQ-2087), and of
a login it does not take (REQ-295)."""

# Requirements: REQ-2087, REQ-1668

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

_CODE = re.compile(r"Neo\.\w+(?:\.\w+)*")
#: What Neo4j raises as it reads the statement, before a row.
_OF_THE_STATEMENT = "Neo.ClientError.Statement.SyntaxError"


class Neo4jLoginRefused(ValueError):  # REQ-295
    """A Neo4j did not take the login its source holds, or asks for one the source has none of.
    Names the source, never the address or any part of the login. Its wording has no word for a
    credential: redaction hides a quoted name beside one (REQ-2087), the source's here."""


def login_refused(source_id: str, response: httpx.Response) -> Neo4jLoginRefused | None:
    """The refusal ``response`` is, where it is one of the login; None for any other answer."""
    if response.status_code != HTTPStatus.UNAUTHORIZED:
        return None
    if "authorization" in response.request.headers:
        return Neo4jLoginRefused(
            f"Neo4j refused the login of source {source_id!r}: correct it in the source's settings"
        )
    return Neo4jLoginRefused(
        f"the Neo4j of source {source_id!r} asks for a login and the source has none: "
        "add one in the source's settings"
    )


def query_failed(errors: Iterable[Any]) -> str:
    """The failure in Neo4j's ``errors``: the code of each, and its message only when it is of the
    statement itself, since any other can quote what a row holds."""
    return "neo4j query failed: " + "; ".join(_told(error) for error in errors)


def _told(error: Any) -> str:  # noqa: ANN401 -- one of the answer's errors, as its JSON has it
    code = error.get("code") if isinstance(error, Mapping) else None
    if not isinstance(code, str) or _CODE.fullmatch(code) is None:
        return "the source refused the statement"
    message = error.get("message") if code == _OF_THE_STATEMENT else None
    # Its first line: those after it repeat the statement, the role's rules written into it.
    return f"{code}: {message.splitlines()[0]}" if message else code
