# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 050dce96-d826-48fe-81a7-54f38eaa2bc5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""schema.sql never swallows errors: no DO block may carry a catch-all handler.

CLAUDE.md forbids silent error handling. A statement that fails inside
``EXCEPTION WHEN OTHERS THEN NULL`` skips the rest of its block unseen.
"""

import re
from pathlib import Path

SCHEMA_SQL = Path(__file__).parents[2] / "provisa" / "core" / "schema.sql"


def test_no_do_block_uses_when_others():
    text = re.sub(r"--[^\n]*", "", SCHEMA_SQL.read_text())
    lines = [
        text[: m.start()].count("\n") + 1
        for m in re.finditer(r"\bWHEN\s+OTHERS\b", text, re.IGNORECASE)
    ]
    assert not lines, (
        f"WHEN OTHERS handlers in schema.sql after comment strip, line offsets: {lines}"
    )
