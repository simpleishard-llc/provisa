#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: ec72db44-89be-4878-9e49-efdcc3ef2d67
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The staged install source of a release run (REQ-1989, amended 2026-12-08, PUBLISH ONLY WHAT PASSED).

Every package a release run builds is kept as a workflow artifact with its SHA-256, and the install
tests install those exact files from a pip index on the runner (PIP_INDEX_URL), never from PyPI.

  record --root <dir> --sums <file> [<file>...]
      Write ``sha256sum`` lines for the named files (every file under ``<dir>`` when none is
      named), each by its path under ``<dir>``. The job that builds a package runs it before the
      upload and keeps the list as the ``<artifact>-sha256`` artifact beside it: a separate
      artifact, so the package's own directory holds only what is published.
  verify --root <dir> [--sums <file>]
      Check ``<dir>`` against its list (``<dir>/SHA256SUMS`` by default). A listed file that is
      missing, a digest that differs, a file the list does not name, or no list at all fails.
  pip-index --first-party <dir> --closure <dir> --out <dir>
      Lay out ``<out>/simple/`` as a PEP 503 index of the run's own wheels (``--first-party``,
      checked against its SHA256SUMS first) and the third-party wheels they need (``--closure``),
      each link carrying its ``#sha256=`` so pip and uv check it again on download, and record
      ``<out>/SHA256SUMS``. A ``provisa`` distribution in the closure that is not byte for byte one
      of the run's own files fails: the index never holds a first-party file from anywhere else.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import re
import shutil
import sys
from pathlib import Path

SUMS = "SHA256SUMS"
#: Every distribution named so is first-party: it may only be one of the run's own files.
FIRST_PARTY_PREFIX = "provisa"


class StageError(Exception):
    """A staged file is missing, unrecorded, or not what was recorded."""


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _files(root: Path, sums: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and p.resolve() != sums.resolve())


def record(root: Path, sums: Path, files: list[Path] | None = None) -> Path:
    """Write ``sums`` for ``files`` (every file under ``root`` when None); none at all is refused."""
    chosen = sorted(files) if files else _files(root, sums)
    if not chosen:
        raise StageError(f"{root} holds no file to record")
    lines = []
    for path in chosen:
        if not path.is_file():
            raise StageError(f"{path} is not a file")
        lines.append(f"{sha256(path)}  {path.relative_to(root).as_posix()}\n")
    sums.parent.mkdir(parents=True, exist_ok=True)
    sums.write_text("".join(lines))
    return sums


def recorded(sums: Path) -> dict[str, str]:
    """A SHA256SUMS file as {relative path: digest}."""
    if not sums.is_file():
        raise StageError(f"{sums} does not exist: the files carry no recorded digest")
    entries: dict[str, str] = {}
    for number, line in enumerate(sums.read_text().splitlines(), 1):
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if not match:
            raise StageError(f"{sums}:{number}: not a sha256sum line: {line!r}")
        entries[match.group(2)] = match.group(1)
    if not entries:
        raise StageError(f"{sums} records no file")
    return entries


def verify(root: Path, sums: Path | None = None) -> dict[str, str]:
    """Check every file under ``root`` against ``sums``; return the recorded digests."""
    sums = sums if sums is not None else root / SUMS
    expected = recorded(sums)
    present = {p.relative_to(root).as_posix(): p for p in _files(root, sums)}
    problems = [
        f"{root}/{n} is recorded but missing" for n in sorted(expected.keys() - present.keys())
    ]
    problems += [
        f"{root}/{n} is not recorded in {sums}" for n in sorted(present.keys() - expected.keys())
    ]
    for name in sorted(expected.keys() & present.keys()):
        actual = sha256(present[name])
        if actual != expected[name]:
            problems.append(f"{root}/{name} has SHA-256 {actual}, recorded {expected[name]}")
    if problems:
        raise StageError("\n".join(problems))
    return expected


def project(wheel: str) -> str:
    """The PEP 503 normalized project name of a wheel file name."""
    if not wheel.endswith(".whl"):
        raise StageError(f"{wheel} is not a wheel")
    return re.sub(r"[-_.]+", "-", wheel.split("-", 1)[0]).lower()


def _page(links: list[tuple[str, str]]) -> str:
    body = "".join(
        f'<a href="{html.escape(href)}">{html.escape(text)}</a><br>\n' for href, text in links
    )
    return f"<!DOCTYPE html>\n<html><body>\n{body}</body></html>\n"


def pip_index(first_party: Path, closure: Path, out: Path) -> dict[str, list[str]]:
    """Lay out ``out`` as the run's pip index; return {project: its files}."""
    own = verify(first_party)
    wheels = [first_party / name for name in own if name.endswith(".whl")]
    if not wheels:
        raise StageError(f"{first_party} holds none of the run's wheels")
    own_digests = {own[name] for name in own if name.endswith(".whl")}
    foreign: list[str] = []
    for path in sorted(closure.glob("*.whl")):
        if project(path.name).startswith(FIRST_PARTY_PREFIX):
            if sha256(path) not in own_digests:
                foreign.append(path.name)
            continue  # staged from the run's own copy
        wheels.append(path)
    if foreign:
        raise StageError(
            "first-party wheels that are not this run's own files reached the closure: "
            + ", ".join(foreign)
        )
    if out.exists():
        shutil.rmtree(out)
    simple = out / "simple"
    by_project: dict[str, list[str]] = {}
    for path in wheels:
        name = project(path.name)
        staged = by_project.setdefault(name, [])
        if path.name in staged:
            raise StageError(f"{path.name} is staged twice")
        (simple / name).mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, simple / name / path.name)
        staged.append(path.name)
    for name, files in by_project.items():
        links = [(f"{f}#sha256={sha256(simple / name / f)}", f) for f in sorted(files)]
        (simple / name / "index.html").write_text(_page(links))
    (simple / "index.html").write_text(_page([(f"{n}/", n) for n in sorted(by_project)]))
    record(out, out / SUMS)
    return {name: sorted(files) for name, files in sorted(by_project.items())}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--root", type=Path, required=True)
    rec.add_argument("--sums", type=Path, required=True)
    rec.add_argument("files", type=Path, nargs="*")
    ver = sub.add_parser("verify")
    ver.add_argument("--root", type=Path, required=True)
    ver.add_argument("--sums", type=Path)
    index = sub.add_parser("pip-index")
    index.add_argument("--first-party", type=Path, required=True)
    index.add_argument("--closure", type=Path, required=True)
    index.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            print(f"recorded {record(args.root, args.sums, args.files or None)}")
        elif args.command == "verify":
            checked = verify(args.root, args.sums)
            print(f"verified {len(checked)} file(s) in {args.root} against their recorded SHA-256")
        else:
            for name, files in pip_index(args.first_party, args.closure, args.out).items():
                print(f"{name}: {', '.join(files)}")
    except StageError as refused:
        print(f"::error::{refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
