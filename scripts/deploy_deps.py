# Copyright (c) 2026 Kenneth Stott
# Canary: 1808e9b5-b468-4fac-bb32-f93d7b0905df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The release's Python dependency set for scripts/deploy-cloud.sh.

deploy-cloud pushes the source tree onto a node's provisa/provisa:local image; it never rebuilds
the image. A release that adds a dependency therefore reached cloud-dev as code importing a package
the image did not have, and the coordinator and the sandbox VM crash-looped (511, 2026-11-23). This
helper gives the script the dependency set the Dockerfile installs and the means to tell whether a
node's image already holds it:

  stage REPO OUTDIR   export the set as the Dockerfile does (same uv export, same extras, same torch
                      split) and write OUTDIR/{requirements.txt,torch.txt,Dockerfile,fingerprint,
                      deploy_deps.py,ext-src/}; print the fingerprint

The image's DuckDB extension directory belongs to the same set: the Dockerfile stages it at build
(provisa.runtime_deps.stage_assets) for the provisa-duckdb-ext release the code pins. Code shipped
onto an image staged for an earlier release loaded postgres FROM a repository the image never
staged, and the sandbox tier's boot failed on it (2026-11-30). The layer therefore stages the
extensions again with the pushed code, and the pin is part of the fingerprint.

The release's Pages index holds provisa-duckdb-ext only once a release has published it, and the
code pins the next release before that: the layer's stage found no 0.4.0 part there and the
coordinator's layer build failed (2026-11-30). The layer therefore first builds the node platform's
wheels from the pushed checkout, as every CI and release image build does
(.github/actions/duckdb-ext-wheels), and the stage takes them as find-links.

  ext-label           run inside the node's image: the provisa-duckdb-ext platform label
                      (packaging/duckdb-ext/collect.py PLATFORMS) of the image's DuckDB
  plan WANT HAVE      "install" or "current" for one node, from the fingerprint this checkout wants
                      and the one the node's image records (empty: the image records none)
  incomplete REQUIREMENTS
                      run inside the node's image: print each requirement installed at its locked
                      version with a recorded file under site-packages or bin gone, one per line
  check REQUIREMENTS  run inside the node's image: exit 1 naming every requirement the interpreter
                      does not satisfy at its locked version, and every one that is incomplete
  replace-package DIR run inside the node's image: replace the package of DIR's name in the
                      interpreter's site-packages whole with DIR (the pushed vendored buenavista)

An image can hold a package at its locked version with files of it gone: images built before
99d73b7c39 deleted the uv wheel's executable (/usr/local/bin/uv). pip counts such a package as
installed and skips it, so the layer kept the broken copy and every code source on cloud-dev failed
with RuntimeUnavailable (2026-11-30). The layer therefore force-reinstalls each incomplete package,
and the layer's own text is part of the fingerprint, so a changed layer installs again.
"""

from __future__ import annotations

import csv
import hashlib
import os.path
import re
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable, Mapping
from importlib.metadata import Distribution
from pathlib import Path

# The file the dependency layer writes into the image. It lives in the image rather than beside it:
# a node whose image is replaced (first-launch reloads it from the release on every boot) loses the
# record along with the packages, so the next deploy installs again.
RECORD_PATH = "/etc/provisa-deps.sha256"

# The Dockerfile's filter: torch (and the CUDA stack it would pull) comes from the CPU index, and
# the editable provisa-notebook is built into the image by its own stage.
_EXCLUDED = re.compile(r"^(torch|triton|nvidia-|cuda-|-e )")
_TORCH_CPU = re.compile(r"^torch==\S+\+cpu ")
_EXTRAS_ARG = re.compile(r"^ARG PROVISA_EXTRAS=(\S*)$", re.MULTILINE)
_EXT_PIN = re.compile(r'^(EXT_PACKAGE_RELEASE = "[^"]+"|EXT_PACKAGE_PARTS = \d+)$', re.MULTILINE)
#: The module that pins the provisa-duckdb-ext release the code stages, relative to the repository.
EXTENSIONS_MODULE = "provisa/federation/duckdb_extensions.py"
#: What builds provisa-duckdb-ext's wheels from a mirror, copied into the layer inputs at their
#: repository paths: the mirror script finds the packaging by its own location, the build script by
#: the working directory.
EXT_BUILD_SOURCES = (
    "packaging/duckdb-ext",
    "scripts/ci/mirror_duckdb_extensions.py",
    "scripts/ci/build_duckdb_ext_wheels.sh",
)
#: Where the layer inputs put them (EXT_SRC) and the wheels the layer builds (EXT_WHEELS).
_DEPS = "/tmp/provisa-deps"
#: The pushed vendored buenavista (vendor/buenavista/buenavista), copied beside the inputs by push_deps.
PUSHED_BUENAVISTA = f"{_DEPS}/buenavista"
EXT_SRC = f"{_DEPS}/ext-src"
EXT_WHEELS = f"{_DEPS}/ext-wheels"
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)(?:\s*;\s*(.+))?$")


def dockerfile_extras(dockerfile: str) -> list[str]:
    """The extra set the release image is built with: the Dockerfile's PROVISA_EXTRAS default."""
    match = _EXTRAS_ARG.search(dockerfile)
    if match is None:
        raise ValueError("Dockerfile declares no ARG PROVISA_EXTRAS default")
    return [extra for extra in match.group(1).split(",") if extra]


def extension_pin(module: str) -> str:
    """The provisa-duckdb-ext release and part count ``module`` (EXTENSIONS_MODULE) pins."""
    found = _EXT_PIN.findall(module)
    if len(found) != 2:
        raise ValueError(f"{EXTENSIONS_MODULE} pins no EXT_PACKAGE_RELEASE and EXT_PACKAGE_PARTS")
    return "\n".join(found)


def fingerprint(
    pyproject: bytes, lock: bytes, extras: list[str], extensions: str, layer: str
) -> str:
    """One hash over everything that decides the exported set, the staged extensions and how the
    layer installs them (the DuckDB version is in the lock; ``extensions`` is
    :func:`extension_pin`'s, ``layer`` :func:`layer_dockerfile`'s)."""
    digest = hashlib.sha256()
    for part in (pyproject, lock, ",".join(extras).encode(), extensions.encode(), layer.encode()):
        digest.update(hashlib.sha256(part).digest())
    return digest.hexdigest()


def split_locked(locked: str) -> tuple[str, list[str]]:
    """(the Linux CPU torch pin, every other requirement line), as the Dockerfile splits them."""
    lines = [line.strip() for line in locked.splitlines() if line.strip()]
    torch = [line.split(" ", 1)[0] for line in lines if _TORCH_CPU.match(line)]
    if len(torch) != 1:
        raise ValueError(f"expected one Linux torch+cpu pin in the export, found {len(torch)}")
    return torch[0], [line for line in lines if not _EXCLUDED.match(line)]


def plan(want: str, have: str) -> str:
    """Whether a node's image needs the set installed."""
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise ValueError(f"not a fingerprint: {want!r}")
    return "current" if have == want else "install"


def ext_label(duckdb_platform: str, platforms: Mapping[str, tuple[str, str]]) -> str:
    """The provisa-duckdb-ext label (collect.py ``PLATFORMS``) whose DuckDB platform is
    ``duckdb_platform``."""
    labels = [label for label, (plat, _tag) in platforms.items() if plat == duckdb_platform]
    if len(labels) != 1:
        raise ValueError(
            f"provisa-duckdb-ext builds no wheel for DuckDB platform {duckdb_platform!r}; "
            f"known: {', '.join(plat for plat, _tag in platforms.values())}"
        )
    return labels[0]


def layer_dockerfile() -> str:
    """The layer that installs the set onto a node's image, builds the provisa-duckdb-ext wheels of
    the image's platform from the pushed checkout, stages the DuckDB extensions the pushed code pins
    from them (``provisa/``, the pushed tree, copied beside the inputs by push_deps; the overlay
    mount serves the same tree at run time), checks them, and records its fingerprint.

    The wheels are built here, not fetched: the release's Pages index serves a provisa-duckdb-ext
    release only after that release is published, and the code pins it before (2026-11-30). The
    build tools go to a directory the layer removes, so the image gains only the staged files.

    The image's /app/provisa is the previous release's code, and COPY merges into a directory, so
    every entry but _graph_render (built into the image, never shipped) is removed before the pushed
    package is copied: a module the release deleted would otherwise stay (2026-12-18, 518: "source
    type 'spark' is declared twice").

    The image's site-packages buenavista (from the provisa wheel) is the previous release's too, and
    a process that does not run from /app imports it rather than the pushed /app/buenavista: the
    codehost pgwire sidecar imported one whose postgres.py named a module 518 deleted, and cloud-dev
    failed at startup (2026-12-18). The layer replaces it whole with the pushed package
    (:func:`replace_package`), after the set's install."""
    return (
        "ARG BASE\n"
        "FROM ${BASE}\n"
        f"COPY requirements.txt torch.txt fingerprint deploy_deps.py {_DEPS}/\n"
        f"COPY buenavista {PUSHED_BUENAVISTA}\n"
        f"COPY ext-src {EXT_SRC}\n"
        "RUN find /app/provisa -mindepth 1 -maxdepth 1 ! -name _graph_render -exec rm -rf {} +\n"
        "COPY provisa /app/provisa\n"
        f'RUN pip install --no-cache-dir "$(cat {_DEPS}/torch.txt)" \\\n'
        "      --index-url https://download.pytorch.org/whl/cpu \\\n"
        f" && pip install --no-cache-dir --no-deps -r {_DEPS}/requirements.txt \\\n"
        f' && reinstall="$(python {_DEPS}/deploy_deps.py incomplete {_DEPS}/requirements.txt)" \\\n'
        ' && if [ -n "$reinstall" ]; then pip install --no-cache-dir --no-deps --force-reinstall'
        " $reinstall; fi \\\n"
        f" && python {_DEPS}/deploy_deps.py replace-package {PUSHED_BUENAVISTA} \\\n"
        f" && python {_DEPS}/deploy_deps.py check {_DEPS}/requirements.txt \\\n"
        " && \"$(python -c 'from uv import find_uv_bin; print(find_uv_bin())')\" --version \\\n"
        f' && label="$(python {_DEPS}/deploy_deps.py ext-label {EXT_SRC})" \\\n'
        f" && cd {EXT_SRC} \\\n"
        f' && PYTHONPATH=/app python scripts/ci/mirror_duckdb_extensions.py "{_DEPS}/mirror/$label" \\\n'
        f" && pip install --no-cache-dir --target {_DEPS}/tools build wheel \\\n"
        f" && PYTHONPATH={_DEPS}/tools bash scripts/ci/build_duckdb_ext_wheels.sh \\\n"
        f'      {_DEPS}/mirror {EXT_WHEELS} "$label" \\\n'
        " && cd /app \\\n"
        f" && PIP_FIND_LINKS={EXT_WHEELS} python -m provisa.federation.stage_duckdb_extensions \\\n"
        " && python -m provisa.federation.duckdb_extensions \\\n"
        f" && cp {_DEPS}/fingerprint {RECORD_PATH} \\\n"
        f" && rm -rf {_DEPS}\n"
    )


def replace_package(source: Path, site: Path) -> None:
    """Replace ``site``'s package of ``source``'s name whole with ``source``: copied over, a module
    the release deleted would stay. An image without that package there is not the node image."""
    target = site / source.name
    if not target.is_dir():
        raise SystemExit(f"{target}: the image holds no {source.name} package to replace")
    shutil.rmtree(target)
    shutil.copytree(source, target)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _applicable(requirements: list[str], applies: Callable[[str], bool]) -> list[tuple[str, str]]:
    """(name, locked version) of each requirement whose marker applies here."""
    pins: list[tuple[str, str]] = []
    for line in requirements:
        match = _REQUIREMENT.match(line)
        if match is None:
            raise ValueError(f"not a pinned requirement: {line!r}")
        name, version, marker = match.groups()
        if marker and not applies(marker):
            continue
        pins.append((name, version))
    return pins


def unmet(
    requirements: list[str],
    installed: Mapping[str, str],
    applies: Callable[[str], bool],
) -> list[str]:
    """Each requirement whose marker applies here but whose locked version is not installed.

    `installed` maps canonical distribution names to versions; `applies(marker)` evaluates a PEP 508
    marker for this interpreter.
    """
    missing: list[str] = []
    for name, version in _applicable(requirements, applies):
        have = installed.get(_canonical(name))
        if have != version:
            missing.append(f"{name}=={version} (installed: {have or 'none'})")
    return missing


def missing_files(dist: Distribution) -> list[str]:
    """The files ``dist``'s RECORD names under site-packages or the environment's bin that are not on
    disk. Those are the two directories the Dockerfile's runtime image copies from its installer
    stage: a file recorded elsewhere (a C header under include/, a man page under share/) is in no
    image. Bytecode caches are not counted: the interpreter writes them again on import. RECORD is
    read directly: ``Distribution.files`` leaves out the files that are gone (Python 3.12,
    skip_missing_files)."""
    record = dist.read_text("RECORD")
    if record is None:
        raise ValueError(f"{dist.metadata['Name']} {dist.version} has no RECORD")
    site = Path(os.path.abspath(str(dist.locate_file(""))))
    # site-packages is <prefix>/lib/pythonX.Y/site-packages; executables are in <prefix>/bin.
    copied = (site, Path(os.path.abspath(site / "../../../bin")))
    gone: list[str] = []
    for row in csv.reader(record.splitlines()):
        if not row or row[0].endswith(".pyc"):
            continue
        path = Path(os.path.abspath(str(dist.locate_file(row[0]))))
        if any(path.is_relative_to(root) for root in copied) and not path.exists():
            gone.append(row[0])
    return gone


def incomplete(
    requirements: list[str],
    installed: Mapping[str, Distribution],
    applies: Callable[[str], bool],
) -> dict[str, list[str]]:
    """``name==version`` -> its missing files, for each applicable requirement installed at its
    locked version that has :func:`missing_files`. A requirement installed at another version, or
    not at all, is :func:`unmet`'s."""
    found: dict[str, list[str]] = {}
    for name, version in _applicable(requirements, applies):
        dist = installed.get(_canonical(name))
        if dist is None or dist.version != version:
            continue
        gone = missing_files(dist)
        if gone:
            found[f"{name}=={version}"] = gone
    return found


def _stage(repo: Path, out: Path) -> str:
    extras = dockerfile_extras((repo / "Dockerfile").read_text())
    fp = fingerprint(
        (repo / "pyproject.toml").read_bytes(),
        (repo / "uv.lock").read_bytes(),
        extras,
        extension_pin((repo / EXTENSIONS_MODULE).read_text()),
        layer_dockerfile(),
    )
    locked = subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--no-annotate",
            "--no-header",
            *[a for e in extras for a in ("--extra", e)],
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    torch, requirements = split_locked(locked)
    out.mkdir(parents=True, exist_ok=True)
    (out / "torch.txt").write_text(torch + "\n")
    (out / "requirements.txt").write_text("\n".join(requirements) + "\n")
    (out / "Dockerfile").write_text(layer_dockerfile())
    (out / "fingerprint").write_text(fp + "\n")
    shutil.copy(Path(__file__), out / "deploy_deps.py")
    _copy_ext_build_sources(repo, out / "ext-src")
    return fp


def _copy_ext_build_sources(repo: Path, dest: Path) -> None:
    """EXT_BUILD_SOURCES from ``repo`` into ``dest`` at their repository paths, without a previous
    build's leftovers."""
    shutil.rmtree(dest, ignore_errors=True)
    leftovers = shutil.ignore_patterns("build", "*.egg-info", "__pycache__", "wheel-build")
    for rel in EXT_BUILD_SOURCES:
        src, dst = repo / rel, dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=leftovers)
        else:
            shutil.copy(src, dst)


def _ext_label(ext_src: Path) -> str:
    import importlib.util

    import duckdb

    spec = importlib.util.spec_from_file_location(
        "collect", ext_src / "packaging" / "duckdb-ext" / "collect.py"
    )
    if spec is None or spec.loader is None:
        raise ValueError(f"no packaging/duckdb-ext/collect.py under {ext_src}")
    collect = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collect)
    con = duckdb.connect()
    try:
        (duckdb_platform,) = con.execute("PRAGMA platform").fetchall()[0]
    finally:
        con.close()
    return ext_label(duckdb_platform, collect.PLATFORMS)


def _lines(requirements_file: Path) -> list[str]:
    return [line.strip() for line in requirements_file.read_text().splitlines() if line.strip()]


def _installed() -> dict[str, Distribution]:
    from importlib.metadata import distributions

    return {_canonical(d.metadata["Name"]): d for d in distributions()}


def _applies(marker: str) -> bool:
    from packaging.markers import Marker

    return Marker(marker).evaluate()


def _incomplete(requirements_file: Path) -> dict[str, list[str]]:
    return incomplete(_lines(requirements_file), _installed(), _applies)


def _check(requirements_file: Path) -> list[str]:
    installed = _installed()
    lines = _lines(requirements_file)
    versions = {name: dist.version for name, dist in installed.items()}
    problems = [f"unmet: {item}" for item in unmet(lines, versions, _applies)]
    problems += [
        f"incomplete: {pin} (missing: {', '.join(gone)})"
        for pin, gone in incomplete(lines, installed, _applies).items()
    ]
    return problems


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "stage":
        print(_stage(Path(argv[1]), Path(argv[2])))
        return 0
    if len(argv) == 3 and argv[0] == "plan":
        print(plan(argv[1], argv[2]))
        return 0
    if len(argv) == 2 and argv[0] == "ext-label":
        print(_ext_label(Path(argv[1])))
        return 0
    if len(argv) == 2 and argv[0] == "incomplete":
        for pin in _incomplete(Path(argv[1])):
            print(pin)
        return 0
    if len(argv) == 2 and argv[0] == "check":
        problems = _check(Path(argv[1]))
        for item in problems:
            print(item, file=sys.stderr)
        return 1 if problems else 0
    if len(argv) == 2 and argv[0] == "replace-package":
        replace_package(Path(argv[1]), Path(sysconfig.get_paths()["purelib"]))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
