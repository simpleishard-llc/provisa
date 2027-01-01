# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0f2b8e-71c4-4d0b-9a35-2c8f7ab1d964
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every HTTP path a published docs page names (``GET /data/domains``) is one the app routes.

Polly reads these pages and repeats them, so a path nobody built is a defect in the page: the
Cypher page once described a graph analytics endpoint that was never routed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from starlette.routing import Mount

from tests.unit.test_no_requirement_ids_in_docs import ROOT, _published

#: A method, then its path: in one code span, or in two cells or spans side by side. The path begins
#: with a name or a parameter, so SPARQL's `DELETE`/`INSERT` is none.
_NAMED = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE)\b[`*| ]{1,6}"
    r"(/(?=[\w{<$])(?:\{[^}\n]*\}|<[^>\n]*>|[^\s`|\"'<>,;(){}\[\]?#])+)"
)
#: A parameter as a page writes one: {name} or <name>.
_PARAMETER = re.compile(r"\{[^}]*\}|<[^>]*>")

#: The operations of other services' APIs that the pages name, each with whose it is. The app has no
#: route for them.
OTHER_SERVICES = {
    "/api/v1/datasets/list": "Kaggle",
    "/api/v1/datasets/download/{owner}/{ref}": "Kaggle",
    "/v1/balance": "Stripe",
    "/v1/users/loggedInUser": "OpenMetadata",
    "/openapi/v3/entity/corpuser": "DataHub",
    "/api/4.0/user": "Looker",
    "/v2/customers": "an OpenAPI source's operation, the example of a source address",
}


def _pattern(route: str) -> re.Pattern[str]:
    """The paths ``route`` serves: a ``{parameter}`` takes one segment, a ``{parameter:path}`` one
    or more."""
    out = ""
    for part in re.split(r"(\{[^}]*\})", route.rstrip("/")):
        if part.startswith("{"):
            out += ".+" if part.endswith(":path}") else "[^/]+"
        else:
            out += re.escape(part)
    return re.compile(out)


def _path(named: str) -> str:
    """A path as a page names it, each parameter a character no route spells out: it is served only
    where the route takes a parameter too."""
    return _PARAMETER.sub("\0", named).rstrip("/.:*")


def _walk(routes, prefix: str = "") -> Iterator[tuple[str, str]]:
    for route in routes:
        if isinstance(route, Mount):
            yield from _walk(route.app.routes, prefix + route.path)
            continue
        for method in getattr(route, "methods", None) or ():
            yield method, prefix + route.path


@pytest.fixture(scope="module")
def routed() -> dict[str, list[re.Pattern[str]]]:
    """The app's routes by method, built so that building it leaves nothing behind."""
    from provisa.api import otel_setup
    from provisa.api.app import create_app
    from provisa.core import settings_registry

    with pytest.MonkeyPatch.context() as saved:
        for module, name in (
            (settings_registry, "_config"),
            (settings_registry, "_frozen"),
            (otel_setup, "_attached"),
        ):
            saved.setattr(module, name, getattr(module, name))
        served: dict[str, list[re.Pattern[str]]] = {}
        for method, path in _walk(create_app().routes):
            served.setdefault(method, []).append(_pattern(path))
        yield served


def _named() -> Iterator[tuple[str, str, str]]:
    """Each path a page names: where, the method and the path. A release note describes its own
    version, whose routes are not these."""
    for path, rel in _published():
        if "releases/" in rel:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for n, line in enumerate(lines, 1):
            for method, named in _NAMED.findall(line):
                yield f"{path.relative_to(ROOT)}:{n}", method, named


def test_the_docs_name_paths_to_check():
    assert len({(method, path) for _, method, path in _named()}) > 100


def test_a_path_is_read_as_a_page_writes_it():
    assert _NAMED.findall("| `GET` | `/data/domains` | and `POST /data/sql?x=1`") == [
        ("GET", "/data/domains"),
        ("POST", "/data/sql"),
    ]
    assert _NAMED.findall("`GET /data/rest/<domain>/<table>[?<params>]`") == [
        ("GET", "/data/rest/<domain>/<table>")
    ]
    assert _NAMED.findall("`DELETE`/`INSERT ... WHERE`") == []


def test_a_parameter_is_served_only_where_the_route_takes_one():
    route = _pattern("/data/jsonapi/{domain_id}/{table_name}")
    assert route.fullmatch(_path("/data/jsonapi/<domain>/<table>"))
    assert route.fullmatch(_path("/data/jsonapi/pet-store/pets"))
    assert not route.fullmatch(_path("/data/{what}/pet-store/pets"))
    assert not route.fullmatch(_path("/data/jsonapi/{table}"))


def test_every_other_services_path_is_named_by_a_page():
    assert set(OTHER_SERVICES) <= {path for _, _, path in _named()}


def test_every_http_path_a_page_names_is_routed(routed):
    unrouted = [
        f"{where}: {method} {named}"
        for where, method, named in _named()
        if named not in OTHER_SERVICES
        and not any(route.fullmatch(_path(named)) for route in routed[method])
    ]
    assert unrouted == [], "\n".join(unrouted)
