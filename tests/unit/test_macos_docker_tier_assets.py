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

import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

import pytest
import yaml

from tests.unit.shell_release_double import CURL_STUB, serve_directory

_ROOT = Path(__file__).resolve().parents[2]
_TAG = "v9.9.9"
_NEXT_TAG = "v9.9.10"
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


#: The images in each release's tarballs: the Trino engine, the tier's others, a core image,
#: observability and demo.
_IMAGES = ("trino", "hive", "provisa", "grafana", "petstore")


def _images(tag: str, *names: str) -> list[str]:
    """What `docker load` is given for ``names`` of the release ``tag``, sorted."""
    return sorted(f"{name} {tag}" for name in names)


def _build_release(out: Path, tag: str) -> Path:
    """One release's assets: the real compose tree, and stand-ins for the plugins and images. Each
    image's bytes name the release, as its tarball's name in the staged directory does not."""
    subprocess.run(
        ["bash", str(_ROOT / "packaging/macos/build-compose-asset.sh"), tag, str(out)], check=True
    )
    trino, hive, provisa, grafana, petstore = (f"{name} {tag}\n".encode() for name in _IMAGES)
    _tarball(
        out / f"provisa-trino-plugins-{tag}.tar.gz",
        {f"{name}/{name}.jar": b"jar" for name in _PLUGIN_DIRS},
    )
    _tarball(out / f"provisa-trino-image-{tag}.tar.gz", {"trino.tar.gz": trino})
    _tarball(out / f"provisa-trino-tier-images-{tag}.tar.gz", {"hive.tar.gz": hive})
    _tarball(out / f"provisa-obs-images-{tag}.tar.gz", {"grafana.tar.gz": grafana})
    _tarball(out / f"provisa-demo-images-{tag}.tar.gz", {"petstore.tar.gz": petstore})
    core = f"provisa-core-image-provisa-local-arm64-{tag}.tar.gz"
    (out / core).write_bytes(provisa)
    (out / f"provisa-core-images-arm64-{tag}.sha256").write_text(
        f"{hashlib.sha256(provisa).hexdigest()}  {core}\n"
    )
    return out


@pytest.fixture(scope="module")
def release(tmp_path_factory) -> Path:
    return _build_release(tmp_path_factory.mktemp("release"), _TAG)


@pytest.fixture(scope="module")
def next_release(tmp_path_factory) -> Path:
    return _build_release(tmp_path_factory.mktemp("next-release"), _NEXT_TAG)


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
        self.version = contents / "Resources/VERSION"
        self.version.write_text(_TAG)
        (contents / "Resources/provisa-cli").write_text("#!/bin/bash\n")
        self.script = contents / "MacOS/first-launch.sh"
        # The CLI's directory is this machine's own: the copy under test installs into the test's.
        text = (_ROOT / "packaging/macos/first-launch.sh").read_text()
        assert "/usr/local/bin" in text
        self.script.write_text(text.replace("/usr/local/bin", str(bin_dir)))
        for name, body in {
            "uname": "echo arm64\n",
            # `docker load -i <file>` also logs what the file holds; docker-refuses names a file
            # whose load fails, docker-stopped a Docker that is not running.
            "docker": f'echo "$*" >> "{tmp_path}/docker.log"\n'
            f'[ ! -e "{tmp_path}/docker-stopped" ] || exit 1\n'
            'if [ "$1" = load ]; then\n'
            f'  if [ "${{3##*/}}" = "$(cat "{tmp_path}/docker-refuses" 2>/dev/null)" ]; then exit 1; fi\n'
            f'  cat "$3" >> "{tmp_path}/loaded"\n'
            "fi\n",
            "curl": f'{CURL_STUB}\ncurl "$@"\n',
        }.items():
            (bin_dir / name).write_text(f"#!/bin/bash\n{body}")
            (bin_dir / name).chmod(0o755)

    def place_beside(self, release: Path, *names: str) -> None:
        for name in names or [p.name for p in release.iterdir()]:
            (self.beside / name).write_bytes((release / name).read_bytes())

    def serve(self, release: Path, *names: str) -> None:
        for stale in (self.tmp / "served", self.tmp / "api"):
            shutil.rmtree(stale, ignore_errors=True)
        served = self.tmp / "served"
        served.mkdir()
        for name in names or [p.name for p in release.iterdir()]:
            (served / name).write_bytes((release / name).read_bytes())
        serve_directory(self.tmp / "api", _REPO, self.version.read_text(), served)

    def upgrade(self, release: Path, *names: str) -> None:
        """Put the next release's app in place of this one, its assets (``names``) downloadable."""
        self.version.write_text(_NEXT_TAG)
        self.serve(release, *names)
        self.forget()

    def forget(self) -> None:
        """Empty the logs of what was fetched and what Docker was asked."""
        for log in ("fetched", "loaded", "docker.log"):
            (self.tmp / log).unlink(missing_ok=True)

    def loaded(self) -> list[str]:
        log = self.tmp / "loaded"
        return sorted(log.read_text().splitlines()) if log.exists() else []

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


@pytest.mark.parametrize("missing", (*_TIER_FILES, f"provisa-trino-tier-images-{_TAG}.tar.gz"))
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


_EVERYTHING = {
    "PROVISA_ENGINE": "trino",
    "PROVISA_OBS_MODE": "docker",
    "PROVISA_INSTALL_DEMO": "y",
    "PROVISA_DEMO_MODE": "docker",
}


@pytest.mark.parametrize("path", ["rerun", "overwritten"])
def test_an_upgrade_loads_the_new_releases_images(tmp_path, release, next_release, path):
    """``rerun``: the script runs again on a completed install. ``overwritten``: the user chose
    Overwrite, so the launcher removed the sentinel and the config, and setup runs again over the
    old release's files."""
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(**_EVERYTHING).returncode == 0
    assert mac.loaded() == _images(_TAG, *_IMAGES)
    mac.upgrade(next_release)
    if path == "overwritten":
        (mac.provisa / ".first-launch-complete").unlink()
        (mac.provisa / "config.yaml").unlink()
    done = mac.launch(**(_EVERYTHING if path == "overwritten" else {}))
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_NEXT_TAG, *_IMAGES)
    # Docker is asked nothing else: no container, volume or image of the user's is touched.
    asked = (tmp_path / "docker.log").read_text().splitlines()
    assert {line.split()[0] for line in asked} == {"info", "load"}
    # The same release again: nothing is fetched and Docker is not used.
    mac.forget()
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert (mac.fetched(), mac.loaded()) == ([], [])
    assert not (tmp_path / "docker.log").exists()


def test_an_upgrade_loads_only_the_images_the_install_runs(tmp_path, release, next_release):
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino").returncode == 0
    mac.upgrade(next_release)
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_NEXT_TAG, "trino", "hive", "provisa")
    assert not [name for name in mac.fetched() if "-obs-" in name or "-demo-" in name]


def test_images_staged_by_a_release_that_wrote_no_version_are_replaced(
    tmp_path, release, next_release
):
    """Every install made before the staged images carried their release."""
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino").returncode == 0
    images = mac.provisa / "images"
    for stamp in images.glob(".*"):
        stamp.unlink()
    (images / "gone-in-the-next-release.tar.gz").write_text("gone\n")
    mac.upgrade(next_release)
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_NEXT_TAG, "trino", "hive", "provisa")


def test_an_images_folder_of_no_known_release_is_not_used(tmp_path, release):
    """An `images` folder beside the app carries no version: it may be an older release's."""
    mac = _Mac(tmp_path)
    mac.serve(release)
    for name in ("images", ".images"):
        (mac.beside / name).mkdir()
        (mac.beside / name / "provisa-local.tar.gz").write_text("provisa v0\n")
    done = mac.launch(PROVISA_ENGINE="trino")
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_TAG, "trino", "hive", "provisa")


def test_an_upgrade_whose_load_failed_loads_at_the_next_launch(tmp_path, release, next_release):
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino").returncode == 0
    mac.upgrade(next_release)
    (tmp_path / "docker-refuses").write_text("trino.tar.gz")
    assert mac.launch().returncode != 0
    (tmp_path / "docker-refuses").unlink()
    mac.forget()
    done = mac.launch()
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_NEXT_TAG, "trino", "hive", "provisa")
    # The images staged before the failure are this release's: they are not fetched again.
    assert mac.fetched() == []


def test_an_upgrade_with_docker_stopped_says_so_and_changes_nothing(
    tmp_path, release, next_release
):
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino").returncode == 0
    mac.upgrade(next_release)
    (tmp_path / "docker-stopped").touch()
    done = mac.launch()
    assert done.returncode == 1
    assert "Docker is installed but not running" in done.stderr
    assert mac.fetched() == []
    assert (mac.compose / ".version").read_text() == _TAG


@pytest.mark.parametrize(
    "image", ["provisa-trino-image", "provisa-trino-tier-images", "provisa-obs-images"]
)
def test_an_upgrade_that_cannot_get_an_image_stops_by_name(tmp_path, release, next_release, image):
    """Nothing is loaded and the compose files stay the old release's: the stack still starts."""
    missing = f"{image}-{_NEXT_TAG}.tar.gz"
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(PROVISA_ENGINE="trino", PROVISA_OBS_MODE="docker").returncode == 0
    mac.upgrade(next_release, *(p.name for p in next_release.iterdir() if p.name != missing))
    done = mac.launch()
    assert done.returncode == 1
    assert f"Place {missing} beside the installer" in done.stderr
    assert mac.loaded() == []
    assert (mac.compose / ".version").read_text() == _TAG


#: What the app gives the script when the user answers Keep Current: SetupConfig's defaults, whatever
#: the install they keep chose (Models/SetupConfig.swift, ``environment``).
_KEEP_CURRENT = {
    "PROVISA_WORKERS": "0",
    "PROVISA_HOSTNAME": "localhost",
    "PROVISA_UI_PORT": "3000",
    "PROVISA_API_PORT": "8000",
    "PROVISA_FLIGHT_PORT": "8815",
    "PROVISA_ENGINE": "duckdb",
    "PROVISA_OBS_MODE": "none",
    "PROVISA_INSTALL_DEMO": "n",
    "PROVISA_DEMO_MODE": "native",
    "PROVISA_DQ_CHECKER": "none",
}


def _keep_current(mac: _Mac) -> subprocess.CompletedProcess:
    return mac.launch(PROVISA_INSTALL_DIR=str(mac.provisa), **_KEEP_CURRENT)


@pytest.mark.parametrize("names_its_runtime", [True, False])
def test_keep_current_loads_the_new_images_and_leaves_the_config_as_it_is(
    tmp_path, release, next_release, names_its_runtime
):
    """A config with no ``runtime:`` is an earlier release's, and scripts/provisa runs it on Docker."""
    mac = _Mac(tmp_path)
    mac.serve(release)
    assert mac.launch(**_EVERYTHING).returncode == 0
    config = mac.provisa / "config.yaml"
    text = config.read_text().replace("ui_port: 3000", "ui_port: 3456   # mine")
    if not names_its_runtime:
        text = text.replace("runtime: docker\n", "")
    config.write_text(text)
    kept = config.read_bytes()
    mac.upgrade(next_release)
    done = _keep_current(mac)
    assert done.returncode == 0, done.stdout + done.stderr
    assert mac.loaded() == _images(_NEXT_TAG, *_IMAGES)
    assert (mac.compose / ".version").read_text() == _NEXT_TAG
    assert config.read_bytes() == kept


def _native_runtime(mac: _Mac) -> Path:
    """The Python runtime beside the installer. It logs what it is asked, and ``pip-refuses`` makes
    its pip fail."""
    python = mac.beside / "runtime/bin/python3"
    python.parent.mkdir(parents=True)
    log = mac.tmp / "python.log"
    python.write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" | tail -n 1 >> "{log}"\n'
        'case "$*" in\n'
        "  *importlib.metadata*) echo checker-package ;;\n"
        f'  *"pip install"*) [ ! -e "{mac.tmp}/pip-refuses" ] || exit 1 ;;\n'
        "esac\n"
    )
    python.chmod(0o755)
    return log


def test_keep_current_keeps_the_data_quality_checker_the_config_names(tmp_path):
    """The runtime is replaced, and the checker was installed in the old one."""
    mac = _Mac(tmp_path)
    log = _native_runtime(mac)
    assert mac.launch(PROVISA_DQ_CHECKER="gx").returncode == 0
    kept = (mac.provisa / "config.yaml").read_bytes()
    mac.version.write_text(_NEXT_TAG)
    log.unlink()
    (tmp_path / "pip-refuses").touch()
    assert _keep_current(mac).returncode == 1
    # The install that failed is tried again at the next launch, not taken as done.
    (tmp_path / "pip-refuses").unlink()
    log.unlink()
    done = _keep_current(mac)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "-m pip install --quiet checker-package" in log.read_text()
    assert (mac.provisa / "venv/.runtime-version").read_text() == _NEXT_TAG
    assert (mac.provisa / "config.yaml").read_bytes() == kept


def _server(mac: _Mac, signal: str, stopped: Path) -> subprocess.Popen:
    """A server of the native tier: its command is in the install's runtime. Told to end, it takes a
    second, and writes ``stopped`` if its runtime is still there."""
    venv = mac.provisa / "venv"
    (venv / "old-release").touch()
    ready = mac.tmp / f"{stopped.name}-ready"
    body = (
        f'trap \'sleep 1; [ -e "{venv}/old-release" ] && touch "{stopped}"; exit 0\' {signal}\n'
        f'touch "{ready}"\n'
        "while :; do sleep 0.1; done\n"
    )
    server = subprocess.Popen([f"{venv}/bin/python3", "-c", body], executable="/bin/bash")
    while not ready.exists():
        assert server.poll() is None
        time.sleep(0.01)
    return server


def test_an_upgrade_stops_the_old_releases_servers_before_replacing_their_runtime(tmp_path):
    """`provisa start` leaves servers that are running, and the control plane's PostgreSQL outlives
    `provisa stop`, so the old release's would go on running, over a runtime that is gone."""
    mac = _Mac(tmp_path)
    _native_runtime(mac)
    assert mac.launch().returncode == 0
    stopped = [tmp_path / "api-stopped", tmp_path / "postgres-stopped"]
    api, postgres = servers = [_server(mac, "TERM", stopped[0]), _server(mac, "INT", stopped[1])]
    try:
        (mac.provisa / "native/control-pg").mkdir(parents=True)
        (mac.provisa / ".native.pid").write_text(f"{api.pid}\n")
        (mac.provisa / "native/control-pg/postmaster.pid").write_text(
            f"{postgres.pid}\n{mac.provisa}/native/control-pg\n1790000000\n5432\n"
        )
        # The same release: they go on running.
        assert _keep_current(mac).returncode == 0
        assert [server.poll() for server in servers] == [None, None]
        mac.version.write_text(_NEXT_TAG)
        done = _keep_current(mac)
        assert done.returncode == 0, done.stdout + done.stderr
        assert [path.exists() for path in stopped] == [True, True]
        assert not (mac.provisa / ".native.pid").exists()
    finally:
        for server in servers:
            server.kill()
            server.wait()


def test_an_upgrade_leaves_a_program_that_took_a_servers_number(tmp_path):
    """The pid files outlive a restart of the Mac, and their numbers are then other programs'."""
    mac = _Mac(tmp_path)
    _native_runtime(mac)
    assert mac.launch().returncode == 0
    with subprocess.Popen(["sleep", "60"]) as other:
        try:
            (mac.provisa / ".native.pid").write_text(f"{other.pid} {other.pid}\n")
            (mac.provisa / "native/control-pg").mkdir(parents=True)
            (mac.provisa / "native/control-pg/postmaster.pid").write_text(f"{other.pid}\n")
            mac.version.write_text(_NEXT_TAG)
            done = _keep_current(mac)
            assert done.returncode == 0, done.stdout + done.stderr
            assert other.poll() is None
        finally:
            other.kill()


def test_the_cli_is_installed_again_only_when_it_changed(tmp_path):
    """Installing it asks for an administrator's password where /usr/local/bin is root's."""
    mac = _Mac(tmp_path)
    _native_runtime(mac)
    assert mac.launch().returncode == 0
    cli = tmp_path / "bin/provisa"
    os.utime(cli, (1, 1))
    assert _keep_current(mac).returncode == 0
    assert cli.stat().st_mtime == 1
    (mac.beside / "Provisa.app/Contents/Resources/provisa-cli").write_text("#!/bin/bash\n# new\n")
    assert _keep_current(mac).returncode == 0
    assert cli.read_text() == "#!/bin/bash\n# new\n"
    assert os.access(cli, os.X_OK)


_APP_DELEGATE = _ROOT / "packaging/macos/ProvisaLauncher/Sources/ProvisaLauncher/AppDelegate.swift"


def _swift_block(text: str, start: str) -> str:
    """The braced block that follows ``start``."""
    begin = text.index("{", text.index(start) + len(start) - 1)
    depth = 0
    for i in range(begin, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[begin : i + 1]
    raise AssertionError(f"{start} is not closed")


def test_both_answers_about_an_earlier_releases_config_run_the_script():
    text = _APP_DELEGATE.read_text()
    prompt = _swift_block(text, "func promptStaleConfig(")
    overwrite, keep = prompt.split("} else {")
    assert "showSetupWizard()" in overwrite and "removeItem(at: Self.configFile)" in overwrite
    assert "updateKeepingConfig(release: new)" in keep
    assert "removeItem" not in keep and "activateMenuBar" not in keep
    update = _swift_block(text, "final class KeepCurrentUpdate")
    assert "runner.run(config: config, state: script)" in update
    # The install being kept, wherever it is: another directory would get a new setup.
    assert "config.installDir = installDir" in update
    assert "KeepCurrentUpdate(installDir: Self.installBase, release: release)" in text
    for changes_a_file in ("removeItem", "configFile", "config.yaml"):
        assert changes_a_file not in update


def test_the_app_shows_that_keep_current_is_working_and_why_it_stopped():
    text = _APP_DELEGATE.read_text()
    view = _swift_block(text, "struct KeepCurrentView")
    assert "ProgressView()" in view
    failed = view[view.index("case .failed(let reason):") : view.index("case .updating, ")]
    assert "Text(reason)" in failed
    assert 'Button("Try Again"' in failed and 'Button("Continue Anyway"' in failed
    # The new images run only once the stack is started again, and a start that fails is shown.
    update = _swift_block(text, "final class KeepCurrentUpdate")
    assert '["start"]' in update
    assert "try?" not in update


def test_the_app_records_the_release_only_when_its_upgrade_succeeded():
    """The release is kept in the sentinel: a new setup makes that file again, empty."""
    text = _APP_DELEGATE.read_text()
    update = _swift_block(text, "final class KeepCurrentUpdate")
    assert update.count("InstalledRelease.record(") == 1
    started = _swift_block(update, "func started(status: Int32, log: URL)")
    succeeded = _swift_block(started, "if status == 0")
    recorded = succeeded.index("try InstalledRelease.record(release, in: installDir)")
    assert recorded < succeeded.index("phase = .done") < succeeded.index("onDone()")
    # A release that could not be recorded would be asked about again with nothing said.
    assert "phase = .failed(" in _swift_block(succeeded, "catch")


def test_a_launch_that_asks_nothing_starts_nothing():
    text = _APP_DELEGATE.read_text()
    launched = _swift_block(text, "func applicationDidFinishLaunching(")
    asks = "if let (old, new) = InstalledRelease.toUpgrade(in: Self.installBase, bundle: bundleVersion())"
    assert "promptStaleConfig(old: old, new: new)" in _swift_block(launched, asks)
    after = launched[launched.index(asks) :]
    assert _swift_block(after, "} else").split() == ["{", "activateMenuBar()", "}"]
    # The menu bar starts Provisa only when its Start is chosen.
    menu = _swift_block(text, "private func activateMenuBar()")
    assert re.findall(r".*\.start\(\).*", menu) == ["                onStart: { service.start() },"]


def test_setting_up_again_forgets_the_release_the_install_was_upgraded_to(tmp_path):
    """The new config names the release, and an older one left in the sentinel would be believed."""
    mac = _Mac(tmp_path)
    _native_runtime(mac)
    assert mac.launch().returncode == 0
    sentinel = mac.provisa / ".first-launch-complete"
    assert sentinel.read_text() == ""
    sentinel.write_text("v9.9.8")
    # The script leaves the record to the app, which knows whether Provisa then started.
    assert _keep_current(mac).returncode == 0
    assert sentinel.read_text() == "v9.9.8"
    prompt = _swift_block(_APP_DELEGATE.read_text(), "func promptStaleConfig(")
    overwrite = prompt.split("} else {")[0]
    assert "removeItem(at: Self.sentinel)" in overwrite
    sentinel.unlink()
    (mac.provisa / "config.yaml").unlink()
    mac.version.write_text(_NEXT_TAG)
    assert mac.launch().returncode == 0
    assert sentinel.read_text() == ""
    assert yaml.safe_load((mac.provisa / "config.yaml").read_text())["version"] == _NEXT_TAG


def test_the_app_gives_the_script_a_path_that_holds_docker():
    """An app opened from Finder has only the system directories on its PATH."""
    text = _APP_DELEGATE.read_text()
    assert "Self.addToolDirectoriesToPath()" in _swift_block(
        text, "func applicationDidFinishLaunching("
    )
    added = _swift_block(text, "static func addToolDirectoriesToPath()")
    for directory in ("/usr/local/bin", "/opt/homebrew/bin", ".docker/bin"):
        assert directory in added


def test_the_wizard_always_offers_what_runs_on_docker():
    """The one DMG carries no compose file, so the wizard does not look for one to offer Trino."""
    sources = _ROOT / "packaging/macos/ProvisaLauncher/Sources/ProvisaLauncher"
    assert "hasContainerTier" not in "".join(p.read_text() for p in sources.rglob("*.swift"))
    view = (sources / "Views/Setup/DeploymentView.swift").read_text()
    assert ".tag(FederationEngineChoice.trino)" in view
    assert ".tag(ObsMode.docker)" in view


#: What stands in for the release's runner: `docker save` writes the saved image's name.
_RUNNER_DOCKER = """#!/bin/bash
if [ "$1" = save ]; then echo "${!#}"; fi
"""


def _image_assets(work: Path, out: Path) -> None:
    """Every arm64 image asset of a release, as release-prebuilt.yml's own steps make them: each
    saved image's bytes are its name."""
    action = (_ROOT / ".github/actions/release-metadata/action.yml").read_text()
    names = dict(re.findall(r'echo "(\w+)=([^"$]*\$\{TAG\}[^"]*)"', action))

    def resolve(text: str) -> str:
        text = re.sub(
            r"\$\{\{ needs\.metadata\.outputs\.(\w+) \}\}",
            lambda m: names[m[1]].replace("${TAG}", _TAG),
            text,
        )
        return text.replace("${{ inputs.version }}", _TAG)

    bin_dir = work / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "docker").write_text(_RUNNER_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    workflow = yaml.safe_load((_ROOT / ".github/workflows/release-prebuilt.yml").read_text())
    for job, body in workflow["jobs"].items():
        if not job.startswith(("pull-images-", "package-")) or job.endswith("-amd64"):
            continue
        if job == "package-plugins":
            continue  # no image
        runner = work / job
        runner.mkdir()
        (runner / "scripts").symlink_to(_ROOT / "scripts")
        for step in body["steps"]:
            given = {k: resolve(str(v)) for k, v in step.get("with", {}).items()}
            uses = step.get("uses", "")
            if given.get("name") == "provisa-duckdb-ext-wheels":
                continue  # what the app image is built from, not an image
            if uses.startswith("actions/download-artifact"):
                shutil.copytree(work / "artifacts" / given["name"], runner / given["path"])
            elif uses.startswith("actions/upload-artifact") and (runner / given["path"]).is_dir():
                shutil.copytree(
                    runner / given["path"],
                    work / "artifacts" / given["name"],
                )
            elif uses.endswith("/attach-release-assets"):
                [*built] = runner.glob(given["files"])
                assert built, (job, given["files"])
                for path in built:
                    shutil.copy(path, out)
            elif re.search(
                r"^\s*(docker save|tar -czf|bash scripts/ci/)", step.get("run", ""), re.M
            ):
                done = subprocess.run(
                    ["bash", "-e", "-c", resolve(step["run"])],
                    cwd=runner,
                    env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
                    capture_output=True,
                    text=True,
                )
                assert done.returncode == 0, (job, done.stdout + done.stderr)


def _tagged(image: str) -> str:
    """The name Docker finds a loaded image by: no digest, and a tag."""
    name = image.split("@")[0]
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _images_run(compose: Path, *extensions: str) -> set[str]:
    """The image of every service the staged compose files start, merged in the order
    scripts/provisa passes them."""
    loader = type("_Loader", (yaml.SafeLoader,), {})
    loader.add_multi_constructor("!", lambda *_args: None)
    images: dict[str, str | None] = {}
    for name in ("core", "app", "trino-internal-tls", "airgap", *extensions):
        text = (compose / f"docker-compose.{name}.yml").read_text()
        for service, body in (yaml.load(text, Loader=loader).get("services") or {}).items():
            images[service] = (body or {}).get("image") or images.get(service)
    unnamed = [service for service, image in images.items() if image is None]
    assert unnamed == []
    return {_tagged(str(image)) for image in images.values()}


@pytest.mark.parametrize(
    ("choices", "extensions"),
    [
        ({"PROVISA_ENGINE": "trino"}, ()),
        (
            {
                "PROVISA_ENGINE": "trino",
                "PROVISA_OBS_MODE": "docker",
                "PROVISA_INSTALL_DEMO": "y",
                "PROVISA_DEMO_MODE": "docker",
            },
            ("observability", "demo"),
        ),
    ],
    ids=["trino", "trino-observability-demo"],
)
def test_first_launch_loads_every_image_the_stack_runs_with_no_network(
    tmp_path, release, choices, extensions
):
    """The assets are the release's own (release-prebuilt.yml's steps), put beside the installer.
    An image in none of those first launch takes would be pulled by `docker compose up`."""
    mac = _Mac(tmp_path)
    mac.place_beside(release, *_TIER_FILES)
    _image_assets(tmp_path / "runner", mac.beside)
    done = mac.launch(**choices)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (tmp_path / "fetched").exists()
    loaded = gzip.decompress((tmp_path / "loaded").read_bytes()).decode().split()
    assert sorted(_images_run(mac.compose, *extensions) - set(loaded)) == []
    # Each image is in one asset.
    assert sorted(loaded) == sorted(set(loaded))
