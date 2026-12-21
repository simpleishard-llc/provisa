"""REQ-2404: the adapter's core is one, and every front uses it (docs/arch/compiled-operations.md,
section 8). The core names neither the HTTP request, its framing nor GraphQL, so pgwire and Bolt can
use it as the HTTP fronts do: it takes a caller already resolved, and writes rows to the encoder a
front gives and frames the front writes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_CRATE = Path(__file__).resolve().parents[2] / "rust" / "ops" / "http_graphql" / "src"
_CORE = _CRATE / "core"

#: What only a front knows: the HTTP request and its framing, GraphQL's document and its answer.
_FRONTS = (
    r"\bAsk\b",
    r"crate::http\b",
    r"crate::graphql\b",
    r"crate::sending\b",
    r"\bSending\b",
    r"crate::front\b",
    r"/data/graphql",
    r"json::Body\b",
    r"\bHTTP\b",
    r"GraphQL",
    r"chunked",
)


def _core_files() -> list[Path]:
    return sorted(_CORE.glob("*.rs"))


def test_the_core_is_a_module_of_its_own():
    names = {path.name for path in _core_files()}
    assert {"mod.rs", "run.rs", "source.rs", "out.rs", "record.rs", "org.rs"} <= names, names


@pytest.mark.parametrize("pattern", _FRONTS)
def test_the_core_names_nothing_only_a_front_knows(pattern):
    named = [
        f"{path.name}:{n}: {line.strip()}"
        for path in _core_files()
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(pattern, line)
    ]
    assert not named, "\n".join(named)


def test_the_graphql_front_uses_the_core_and_keeps_no_copy_of_it():
    """The run of a statement, its records and its reply are written once, in the core."""
    for path in _CRATE.rglob("*.rs"):
        if _CORE in path.parents:
            continue
        text = path.read_text()
        for owned in (
            "struct Running",
            "struct Source",
            "async fn record(",
            "struct Limits",
            "fn off_the_loop",
        ):
            assert owned not in text, f"{path.relative_to(_CRATE)} holds {owned!r}"
