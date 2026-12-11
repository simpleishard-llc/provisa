# Copyright (c) 2026 Kenneth Stott
# Canary: 78af5d09-3912-4240-a0a9-d5dd894e6629
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""packaging/pg-ext/collect.py: one wheel project per platform per PostgreSQL major (REQ-898,
amended 2026-12-07), and no tree whose manifest does not match its files.

A version on PyPI cannot be replaced: 0.1.1 shipped five manifest rows that matched nothing, which
every installer that checks them refuses. So the tree is checked here, before the wheel exists."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _collect():
    spec = importlib.util.spec_from_file_location(
        "pg_ext_collect", REPO / "packaging/pg-ext/collect.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["pg_ext_collect"] = module
    spec.loader.exec_module(module)
    return module


def _tree(root: Path, platform: str, body: bytes, recorded: bytes) -> Path:
    plat = root / platform
    (plat / "lib").mkdir(parents=True)
    (plat / "lib" / "postgres_fdw.so").write_bytes(body)
    row = {"name": "postgres_fdw", "file": "lib/postgres_fdw.so"}
    row["sha256"] = hashlib.sha256(recorded).hexdigest()
    (plat / "manifest.json").write_text(json.dumps({"artifacts": [row]}))
    return plat


def test_a_matching_tree_has_no_stale_rows(tmp_path):
    plat = _tree(tmp_path, "linux-x64", b"SHIPPED", recorded=b"SHIPPED")
    assert _collect().stale_rows(plat) == []


def test_a_row_hashed_before_the_file_changed_is_stale(tmp_path):
    plat = _tree(tmp_path, "linux-x64", b"RELOCATED", recorded=b"BEFORE-PATCHELF")
    assert _collect().stale_rows(plat) == [
        "lib/postgres_fdw.so: sha256 does not match its manifest row"
    ]


def test_collect_refuses_to_package_a_stale_tree(tmp_path, capsys):
    collect = _collect()
    plat = _tree(tmp_path / "artifacts", "linux-x64", b"RELOCATED", recorded=b"BEFORE-PATCHELF")
    manifest = json.loads((plat / "manifest.json").read_text())
    manifest.update({"os": "linux", "arch": "x64", "pg_major": "16"})
    (plat / "manifest.json").write_text(json.dumps(manifest))

    assert collect.stage(tmp_path / "artifacts", "linux-x64", "16", tmp_path / "project") == 1
    assert "linux-x64: lib/postgres_fdw.so: sha256 does not match" in capsys.readouterr().err
    assert not (tmp_path / "project").exists()


def _bundle(root: Path, name: str, os_: str, arch: str, pg_major: str) -> None:
    tree = root / name
    (tree / "lib").mkdir(parents=True)
    body = f"{name}".encode()
    (tree / "lib" / "postgres_fdw.so").write_bytes(body)
    row = {"name": "postgres_fdw", "file": "lib/postgres_fdw.so"}
    row["sha256"] = hashlib.sha256(body).hexdigest()
    manifest = {"os": os_, "arch": arch, "pg_major": pg_major, "artifacts": [row]}
    (tree / "manifest.json").write_text(json.dumps(manifest))


def _two_platforms_two_majors(root: Path) -> None:
    _bundle(root, "linux-x64", "linux", "x64", "16")
    _bundle(root, "linux-x64-pg17", "linux", "x64", "17")
    _bundle(root, "darwin-arm64", "darwin", "arm64", "16")
    _bundle(root, "darwin-arm64-pg17", "darwin", "arm64", "17")


def _stage_all(collect, root: Path, work: Path) -> dict[tuple[str, str], Path]:
    """What build_pg_ext_wheels.sh does: one staged project per platform and major."""
    projects = {}
    for platform in ("darwin-arm64", "linux-x64"):
        assert collect.majors(root, platform) == ["16", "17"]
        for major in collect.majors(root, platform):
            project = work / f"{platform}-pg{major}" / "project"
            assert collect.stage(root, platform, major, project) == 0
            projects[(platform, major)] = project
    return projects


def test_a_two_major_bundle_stages_two_projects_per_platform_each_with_one_major(tmp_path):
    """pg16 and pg17 in one linux-x64 wheel was about 120 MB stripped: each major is its own
    project, and each project holds only its own platform's tree of its own major."""
    collect = _collect()
    root = tmp_path / "artifacts"
    _two_platforms_two_majors(root)
    projects = _stage_all(collect, root, tmp_path / "work")

    for (platform, major), project in projects.items():
        trees = sorted(p.name for p in (project / "provisa_pg_ext" / "_ext").iterdir())
        assert trees == [platform if major == "16" else f"{platform}-pg{major}"]
        name = tomllib.loads((project / "pyproject.toml").read_text())["project"]["name"]
        assert name == ("provisa-pg-ext" if major == "16" else "provisa-pg-ext-pg17")


def test_the_pg17_project_depends_on_provisa_pg_ext_and_adds_only_data(tmp_path):
    """provisa-pg-ext owns provisa_pg_ext/__init__.py; the per-major project adds its trees beside
    the primary's, so provisa_pg_ext.ext_root() lists every installed major."""
    collect = _collect()
    root = tmp_path / "artifacts"
    _two_platforms_two_majors(root)
    assert collect.stage(root, "linux-x64", "17", tmp_path / "p17") == 0
    assert collect.stage(root, "linux-x64", "16", tmp_path / "p16") == 0

    p17 = tomllib.loads((tmp_path / "p17" / "pyproject.toml").read_text())["project"]
    assert p17["version"] == collect.version()
    assert p17["dependencies"] == [f"provisa-pg-ext=={collect.version()}"]
    assert not (tmp_path / "p17" / "provisa_pg_ext" / "__init__.py").exists()
    assert (tmp_path / "p16" / "provisa_pg_ext" / "__init__.py").read_text() == (
        REPO / "packaging/pg-ext/provisa_pg_ext/__init__.py"
    ).read_text()


def test_restaging_drops_the_previous_platforms_trees(tmp_path):
    collect = _collect()
    root = tmp_path / "artifacts"
    _two_platforms_two_majors(root)
    project = tmp_path / "project"
    assert collect.stage(root, "darwin-arm64", "16", project) == 0
    assert collect.stage(root, "linux-x64", "16", project) == 0
    assert [p.name for p in (project / "provisa_pg_ext" / "_ext").iterdir()] == ["linux-x64"]


def test_a_major_with_no_bundle_for_the_platform_is_refused(tmp_path, capsys):
    collect = _collect()
    _bundle(tmp_path, "linux-x64", "linux", "x64", "16")
    assert collect.stage(tmp_path, "linux-x64", "17", tmp_path / "project") == 1
    assert "no manifest.json for linux-x64 PostgreSQL 17" in capsys.readouterr().err


def _wheel(project: Path, out: Path) -> Path:
    """Build the staged project's wheel with setuptools' own backend (no network, no isolation)."""
    out.mkdir(parents=True)
    built = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            "import sys, setuptools.build_meta as b; print(b.build_wheel(sys.argv[1]))",
            str(out),
        ],
        cwd=project,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    return out / built.stdout.strip().splitlines()[-1]


def test_the_built_wheels_are_two_projects_per_platform_each_holding_one_major(tmp_path):
    """The staged projects built into real wheels: two distributions per platform, each wheel's
    data one major's tree, and only provisa-pg-ext carries the module."""
    collect = _collect()
    root = tmp_path / "artifacts"
    _two_platforms_two_majors(root)
    projects = _stage_all(collect, root, tmp_path / "work")

    contents = {}
    for (platform, major), project in projects.items():
        wheel = _wheel(project, tmp_path / "dist" / f"{platform}-pg{major}")
        with zipfile.ZipFile(wheel) as zf:
            names = zf.namelist()
        trees = {n.split("/")[2] for n in names if n.startswith("provisa_pg_ext/_ext/")}
        contents[(platform, major)] = (wheel.name.split("-")[0], trees, names)

    for platform in ("darwin-arm64", "linux-x64"):
        dist16, trees16, names16 = contents[(platform, "16")]
        dist17, trees17, names17 = contents[(platform, "17")]
        assert (dist16, trees16) == ("provisa_pg_ext", {platform})
        assert (dist17, trees17) == ("provisa_pg_ext_pg17", {f"{platform}-pg17"})
        assert "provisa_pg_ext/__init__.py" in names16
        assert "provisa_pg_ext/__init__.py" not in names17


def test_the_platforms_with_a_bundle_are_listed_in_wheel_order(tmp_path, capsys):
    collect = _collect()
    root = tmp_path / "artifacts"
    _bundle(root, "windows-x64", "windows", "x64", "16")
    _bundle(root, "darwin-arm64-pg17", "darwin", "arm64", "17")
    assert collect._cli(["platforms", str(root)]) == 0
    assert capsys.readouterr().out.split() == ["darwin-arm64", "windows-x64"]


def test_intel_macos_is_refused_by_name(tmp_path, capsys):
    """Intel (x86_64) macOS is not a supported platform (REQ-227, REQ-898; maintainer
    2026-12-11): no darwin-x64 wheel is staged and no macosx_*_x86_64 wheel passes the check."""
    collect = _collect()
    assert "darwin-x64" not in collect.PLATFORMS
    assert not any(
        tag.endswith("x86_64") and tag.startswith("macosx") for tag in collect.PLATFORMS.values()
    )
    _bundle(tmp_path, "darwin-x64", "darwin", "x64", "16")
    assert collect.stage(tmp_path, "darwin-x64", "16", tmp_path / "project") == 1
    assert "Intel (x86_64) macOS is not a supported platform" in capsys.readouterr().err
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "provisa_pg_ext-0.3.0-py3-none-macosx_15_0_x86_64.whl").write_bytes(b"w")
    assert collect.check_wheels(dist) == 1


def test_an_unknown_platform_is_refused(tmp_path):
    collect = _collect()
    _bundle(tmp_path, "linux-x64", "linux", "x64", "16")
    assert collect.stage(tmp_path, "solaris-sparc", "16", tmp_path / "project") == 1


def test_every_wheel_is_a_platform_wheel_under_the_limit(tmp_path, monkeypatch):
    collect = _collect()
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "provisa_pg_ext-0.3.0-py3-none-manylinux_2_35_x86_64.whl").write_bytes(b"w")
    (dist / "provisa_pg_ext-0.3.0-py3-none-win_amd64.whl").write_bytes(b"w")
    (dist / "provisa_pg_ext_pg17-0.3.0-py3-none-manylinux_2_35_x86_64.whl").write_bytes(b"w")
    assert collect.check_wheels(dist) == 0
    (dist / "provisa_pg_ext-0.3.0-py3-none-any.whl").write_bytes(b"w")
    assert collect.check_wheels(dist) == 1
    (dist / "provisa_pg_ext-0.3.0-py3-none-any.whl").unlink()
    monkeypatch.setattr(collect, "MAX_WHEEL_BYTES", 1)
    assert collect.check_wheels(dist) == 1


def test_two_wheels_of_one_project_for_one_platform_are_refused(tmp_path):
    collect = _collect()
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "provisa_pg_ext_pg17-0.3.0-py3-none-manylinux_2_35_x86_64.whl").write_bytes(b"w")
    (dist / "provisa_pg_ext_pg17-0.3.1-py3-none-manylinux_2_35_x86_64.whl").write_bytes(b"w")
    assert collect.check_wheels(dist) == 1


def test_only_pg16_ships_as_provisa_pg_ext():
    collect = _collect()
    assert collect.PRIMARY_MAJOR == "16"
    assert collect.project_name("16") == "provisa-pg-ext"
    assert collect.project_name("17") == "provisa-pg-ext-pg17"


def test_provisa_pins_provisa_pg_ext_and_no_per_major_project():
    """provisa uses only pgserver's major, so it pins provisa-pg-ext alone."""
    text = (REPO / "pyproject.toml").read_text()
    assert '"provisa-pg-ext==' in text
    assert "provisa-pg-ext-pg" not in text
