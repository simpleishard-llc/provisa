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
