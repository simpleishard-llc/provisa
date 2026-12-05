# Copyright (c) 2026 Kenneth Stott
# Canary: 9d41c6b2-7e3a-4f15-8b0c-2a6e5f9d3c71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in code source (REQ-2267, amended 2026-11-24): an OpenAPI, remote GraphQL or OData
(REQ-2192, amended 2026-11-29) source whose code is Provisa's own.

Saving one writes the built-in's code into a server-owned code directory for the source -- under
its org's folder, ``code/builtin/<source id>`` -- records the code as the ``builtin`` kind
(``mapping["code"] = {"kind": "builtin"}``) with its content hash, and declares the built-in's
credential as the source's secret reference (``mapping["secrets"]``,
provisa/codesource/credentials.py). A credential given as a value is refused by name. The
code-source runtime then serves the source: :func:`prepare` reads the code with Provisa's Python
reader and runs it in Provisa's Python host, as every Python code source runs.

What the code is written from is the source as saved: an OpenAPI source's spec is the one its
``path`` names (read as ``load_source_spec`` reads it, with its mapping's exclusions), its address
the mapping's ``base_url`` or the spec's first server, its auth the mapping's, its headers the
mapping's and its brand's, and the version each operation's calls carry its brand's (REQ-1874,
as api_source.loader derives them for an ApiSource); a
remote GraphQL source's endpoint is its ``path``, its schema the one the endpoint answers
introspection with, its auth, namespace and field overrides the mapping's, and its mapping limits
the deployment's (``graphql_remote`` settings); an OData source's URI is its ``path``,
interpreted against its service's $metadata, its auth the mapping's and its capability settings
the mapping's where kept, else seeded from $metadata (provisa/odata_source/code_source.py).
"""

# Requirements: REQ-2267, REQ-1874, REQ-2192
from __future__ import annotations

import importlib
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.languages import BUILTIN_KIND, BUILTIN_TYPES

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.source import CodeConfig, Context, Prepared
    from provisa.codesource.worker import HostCommand

#: The environment the reader and the host get beside PATH (as provisa/python/source.py's).
_PYTHON_ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}


def _provisa_environment() -> dict[str, str]:
    """``_PYTHON_ENV`` and where this process's provisa package is imported from: the code
    imports Provisa, and the reader and the host run isolated (-I), so neither sees the
    parent's sys.path. The directory holding the running provisa package -- site-packages for an
    installed wheel, the checkout for a source tree, /app for the image's overlay -- is named
    (``PROVISA_PACKAGE_ROOT``) so the child imports the same provisa the parent runs."""
    import provisa

    root = Path(provisa.__file__).absolute().parent.parent
    return {**_PYTHON_ENV, "PROVISA_PACKAGE_ROOT": str(root)}


def is_builtin(source_type: str, mapping: dict | None) -> bool:
    """Whether a source of ``source_type`` with ``mapping`` is a built-in code source."""
    return (
        source_type in BUILTIN_TYPES
        and ((mapping or {}).get("code") or {}).get("kind") == BUILTIN_KIND
    )


def module_of(source_type: str) -> Any:  # the built-in's module
    """The module of the built-in ``source_type``: its ``ENTRY``, ``write_code`` and
    ``declared_secrets``."""
    return importlib.import_module(BUILTIN_TYPES[source_type])


def code_directory(org_id: str, source_id: str) -> Path:
    """The server-owned directory the source's code is written to: under its org's folder."""
    from provisa.core.org_files import org_path

    return org_path("code", BUILTIN_KIND, source_id, org_id=org_id)


#: What a save records of the built-in's code in its source's mapping (:func:`write`).
_RECORDED = ("code", "secrets", "content_hash")


def unwritten(mapping: dict) -> dict:
    """``mapping`` as it was before a save wrote its built-in code: none of :func:`write`'s record.
    A source whose model outlives its org's folder (a demo template's model rebuilt on a fresh
    folder, REQ-2006) is written again from this, as a config-declared built-in is at startup
    (codesource.attach.seed_config_declared_builtin)."""
    return {key: value for key, value in mapping.items() if key not in _RECORDED}


def copy_code(from_org: str, to_org: str) -> None:
    """The code ``from_org``'s built-in sources were written with, into ``to_org``'s folder as
    written (REQ-2006): an org whose model is cloned from another's -- a demo sandbox from its
    template (env_copy.clone_model) -- carries each built-in source's recorded content hash, and
    :func:`prepare` reads the code from the org's own folder (:func:`code_directory`)."""
    from provisa.core.org_files import org_path, org_root

    written = org_root(from_org) / "code" / BUILTIN_KIND
    if not written.is_dir():
        # No built-in source of ``from_org`` has been written (org_path makes the directory at
        # the first write): its model records no built-in code, so there is none to carry.
        return
    shutil.copytree(
        written, org_path("code", BUILTIN_KIND, org_id=to_org), symlinks=True, dirs_exist_ok=True
    )


def read_code(directory: Path, entry: str) -> Manifest:
    """The code's tables, queries and commands, read by Provisa's Python reader under Provisa's
    own Python (the code imports Provisa); refused with every problem by name."""
    from provisa.codesource.manifest import PYTHON_RULES, read_manifest
    from provisa.codesource.worker import private_environment
    from provisa.python.source import READER, run_reader

    # -B: -I ignores PYTHONDONTWRITEBYTECODE, and bytecode written beside the code would change
    # its content hash.
    argv = [sys.executable, "-I", "-B", str(READER), str(directory), entry]
    return read_manifest(
        run_reader(argv, private_environment(**_provisa_environment())), PYTHON_RULES
    )


def host_command(directory: Path, entry: str, manifest: Manifest) -> HostCommand:
    """How Provisa's own Python runs the host on the code: unsandboxed, its source's API called
    directly (no ``HTTP_PROXY``), and Provisa's services -- its credential, read at each call --
    through the process's services-only egress proxy (REQ-2267, amended 2026-11-30)."""
    from provisa.codesource.manifest import discovered_handlers
    from provisa.codesource.sandbox import egress_proxy
    from provisa.codesource.worker import HostCommand, private_environment
    from provisa.python.source import HOST

    return HostCommand(
        argv=lambda address: [
            sys.executable,
            "-I",
            "-B",
            str(HOST),
            address,
            str(directory),
            entry,
        ],
        # An empty allow-list: the proxy answers Provisa's services and refuses every host.
        env=private_environment(
            **_provisa_environment(), **egress_proxy(()).services_environment()
        ),
        cwd=directory,
        discovered=discovered_handlers(manifest),
    )


def prepare(source_id: str, config: CodeConfig, ctx: Context) -> Prepared:
    """The source made ready from the code its save wrote: read, and how its worker starts. Code
    whose content is not the hash its save recorded is refused by both hashes."""
    from provisa.codesource.bundle import content_hash
    from provisa.codesource.source import Prepared, granted

    directory = code_directory(ctx.org_id, source_id)
    found = content_hash(directory)
    if config.content_hash is not None and found != config.content_hash:
        raise BundleRefused(
            "content_changed",
            f"source {source_id}: its built-in code is {found}, not the {config.content_hash} "
            "its save recorded; save the source again to write it afresh",
            source=source_id,
            expected=config.content_hash,
            found=found,
        )
    entry = module_of(config.language).ENTRY
    manifest = read_code(directory, entry)
    command = granted(host_command(directory, entry, manifest), source_id, config, ctx)
    return Prepared(source_id, found, manifest, command, ctx.org_id, workers=config.workers)


# -- the save ---------------------------------------------------------------------------------------


def _refused(refused: Exception, source_id: str) -> BundleRefused:
    if isinstance(refused, BundleRefused):
        return refused
    return BundleRefused(
        "builtin_unwritable",
        f"source {source_id}: its built-in code could not be written: {refused}",
        source=source_id,
        reason=str(refused),
    )


def _openapi_code(directory: Path, source_id: str, path: str, mapping: dict) -> str:
    from provisa.api_source.openapi_endpoint import api_auth
    from provisa.core.secrets import resolve_secrets
    from provisa.openapi.brands import spec_headers, spec_operation_headers
    from provisa.openapi.code_source import write_code
    from provisa.openapi.exclusions import load_source_spec
    from provisa.openapi.loader import spec_server_url

    auth = mapping.get("auth")
    module_of("openapi").declared_secrets(source_id, auth)  # a literal refused before any read
    spec_path = resolve_secrets(path)
    spec = load_source_spec(spec_path, mapping, source_id=source_id, auth=api_auth(auth))
    base_url = (mapping.get("base_url") or "").strip() or spec_server_url(spec, spec_path)
    return write_code(
        directory,
        source_id=source_id,
        spec=spec,
        base_url=base_url,
        auth=auth,
        # REQ-1874: every brand header reaches the code's calls -- the brand's beside the
        # mapping's, the brand's version prevailing, so an answer has the spec's shape.
        headers={**(mapping.get("headers") or {}), **spec_headers(spec_path)},
        operation_headers=spec_operation_headers(spec_path),
    )


async def _graphql_config(path: str, mapping: dict, limits: Any) -> dict:
    from provisa.core.secrets_store import resolved_credential
    from provisa.graphql_remote.discovered import AUTH_CREDENTIAL
    from provisa.graphql_remote.introspect import introspect_schema

    auth = mapping.get("auth")
    url = await resolved_credential(path)
    config = {
        "url": url,
        "auth": auth,
        "namespace": mapping.get("namespace", ""),
        "schema": None,
        "max_object_depth": limits.max_object_depth,
        "max_list_depth": limits.max_list_depth,
        "max_list_items": limits.max_list_items,
        "max_rows": limits.max_rows,
        # A loader batch is one page of the remote's list: the most items one request answers.
        "loader_batch": limits.max_list_items,
        "field_overrides": mapping.get("field_overrides"),
    }
    module_of("graphql_remote").declared_secrets(config)  # a literal refused before any call
    # Introspection is called with the credential the reference names, read now.
    called = auth
    field = None if not auth else AUTH_CREDENTIAL.get(auth.get("type", "none"))
    if auth and field is not None:
        called = {**auth, field: await resolved_credential(auth[field])}
    config["schema"] = await introspect_schema(url, called)
    return config


async def _odata_config(source_id: str, path: str, mapping: dict) -> dict:
    """REQ-2192: an OData source's configuration: its URI interpreted against its service's
    $metadata (read with the credential the reference names, read now, and its brand's query
    parameters), its capability and write settings seeded where the mapping keeps none for a
    table, its page bound, its auth, and what its brand declares (provisa/odata_source/brands.py)."""
    from provisa.core.secrets_store import resolved_credential
    from provisa.odata_source.auth import AUTH_CREDENTIAL, checked
    from provisa.odata_source.brands import MAPPING_CLIENT, brand_of, check_client
    from provisa.odata_source.code_source import configuration, declared_secrets, interpret

    auth = checked(mapping.get("auth"))
    declared_secrets(source_id, auth)  # a literal refused before any call
    brand = brand_of(mapping)
    client = None if brand is None else check_client(brand, mapping.get(MAPPING_CLIENT))
    params = () if brand is None else brand.params(client)
    called = auth
    field = None if not auth else AUTH_CREDENTIAL.get(auth["type"])
    if auth and field is not None:
        called = {**auth, field: await resolved_credential(auth[field])}
    interpreted = await interpret(await resolved_credential(path), called, params)
    # A source saved for the first time keeps no capability or write settings yet: each is seeded.
    return configuration(
        source_id,
        interpreted,
        auth,
        mapping.get("capabilities") or {},
        mapping.get("max_pages"),  # None: a source saved without one starts at the default
        mapping.get("writes") or {},
        brand,
        client,
    )


async def write(
    source_id: str, source_type: str, mapping: dict, path: str | None, ctx: Context, limits: Any
) -> None:
    """Write the built-in's code for the source being saved and record it in ``mapping`` (in
    place): its ``code`` the built-in kind, its ``secrets`` the built-in's declared credential and
    its ``content_hash`` the written code's. ``limits``: the deployment's ``graphql_remote``
    settings. Refused by name (:class:`BundleRefused`) when the credential is a value, the source
    names no ``path``, or the spec or schema cannot be read."""
    from provisa.codesource.bundle import content_hash

    if not path:
        raise BundleRefused(
            "builtin_path_missing",
            f"source {source_id}: a {source_type} source names where its "
            + {"openapi": "spec is", "odata": "service is"}.get(source_type, "endpoint is"),
            source=source_id,
        )
    directory = code_directory(ctx.org_id, source_id)
    shutil.rmtree(directory)  # the code as this save writes it, nothing an earlier save left
    try:
        if source_type == "openapi":
            secrets = module_of(source_type).declared_secrets(source_id, mapping.get("auth"))
            _openapi_code(directory, source_id, path, mapping)
        elif source_type == "odata":
            from provisa.odata_source.code_source import write_code as write_odata

            config = await _odata_config(source_id, path, mapping)
            secrets = module_of(source_type).declared_secrets(source_id, mapping.get("auth"))
            write_odata(directory, source_id, config)
            # REQ-2192: the capability settings are kept in the model, a steward's prevailing.
            mapping["capabilities"] = config["capabilities"]
            mapping["max_pages"] = config["max_pages"]  # REQ-2192: the page bound, likewise
            mapping["writes"] = config["writes"]  # REQ-2192: the write settings, likewise
        else:
            config = await _graphql_config(path, mapping, limits)
            secrets = module_of(source_type).declared_secrets(config)
            module_of(source_type).write_code(directory, config)
    except Exception as refused:  # noqa: BLE001 -- every cause is refused by name below
        raise _refused(refused, source_id) from refused
    mapping["code"] = {"kind": BUILTIN_KIND}
    mapping["secrets"] = secrets
    mapping["content_hash"] = content_hash(directory)
