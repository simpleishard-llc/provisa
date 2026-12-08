# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ab10e530-e47a-48cd-af8d-9e3c87baef44
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in for the public countries GraphQL API (github.com/trevorblades/countries),
served per test run.

Hasura's metadatautil sample declares a remote schema named ``countries``; the import tests land it
and query it. They read this server instead of the public API, so a test run never depends on an
outside service. It serves the API's own schema (schema.graphql, from its introspection) over a
snapshot of its data (countries.json: 250 countries, 7 continents, 114 languages, read from the API
on 2026-12-08; the API serves the MIT-licensed countries-list data set).

Run it the way demo/graphql_server is run:
``uvicorn server:app --app-dir tests/fixtures/countries_api --port <port>``; the endpoint is
``/graphql`` (POST a JSON body, or GET with ``?query=``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from graphql import GraphQLError, build_schema, graphql
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

_HERE = Path(__file__).resolve().parent
SCHEMA = build_schema((_HERE / "schema.graphql").read_text(encoding="utf-8"))


def _load() -> tuple[list[dict], list[dict], list[dict]]:
    """The snapshot, linked into the object graph the schema walks: a country's continent and
    languages are the shared objects, which list their countries back, and a state names its
    country."""
    raw = json.loads((_HERE / "countries.json").read_text(encoding="utf-8"))
    continents = {c["code"]: {**c, "countries": []} for c in raw["continents"]}
    languages = {lang["code"]: {**lang, "countries": []} for lang in raw["languages"]}
    countries = []
    for row in raw["countries"]:
        country = {
            **row,
            "continent": continents[row["continent"]["code"]],
            "languages": [languages[lang["code"]] for lang in row["languages"]],
        }
        country["states"] = [{**s, "country": country} for s in row["states"]]
        country["continent"]["countries"].append(country)
        for lang in country["languages"]:
            lang["countries"].append(country)
        countries.append(country)
    return list(continents.values()), list(languages.values()), countries


CONTINENTS, LANGUAGES, COUNTRIES = _load()


def _holds(op: dict[str, Any], values: list[str | None]) -> bool:
    """One StringQueryOperatorInput against a field's values. A list-valued field (a country's
    currencies) matches eq/in/regex when any value does, and ne/nin when none does."""
    if "eq" in op and op["eq"] not in values:
        return False
    if "ne" in op and op["ne"] in values:
        return False
    if "in" in op and not any(v in op["in"] for v in values):
        return False
    if "nin" in op and any(v in op["nin"] for v in values):
        return False
    if "regex" in op and not any(v is not None and re.search(op["regex"], v) for v in values):
        return False
    return True


def _filtered(rows: list[dict], flt: dict[str, Any] | None, values_of) -> list[dict]:
    if not flt:
        return rows
    return [r for r in rows if all(_holds(op, values_of(r, k)) for k, op in flt.items())]


def _country_values(country: dict, key: str) -> list[str | None]:
    if key == "continent":
        return [country["continent"]["code"]]
    if key == "currency":
        return country["currencies"]
    return [country[key]]


def _by_code(rows: list[dict], code: str) -> dict | None:
    return next((r for r in rows if r["code"] == code), None)


ROOT = {
    "continent": lambda _info, code: _by_code(CONTINENTS, code),
    "continents": lambda _info, filter=None: _filtered(  # noqa: A002 - the API's argument name
        CONTINENTS, filter, lambda r, k: [r[k]]
    ),
    "countries": lambda _info, filter=None: _filtered(COUNTRIES, filter, _country_values),  # noqa: A002
    "country": lambda _info, code: _by_code(COUNTRIES, code),
    "language": lambda _info, code: _by_code(LANGUAGES, code),
    "languages": lambda _info, filter=None: _filtered(  # noqa: A002
        LANGUAGES, filter, lambda r, k: [r[k]]
    ),
}


def _country_name(country: dict, _info, lang: str | None = None) -> str:
    # The API translates a name on ``lang``; the snapshot holds the English names only, so a
    # translated name is refused rather than answered in English.
    if lang is not None:
        raise GraphQLError(f"this countries stand-in holds no {lang!r} translations")
    return country["name"]


SCHEMA.type_map["Country"].fields["name"].resolve = _country_name  # type: ignore[union-attr]


async def _graphql(request: Request) -> JSONResponse:
    if request.method == "GET":
        params = dict(request.query_params)
        variables = json.loads(params["variables"]) if "variables" in params else None
    else:
        params = await request.json()
        variables = params.get("variables")
    if "query" not in params:
        return JSONResponse({"errors": [{"message": "no query given"}]}, status_code=400)
    result = await graphql(
        SCHEMA,
        params["query"],
        root_value=ROOT,
        variable_values=variables,
        operation_name=params.get("operationName"),
    )
    return JSONResponse(result.formatted)


app = Starlette(routes=[Route("/graphql", _graphql, methods=["GET", "POST"])])
