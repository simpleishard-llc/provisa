# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1c7e92-3b8f-4a60-9f27-c84e0b6a19d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-227: Provisa.dmg is the one macOS installer. What a deployment on Docker needs (the compose
tree, the Trino plugins, the images) is taken from beside the installer, else from the release.

Each test runs the whole of packaging/macos/first-launch.sh from a Provisa.app in a temporary
directory, over stubs of docker and the release API."""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from tests.unit.shell_release_double import CURL_STUB, serve_directory

_ROOT = Path(__file__).resolve().parents[2]
_TAG = "v9.9.9"
_REPO = "simpleishard-llc/provisa"
_COMPOSE = f"provisa-compose-{_TAG}.tar.gz"
_PLUGINS = f"provisa-trino-plugins-{_TAG}.tar.gz"
_TIER_FILES = (_COMPOSE, _PLUGINS)
#: The plugins the release builds (release-prebuilt.yml), as docker-compose.core.yml mounts them.
_PLUGIN_DIRS = sorted(
    set(
        re.findall(r"- \./trino/plugins/([\w-]+):", (_ROOT / "docker-compose.core.yml").read_text())
    )
)


def _tarball(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


@pytest.fixture(scope="module")
def release(tmp_path_factory) -> Path:
    """One release's assets: the real compose tree, and stand-ins for the plugins and images."""
    out = tmp_path_factory.mktemp("release")
    subprocess.run(
        ["bash", str(_ROOT / "packaging/macos/build-compose-asset.sh"), _TAG, str(out)], check=True
    )
    _tarball(out / _PLUGINS, {f"{name}/{name}.jar": b"jar" for name in _PLUGIN_DIRS})
    _tarball(out / f"provisa-trino-image-{_TAG}.tar.gz", {"trino.tar.gz": b"trino"})
    _tarball(out / f"provisa-obs-images-{_TAG}.tar.gz", {"grafana.tar.gz": b"grafana"})
    _tarball(out / f"provisa-demo-images-{_TAG}.tar.gz", {"petstore.tar.gz": b"petstore"})
    core = f"provisa-core-image-provisa-local-arm64-{_TAG}.tar.gz"
    (out / core).write_bytes(b"provisa")
    (out / f"provisa-core-images-arm64-{_TAG}.sha256").write_text(
        f"{hashlib.sha256(b'provisa').hexdigest()}  {core}\n"
    )
    return out


class _Mac:
    """A Provisa.app at ``beside``/Provisa.app and the home directory it installs into."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.beside = tmp_path / "installer"
        self.home = tmp_path / "home"
        self.provisa = self.home / ".provisa"
        self.compose = self.provisa / "compose"
        self.extensions = self.provisa / "extensions"
        contents = self.beside / "Provisa.app/Contents"
        bin_dir = tmp_path / "bin"
        for d in (contents / "MacOS", contents / "Resources", bin_dir, self.home):
            d.mkdir(parents=True)
        (contents / "Resources/VERSION").write_text(_TAG)
        (contents / "Resources/provisa-cli").write_text("#!/bin/bash\n")
        self.script = contents / "MacOS/first-launch.sh"
        # The CLI's directory is this machine's own: the copy under test installs into the test's.
        text = (_ROOT / "packaging/macos/first-launch.sh").read_text()
        assert "/usr/local/bin" in text
        self.script.write_text(text.replace("/usr/local/bin", str(bin_dir)))
        for name, body in {
            "uname": "echo arm64\n",
            "docker": f'echo "$*" >> "{tmp_path}/docker.log"\n',
            "curl": f'{CURL_STUB}\ncurl "$@"\n',
        }.items():
            (bin_dir / name).write_text(f"#!/bin/bash\n{body}")
            (bin_dir / name).chmod(0o755)

    def place_beside(self, release: Path, *names: str) -> None:
        for name in names or [p.name for p in release.iterdir()]:
            (self.beside / name).write_bytes((release / name).read_bytes())

    def serve(self, release: Path, *names: str) -> None:
        served = self.tmp / "served"
        served.mkdir()
        for name in names or [p.name for p in release.iterdir()]:
            (served / name).write_bytes((release / name).read_bytes())
        serve_directory(self.tmp / "api", _REPO, _TAG, served)

    def launch(self, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/bash", str(self.script)],
            env={
                "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                "HOME": str(self.home),
                "PROVISA_NONINTERACTIVE": "1",
                "API_DIR": str(self.tmp / "api"),
                "FETCHED": str(self.tmp / "fetched"),
                **env,
            },
            capture_output=True,
            text=True,
        )

    def fetched(self) -> list[str]:
        log = self.tmp / "fetched"
        lines = log.read_text().splitlines() if log.exists() else []
        return [line.removeprefix("asset ") for line in lines if line.startswith("asset ")]


def _jars(mac: _Mac) -> list[str]:
    return sorted(p.parent.name for p in (mac.compose / "trino/plugins").glob("*/*.jar"))


def test_trino_is_staged_from_the_files_beside_the_installer_with_no_network(tmp_path, release):
    mac = _Mac(tmp_path)
    mac.place_beside(release)
    done = mac.launch(PROVISA_ENGINE="trino")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (tmp_path / "fetched").exists()
    assert (mac.compose / "docker-compose.core.yml").is_file()
    assert (mac.compose / "trino/etc/config.properties").is_file()
    assert _jars(mac) == _PLUGIN_DIRS
    # Nothing beside the installer is used up, and nothing unpacked is left over.
    assert (mac.beside / _COMPOSE).is_file()
    assert not (mac.provisa / "compose-download").exists()
    assert (mac.provisa / ".first-launch-complete").exists()
    assert not mac.extensions.exists()


def test_trino_is_downloaded_from_the_release_when_nothing_is_beside_the_installer(
    tmp_path, release
):
    mac = _Mac(tmp_path)
    mac.serve(release)
    done = mac.launch(PROVISA_ENGINE="trino")
    assert done.returncode == 0, done.stdout + done.stderr
    assert set(_TIER_FILES) <= set(mac.fetched())
    assert (mac.compose / "trino/etc/config.properties").is_file()
    assert _jars(mac) == _PLUGIN_DIRS
    assert not list(mac.provisa.glob("*.tar.gz"))


@pytest.mark.parametrize("missing", _TIER_FILES)
def test_a_file_neither_beside_nor_in_the_release_stops_the_launch_by_name(
    tmp_path, release, missing
):
    mac = _Mac(tmp_path)
    mac.serve(release, *(p.name for p in release.iterdir() if p.name != missing))
    done = mac.launch(PROVISA_ENGINE="trino")
    assert done.returncode == 1
    assert f"Place {missing} beside the installer" in done.stderr
    assert not (mac.provisa / ".first-launch-complete").exists()


def test_a_setup_that_stopped_does_not_keep_its_choices_for_the_next_one(tmp_path, release):
    """Trino with no network stops; choosing the embedded engine then sets up without Docker."""
    mac = _Mac(tmp_path)
    assert mac.launch(PROVISA_ENGINE="trino").returncode == 1
    runtime = mac.beside / "runtime/bin/python3"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("#!/bin/bash\nexit 0\n")
    runtime.chmod(0o755)
    done = mac.launch(PROVISA_ENGINE="duckdb")
    assert done.returncode == 0, done.stdout + done.stderr
    config = yaml.safe_load((mac.provisa / "config.yaml").read_text())
    assert (config["runtime"], config["engine"]) == ("native", "duckdb")


def test_every_file_the_staged_stack_mounts_is_there(tmp_path, release):
    """Docker creates a missing bind-mount source as an empty directory, and Trino does not start
    on an empty plugin directory: each ``./`` source the staged YAMLs name exists."""
    mac = _Mac(tmp_path)
    mac.place_beside(release)
    done = mac.launch(
        PROVISA_ENGINE="trino",
        PROVISA_OBS_MODE="docker",
        PROVISA_INSTALL_DEMO="y",
        PROVISA_DEMO_MODE="docker",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    # A tag Compose alone knows (airgap's `!reset`) reads as nothing here.
    loader = type("_Loader", (yaml.SafeLoader,), {})
    loader.add_multi_constructor("!", lambda *_args: None)
    sources = set()
    for path in mac.compose.glob("docker-compose.*.yml"):
        for service in (yaml.load(path.read_text(), Loader=loader)["services"] or {}).values():
            for volume in (service or {}).get("volumes") or []:
                text = volume if isinstance(volume, str) else str(volume.get("source"))
                text = text.replace("${PROVISA_TRINO_ETC_HOST:-./trino}", "./trino")
                if text.startswith("./"):
                    sources.add(text.split(":")[0])
    assert "./demo/files" in sources and "./trino/etc/config.properties" in sources
    missing = sorted(s for s in sources if not (mac.compose / s).exists())
    assert missing == []


def test_the_docker_observability_and_demo_join_the_stack(tmp_path, release):
    """REQ-633: scripts/provisa adds each extensions/*/docker-compose.*.yml to the stack."""
    mac = _Mac(tmp_path)
    mac.place_beside(release)
    done = mac.launch(
        PROVISA_OBS_MODE="docker", PROVISA_INSTALL_DEMO="y", PROVISA_DEMO_MODE="docker"
    )
    assert done.returncode == 0, done.stdout + done.stderr
    obs = mac.extensions / "observability/docker-compose.observability.yml"
    assert obs.read_bytes() == (_ROOT / "docker-compose.observability.yml").read_bytes()
    demo = yaml.safe_load((mac.extensions / "demo/docker-compose.demo.yml").read_text())
    # The services run the loaded images: this machine has no build context.
    assert {name: s.get("image") for name, s in demo["services"].items()} == {
        "petstore-mock": "provisa/petstore-demo:local",
        "graphql-demo": "provisa/graphql-demo:local",
    }
    assert not [name for name, s in demo["services"].items() if "build" in s]
    loaded = (tmp_path / "docker.log").read_text()
    assert "grafana.tar.gz" in loaded and "petstore.tar.gz" in loaded


def test_setting_up_again_without_docker_observability_takes_it_out_of_the_stack(tmp_path, release):
    mac = _Mac(tmp_path)
    mac.place_beside(release)
    assert mac.launch(PROVISA_OBS_MODE="docker", PROVISA_ENGINE="trino").returncode == 0
    # What the launcher does for a new setup: the sentinel and the config go, the files stay.
    (mac.provisa / ".first-launch-complete").unlink()
    (mac.provisa / "config.yaml").unlink()
    done = mac.launch(PROVISA_ENGINE="trino")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not list(mac.extensions.glob("*/*.yml"))


def test_an_upgrade_restages_the_docker_tier_once_per_release(tmp_path, release):
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino", PROVISA_OBS_MODE="docker").returncode == 0
    (tmp_path / "fetched").unlink()
    # Same release again: nothing is fetched.
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.fetched() == []
    # An older release's files, one the user edited, and an older plugin.
    extension = mac.extensions / "observability/docker-compose.observability.yml"
    for stale in (mac.compose / "docker-compose.core.yml", extension):
        stale.write_text("old")
    for stamp in (mac.compose / ".version", mac.compose / "trino/plugins/.version"):
        stamp.write_text("v9.9.8")
    (mac.compose / "trino/etc/config.properties").write_text("edited")
    (mac.compose / "trino/plugins/trino-file/old.jar").write_text("old")
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert sorted(mac.fetched()) == sorted(_TIER_FILES)
    for name, path in {
        "core": mac.compose / "docker-compose.core.yml",
        "observability": extension,
    }.items():
        assert path.read_bytes() == (_ROOT / f"docker-compose.{name}.yml").read_bytes()
    assert (mac.compose / "trino/etc/config.properties").read_text() == "edited"
    assert not (mac.compose / "trino/plugins/trino-file/old.jar").exists()
    assert _jars(mac) == _PLUGIN_DIRS


def test_the_wizard_always_offers_what_runs_on_docker():
    """The one DMG carries no compose file, so the wizard does not look for one to offer Trino."""
    sources = _ROOT / "packaging/macos/ProvisaLauncher/Sources/ProvisaLauncher"
    assert "hasContainerTier" not in "".join(p.read_text() for p in sources.rglob("*.swift"))
    view = (sources / "Views/Setup/DeploymentView.swift").read_text()
    assert ".tag(FederationEngineChoice.trino)" in view
    assert ".tag(ObsMode.docker)" in view
