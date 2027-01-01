# Copyright (c) 2026 Kenneth Stott
# Canary: 5f3639e1-cef7-4a2e-ab17-1ac1e5f13128
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A page that gives the JDBC driver's address names the port the driver signs in at, the API's.

The driver exchanges the user and password for a token at the address in its URL, so
``jdbc:provisa://localhost:8815`` sends the sign-in to the Arrow Flight port. That port belongs in
``flight_port``. The driver takes Flight to be 814 above the address's port (8815 beside 8001), so
an address on another port gives ``flight_port`` too."""

# Requirements: REQ-131, REQ-1228

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_PAGES = sorted(
    {
        *_ROOT.glob("README*.md"),
        *(_ROOT / "docs").rglob("*.md"),
        *(_ROOT / "site").rglob("*.html"),
        *(_ROOT / "jdbc-driver").glob("*.md"),
        *(_ROOT / "provisa-client").glob("*.md"),
    }
)
_ADDRESS = re.compile(
    r"jdbc:provisa:(?P<https>https:)?//(?P<server>(?:<host>|[^/?\s`\"'<])+)(?:\?[^\s`\"'<]*)?"
)
_FLIGHT_PORT = "8815"
_README_PAGES = sorted(_ROOT.glob("README*.md"))
_INSTALLED = [*_README_PAGES, _ROOT / "site/start/bi-across-sources.html"]
_INTEGRATIONS = sorted((_ROOT / "docs").glob("**/integrations.md"))


def _addresses(page: Path) -> list[re.Match[str]]:
    return list(_ADDRESS.finditer(page.read_text(encoding="utf-8")))


def _name(page: Path) -> str:
    return page.relative_to(_ROOT).as_posix()


def test_no_page_gives_the_flight_port_as_the_port_of_a_jdbc_address() -> None:
    addresses = [(page, found) for page in _PAGES for found in _addresses(page)]
    assert {page for page, _ in addresses} >= {*_INSTALLED, *_INTEGRATIONS}
    wrong = [
        f"{_name(page)}: {found[0]}"
        for page, found in addresses
        if found["server"].endswith(f":{_FLIGHT_PORT}")
    ]
    assert wrong == []


@pytest.mark.parametrize("page", _INSTALLED, ids=_name)
def test_an_installed_provisa_is_addressed_at_its_api_port_and_its_flight_port(page: Path) -> None:
    """These pages start Provisa with ``provisa start`` or ``provisa run``: API 8000, Flight 8815."""
    local = [found[0] for found in _addresses(page) if found["server"].startswith("localhost")]
    assert local == ["jdbc:provisa://localhost:8000?flight_port=8815"]


@pytest.mark.parametrize("page", [*_README_PAGES, *_INTEGRATIONS], ids=_name)
def test_a_page_that_speaks_of_a_remote_server_gives_the_https_address(page: Path) -> None:
    assert any(found["https"] for found in _addresses(page))
