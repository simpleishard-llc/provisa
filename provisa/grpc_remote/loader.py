# Copyright (c) 2026 Kenneth Stott
# Canary: a769886d-ad5d-42e6-8fbe-eb7ceed0349e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Load and parse .proto files for the gRPC Remote Schema Connector (Phase AR).

Two distinct operations:
  parse_proto_text(text)     — pure text parsing, no I/O, no external deps
  load_proto(path_or_url)    — fetch file or URL, return parsed dict
  compile_proto_stubs(...)   — compile proto → Python stubs via grpc_tools.protoc
"""

# Requirements: REQ-322, REQ-329

from __future__ import annotations

from provisa.security import sandbox_egress  # REQ-2006

import os
import re
from pathlib import Path

from provisa.core.url_redaction import shown_address  # REQ-1575


# ---------------------------------------------------------------------------
# Text-based proto parser (pure, no external deps)
# ---------------------------------------------------------------------------


def _strip_comments(text: str) -> str:
    text = re.sub(r"//[^\n]*", "", text)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return text


def _extract_blocks(text: str, keyword: str) -> list[tuple[str, str]]:
    """Extract named top-level blocks (message/service/enum), handling nested braces."""
    results = []
    pattern = re.compile(rf"\b{keyword}\s+(\w+)\s*\{{")
    for m in pattern.finditer(text):
        name = m.group(1)
        start = m.end()
        depth = 1
        i = start
        while i < len(text) and depth > 0:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        body = text[start : i - 1]
        results.append((name, body))
    return results


def _parse_message_fields(body: str) -> list[dict]:
    """Parse field declarations from a message body."""
    fields = []
    skip = {"option", "reserved", "extensions"}

    # map<K, V> field_name = N  →  jsonb
    map_pattern = re.compile(r"\bmap\s*<[^>]+>\s+(\w+)\s*=\s*\d+")
    for m in map_pattern.finditer(body):
        fields.append({"name": m.group(1), "type": "jsonb", "repeated": False})

    # oneof block: emit each inner field normally; strip blocks so main loop skips them
    oneof_pattern = re.compile(r"\boneof\s+\w+\s*\{([^}]*)\}", re.DOTALL)
    remainder = body
    for block in oneof_pattern.finditer(body):
        inner = block.group(1)
        for m in re.finditer(r"(repeated\s+)?(\w[\w.]*)\s+(\w+)\s*=\s*\d+", inner):
            if m.group(2) not in skip:
                fields.append(
                    {"name": m.group(3), "type": m.group(2), "repeated": bool(m.group(1))}
                )
        remainder = remainder.replace(block.group(0), "")

    # Strip map fields from remainder so main loop doesn't see them either
    remainder = map_pattern.sub("", remainder)

    pattern = re.compile(r"(repeated\s+)?(\w[\w.]*)\s+(\w+)\s*=\s*\d+")
    for m in pattern.finditer(remainder):
        field_type = m.group(2)
        if field_type in skip:
            continue
        fields.append(
            {
                "name": m.group(3),
                "type": field_type,
                "repeated": bool(m.group(1)),
            }
        )
    return fields


def _parse_service_methods(body: str) -> list[dict]:
    """Parse rpc declarations from a service body."""
    methods = []
    pattern = re.compile(
        r"rpc\s+(\w+)\s*\(\s*(stream\s+)?(\w+)\s*\)\s+returns\s*\(\s*(stream\s+)?(\w+)\s*\)"
    )
    for m in pattern.finditer(body):
        methods.append(
            {
                "name": m.group(1),
                "client_streaming": bool(m.group(2)),
                "input_type": m.group(3),
                "server_streaming": bool(m.group(4)),
                "output_type": m.group(5),
            }
        )
    return methods


def _extract_package(text: str) -> str:
    m = re.search(r"\bpackage\s+([\w.]+)\s*;", text)
    return m.group(1) if m else ""


def parse_proto_text(proto_text: str) -> dict:  # REQ-322
    """Parse proto3 text into an intermediate schema dict.

    Returns:
        {
            "package": str,
            "services": [{"name": str, "methods": [...]}],
            "messages": {name: [{"name", "type", "repeated"}]},
            "enums": [str],
        }
    """
    text = _strip_comments(proto_text)
    package = _extract_package(text)

    messages: dict[str, list[dict]] = {}
    for name, body in _extract_blocks(text, "message"):
        messages[name] = _parse_message_fields(body)

    enums: list[str] = [name for name, _ in _extract_blocks(text, "enum")]

    services: list[dict] = []
    for name, body in _extract_blocks(text, "service"):
        services.append({"name": name, "methods": _parse_service_methods(body)})

    return {
        "package": package,
        "services": services,
        "messages": messages,
        "enums": enums,
    }


# ---------------------------------------------------------------------------
# File / URL loader
# ---------------------------------------------------------------------------


async def load_proto(  # REQ-322, REQ-329
    path_or_url: str,
    import_paths: list[str] | None = None,
) -> dict:
    """Load and parse a .proto file from a local path or http/https URL.

    Returns the same intermediate dict as parse_proto_text().

    Raises:
        FileNotFoundError — missing local path
        httpx.HTTPError   — HTTP fetch failure
        ValueError        — proto parse error
    """
    from provisa.core import org_files
    from provisa.core.source_uploads import on_own_disk, require_own_disk

    # REQ-1997: a held org's proto file and import directories on the server's own disk are in
    # its own folder.
    for directory in import_paths or []:
        require_own_disk(directory)
    if not on_own_disk(path_or_url) and path_or_url.startswith(("http://", "https://")):
        r = sandbox_egress.checked_get(path_or_url, timeout=30)
        r.raise_for_status()
        text = r.text
    else:
        require_own_disk(path_or_url)
        p = Path(org_files.resolve_path(path_or_url))
        if not p.exists():
            raise FileNotFoundError(f"Proto file not found: {shown_address(path_or_url)!r}")
        text = p.read_text()

    return parse_proto_text(text)


# ---------------------------------------------------------------------------
# Stub compiler (requires grpcio-tools)
# ---------------------------------------------------------------------------


def compile_proto_stubs(  # REQ-329
    proto_text: str,
    proto_name: str = "remote",
    import_paths: list[str] | None = None,
    out_dir: str | None = None,
) -> tuple[str, str]:
    """Compile proto text to Python stubs using grpc_tools.protoc, and beside them its descriptor
    set, its imports included (``<proto_name>.desc``), which executor.load_stubs builds the
    source's message classes from.

    Returns:
        (pb2_path, pb2_grpc_path) — absolute paths to the generated modules.

    Raises:
        ValueError — if protoc compilation fails.
    """
    import grpc_tools
    from grpc_tools import protoc  # type: ignore[import]

    # REQ-1992: in the org's folder on this node, never the node's temporary directory.
    from provisa.core import org_files

    tmp = out_dir or org_files.mkdtemp("grpc_remote_stubs_")
    proto_file = os.path.join(tmp, f"{proto_name}.proto")
    Path(proto_file).write_text(proto_text)

    # Well-known proto include path is required to compile; a failure here would
    # otherwise surface as a confusing missing-import protoc error. `grpc_tools` ships `_proto`
    # as a regular package directory alongside its own __init__.py — resolved from the module's
    # own file location rather than pkg_resources, which setuptools >= 81 no longer installs by
    # default (ModuleNotFoundError: no module named 'pkg_resources').
    well_known = os.path.join(os.path.dirname(grpc_tools.__file__), "_proto")

    include_flags: list[str] = [f"-I{tmp}", f"-I{well_known}"]
    from provisa.core.source_uploads import require_own_disk

    for ip in import_paths or []:
        require_own_disk(ip)  # REQ-1997, as load_proto
        include_flags.append(f"-I{ip}")

    args = [
        "grpc_tools.protoc",
        *include_flags,
        f"--python_out={tmp}",
        f"--grpc_python_out={tmp}",
        f"--descriptor_set_out={os.path.join(tmp, f'{proto_name}.desc')}",
        "--include_imports",
        proto_file,
    ]
    ret = protoc.main(args)
    if ret != 0:
        raise ValueError(f"protoc compilation failed (exit {ret}) for {proto_name!r}")

    pb2_path = os.path.join(tmp, f"{proto_name}_pb2.py")
    pb2_grpc_path = os.path.join(tmp, f"{proto_name}_pb2_grpc.py")
    if not os.path.exists(pb2_path):
        raise ValueError(f"protoc did not generate {pb2_path}")

    return pb2_path, pb2_grpc_path
