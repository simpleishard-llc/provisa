# Copyright (c) 2026 Kenneth Stott
# Canary: a3679718-9cd6-4023-90ee-cdd6d2e6126d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A template export's folder carries no node's own state (REQ-2006, REQ-1992).

An org folder's node subtrees (``nodes/<node id>``) hold what one process on one node keeps: a
connector server's run directory, whose ``bin`` links to that machine's bundle cache by absolute
path. Exported, the tier's start refused the whole template (``AbsoluteLinkError``). The export
leaves every node subtree out, and an import refuses one by name."""

# Requirements: REQ-2006

from __future__ import annotations

import tarfile
from pathlib import Path

import pytest

from provisa.core.org_files import NODES
from provisa.core.template_export import TemplateExportError, pack_folder, unpack_folder

pytestmark = pytest.mark.unit

ORG = "sbxtplnodes"


def _org_folder(root: Path, bundle: Path) -> Path:
    """An org folder as a prepared template leaves it: its files, and a node's pgwire run
    directory with ``bin`` linked to the machine's bundle cache by absolute path."""
    bundle_bin = bundle / "bin"
    bundle_bin.mkdir(parents=True)
    folder = root / ORG
    (folder / "files").mkdir(parents=True)
    (folder / "files" / "upload.csv").write_text("a,b\n1,2\n")
    (folder / "materialize.duckdb").write_bytes(b"store")
    (folder / "code").mkdir()
    (folder / "code" / "rel.txt").write_text("x")
    (folder / "code" / "link").symlink_to("rel.txt")
    state = folder / NODES / "ip-10-0-138-230" / "pgwire" / "engine-v0.131.1" / "drop@524abe"
    state.mkdir(parents=True)
    (state / "bin").symlink_to(bundle_bin.resolve())
    (state / "server.log").write_text("log")
    return folder


def test_an_export_carries_no_node_subtree_and_no_absolute_link(tmp_path):
    folder = _org_folder(tmp_path / "built", tmp_path / "cache" / "bundle")
    archive = tmp_path / "folder.tar"
    pack_folder(folder, archive)

    with tarfile.open(archive) as tar:
        names = tar.getnames()
        links = [m for m in tar.getmembers() if m.issym() or m.islnk()]
    assert not [n for n in names if NODES in Path(n).parts], names
    assert not [m.name for m in links if Path(m.linkname).is_absolute()]
    assert {"./files/upload.csv", "./materialize.duckdb", "./code/link"} <= set(names)


def test_a_packed_folder_unpacks_whole_less_its_node_state(tmp_path):
    folder = _org_folder(tmp_path / "built", tmp_path / "cache" / "bundle")
    archive = tmp_path / "folder.tar"
    pack_folder(folder, archive)

    target = tmp_path / "tier" / ORG
    unpack_folder(archive, target, org_id=ORG)
    assert (target / "files" / "upload.csv").read_text() == "a,b\n1,2\n"
    assert (target / "materialize.duckdb").read_bytes() == b"store"
    assert (target / "code" / "link").read_text() == "x"
    assert not (target / NODES).exists()


def test_an_archive_holding_a_node_subtree_is_refused_by_name(tmp_path):
    src = tmp_path / "src"
    (src / NODES / "host-a" / "tmp").mkdir(parents=True)
    (src / NODES / "host-a" / "tmp" / "spool").write_text("x")
    archive = tmp_path / "folder.tar"
    with tarfile.open(archive, "w") as tar:
        tar.add(src, arcname=".")

    with pytest.raises(TemplateExportError, match=r"nodes.*one node's own state"):
        unpack_folder(archive, tmp_path / "tier" / ORG, org_id=ORG)
