# Copyright (c) 2026 Kenneth Stott
# Canary: ca7f3936-63ea-4470-b9ff-8310163a2a89
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A deploy that fails before its restart leaves what the running containers see as it was.

2026-12-11: seed_overlay deleted and recreated the host directories the running containers
bind-mount, and the copy after it failed: cloud.provisa.dev answered 503 on empty directories until
the stack was restarted by hand. The next tree is built beside the live one, every push lands in
it, and the arm's one restart switches it in.

The steps run as deploy-cloud.sh defines them, against a node that is a folder: ssh_node runs its
command here, sudo moves /root under the folder, and docker is a stub. A running container is an
open descriptor of each directory it mounts: like a bind mount, it stays on the directory through a
rename of the path and sees every file deleted from it."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_BAKED = ("static", "provisa", "config")

# The image's /app is $NODE_DIR/image. FAIL_COPY names the directory whose copy out of it fails.
_DOCKER = r"""#!/bin/bash
case "$1" in
  inspect) echo provisa/provisa:local ;;
  create) echo seed ;;
  rm|run) ;;
  cp)
    from="${2#seed:/app/}"
    [ "$from" != "$FAIL_COPY" ] || { echo "no space left on device" >&2; exit 1; }
    cp -R "$NODE_DIR/image/$from" "$3" ;;
  ps) printf '%s\n' compose-provisa-1 compose-provisa-sandbox-regions-1 ;;
  restart) echo "docker $*" >> "$NODE_DIR/restarts"; exit "$RESTART_RC" ;;
  *) echo "unexpected docker $*" >&2; exit 9 ;;
esac
"""
_SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$NODE_DIR/restarts"
exit "$RESTART_RC"
"""
_SUDO = r"""#!/bin/bash
set -- "${@//\/root\//$NODE_DIR/root/}"
"$@"
"""
# The node is an amd64 one, whatever runs the test.
_UNAME = """#!/bin/bash
[ "$1" = -m ] || exec /usr/bin/uname "$@"
echo x86_64
"""
# GNU's `sed -i EXPR FILE`, which macOS's sed reads otherwise.
_SED = r"""#!/bin/bash
[ "$1" = -i ] || exec /usr/bin/sed "$@"
/usr/bin/sed "$2" "$3" > "$3.sed" && mv "$3.sed" "$3"
"""


def _tgz(path: Path, files: dict[str, str]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))


def _files(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


_LIVE = {
    "static/assets/index-old.js": "old",
    "static/index.html": "index-old.js",
    "provisa/app.py": "old",
    "buenavista/core.py": "old",
    "config/provisa-install.yaml": "federation_engine: trino\nold: 1\n",
}
_IMAGE = {
    "static/assets/index-image.js": "image",
    "static/index.html": "index-image.js",
    "provisa/app.py": "image",
    "config/provisa-install.yaml": "federation_engine: duckdb\nimage: 1\n",
}
_PUSHED = {
    "static/assets/index-new.js": "new",
    "static/index.html": "index-new.js",
    "provisa/app.py": "new",
    "provisa/provisa-connectors": "x86_64's",
    "buenavista/core.py": "new",
    "config/provisa-install.yaml": "federation_engine: trino\nnew: 1\n",
}
# The built-in connectors' worker of each architecture (REQ-2267); the node keeps its own.
_API = {
    "provisa/app.py": "new",
    "provisa/provisa-connectors.x86_64": "x86_64's",
    "provisa/provisa-connectors.aarch64": "aarch64's",
    "buenavista/core.py": "new",
}


class _Node:
    def __init__(self, tmp_path: Path, *, live: bool = True) -> None:
        self.dir = tmp_path / "node"
        self.home = self.dir / "root" / ".provisa"
        self.overlay = self.home / "overlay"
        self.ext = self.home / "extensions" / "overlay" / "docker-compose.overlay.yml"
        self.tmp = tmp_path
        self.home.mkdir(parents=True)
        (self.dir / "tmp").mkdir()
        _write(self.dir / "image", _IMAGE)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, text in (
            ("docker", _DOCKER),
            ("systemctl", _SYSTEMCTL),
            ("sudo", _SUDO),
            ("sed", _SED),
            ("uname", _UNAME),
        ):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.mounts: dict[str, int] = {}
        if live:
            _write(self.overlay, _LIVE)
            for name in (*_BAKED, "buenavista"):
                self.mounts[name] = os.open(self.overlay / name, os.O_RDONLY)

    def seen(self) -> dict[str, str]:
        """What the running containers read under /app."""
        found = {}
        for name, fd in self.mounts.items():
            for folder, _dirs, files, dir_fd in os.fwalk(".", dir_fd=fd):
                for file in files:
                    with os.fdopen(os.open(file, os.O_RDONLY, dir_fd=dir_fd)) as handle:
                        found[os.path.normpath(f"{name}/{folder}/{file}")] = handle.read()
        return found

    def restarts(self) -> list[str]:
        log = self.dir / "restarts"
        return log.read_text().splitlines() if log.exists() else []

    def run(
        self,
        steps: str,
        *,
        setup: str = "",
        fail_copy: str = "",
        restart_rc: int = 0,
        archives: dict[str, dict[str, str]] | None = None,
    ) -> subprocess.CompletedProcess:
        stage = self.tmp / "stage"
        stage.mkdir(exist_ok=True)
        shipped = {
            "ui": {"assets/index-new.js": "new", "index.html": "index-new.js"},
            "api": _API,
            "cfg": {"provisa-install.yaml": "federation_engine: duckdb\nnew: 1\n"},
        } | (archives or {})
        for archive, files in shipped.items():
            _tgz(stage / f"{archive}.tgz", files)
        # The script's own definitions, up to its first act on the node.
        text = _SCRIPT.read_text()
        text = text[: text.index("# Before any arm's first ssh")]
        repo_line = next(line for line in text.splitlines() if line.startswith("REPO="))
        script = self.tmp / "deploy.sh"
        script.write_text(
            "\n".join(
                [
                    text.replace(repo_line, f"REPO={_REPO}"),
                    f"STAGE={stage} COMMERCIAL_DIR={self.tmp}/no-plugin NODE=node-a",
                    'ssh_node() { bash -c "${1//\\/tmp\\//$NODE_DIR/tmp/}" </dev/null; }',
                    'scp_node() { cp "$1" "${2/#\\/tmp\\//$NODE_DIR/tmp/}"; }',
                    "sandbox_on_own_vm() { return 1; }",
                    "check_overlay_mount() { :; }",
                    setup,
                    steps,
                ]
            )
        )
        return subprocess.run(
            ["/bin/bash", str(script), "patch"],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
                "HOME": str(self.tmp),
                "NODE_DIR": str(self.dir),
                "FAIL_COPY": fail_copy,
                "RESTART_RC": str(restart_rc),
            },
        )

    def install_overlay(self) -> None:
        """The node's overlay is the one this checkout renders: nothing to seed from the image."""
        self.ext.parent.mkdir(parents=True)
        done = self.run(f'render_overlay; cp "$STAGE/docker-compose.overlay.yml" "{self.ext}"')
        assert done.returncode == 0, done.stderr


_PUSHES = "seed_overlay; push_ui; push_api; push_plugin_tree; push_cfg; push_overlay"


@pytest.fixture(params=["overlay current", "overlay to change"])
def node(request, tmp_path):
    made = _Node(tmp_path)
    if request.param == "overlay current":
        made.install_overlay()
    yield made
    for fd in made.mounts.values():
        os.close(fd)


def test_no_push_changes_what_the_running_containers_see(node):
    ext = node.ext.read_text() if node.ext.exists() else None
    done = node.run(_PUSHES)
    assert done.returncode == 0, done.stderr
    assert node.seen() == _LIVE
    # Nor the paths: a container that restarts by itself, or a node that reboots, before the
    # deploy's restart starts on the tree and the overlay it ran before.
    assert _files(node.overlay) == _LIVE
    assert (node.ext.read_text() if node.ext.exists() else None) == ext
    assert node.restarts() == []


def test_the_one_restart_switches_the_pushed_tree_in(node):
    done = node.run(f"{_PUSHES}; restart")
    assert done.returncode == 0, done.stderr
    # The old bundle is gone with the old tree; the pushed files are all the tree holds.
    assert _files(node.overlay) == _PUSHED
    assert "VITE_ORG_BASE_DOMAIN" in node.ext.read_text()
    assert len(node.restarts()) == 1, node.restarts()
    assert sorted(p.name for p in node.home.iterdir() if p.name.startswith("overlay")) == [
        "overlay"
    ]
    assert [p.name for p in node.ext.parent.iterdir()] == [node.ext.name]


@pytest.mark.parametrize("directory", _BAKED)
def test_a_failed_copy_from_the_image_leaves_the_live_tree_untouched(tmp_path, directory):
    """2026-12-11's failure: a copy part way through the seed."""
    node = _Node(tmp_path)
    done = node.run(f"{_PUSHES}; restart", fail_copy=directory)
    assert done.returncode != 0
    assert "no space left on device" in done.stderr
    assert node.seen() == _LIVE
    assert _files(node.overlay) == _LIVE
    assert not node.ext.exists()
    assert node.restarts() == []


@pytest.mark.parametrize("archive", ["ui", "api", "cfg"])
@pytest.mark.parametrize("failure", ["refused", "truncated"])
def test_a_failed_push_leaves_the_live_tree_untouched(node, archive, failure):
    """scp refused (its illegal option on 2026-12-11), and an archive cut short on the way."""
    act = (
        "return 1" if failure == "refused" else 'head -c 40 "$1" > "${2/#\\/tmp\\//$NODE_DIR/tmp/}"'
    )
    setup = (
        f'scp_node() {{ case "$1" in */{archive}.tgz) {act} ;; '
        '*) cp "$1" "${2/#\\/tmp\\//$NODE_DIR/tmp/}" ;; esac; }'
    )
    done = node.run(f"{_PUSHES}; restart", setup=setup)
    assert done.returncode != 0
    assert node.seen() == _LIVE
    assert _files(node.overlay) == _LIVE
    assert node.restarts() == []


def test_a_deploy_after_a_failed_one_starts_from_the_live_tree(node):
    (node.home / "overlay.next" / "provisa").mkdir(parents=True)
    (node.home / "overlay.next" / "provisa" / "left_over.py").write_text("from a failed deploy")
    done = node.run(f"{_PUSHES}; restart")
    assert done.returncode == 0, done.stderr
    assert _files(node.overlay) == _PUSHED


def test_a_node_with_no_tree_yet_gets_the_images(tmp_path):
    node = _Node(tmp_path, live=False)
    done = node.run("seed_overlay; push_api; push_overlay; restart")
    assert done.returncode == 0, done.stderr
    assert _files(node.overlay) == _IMAGE | {
        "provisa/app.py": "new",
        "provisa/provisa-connectors": "x86_64's",
        "buenavista/core.py": "new",
    }
    assert node.restarts() == ["systemctl restart provisa"]


def test_the_switch_is_in_the_restarts_own_command_and_refused_without_a_next_tree(node):
    # Nothing staged: a restart alone (the reset arm) moves nothing.
    done = node.run("restart")
    assert done.returncode == 0, done.stderr
    assert _files(node.overlay) == _LIVE
    assert len(node.restarts()) == 1
    # Staged, and gone by the restart: the live tree stays and nothing restarts.
    done = node.run(f"{_PUSHES}; rm -rf {node.home}/overlay.next; restart")
    assert done.returncode != 0
    assert _files(node.overlay) == _LIVE
    assert len(node.restarts()) == 1


def test_a_failed_restart_keeps_the_previous_tree(node):
    done = node.run(f"{_PUSHES}; restart", restart_rc=1)
    assert done.returncode != 0
    assert _files(node.home / "overlay.prev") == _LIVE
    assert node.seen() == _LIVE


def test_the_restart_reaches_every_container_that_mounts_the_tree(tmp_path):
    """One left running would stay on the previous tree, which the restart removes."""
    node = _Node(tmp_path)
    node.install_overlay()
    done = node.run(f"{_PUSHES}; restart", setup="node_containers() { echo compose-provisa-1; }")
    assert done.returncode == 0, done.stderr
    assert node.restarts() == ["docker restart compose-provisa-1 compose-provisa-sandbox-regions-1"]


def test_a_tree_nothing_restarts_for_is_discarded(tmp_path):
    node = _Node(tmp_path)
    node.install_overlay()
    done = node.run("seed_overlay; discard_next_tree; restart")
    assert done.returncode == 0, done.stderr
    assert _files(node.overlay) == _LIVE
    assert not (node.home / "overlay.next").exists()


# 2026-12-17: 518 deleted provisa/codesource/source_descriptor.py, and the next tree, a copy of the
# live one with the package unpacked over it, kept 517's copy: the dependency layer's build failed on
# "source type 'spark' is declared twice". Each directory a push ships whole replaces its copy.
_STALE = {
    "provisa/codesource/source_descriptor.py": "deleted in the release",
    "buenavista/gone.py": "deleted in the release",
    "static/assets/index-old.js": "old",
    "static/voyager/voyager-old.js": "old",
    "static/swagger-ui/swagger-old.js": "old",
    "config/pgbouncer/gone.ini": "deleted in the release",
    "config/demo/files/documents/gone.md": "deleted in the release",
}
# What the image baked that no push ships: the graph renderer build_api leaves out of its tarball.
_IMAGE_ONLY = {"provisa/_graph_render/dist/render.js": "image"}
_WHOLE_PUSHED = {
    "ui": {
        "assets/index-new.js": "new",
        "index.html": "index-new.js",
        "voyager/voyager-new.js": "new",
        "swagger-ui/swagger-new.js": "new",
    },
    "api": _API,
    "cfg": {
        "provisa-install.yaml": "federation_engine: duckdb\nnew: 1\n",
        "pgbouncer/pgbouncer.ini": "new",
        "demo/files/documents/kept.md": "new",
    },
}


def _plugin(tmp_path: Path) -> str:
    """A private plugin checkout whose provisa_commercial holds one module."""
    plugin = tmp_path / "plugin"
    _write(plugin, {"deploy-plugin.sh": "", "provisa_commercial/app.py": "new"})
    return f"COMMERCIAL_DIR={plugin}"


def test_a_file_the_release_deleted_does_not_survive_in_the_pushed_tree(node):
    _write(node.overlay, _STALE | _IMAGE_ONLY)
    _write(node.dir / "image", _IMAGE_ONLY)
    done = node.run(f"{_PUSHES}; restart", archives=_WHOLE_PUSHED)
    assert done.returncode == 0, done.stderr
    tree = _files(node.overlay)
    assert sorted(set(_STALE) & set(tree)) == []
    assert tree["provisa/_graph_render/dist/render.js"] == "image"
    assert tree["static/voyager/voyager-new.js"] == "new"
    assert tree["config/pgbouncer/pgbouncer.ini"] == "new"
    assert tree["config/demo/files/documents/kept.md"] == "new"


def test_a_plugin_module_the_release_deleted_does_not_survive(node, tmp_path):
    _write(node.overlay, {"provisa_commercial/gone.py": "deleted in the release"})
    done = node.run(f"{_PUSHES}; restart", setup=_plugin(tmp_path))
    assert done.returncode == 0, done.stderr
    tree = _files(node.overlay)
    assert "provisa_commercial/gone.py" not in tree
    assert tree["provisa_commercial/app.py"] == "new"
