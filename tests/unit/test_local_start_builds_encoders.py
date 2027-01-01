# Copyright (c) 2026 Kenneth Stott
# Canary: 92933e3d-f097-4388-ada4-f6c696804d6e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A start from source builds provisa._encoders when provisa/_encoders.so is missing or older than
its Rust sources, and skips the build when it is fresh (REQ-2194). The module checked is the one
Python would import: a build under a name the interpreter tries first (what `uv sync` leaves) hides
provisa/_encoders.so, so a stale one is removed.

rust/ensure-local-build.sh is run in a scratch checkout whose rust/build-local.sh is a stub that
records it ran and writes the module; cargo is a stub on a PATH of its own, or absent, and
.venv/bin/python is a stub that prints a platform's extension suffixes. The start
scripts are never run: that they call it before the API starts is checked as text, in order.
"""

# Requirements: REQ-2194

from __future__ import annotations

import importlib.machinery
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENSURE = REPO / "rust" / "ensure-local-build.sh"
BUILD = REPO / "rust" / "build-local.sh"
# importlib.machinery.EXTENSION_SUFFIXES of CPython 3.12, in the order Python tries them.
MACOS = (".cpython-312-darwin.so", ".abi3.so", ".so")
LINUX = (".cpython-312-x86_64-linux-gnu.so", ".abi3.so", ".so")
PLATFORMS = pytest.mark.parametrize("suffixes", [MACOS, LINUX], ids=["macos", "linux"])


def _venv_python(root: Path, body: str) -> None:
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text(f"#!/bin/bash\n{body}\n")
    python.chmod(0o755)


def _suffixes(root: Path, suffixes: tuple[str, ...]) -> None:
    """The checkout's interpreter is one that imports extension modules under ``suffixes``."""
    _venv_python(root, f"printf '%s\\n' {' '.join(suffixes)}")


def _checkout(tmp_path: Path, *, build_fails: bool = False) -> Path:
    """A scratch checkout: rust/ with the real ensure script, a stub build-local.sh and a few Rust
    sources, and provisa/."""
    root = tmp_path / "checkout"
    (root / "rust" / "encoders" / "src").mkdir(parents=True)
    (root / "rust" / "pgwire" / "third_party" / "ryu-pg").mkdir(parents=True)
    (root / "rust" / "encoders" / "target" / "release").mkdir(parents=True)
    (root / "provisa").mkdir()
    shutil.copy(ENSURE, root / "rust" / "ensure-local-build.sh")
    build = root / "rust" / "build-local.sh"
    build.write_text(
        "#!/bin/bash\n"
        f'echo built >> "{tmp_path}/builds"\n'
        + (
            "exit 3\n"
            if build_fails
            else "for built in _encoders.so provisa-connectors; do "
            f'echo module > "{root}/provisa/$built"; done\n'
        )
    )
    build.chmod(0o755)
    for name in (
        "rust/encoders/Cargo.toml",
        "rust/encoders/Cargo.lock",
        "rust/encoders/src/lib.rs",
        "rust/pgwire/third_party/ryu-pg/Cargo.toml",
        "rust/encoders/target/release/lib_encoders.dylib",
        "rust/encoders/target/release/provisa-connectors",
    ):
        (root / name).write_text("x\n")
        os.utime(root / name, (1_000_000, 1_000_000))
    _suffixes(root, MACOS)
    return root


def _run(tmp_path: Path, root: Path, *, cargo: bool = True) -> tuple[int, str, int]:
    """Run the ensure script with only find, dirname and rm on PATH, plus a stub cargo when ``cargo``:
    (exit code, output, how many times build-local.sh ran)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("find", "dirname", "rm"):
        link = bin_dir / tool
        if not link.exists():
            link.symlink_to(shutil.which(tool) or f"/usr/bin/{tool}")
    stub = bin_dir / "cargo"
    if cargo:
        stub.write_text("#!/bin/bash\nexit 0\n")
        stub.chmod(0o755)
    elif stub.exists():
        stub.unlink()
    done = subprocess.run(
        ["/bin/bash", str(root / "rust" / "ensure-local-build.sh")],
        capture_output=True,
        text=True,
        env={"PATH": str(bin_dir)},
    )
    builds = tmp_path / "builds"
    count = len(builds.read_text().splitlines()) if builds.exists() else 0
    return done.returncode, done.stdout + done.stderr, count


def _module(root: Path, mtime: int, suffix: str = ".so") -> Path:
    so = root / "provisa" / f"_encoders{suffix}"
    so.write_text("module\n")
    os.utime(so, (mtime, mtime))
    _worker(root, mtime)
    return so


def _worker(root: Path, mtime: int) -> Path:
    """The connectors' worker a build leaves beside the module, no older than one already there."""
    program = root / "provisa" / "provisa-connectors"
    if program.exists():
        mtime = max(mtime, int(program.stat().st_mtime))
    program.write_text("program\n")
    os.utime(program, (mtime, mtime))
    return program


def test_a_missing_module_is_built(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    code, out, builds = _run(tmp_path, root)
    assert (code, builds) == (0, 1), out
    assert "is missing" in out
    assert (root / "provisa" / "_encoders.so").exists()


def test_a_fresh_module_is_not_rebuilt(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    _module(root, 2_000_000)
    code, out, builds = _run(tmp_path, root)
    assert (code, builds, out) == (0, 0, "")


def test_a_module_older_than_a_source_file_is_rebuilt(tmp_path: Path) -> None:
    for source in (
        "rust/encoders/src/lib.rs",
        "rust/encoders/Cargo.toml",
        "rust/encoders/Cargo.lock",
        "rust/pgwire/third_party/ryu-pg/Cargo.toml",
    ):
        case = tmp_path / source.replace("/", "_")
        case.mkdir()
        root = _checkout(case)
        _module(root, 2_000_000)
        os.utime(root / source, (3_000_000, 3_000_000))
        code, out, builds = _run(case, root)
        assert (code, builds) == (0, 1), (source, out)
        assert f"older than {root / source}" in out


def test_a_missing_or_older_connectors_worker_is_built_beside_a_fresh_module(
    tmp_path: Path,
) -> None:
    """REQ-2267: rust/build-local.sh builds the two together."""
    for case, said in (("missing", "is missing"), ("older", "is older than")):
        (tmp_path / case).mkdir()
        root = _checkout(tmp_path / case)
        module = _module(root, 2_000_000)
        program = root / "provisa" / "provisa-connectors"
        if case == "missing":
            program.unlink()
        else:
            os.utime(program, (500_000, 500_000))
        code, out, builds = _run(tmp_path / case, root)
        assert (code, builds) == (0, 1), out
        assert f"{program} {said}" in out
        assert module.exists() and program.exists()


def test_cargo_output_newer_than_the_module_does_not_rebuild_it(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    _module(root, 2_000_000)
    os.utime(root / "rust/encoders/target/release/lib_encoders.dylib", (3_000_000, 3_000_000))
    code, out, builds = _run(tmp_path, root)
    assert (code, builds, out) == (0, 0, "")


def test_no_cargo_stops_the_start_naming_cargo(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    code, out, builds = _run(tmp_path, root, cargo=False)
    assert (code, builds) == (1, 0)
    assert "cargo not found" in out
    assert "provisa._encoders" in out


def test_no_cargo_is_no_matter_when_the_module_is_fresh(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    _module(root, 2_000_000)
    code, out, builds = _run(tmp_path, root, cargo=False)
    assert (code, builds, out) == (0, 0, "")


def test_a_failed_build_stops_the_start(tmp_path: Path) -> None:
    root = _checkout(tmp_path, build_fails=True)
    code, out, builds = _run(tmp_path, root)
    assert (code, builds) == (1, 1)
    assert "building provisa._encoders failed" in out


@PLATFORMS
def test_a_stale_build_hiding_a_fresh_one_is_removed(
    tmp_path: Path, suffixes: tuple[str, ...]
) -> None:
    for hiding in suffixes[:-1]:
        case = tmp_path / hiding
        case.mkdir()
        root = _checkout(case)
        _suffixes(root, suffixes)
        source = root / "rust/encoders/src/lib.rs"
        stale = _module(root, 2_000_000, hiding)
        os.utime(source, (3_000_000, 3_000_000))
        fresh = _module(root, 4_000_000)
        code, out, builds = _run(case, root)
        assert (code, builds) == (0, 0), out
        assert not stale.exists() and fresh.exists()
        assert f"Removed {stale}" in out and f"older than {source}" in out


@PLATFORMS
def test_a_stale_build_is_removed_and_the_module_rebuilt_when_no_build_is_fresh(
    tmp_path: Path, suffixes: tuple[str, ...]
) -> None:
    for plain in (None, 2_000_000):
        case = tmp_path / str(plain)
        case.mkdir()
        root = _checkout(case)
        _suffixes(root, suffixes)
        stale = _module(root, 2_000_000, suffixes[0])
        if plain:
            _module(root, plain)
        os.utime(root / "rust/encoders/src/lib.rs", (3_000_000, 3_000_000))
        code, out, builds = _run(case, root)
        assert (code, builds) == (0, 1), out
        assert not stale.exists()
        assert f"Removed {stale}" in out


@PLATFORMS
def test_a_current_build_python_imports_first_is_kept(
    tmp_path: Path, suffixes: tuple[str, ...]
) -> None:
    """What `uv sync` just built is what Python imports: an older _encoders.so behind it is never
    loaded, so nothing is rebuilt."""
    root = _checkout(tmp_path)
    _suffixes(root, suffixes)
    _module(root, 2_000_000)
    os.utime(root / "rust/encoders/src/lib.rs", (3_000_000, 3_000_000))
    current = _module(root, 4_000_000, suffixes[0])
    code, out, builds = _run(tmp_path, root)
    assert (code, builds, out) == (0, 0, "")
    assert current.exists()


def test_a_build_this_python_never_imports_is_left_alone(tmp_path: Path) -> None:
    """A checkout shared with a container holds the other platform's build beside its own."""
    root = _checkout(tmp_path)
    other = _module(root, 500_000, LINUX[0])
    _module(root, 2_000_000)
    code, out, builds = _run(tmp_path, root)
    assert (code, builds, out) == (0, 0, "")
    assert other.exists()


def test_the_order_is_the_venv_interpreters_own(tmp_path: Path) -> None:
    """With this environment's real interpreter: what a start leaves is what Python imports."""
    root = _checkout(tmp_path)
    _venv_python(root, f'exec "{sys.executable}" "$@"')
    _module(root, 500_000, importlib.machinery.EXTENSION_SUFFIXES[0])
    fresh = _module(root, 2_000_000)
    code, out, builds = _run(tmp_path, root)
    assert (code, builds) == (0, 0), out
    finder = importlib.machinery.FileFinder(
        str(root / "provisa"),
        (importlib.machinery.ExtensionFileLoader, importlib.machinery.EXTENSION_SUFFIXES),
    )
    spec = finder.find_spec("_encoders")
    assert spec and spec.origin == str(fresh)


def test_a_checkout_without_its_interpreter_is_stopped(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    _module(root, 2_000_000)
    (root / ".venv" / "bin" / "python").unlink()
    code, out, builds = _run(tmp_path, root)
    assert (code, builds) == (1, 0)
    assert f"{root}/.venv/bin/python not found" in out


@PLATFORMS
def test_build_local_leaves_its_own_build_as_the_one_python_imports(
    tmp_path: Path, suffixes: tuple[str, ...]
) -> None:
    """The real rust/build-local.sh with a stub cargo: however new a build that would hide the one
    just made is, it goes; another platform's stays."""
    root = _checkout(tmp_path)
    _suffixes(root, suffixes)
    shutil.copy(BUILD, root / "rust" / "build-local.sh")
    (root / "rust/encoders/target/release/lib_encoders.dylib").write_text("just built\n")
    cargo = tmp_path / "bin" / "cargo"
    cargo.parent.mkdir()
    cargo.write_text("#!/bin/bash\nexit 0\n")
    cargo.chmod(0o755)
    hiding = [_module(root, 4_000_000_000, suffix) for suffix in suffixes[:-1]]
    other = _module(root, 4_000_000_000, (LINUX if suffixes is MACOS else MACOS)[0])
    done = subprocess.run(
        ["/bin/bash", str(root / "rust" / "build-local.sh")],
        capture_output=True,
        text=True,
        env={"PATH": f"{cargo.parent}:/usr/bin:/bin"},
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert (root / "provisa" / "_encoders.so").read_text() == "just built\n"
    for path in hiding:
        assert not path.exists() and f"Removed {path}" in done.stdout
    assert other.exists()


def _ensure_before_backend(script: str, launch: str) -> None:
    text = (REPO / script).read_text()
    call = text.index('"$SCRIPT_DIR/rust/ensure-local-build.sh" || exit 1')
    assert call < text.index(launch)
    assert "rust/build-local.sh" in text[: text.index("set -euo pipefail")]


def test_start_ui_install_builds_the_module_before_the_api_starts() -> None:
    _ensure_before_backend("start-ui-install.sh", "\nstart_backend\n")


def test_start_ui_builds_the_module_before_the_api_starts() -> None:
    _ensure_before_backend("start-ui.sh", "\n_start_backend\n")


def test_build_local_puts_each_build_in_a_new_file(tmp_path: Path) -> None:
    """A rebuild renames a new file over provisa/_encoders.so instead of rewriting the old one in
    place: macOS keeps the code signature it checked for a file, so the next process that maps a
    rewritten module is killed (SIGKILL, Code Signature Invalid). Nothing of the copy is left
    beside it."""
    root = _checkout(tmp_path)
    shutil.copy(BUILD, root / "rust" / "build-local.sh")
    cargo = tmp_path / "bin" / "cargo"
    cargo.parent.mkdir()
    cargo.write_text("#!/bin/bash\nexit 0\n")
    cargo.chmod(0o755)
    built = root / "rust/encoders/target/release/lib_encoders.dylib"
    module = root / "provisa" / "_encoders.so"
    inodes = []
    for build in ("first build\n", "second build\n"):
        built.write_text(build)
        done = subprocess.run(
            ["/bin/bash", str(root / "rust" / "build-local.sh")],
            capture_output=True,
            text=True,
            env={"PATH": f"{cargo.parent}:/usr/bin:/bin"},
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert module.read_text() == build
        inodes.append(module.stat().st_ino)
    assert inodes[0] != inodes[1]
    assert sorted(p.name for p in module.parent.iterdir()) == ["_encoders.so", "provisa-connectors"]
    assert os.access(module.parent / "provisa-connectors", os.X_OK)
