# Copyright (c) 2026 Kenneth Stott
# Canary: efb190e7-4348-433a-ade9-46e1e5661b52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa loads one Rust extension module, provisa._encoders, built from a Cargo workspace of
separate crates linked into it (rust/encoders), on one lock. The module owns one shared thread
pool and one background thread for recorded work, started on their first job, with the point a
recorder registers at (REQ-2445)."""

# Requirements: REQ-2445

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUST = REPO / "rust"
ROOT = RUST / "encoders"

#: Every submodule the one module serves: the encoders, the compiled operations and its threads.
SUBMODULES = (
    "pgwire",
    "grpc",
    "json",
    "token",
    "plans",
    "bind",
    "pgexec",
    "audit",
    "redis",
    "http_graphql",
    "listener",
    "mysqlexec",
    "sqliteexec",
    "freshness",
    "graph",
    "runtime",
    "trace",
)

#: Run in a fresh interpreter: imports Provisa and every submodule, then reports the native
#: libraries loaded from the provisa package and what the module's threads are.
_PROBE = """
import ctypes, importlib, json, os, sys
import provisa
import provisa._encoders as encoders
for name in %(submodules)r:
    importlib.import_module("provisa._encoders." + name)
package = os.path.realpath(os.path.dirname(provisa.__file__)) + os.sep
if sys.platform == "linux":
    with open("/proc/self/maps") as maps:
        loaded = {line.split()[-1] for line in maps if len(line.split()) >= 6}
elif sys.platform == "darwin":
    dyld = ctypes.CDLL(None)
    dyld._dyld_image_count.restype = ctypes.c_uint32
    dyld._dyld_get_image_name.restype = ctypes.c_char_p
    loaded = {dyld._dyld_get_image_name(i).decode() for i in range(dyld._dyld_image_count())}
else:
    raise SystemExit("no loaded-library list on " + sys.platform)
native = sorted(
    {os.path.realpath(p) for p in loaded if os.path.realpath(p).startswith(package)}
)
from_modules = sorted(
    {
        os.path.realpath(m.__file__)
        for m in list(sys.modules.values())
        if getattr(m, "__file__", None)
        and os.path.realpath(m.__file__).startswith(package)
        and m.__file__.endswith((".so", ".pyd", ".dylib"))
    }
)
print(json.dumps({
    "package": package,
    "native": native,
    "from_modules": from_modules,
    "module": os.path.realpath(encoders.__file__),
    "submodule_files": sorted(
        {os.path.realpath(getattr(encoders, n).__file__) for n in %(submodules)r
         if getattr(getattr(encoders, n), "__file__", None)}
    ),
    "threads": encoders.runtime.threads(),
    "recorders": encoders.runtime.recorders(),
}))
"""


def _probe() -> dict:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE % {"submodules": SUBMODULES}],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def test_importing_provisa_loads_exactly_one_rust_library():
    probe = _probe()
    assert probe["native"] == [probe["module"]], probe
    assert probe["from_modules"] == [probe["module"]], probe
    assert Path(probe["module"]).name.startswith("_encoders."), probe
    # A submodule is no library of its own: none names a file other than the module's.
    assert set(probe["submodule_files"]) <= {probe["module"]}, probe


def test_importing_starts_no_thread_and_registers_no_recorder():
    """The pool and the background thread start on their first job, never at import: a worker
    forked after importing Provisa would not have them."""
    probe = _probe()
    assert probe["threads"] == 0, probe
    assert probe["recorders"] == [], probe


def test_every_crate_is_a_member_of_one_workspace_on_one_lock():
    root = _toml(ROOT / "Cargo.toml")
    members = {(ROOT / m).resolve() for m in root["workspace"]["members"]}
    crates = {
        p.parent.resolve()
        for p in RUST.rglob("Cargo.toml")
        if "target" not in p.relative_to(RUST).parts
        and "third_party" not in p.relative_to(RUST).parts
    }
    assert crates - {ROOT} == members, sorted(map(str, crates ^ (members | {ROOT})))
    # One lock: the workspace's. The vendored crates pgwire builds against are on it too.
    locks = sorted(
        p.relative_to(REPO).as_posix()
        for p in RUST.rglob("Cargo.lock")
        if "target" not in p.relative_to(RUST).parts
    )
    assert locks == ["rust/encoders/Cargo.lock"], locks
    locked = {pkg["name"] for pkg in _toml(ROOT / "Cargo.lock")["package"]}
    for member in members:
        assert _toml(member / "Cargo.toml")["package"]["name"] in locked, member


def test_the_module_serves_every_crate_as_its_submodule():
    lib = (ROOT / "src" / "lib.rs").read_text()
    for name in SUBMODULES:
        assert f'add_encoder(m, "{name}",' in lib or f'm.add("{name}",' in lib, name
    # The one init Python finds: the crates it links serve no module of their own to Python.
    assert len(re.findall(r"^#\[pymodule\]", lib, re.M)) == 1


def test_the_runtime_core_cannot_take_the_gil_and_its_stub_names_what_python_reads():
    """As each compiled operation: only src/python.rs, behind the `python` feature, names pyo3."""
    crate = RUST / "ops" / "runtime"
    cargo = _toml(crate / "Cargo.toml")
    assert cargo["dependencies"]["pyo3"]["optional"] is True
    assert cargo["features"] == {"python": ["dep:pyo3"]}
    for path in (crate / "src").rglob("*.rs"):
        if path.name != "python.rs":
            assert "pyo3" not in path.read_text(), path
    from provisa._encoders import runtime

    served = {n for n in dir(runtime) if not n.startswith("_")}
    stub = ast.parse((REPO / "provisa" / "_encoders" / "runtime.pyi").read_text())
    assert served == {n.name for n in stub.body if isinstance(n, ast.FunctionDef)}


def test_the_connectors_worker_is_a_program_and_no_part_of_the_module():
    """REQ-2267: it is started as a source's host, so the module links none of it."""
    cargo = _toml(RUST / "connectors" / "Cargo.toml")
    assert [b["name"] for b in cargo["bin"]] == ["provisa-connectors"] and "lib" not in cargo
    assert "provisa_connectors" not in _toml(ROOT / "Cargo.toml")["dependencies"]


def test_no_crate_but_the_runtime_starts_a_thread():
    """Every thread is the runtime's: a crate submits a job to its pool, sends a record to its
    recorder, or has it serve a long-lived loop. Test code may start its own."""
    # The connectors' worker is a process of its own, no part of the module: its threads are its.
    starts = re.compile(r"thread::(?:spawn|scope|Builder)|spawn_blocking|new_multi_thread")
    found = []
    for path in sorted(RUST.rglob("*.rs")):
        inside = path.relative_to(RUST).parts
        if {"target", "third_party", "tests"} & set(inside) or inside[:2] == ("ops", "runtime"):
            continue
        if inside[0] == "connectors":
            continue
        # A module declared under cfg(test) by the module above it is test code whole: the crate's
        # root, or, for a file in a module's directory, that module's own file.
        above = [path.with_name("lib.rs"), path.with_name("mod.rs"), path.parent.with_suffix(".rs")]
        declared = f"#[cfg(test)]\nmod {path.stem};"
        if any(file.exists() and declared in file.read_text() for file in above):
            continue
        shipped = path.read_text().split("#[cfg(test)]\nmod tests {")[0]
        found += [
            f"{path.relative_to(RUST)}:{n}"
            for n, line in enumerate(shipped.splitlines(), 1)
            if starts.search(line)
        ]
    assert found == []
