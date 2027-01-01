# Copyright (c) 2026 Kenneth Stott
# Canary: 5f2d60c8-53ed-4178-aa25-8b27e904b97c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CI keeps cargo's build folder and restores it (.github/actions/setup-python): unchanged Rust is
not compiled again, and a changed file always is, whatever its commit's time."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ACTION = REPO / ".github/actions/setup-python/action.yml"
SOURCES = REPO / ".github/actions/setup-python/rust-sources.sh"
WRITER = REPO / ".github/workflows/rust-build-cache.yml"

MANIFEST = '[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'
USES = """
[dependencies]
ops = { path = "../ops" }
zones = { path = "../zones" }

[workspace]
members = ["../ops", "../zones"]
"""


def _run(cwd: Path, *args: str, **env: str) -> str:
    done = subprocess.run(
        args, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"{args}: {done.stdout}{done.stderr}"
    return done.stdout + done.stderr


def _commit(repo: Path, when: str) -> None:
    _run(repo, "git", "add", "-A")
    _run(
        repo,
        *("git", "-c", "user.name=t", "-c", "user.email=t@example.test"),
        *("-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "x"),
        GIT_AUTHOR_DATE=when,
        GIT_COMMITTER_DATE=when,
    )


class _Checkout:
    """A repository with crates under rust/, as the product's are: a program, a crate it uses, and
    one whose build script names no file it reads (chrono-tz's does not)."""

    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "repo"
        self.kept = tmp / "kept"
        self.target = self.repo / "rust/encoders/target"
        member = MANIFEST + 'workspace = "../encoders"\n'
        self.write("rust/encoders/Cargo.toml", MANIFEST.format(name="top") + USES)
        self.write("rust/encoders/src/main.rs", 'fn main() { println!("{}", ops::answer()); }\n')
        self.write("rust/ops/Cargo.toml", member.format(name="ops"))
        self.write("rust/ops/src/lib.rs", "pub fn answer() -> u32 { 1 }\n")
        self.write("rust/zones/Cargo.toml", member.format(name="zones"))
        self.write("rust/zones/src/lib.rs", "")
        self.write("rust/zones/build.rs", "fn main() {}\n")
        self.write("rust/zones/tz/africa", "a\n")
        self.write(".gitignore", "target/\n")
        _run(self.repo, "git", "init", "-q")
        _run(self.repo / "rust/encoders", "cargo", "generate-lockfile", "--offline")
        _commit(self.repo, "2026-06-01T00:00:00Z")

    def write(self, name: str, text: str) -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def build(self) -> str:
        return _run(
            self.repo / "rust/encoders", "cargo", "build", "--release", "--offline",
            CARGO_TARGET_DIR=str(self.target), CARGO_TERM_COLOR="never",
        )  # fmt: skip

    def keep(self) -> None:
        _run(self.repo, str(SOURCES), "record")
        self.build()
        _run(self.repo, "cp", "-a", str(self.target), str(self.kept))

    def next_run(self) -> str:
        """A new checkout of the same commit at the same path, the kept build restored into it."""
        shutil.rmtree(self.target)
        _run(self.repo, "git", "rm", "-rq", "--cached", "rust")
        shutil.rmtree(self.repo / "rust")
        _run(self.repo, "git", "checkout", "-q", "HEAD", "--", "rust")
        _run(self.repo, "cp", "-a", str(self.kept), str(self.target))
        _run(self.repo, str(SOURCES), "restore")
        return self.build()

    def answer(self) -> str:
        return _run(self.repo, str(self.target / "release/top")).strip()


@pytest.fixture
def checkout(tmp_path: Path) -> _Checkout:
    made = _Checkout(tmp_path)
    made.keep()
    return made


def test_unchanged_rust_is_not_compiled_again(checkout: _Checkout):
    assert "Compiling" not in checkout.next_run()
    assert checkout.answer() == "1"


def test_a_changed_file_is_rebuilt_though_its_commit_is_older_than_the_build(checkout: _Checkout):
    checkout.write("rust/ops/src/lib.rs", "pub fn answer() -> u32 { 2 }\n")
    _commit(checkout.repo, "2001-01-01T00:00:00Z")
    assert "Compiling ops" in checkout.next_run()
    assert checkout.answer() == "2"


def test_only_the_crate_that_changed_is_rebuilt(checkout: _Checkout):
    checkout.write("rust/encoders/src/main.rs", 'fn main() { println!("7"); }\n')
    _commit(checkout.repo, "2001-01-01T00:00:00Z")
    built = checkout.next_run()
    assert "Compiling top" in built
    assert "Compiling ops" not in built
    assert checkout.answer() == "7"


@pytest.mark.parametrize("change", ["added", "removed"])
def test_a_file_a_build_script_may_read_is_rebuilt_for(checkout: _Checkout, change: str):
    """A build script that names no file is run again when any file of its crate changes."""
    if change == "added":
        checkout.write("rust/zones/tz/asia", "b\n")
    else:
        (checkout.repo / "rust/zones/tz/africa").unlink()
    _commit(checkout.repo, "2001-01-01T00:00:00Z")
    assert "Compiling zones" in checkout.next_run()


def _steps() -> list[dict]:
    return yaml.safe_load(ACTION.read_text())["runs"]["steps"]


def _step(name: str) -> dict:
    (step,) = [s for s in _steps() if s["name"] == name]
    return step


def test_the_build_is_restored_and_its_sources_compared_before_the_install():
    names = [s["name"] for s in _steps()]
    order = [
        "Name the Rust build",
        "Restore the Rust build",
        "Tell cargo which sources changed since that build",
        "Record the sources of the Rust build",
        "Install dependencies",
        "Keep the Rust build",
    ]
    assert [n for n in names if n in order] == order
    restore, keep = _step("Restore the Rust build"), _step("Keep the Rust build")
    # A cache entry is found only under the very path it was saved with.
    assert restore["with"]["path"] == keep["with"]["path"] == "rust/encoders/target"
    assert restore["with"]["key"] == keep["with"]["key"]
    assert "github.ref_type != 'tag'" in _step("Name the Rust build")["if"]


def test_uv_builds_with_an_interpreter_whose_path_stays_the_same():
    """pyo3 is rebuilt, and every crate that uses it, when PYO3_PYTHON changes."""
    env = _step("Install dependencies")["env"]
    assert env["SETUPTOOLS_RUST_PEP517_USE_BASE_PYTHON"] == "1"


def test_only_the_workflow_on_main_writes_the_build():
    writers = [
        path.name
        for path in sorted((REPO / ".github").rglob("*.yml"))
        if "rust-build: write" in path.read_text()
    ]
    assert writers == [WRITER.name]
    assert "inputs.rust-build == 'write'" in _step("Keep the Rust build")["if"]
    assert yaml.safe_load(ACTION.read_text())["inputs"]["rust-build"]["default"] == "restore"
    body = yaml.safe_load(WRITER.read_text())
    # PyYAML reads the bare key `on` as true.
    assert set(body[True]) == {"schedule", "workflow_dispatch"}
    (job,) = body["jobs"].values()
    assert job["if"] == "github.ref == 'refs/heads/main'"
