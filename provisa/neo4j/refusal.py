# Copyright (c) 2026 Kenneth Stott
# Canary: 0d1211b2-e068-411b-93e5-1eb167b72e7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is told of the errors Neo4j's transaction API answers a statement with (REQ-2087)."""

# Requirements: REQ-2087, REQ-1668

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

_CODE = re.compile(r"Neo\.\w+(?:\.\w+)*")
#: What Neo4j raises as it reads the statement, before a row.
_OF_THE_STATEMENT = "Neo.ClientError.Statement.SyntaxError"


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
