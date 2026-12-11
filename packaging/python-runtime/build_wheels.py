#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: f64ff58a-2f4a-4b68-9301-4c01e4063c6e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Build, or unpack, the provisa-python-runtime wheels: python-build-standalone on PyPI.

Each wheel carries one pinned ``install_only`` archive byte for byte
(provisa/runtime_deps/python_runtime_wheels.py names the archives, their sums and the wheels' sums).
The wheel is built reproducibly -- entries stored uncompressed, in a fixed order, with fixed times
and modes -- so its SHA-256 is the same on every machine, and the build refuses a wheel whose sum is
not the pinned one: what goes to PyPI is exactly what Provisa's ``pip download --require-hashes``
accepts.

    build_wheels.py build <dest> [--archives <dir>]   # every platform's wheel into <dest>
    build_wheels.py sums [--archives <dir>]           # the wheel sums to pin, after a bump
    build_wheels.py extract <wheel-dir> <platform-tag> <dest>
                                                      # the archive of one wheel, both sums checked
    build_wheels.py index <wheel-dir> <dest>          # a local pip index of a run's wheels

``build`` and ``sums`` read each archive from ``--archives`` when it is given, else download it
from python-build-standalone's release (this build is the one place that reaches it), and refuse
an archive whose SHA-256 is not the pinned one. ``extract`` is the Windows installer's
(packaging/windows/build-sfx.ps1): it takes the wheel this release's run built. ``index`` is the
release's connector block's (REQ-1989, amended 2026-12-08: a release installs the files its own run
built, from a local pip index named by PIP_INDEX_URL, never from PyPI): it checks every pinned wheel
of the run's artifact against its pinned sum and writes a PEP 503 index of them.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import importlib.util
import io
import sys
import urllib.request
import zipfile
from pathlib import Path
from types import ModuleType

_REPO = Path(__file__).resolve().parents[2]
_PINS = _REPO / "provisa" / "runtime_deps" / "python_runtime_wheels.py"
#: python-build-standalone's release assets, the archives' only home.
UPSTREAM = "https://github.com/astral-sh/python-build-standalone/releases/download/{release}/{name}"
#: A fixed time for every entry (the earliest a zip can hold), so the wheel's bytes never vary.
_EPOCH = (1980, 1, 1, 0, 0, 0)


def load_pins() -> ModuleType:
    """The pins module, loaded from its file: this script needs no installed provisa."""
    spec = importlib.util.spec_from_file_location("python_runtime_wheels", _PINS)
    assert spec is not None and spec.loader is not None, _PINS
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def _record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"sha256={digest.decode()}"


def wheel_bytes(pins: ModuleType, wheel, archive: bytes) -> bytes:
    """The wheel of ``wheel`` (a RuntimeWheel) holding ``archive``, the same bytes on every run."""
    dist_info = f"{pins.DISTRIBUTION}-{pins.WHEEL_VERSION}.dist-info"
    init = (
        f'"""python-build-standalone CPython {pins.VERSION} for {wheel.triple}, its install_only\n'
        f'archive unchanged: {wheel.archive}."""\n\n'
        "from pathlib import Path\n\n"
        f"ARCHIVE = Path(__file__).resolve().parent / {wheel.archive!r}\n"
    ).encode()
    metadata = (
        "Metadata-Version: 2.1\n"
        f"Name: {pins.PROJECT}\n"
        f"Version: {pins.WHEEL_VERSION}\n"
        f"Summary: python-build-standalone CPython {pins.PYTHON} ({pins.RELEASE}) install_only "
        "archive, the interpreter of Provisa's Python code-source images.\n"
        "Home-page: https://github.com/simpleishard-llc/provisa\n"
        "License: The licenses of CPython and of each library it links are inside the archive.\n"
        "Description-Content-Type: text/plain\n"
        "\n"
        f"{wheel.archive} from python-build-standalone's {pins.RELEASE} release, unchanged "
        f"(SHA-256 {wheel.archive_sha256}). Provisa fetches it from the package index pip is "
        "configured for; install provisa rather than this package.\n"
    ).encode()
    tag = (
        "Wheel-Version: 1.0\n"
        "Generator: provisa packaging/python-runtime/build_wheels.py\n"
        "Root-Is-Purelib: false\n"
        f"Tag: py3-none-{wheel.platform_tag}\n"
    ).encode()
    entries = [
        (f"{pins.DISTRIBUTION}/__init__.py", init),
        (wheel.member, archive),
        (f"{dist_info}/METADATA", metadata),
        (f"{dist_info}/WHEEL", tag),
    ]
    record = "".join(f"{name},{_record_hash(data)},{len(data)}\n" for name, data in entries)
    entries.append((f"{dist_info}/RECORD", (record + f"{dist_info}/RECORD,,\n").encode()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as out:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=_EPOCH)
            info.external_attr = 0o644 << 16
            info.create_system = 3  # unix, whatever system builds it
            out.writestr(info, data)
    return buf.getvalue()


def _archive(pins: ModuleType, wheel, archives: Path | None) -> bytes:
    """The pinned archive, from ``archives`` when one is named (it must hold it), else from
    upstream; checked either way."""
    if archives is not None:
        data = (archives / wheel.archive).read_bytes()
    else:
        url = UPSTREAM.format(release=pins.RELEASE, name=wheel.archive.replace("+", "%2B"))
        with urllib.request.urlopen(url, timeout=600) as response:  # nosec B310 - https constant
            data = response.read()
    found = hashlib.sha256(data).hexdigest()
    if found != wheel.archive_sha256:
        raise SystemExit(
            f"{wheel.archive} has SHA-256 {found}, not the pinned {wheel.archive_sha256}"
        )
    return data


def build(dest: Path, archives: Path | None) -> int:
    pins = load_pins()
    dest.mkdir(parents=True, exist_ok=True)
    refused = []
    for wheel in pins.WHEELS.values():
        data = wheel_bytes(pins, wheel, _archive(pins, wheel, archives))
        found = hashlib.sha256(data).hexdigest()
        if found != wheel.wheel_sha256:
            refused.append(
                f"{wheel.filename}: SHA-256 {found}, not the pinned {wheel.wheel_sha256}"
            )
            continue
        (dest / wheel.filename).write_bytes(data)
        print(f"[python-runtime] {wheel.filename} {found}")
    for line in refused:
        print(f"[python-runtime] ERROR: {line}", file=sys.stderr)
    return 1 if refused else 0


def sums(archives: Path | None) -> int:
    pins = load_pins()
    for key, wheel in pins.WHEELS.items():
        data = wheel_bytes(pins, wheel, _archive(pins, wheel, archives))
        print(f"{key}: {wheel.filename} {hashlib.sha256(data).hexdigest()}")
    return 0


def extract(wheel_dir: Path, platform_tag: str, dest: Path) -> int:
    pins = load_pins()
    [wheel] = [w for w in pins.WHEELS.values() if w.platform_tag == platform_tag]
    data = wheel.archive_of((wheel_dir / wheel.filename).read_bytes())
    found = hashlib.sha256(data).hexdigest()
    if found != wheel.archive_sha256:
        raise SystemExit(
            f"{wheel.member} has SHA-256 {found}, not the pinned {wheel.archive_sha256}"
        )
    dest.mkdir(parents=True, exist_ok=True)
    (dest / wheel.archive).write_bytes(data)
    print(dest / wheel.archive)
    return 0


def index(wheel_dir: Path, dest: Path) -> int:
    """A PEP 503 simple index at ``dest`` serving exactly the pinned wheels in ``wheel_dir``, each
    checked against its pinned sum. Refuses a missing wheel, a wheel of another sum and any file
    it does not pin, before anything is written."""
    pins = load_pins()
    pinned = {wheel.filename: wheel for wheel in pins.WHEELS.values()}
    present = {path.name for path in wheel_dir.iterdir()}
    problems = [f"{name}: not a pinned wheel" for name in sorted(present - set(pinned))]
    problems += [f"{name}: missing from {wheel_dir}" for name in sorted(set(pinned) - present)]
    checked: dict[str, bytes] = {}
    for name in sorted(set(pinned) & present):
        data = (wheel_dir / name).read_bytes()
        found = hashlib.sha256(data).hexdigest()
        if found != pinned[name].wheel_sha256:
            problems.append(f"{name}: SHA-256 {found}, not the pinned {pinned[name].wheel_sha256}")
        checked[name] = data
    if problems:
        raise SystemExit("\n".join(f"[python-runtime] ERROR: {line}" for line in problems))
    project = dest / pins.PROJECT
    project.mkdir(parents=True)
    anchors = []
    for name, data in checked.items():
        (project / name).write_bytes(data)
        href = html.escape(f"{name}#sha256={pinned[name].wheel_sha256}")
        anchors.append(f'<a href="{href}">{html.escape(name)}</a><br/>')
        print(f"[python-runtime] indexed {name} {pinned[name].wheel_sha256}")
    page = "<!DOCTYPE html>\n<html><body>\n{}\n</body></html>\n"
    (project / "index.html").write_text(page.format("\n".join(anchors)), encoding="utf-8")
    root = f'<a href="{pins.PROJECT}/">{pins.PROJECT}</a>'
    (dest / "index.html").write_text(page.format(root), encoding="utf-8")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    built = commands.add_parser("build")
    built.add_argument("dest", type=Path)
    built.add_argument("--archives", type=Path)
    summed = commands.add_parser("sums")
    summed.add_argument("--archives", type=Path)
    taken = commands.add_parser("extract")
    taken.add_argument("wheel_dir", type=Path)
    taken.add_argument("platform_tag")
    taken.add_argument("dest", type=Path)
    indexed = commands.add_parser("index")
    indexed.add_argument("wheel_dir", type=Path)
    indexed.add_argument("dest", type=Path)
    args = parser.parse_args(argv)
    if args.command == "build":
        return build(args.dest, args.archives)
    if args.command == "sums":
        return sums(args.archives)
    if args.command == "index":
        return index(args.wheel_dir, args.dest)
    return extract(args.wheel_dir, args.platform_tag, args.dest)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
