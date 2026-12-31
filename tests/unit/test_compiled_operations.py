# Copyright (c) 2026 Kenneth Stott
# Canary: ee134553-b276-4ec3-828a-b2fbb60d7aa8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each hot operation of the warm request path is a Rust crate of its own under rust/ops, served as
a submodule of provisa._encoders (REQ-2404): every build that compiles the module has the crates,
the module serves each, its types are written down, and the crates' own tests pass (cargo test, in
whichever lane runs this file). docs/arch/compiled-operations.md is their interface."""

# Requirements: REQ-2404, REQ-2194

from __future__ import annotations

import ast
import fnmatch
import importlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
OPS = REPO / "rust" / "ops"
STUBS = REPO / "provisa" / "_encoders"
OPERATIONS = (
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
)


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def _stub(name: str) -> ast.Module:
    return ast.parse((STUBS / f"{name}.pyi").read_text())


# ── one crate per operation, in one build ─────────────────────────────────────


def test_every_crate_under_rust_ops_is_an_operation_the_module_links():
    crates = {path.parent.name for path in OPS.glob("*/Cargo.toml")}
    assert set(OPERATIONS) <= crates
    root = _toml(REPO / "rust" / "encoders" / "Cargo.toml")
    locked = {pkg["name"] for pkg in _toml(REPO / "rust/encoders/Cargo.lock")["package"]}
    for name in crates:
        # One lock and one test run: a member of the build root's workspace, built with its module.
        assert f"../ops/{name}" in root["workspace"]["members"], name
        assert root["dependencies"][f"ops_{name}"] == {
            "path": f"../ops/{name}",
            "features": ["python"],
        }
        assert f"ops_{name}" in locked


@pytest.mark.parametrize("name", OPERATIONS)
def test_an_operation_cannot_take_the_gil_outside_its_python_module(name):
    """The crate's core builds without pyo3: only src/python.rs and its own modules (src/python/),
    behind the feature, name it."""
    cargo = _toml(OPS / name / "Cargo.toml")
    assert cargo["dependencies"]["pyo3"]["optional"] is True
    # An operation whose classes take another's (a session) has that one's classes with it.
    used = [dep for dep in cargo["dependencies"] if dep.startswith("ops_")]
    optional = {"dep:pyo3", *(f"{dep}/python" for dep in used)}
    # The encoders link Python whoever uses them: only this feature brings them.
    encoder = cargo["dependencies"].get("json_encoder")
    if encoder is not None:
        assert encoder["optional"] is True
        optional.add("dep:json_encoder")
    # PackStream's core writes a Bolt answer without Python: only its own feature links it.
    if "packstream_encoder" in cargo["dependencies"]:
        packstream = _toml(REPO / "rust" / "encoders" / "packstream" / "Cargo.toml")
        assert packstream["dependencies"]["pyo3"]["optional"] is True
        assert "default" not in packstream["features"]
        optional.add("packstream_encoder/python")
    assert set(cargo["features"]) == {"python"}
    assert "dep:pyo3" in cargo["features"]["python"]
    assert set(cargo["features"]["python"]) <= optional
    source = OPS / name / "src"
    for path in source.rglob("*.rs"):
        if path != source / "python.rs" and source / "python" not in path.parents:
            assert "pyo3" not in path.read_text(), path
    assert (
        '#[cfg(feature = "python")]\npub mod python;' in (OPS / name / "src" / "lib.rs").read_text()
    )


# ── every build has the crates ────────────────────────────────────────────────


def test_uv_rebuilds_provisa_when_an_operation_changes():
    keys = [entry["file"] for entry in _toml(REPO / "pyproject.toml")["tool"]["uv"]["cache-keys"]]
    for path in (*OPS.glob("*/Cargo.toml"), *OPS.glob("*/src/*.rs")):
        source = path.relative_to(REPO).as_posix()
        assert any(fnmatch.fnmatch(source, key.replace("**/", "")) for key in keys), source


def test_the_sdist_and_the_images_carry_the_operations():
    manifest = (REPO / "MANIFEST.in").read_text().splitlines()
    assert "recursive-include rust/ops Cargo.toml *.rs" in manifest
    for name in ("Dockerfile", "Dockerfile.dev"):
        text = (REPO / name).read_text()
        assert "COPY rust/ops/ ./rust/ops/\n" in text, name
        assert text.index("COPY rust/ops/") < text.index("python -m build --wheel"), name


def test_a_local_start_rebuilds_the_module_when_an_operation_changes(tmp_path):
    """rust/ensure-local-build.sh, in a scratch checkout whose build is a stub."""
    (tmp_path / "rust" / "ops" / "token" / "src").mkdir(parents=True)
    (tmp_path / "provisa").mkdir()
    shutil.copy(REPO / "rust" / "ensure-local-build.sh", tmp_path / "rust")
    build = tmp_path / "rust" / "build-local.sh"
    build.write_text(f'#!/bin/bash\necho built > "{tmp_path}/built"\n')
    build.chmod(0o755)
    module = tmp_path / "provisa" / "_encoders.so"
    module.write_text("module\n")
    source = tmp_path / "rust" / "ops" / "token" / "src" / "lib.rs"
    source.write_text("\n")
    cargo = tmp_path / "bin" / "cargo"
    cargo.parent.mkdir()
    cargo.write_text("#!/bin/bash\nexit 0\n")
    cargo.chmod(0o755)
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    os.utime(module, (2_000_000, 2_000_000))
    os.utime(source, (3_000_000, 3_000_000))
    subprocess.run(
        ["/bin/bash", str(tmp_path / "rust" / "ensure-local-build.sh")],
        env={"PATH": f"{cargo.parent}:/usr/bin:/bin"},
        check=True,
    )
    assert (tmp_path / "built").exists()


# ── the module serves each ────────────────────────────────────────────────────


@pytest.mark.parametrize("name", OPERATIONS)
def test_each_operation_is_a_submodule_of_the_compiled_module(name):
    import provisa._encoders as encoders

    module = importlib.import_module(f"provisa._encoders.{name}")
    assert module is getattr(encoders, name) is sys.modules[f"provisa._encoders.{name}"]
    assert module.__name__ == f"provisa._encoders.{name}"


def test_the_wheel_check_imports_each_operation_from_the_wheel():
    spec = importlib.util.spec_from_file_location(
        "check_provisa_wheel", REPO / "scripts" / "check-provisa-wheel.py"
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    assert checker.OPERATIONS == OPERATIONS
    # The probe itself, run on the module this environment built.
    subprocess.run([sys.executable, "-c", checker.PROBE], check=True, cwd=REPO)


# ── its types are written down ────────────────────────────────────────────────


@pytest.mark.parametrize("name", OPERATIONS)
def test_the_stub_names_what_the_module_holds(name):
    module = importlib.import_module(f"provisa._encoders.{name}")
    served = {n for n in dir(module) if not n.startswith("_")}
    body = _stub(name).body
    classes = {n.name: n for n in body if isinstance(n, ast.ClassDef)}
    functions = {n.name for n in body if isinstance(n, ast.FunctionDef)}
    constants = {
        n.target.id for n in body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    assert served == {*classes, *functions, *constants}
    for cls, node in classes.items():
        written = {n.name for n in node.body if isinstance(n, ast.FunctionDef)}
        held = {n for n in vars(getattr(module, cls)) if not n.startswith("_")}
        assert held == {n for n in written if not n.startswith("_")}, cls


def test_the_stubs_ship_and_stand_for_the_module_alone():
    data = _toml(REPO / "pyproject.toml")["tool"]["setuptools"]["package-data"]["provisa"]
    assert "_encoders/*.pyi" in data
    # A directory of stubs only: an __init__.py would make it the package Python imports.
    assert {path.suffix for path in STUBS.iterdir()} == {".pyi"}
    named = {
        a.name for n in _stub("__init__").body if isinstance(n, ast.ImportFrom) for a in n.names
    }
    assert named == {path.stem for path in STUBS.iterdir()} - {"__init__"}
    assert set(OPERATIONS) < named


# ── what Python hands over ────────────────────────────────────────────────────


def test_token_rules_never_show_a_key():
    from provisa._encoders import token

    material = b"not-a-real-signing-value"
    rules = token.Rules(7, [(None, "HS256", material)], required=["sub"])
    assert rules.generation == 7
    assert "hidden" in repr(rules)
    assert material.decode() not in repr(rules) and str(list(material)) not in repr(rules)


@pytest.mark.parametrize("algorithm", ["none", "None", "hs256", "ES256", ""])
def test_token_rules_take_no_other_algorithm(algorithm):
    from provisa._encoders import token

    with pytest.raises(ValueError, match="not an algorithm Provisa accepts"):
        token.Rules(1, [(None, algorithm, b"k")])


def test_token_rules_without_a_key_are_refused():
    from provisa._encoders import token

    with pytest.raises(ValueError, match="no key"):
        token.Rules(1, [])


def test_bind_names_every_style_the_transpiler_has_as_it_describes_it():
    from provisa._encoders import bind
    from provisa.transpiler import bind_style

    styles = [v for v in vars(bind_style).values() if isinstance(v, bind_style.BindStyle)]
    styles += [bind_style.clickhouse_typed(str), bind_style.trino_execute_immediate(str)]
    assert sorted(s.name for s in styles) == sorted(bind.Style.names())
    for style in styles:
        compiled = bind.Style(style.name)
        assert compiled.name == style.name
        assert compiled.positional is style.positional, style.name
        assert compiled.writes_values is style.writes_values, style.name
    with pytest.raises(ValueError, match="not a bind style"):
        bind.Style("ansi")


def test_the_databricks_style_binds_each_value_in_the_texts_order():
    """REQ-913: the connector takes a value per ``?``. A statement written without that order
    would send the values by number, and is not made."""
    from provisa._encoders import bind

    written = bind.Written(["a = ? AND b > ? AND e = ?"], [], "databricks", 2, order=[1, 0, 1])
    assert written.bind((7, "x")) == ("a = ? AND b > ? AND e = ?", ("x", 7, "x"))
    with pytest.raises(ValueError, match="positional style has an order"):
        bind.Written(["a = ?"], [], "databricks", 1)


def test_epochs_differ_when_any_version_does():
    from provisa._encoders import plans

    versions = dict(governance=1, replicas=1, hot=1, views=1, sources=1, engine=1)
    now = plans.Epochs("boot", 1, **versions)
    assert now == plans.Epochs("boot", 1, **versions)
    assert now != plans.Epochs("boot", 2, **versions)
    assert now != plans.Epochs("other", 1, **versions)
    for name in versions:
        assert now != plans.Epochs("boot", 1, **{**versions, name: 2}), name


def test_the_audit_queue_takes_the_writers_bounds():
    from provisa._encoders import audit
    from provisa.audit import writer

    audit.Limits(
        capacity=writer.QUEUE_CAPACITY,
        batch=writer.BATCH_SIZE,
        batch_wait_s=writer.BATCH_INTERVAL_S,
        no_deadline_wait_s=writer._NO_DEADLINE_WAIT_S,
    )
    with pytest.raises(ValueError, match="at least one record"):
        audit.Limits(capacity=0, batch=1, batch_wait_s=0.0, no_deadline_wait_s=0.0)
    with pytest.raises(ValueError, match="batch_wait_s"):
        audit.Limits(capacity=1, batch=1, batch_wait_s=-1.0, no_deadline_wait_s=0.0)


def test_a_connections_facts():
    from provisa._encoders import pgexec

    facts = pgexec.Facts("pg", raw_readable=True, zone=None, prepares=False)
    assert facts == pgexec.Facts("pg", raw_readable=True, zone=None, prepares=False)
    assert facts != pgexec.Facts("pg", raw_readable=True, zone=None, prepares=True)


# ── the crates' own tests ─────────────────────────────────────────────────────


def test_the_crates_own_tests_pass(tmp_path):
    """`cargo test` for every crate under rust/ops, on the lock the wheels are built with. The
    cores link no Python, so the test binaries need none."""
    crates = sorted(path.parent.name for path in OPS.glob("*/Cargo.toml"))
    done = subprocess.run(
        [
            "cargo",
            "test",
            "--color=never",
            "--locked",
            *(a for n in crates for a in ("-p", f"ops_{n}")),
        ],
        cwd=REPO / "rust" / "encoders",
        env={**os.environ, "CARGO_TARGET_DIR": str(tmp_path / "target")},
        # One stream: cargo names each test binary on stderr, and the binary's result is on stdout.
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert done.returncode == 0, done.stdout
    # Every crate ran tests of its own, whatever test binaries it has besides (rust/ops/*/tests).
    ran = re.findall(
        r"Running unittests \S+ \(\S*[/\\]ops_(\w+)-[0-9a-f]+(?:\.exe)?\)"
        r"(?:(?!Running |Doc-tests ).)*?^test result: ok\. [1-9]\d* passed",
        done.stdout,
        flags=re.DOTALL | re.MULTILINE,
    )
    assert sorted(ran) == crates, done.stdout
