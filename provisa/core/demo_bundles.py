# Copyright (c) 2026 Kenneth Stott
# Canary: 548a51a1-b128-4c56-91f2-f54d32ee6e13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A named demo's bundle: built once, published to a registry, pulled by whoever runs the demo
(REQ-2049).

A bundle is one demo, as its build left it: the demo's directory (config.yaml, demo.yaml, its tour
and example queries), what its seeder wrote (logs/), its data stores' dumps (dump/) and the seed
the sandbox tier lands its template from (seeded/). It is published as an OCI artifact in the one
repository every demo shares -- ``<registry>/provisa-demos``, so its visibility is set once --
tagged ``<name>-<version>``. A version is never published twice.

A server runs only the bundles built for the code it runs (REQ-2006, amended 2026-12-05): its build
carries the one version of each demo it pins (``demo-bundle-pins.yaml``, stamped beside the code by
``scripts/demo_bundle.py pin``), and a pull naming no version fetches that one. Nothing resolves the
most recent build: a newer bundle reaches a server only with the code that pins it.

The artifact's config blob is the bundle's manifest (``BundleManifest``): the demo, the version,
the commit it was built from and the oldest Provisa that runs it. Its one layer is the bundle, a
gzipped tar. A bundle that needs a newer Provisa than the one pulling it is refused by name before
its layer is fetched.

Only the OCI distribution API is spoken, over httpx, so neither a deployment nor a solution
engineer's machine needs a registry client installed. A registry that answers 401 names the token
service to ask (``WWW-Authenticate: Bearer``); an anonymous token pulls a public repository, and a
push passes the publisher's credentials to that service.
"""

# Requirements: REQ-2049, REQ-2006

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

ARTIFACT_TYPE = "application/vnd.provisa.demo-bundle.v1"
CONFIG_TYPE = "application/vnd.provisa.demo-bundle.manifest.v1+json"
LAYER_TYPE = "application/vnd.provisa.demo-bundle.layer.v1.tar+gzip"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
MANIFEST_FILE = "bundle.json"

# What a bundle leaves out of its demo's directory: the seeder's own marker volume.
_LEFT_OUT = ("data",)
# A version tag: the build's UTC minute and commit (202610141530-1a2b3c4d5).
_VERSION = re.compile(r"^\d{12}-[0-9a-f]{7,40}$")
# The release versions Provisa is published under (0.1.0, 0.1.0a483, 0.1.0rc1).
_PROVISA_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}


class BundleError(Exception):
    """A bundle could not be published or pulled; the message names why."""


class OldDemoFormat(BundleError):
    """The bundle is in an older demo format than this Provisa reads."""

    def __init__(self, manifest: "BundleManifest") -> None:
        super().__init__(
            f"demo {manifest.demo} {manifest.version} is in demo format {manifest.format}; this "
            f"Provisa reads format {DEMO_FORMAT}: serve the bundle this build pins"
        )
        self.manifest = manifest


class NeedsNewerProvisa(BundleError):
    """The bundle needs a newer Provisa than the one pulling it."""

    def __init__(self, manifest: BundleManifest, running: str) -> None:
        super().__init__(
            f"demo {manifest.demo} {manifest.version} needs Provisa {manifest.requires_provisa} "
            f"or newer; this is Provisa {running}"
        )
        self.manifest = manifest
        self.running = running


class NewerDemoFormat(BundleError):
    """The bundle is in a newer demo format than this Provisa reads: it needs a newer Provisa.

    The format travels with the code that reads it, so this refuses where requires_provisa cannot:
    a build that is no release (a checkout, an app image, a tree deployed over one) reports the
    unstamped version in pyproject.toml, which every alpha's requires_provisa is older than."""

    def __init__(self, manifest: BundleManifest) -> None:
        super().__init__(
            f"demo {manifest.demo} {manifest.version} is in demo format {manifest.format}; this "
            f"Provisa reads format {DEMO_FORMAT}: it needs a newer Provisa"
        )
        self.manifest = manifest


#: The demo format this Provisa reads: bumped whenever a demo's files gain something a reader
#: requires. 2: tour.yaml names its ``landing`` (REQ-2010, the tour's "Where next?"). 3: code
#: exports take ``inputs`` (REQ-2100) and roles name ``parents`` (REQ-2155); a demo using either
#: also sets requires_provisa to the release carrying it. A release older than that refuses it by
#: requires_provisa; any build reading an older format (a checkout or app image, whose version is
#: the unstamped one) refuses it by its format (NewerDemoFormat). 4: a role holds what it lists of
#: what its parents hold (REQ-2155), so a role lists every right it holds and a bundle of an older
#: format would lose rights or be refused at load: it is refused here by name (OldDemoFormat).
DEMO_FORMAT = 4


@dataclass(frozen=True)
class BundleManifest:
    demo: str
    version: str
    commit: str
    requires_provisa: str
    #: The demo format the bundle was built in (DEMO_FORMAT when it was built).
    format: int = DEMO_FORMAT

    @classmethod
    def read(cls, data: dict) -> BundleManifest:
        missing = [f for f in ("demo", "version", "commit", "requires_provisa") if f not in data]
        if missing:
            raise BundleError(f"the bundle manifest has no {', '.join(missing)}")
        # A manifest naming no format was written before formats were versioned: format 1, the
        # one before DEMO_FORMAT 2 (REQ-2049) -- so such a bundle is refused, not read.
        return cls(
            data["demo"],
            data["version"],
            data["commit"],
            data["requires_provisa"],
            data.get("format", 1),
        )


def seeding_run() -> bool:
    """Whether this process is a bundle build's seeding run (``PROVISA_DEMO_SEED_EXPORT=true``,
    scripts/demo_bundle.py): a throwaway sandbox tier that lands each demo's template from the
    demo's own sources and writes the seed. It serves no organization but the demos'."""
    import os

    value = os.environ.get("PROVISA_DEMO_SEED_EXPORT", "false")
    if value not in ("true", "false"):
        raise ValueError(f"PROVISA_DEMO_SEED_EXPORT must be true or false, got {value!r}")
    return value == "true"


def provisa_version_key(version: str) -> tuple[int, int, int, int, int]:
    """``version`` ordered as PEP 440 orders a release and its pre-releases."""
    match = _PROVISA_VERSION.match(version)
    if match is None:
        raise BundleError(f"{version!r} is not a Provisa release version")
    major, minor, patch, pre, number = match.groups()
    stage, step = (_PRE_RANK[pre], int(number)) if pre else (3, 0)
    return (int(major), int(minor), int(patch), stage, step)


def running_provisa() -> str:
    from importlib.metadata import version

    return version("provisa")


def check_runs_here(manifest: BundleManifest, running: str) -> None:
    """Refuse, by name, a bundle that needs a newer Provisa than ``running`` -- by its
    requires_provisa, or by a newer demo format than this Provisa reads -- or one in an older demo
    format than this Provisa reads."""
    if provisa_version_key(running) < provisa_version_key(manifest.requires_provisa):
        raise NeedsNewerProvisa(manifest, running)
    if manifest.format > DEMO_FORMAT:
        raise NewerDemoFormat(manifest)
    if manifest.format < DEMO_FORMAT:
        raise OldDemoFormat(manifest)


def check_directory(directory: Path) -> None:
    """Refuse, by name, a demo directory that is a bundle (it has a bundle.json) this Provisa
    cannot read -- at load, rather than failing each request that reads it. A checkout's demo
    directory is no bundle: it is the current format by being the source."""
    record = directory / MANIFEST_FILE
    if record.is_file():
        check_runs_here(BundleManifest.read(json.loads(record.read_text())), running_provisa())


def link_declared(directory: Path, beside: Path) -> None:
    """Link into ``beside`` what the config in ``directory`` declares beside it: its replica rows
    (REQ-2089), its code archives (REQ-2101) and its secrets (REQ-2095). Each is read from the
    directory of the config served, so a copy of the config served from elsewhere (the bundle
    build's answering config, a test server's) is given them where it is."""
    from provisa.codesource.declared_code import CODE_DIRECTORY
    from provisa.core.demo_secrets import FILE as SECRETS_FILE
    from provisa.federation.declared_replica_rows import ROWS_DIR

    for folder in (ROWS_DIR, CODE_DIRECTORY):
        if (directory / folder).is_dir():
            (beside / folder).symlink_to((directory / folder).resolve(), target_is_directory=True)
    if (directory / SECRETS_FILE).is_file():
        (beside / SECRETS_FILE).symlink_to((directory / SECRETS_FILE).resolve())


#: Where the project publishes its demos (demo-bundles.yml): what ``start-ui-install.sh --demo``
#: and a deployment's sandbox tier pull from unless told another registry (a test's own).
PUBLISHED_AT = "https://ghcr.io/simpleishard-llc"
#: The one repository every demo's bundles are published to.
REPOSITORY = "provisa-demos"


def tag_of(name: str, version: str) -> str:
    """The tag demo ``name``'s bundle ``version`` is published under."""
    return f"{name}-{version}"


# -- the versions a build pins (REQ-2006, amended 2026-12-05) -------------------------------------

#: The file a build carries beside its code naming, for each demo it serves as a bundle, the one
#: version built for that code: ``<demo>: <version>``. Stamped by ``scripts/demo_bundle.py pin``
#: (scripts/deploy-cloud.sh stamps it into the tree it deploys); staged under provisa/_config, so a
#: checkout carries none until one is stamped.
PINS_FILE = Path(__file__).resolve().parents[1] / "_config" / "demo-bundle-pins.yaml"
#: The variable naming a pins file in place of the build's own: a test instance, whose tier and
#: sync run from a checkout that carries none, names the file its test writes.
PINS_ENV = "PROVISA_DEMO_BUNDLE_PINS"


def pins_file() -> Path:
    """The pins file this process reads: ``$PROVISA_DEMO_BUNDLE_PINS`` when the deployment names
    one, else the build's own (``PINS_FILE``)."""
    import os

    # REQ-2006: the named file replaces the build's own wholly; a missing one is refused by name
    # (read_pins), never answered from the other.
    configured = os.environ.get(PINS_ENV)
    return Path(configured) if configured else PINS_FILE


def read_pins(path: Path) -> dict[str, str]:
    """The versions ``path`` pins, by demo; refused by name when it is missing or malformed."""
    import yaml

    if not path.is_file():
        raise BundleError(f"this build pins no demo bundles: {path} is missing")
    data = yaml.safe_load(path.read_text())
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise BundleError(f"{path} is not a mapping of demo to bundle version")
    for name, version in data.items():
        if not isinstance(name, str) or not isinstance(version, str) or not _VERSION.match(version):
            raise BundleError(f"{path}: {name!r}: {version!r} is not a bundle version")
    return dict(data)


def write_pins(path: Path, pins: dict[str, str]) -> None:
    """Write ``pins`` (demo -> version) as the pins file ``path``."""
    import yaml

    for name, version in pins.items():
        if not _VERSION.match(version):
            raise BundleError(f"demo {name}: {version!r} is not a bundle version")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(dict(sorted(pins.items())), default_flow_style=False))


def pinned_version(name: str) -> str:
    """The version of demo ``name`` this build pins; refused by name when it pins none."""
    path = pins_file()
    pins = read_pins(path)
    if name not in pins:
        raise BundleError(f"demo {name}: this build pins no bundle of it ({path})")
    return pins[name]


# -- packing ------------------------------------------------------------------------------------


def pack(directory: Path, manifest: BundleManifest) -> bytes:
    """The bundle of ``directory`` (a built demo), as a gzipped tar, with ``manifest`` in it.
    Byte-for-byte the same for the same files: names sorted, times and owners cleared."""
    if not _VERSION.match(manifest.version):
        raise BundleError(f"{manifest.version!r} is not a bundle version (<UTC minute>-<commit>)")
    files = sorted(
        p
        for p in directory.rglob("*")
        if p.is_file() and p.relative_to(directory).parts[0] not in _LEFT_OUT
    )
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in files:
            _add(tar, str(path.relative_to(directory)), path.read_bytes(), path.stat().st_mode)
        _add(tar, MANIFEST_FILE, _manifest_bytes(manifest), 0o644)
    return gzip.compress(raw.getvalue(), mtime=0)


def _add(tar: tarfile.TarFile, name: str, data: bytes, mode: int) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode & 0o755
    tar.addfile(info, io.BytesIO(data))


def _manifest_bytes(manifest: BundleManifest) -> bytes:
    return json.dumps(asdict(manifest), indent=2, sort_keys=True).encode() + b"\n"


def unpack(blob: bytes, target: Path) -> None:
    """Write the bundle ``blob`` into ``target``, which must not exist. A member that is not a
    plain file or directory, or whose path leaves ``target``, refuses the whole bundle."""
    if target.exists():
        raise BundleError(f"{target} exists; a bundle is unpacked into a new directory")
    staging = target.with_name(f".{target.name}.unpacking")
    if staging.exists():
        raise BundleError(f"{staging} exists: an earlier unpack was interrupted; remove it")
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(blob)), mode="r") as tar:
        members = tar.getmembers()
        for member in members:
            if not (member.isfile() or member.isdir()):
                raise BundleError(f"the bundle holds {member.name!r}, which is not a file")
        tar.extractall(staging, members=members, filter="data")
    staging.rename(target)


# -- the registry -------------------------------------------------------------------------------


class Registry:
    """One registry namespace, e.g. ``https://ghcr.io/simpleishard-llc``. ``credentials`` (user, token)
    are passed to its token service when pushing."""

    def __init__(
        self,
        base: str,
        credentials: tuple[str, str] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        match = re.match(r"^(https?://[^/]+)/([a-z0-9._/-]+)$", base.rstrip("/"))
        if match is None:
            raise BundleError(f"{base!r} is not a registry namespace (https://host/namespace)")
        self.origin, self.namespace = match.groups()
        self.credentials = credentials
        self.client = client or httpx.Client(timeout=120, follow_redirects=True)
        self._tokens: dict[str, str] = {}

    def _url(self, path: str) -> str:
        return f"{self.origin}/v2/{self.namespace}/{REPOSITORY}/{path}"

    def _request(self, method: str, url: str, scope: str, **kw) -> httpx.Response:
        headers = dict(kw.pop("headers", {}))
        if scope in self._tokens:
            headers["Authorization"] = f"Bearer {self._tokens[scope]}"
        response = self.client.request(method, url, headers=headers, **kw)
        if response.status_code != 401 or scope in self._tokens:
            return response
        self._tokens[scope] = self._token(response.headers.get("www-authenticate", ""), scope)
        headers["Authorization"] = f"Bearer {self._tokens[scope]}"
        return self.client.request(method, url, headers=headers, **kw)

    def _token(self, challenge: str, scope: str) -> str:
        fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        if not challenge.lower().startswith("bearer ") or "realm" not in fields:
            raise BundleError(
                f"{self.origin} asked for credentials it does not name: {challenge!r}"
            )
        params = {"scope": scope}
        if "service" in fields:
            params["service"] = fields["service"]
        auth = httpx.BasicAuth(*self.credentials) if self.credentials else None
        response = self.client.get(fields["realm"], params=params, auth=auth)
        _ok(response, f"a token for {scope}")
        body = response.json()
        return body.get("token") or body["access_token"]

    def _scope(self, actions: str) -> str:
        return f"repository:{self.namespace}/{REPOSITORY}:{actions}"

    # pulling

    def resolve(self, name: str, tag: str) -> tuple[str, dict]:
        """The digest and manifest ``tag`` of demo ``name`` names."""
        response = self._request(
            "GET",
            self._url(f"manifests/{tag_of(name, tag)}"),
            self._scope("pull"),
            headers={"Accept": MANIFEST_TYPE},
        )
        if response.status_code == 404:
            raise BundleError(
                f"demo {name} has no bundle {tag!r} at {self.origin}/{self.namespace}"
            )
        _ok(response, f"demo {name} bundle {tag}")
        manifest = response.json()
        if manifest.get("artifactType") != ARTIFACT_TYPE:
            raise BundleError(f"demo {name} {tag} is not a demo bundle")
        return response.headers["docker-content-digest"], manifest

    def _blob(self, name: str, descriptor: dict) -> bytes:
        response = self._request(
            "GET", self._url(f"blobs/{descriptor['digest']}"), self._scope("pull")
        )
        _ok(response, f"demo {name} blob {descriptor['digest']}")
        if _digest(response.content) != descriptor["digest"]:
            raise BundleError(f"demo {name} blob {descriptor['digest']} does not match its digest")
        return response.content

    def manifest_of(self, name: str, oci_manifest: dict) -> BundleManifest:
        return BundleManifest.read(json.loads(self._blob(name, oci_manifest["config"])))

    def versions(self, name: str) -> list[str]:
        """Every version of demo ``name`` published, from the repository's tag list."""
        prefix = f"{name}-"
        url: str | None = self._url("tags/list?n=1000")
        found: list[str] = []
        while url is not None:
            response = self._request("GET", url, self._scope("pull"))
            _ok(response, f"the tags of {self.origin}/{self.namespace}/{REPOSITORY}")
            for tag in response.json().get("tags") or []:
                version = tag[len(prefix) :] if tag.startswith(prefix) else ""
                if _VERSION.match(version):
                    found.append(version)
            # The next page, when the registry pages the list (OCI distribution: a Link header).
            next_page = response.links.get("next", {}).get("url")
            url = str(httpx.URL(self.origin).join(next_page)) if next_page else None
        return sorted(found)

    def pull(self, name: str, tag: str, target: Path, running: str) -> BundleManifest:
        """Pull demo ``name``'s bundle ``tag`` into the new directory ``target``; refused before
        its layer is fetched when it needs a newer Provisa than ``running``."""
        _resolved, oci_manifest = self.resolve(name, tag)
        manifest = self.manifest_of(name, oci_manifest)
        if manifest.demo != name:
            raise BundleError(f"the bundle at {name} {tag} is demo {manifest.demo}'s")
        check_runs_here(manifest, running)
        (layer,) = oci_manifest["layers"]
        unpack(self._blob(name, layer), target)
        return manifest

    # pushing

    def exists(self, name: str, tag: str) -> bool:
        response = self._request(
            "HEAD",
            self._url(f"manifests/{tag_of(name, tag)}"),
            self._scope("pull"),
            headers={"Accept": MANIFEST_TYPE},
        )
        if response.status_code == 404:
            return False
        _ok(response, f"demo {name} bundle {tag}")
        return True

    def _put_blob(self, name: str, data: bytes) -> dict:
        digest = _digest(data)
        scope = self._scope("pull,push")
        started = self._request("POST", self._url("blobs/uploads/"), scope)
        _ok(started, f"an upload to demo {name}")
        location = httpx.URL(self.origin).join(started.headers["location"])
        done = self._request(
            "PUT",
            str(location.copy_merge_params({"digest": digest})),
            scope,
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        _ok(done, f"blob {digest} of demo {name}")
        return {"digest": digest, "size": len(data)}

    def push(self, manifest: BundleManifest, bundle: bytes) -> str:
        """Publish ``bundle`` as demo ``manifest.demo``'s version ``manifest.version``. A version
        already published is refused: a version names one bundle forever."""
        name = manifest.demo
        if self.exists(name, manifest.version):
            raise BundleError(f"demo {name} {manifest.version} is published already")
        config = {**self._put_blob(name, _manifest_bytes(manifest)), "mediaType": CONFIG_TYPE}
        layer = {
            **self._put_blob(name, bundle),
            "mediaType": LAYER_TYPE,
            "annotations": {"org.opencontainers.image.title": f"{name}-{manifest.version}.tar.gz"},
        }
        body = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": MANIFEST_TYPE,
                "artifactType": ARTIFACT_TYPE,
                "config": config,
                "layers": [layer],
                "annotations": {
                    "org.opencontainers.image.version": manifest.version,
                    "org.opencontainers.image.revision": manifest.commit,
                },
            },
            sort_keys=True,
        ).encode()
        put = self._request(
            "PUT",
            self._url(f"manifests/{tag_of(name, manifest.version)}"),
            self._scope("pull,push"),
            content=body,
            headers={"Content-Type": MANIFEST_TYPE},
        )
        _ok(put, f"demo {name} tag {manifest.version}")
        return _digest(body)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _ok(response: httpx.Response, what: str) -> None:
    if response.status_code >= 300:
        raise BundleError(f"{what}: HTTP {response.status_code} {response.text[:300]}")


# -- where a deployment's demos are (REQ-2049) ----------------------------------------------------
#
# A deployment offering demos as bundles (the sandbox tier) names them in PROVISA_DEMO_BUNDLES. The
# node pulls each bundle (scripts/demo_stores_sync.sh) and marks its version offered
# (<name>/pulled); it starts the demo's stores only once the tier has asked for the demo since the
# node started (<name>/requested, which the node clears when it starts, with <name>/ready): its
# data is loaded into the node's shared stores, its stores.env written (where its stores are, and
# the names of its data), and the version marked ready (<name>/ready) -- or, when they cannot be
# brought up, why in <name>/failed, which a waiting visitor is answered with. The tier asks for a
# demo at its first open, and again when the version its build pins is not the ready one (the node
# pulls the pinned version, never the latest published: REQ-2006); it records in <name>/in-use the
# versions its open sandboxes and template read, which the node keeps. When a demo's last sandbox closes, the tier rewrites
# <name>/requested as the time its stores are taken down (sandbox.demo_stores_linger after the
# close); an open before then marks it requested again, and at that time the node takes its stores
# down and clears <name>/requested and <name>/ready, so the next open asks for it again.

_PKG_NAMED = Path(__file__).resolve().parents[1] / "_config" / "demo" / "named"
_REPO_NAMED = Path(__file__).resolve().parents[2] / "demo" / "named"
#: Touched whenever the tier asks for a demo: the node's path unit watches this one file.
WANTED_SIGNAL = ".wanted"
#: Touched when a process of the tier sees its VM resume from a suspend (REQ-2006): the node's
#: path unit runs the sync, which checks every demo store and restarts what the suspend left
#: unhealthy (scripts/demo_stores.py heal).
RESUMED_SIGNAL = ".resumed"


def named_demos_dir() -> Path:
    """Where the named demos are when a deployment serves their directories rather than bundles:
    ``$PROVISA_NAMED_DEMOS_DIR`` when the deployment says, else the wheel-staged copy (REQ-1127),
    else the source checkout's ``demo/named``."""
    import os

    configured = os.environ.get("PROVISA_NAMED_DEMOS_DIR")
    if configured:
        return Path(configured)
    return _PKG_NAMED if _PKG_NAMED.is_dir() else _REPO_NAMED


def bundled_demos() -> tuple[str, ...]:
    """The demos this deployment serves as bundles (``PROVISA_DEMO_BUNDLES``, comma-separated);
    none when it serves the directories under ``named_demos_dir()`` instead."""
    import os

    listed = os.environ.get("PROVISA_DEMO_BUNDLES", "")
    return tuple(name.strip() for name in listed.split(",") if name.strip())


def bundles_root() -> Path:
    """Where the node unpacks the bundles: ``<data dir>/demo-bundles/<name>/<version>``."""
    from provisa.core.org_files import data_dir

    return data_dir() / "demo-bundles"


def _read(path: Path) -> str | None:
    return path.read_text().strip() or None if path.is_file() else None


def _write(path: Path, text: str) -> None:
    """A marker the node's sync reads, written by any of the tier's processes at once (REQ-2006):
    each write is staged under its writer's own name and renamed over the marker atomically."""
    from provisa.core.replaced_file import replace_with

    replace_with(path, (text + "\n").encode())


def pulled_version(name: str) -> str | None:
    """The version of demo ``name`` the node has pulled: the one offered."""
    return _read(bundles_root() / name / "pulled")


def ready_version(name: str) -> str | None:
    """The version of demo ``name`` whose stores the node has up: the one served. The node clears
    it when it starts (scripts/demo_stores_sync.sh --boot), before docker does, as its stores are
    not running then."""
    return _read(bundles_root() / name / "ready")


def request(name: str) -> None:
    """Ask the node to bring demo ``name``'s stores up: they are started only once it is asked for
    (its first open since the node started). An ask is a new attempt: why the last one failed is
    cleared, and the node says it again if this one fails too."""
    (bundles_root() / name / "failed").unlink(missing_ok=True)
    _write(bundles_root() / name / "requested", "requested")
    (bundles_root() / WANTED_SIGNAL).touch()


def signal_resumed() -> None:
    """Tell the node this VM resumed from a suspend (REQ-2006), for its demo stores' check. Only
    where the node keeps bundles: its sync makes the directory, and a node without it runs no demo
    stores to check."""
    root = bundles_root()
    if root.is_dir():
        (root / RESUMED_SIGNAL).touch()


def stores_failed(name: str) -> str | None:
    """Why the node could not bring demo ``name``'s stores up since it was last asked for
    (``<name>/failed``, scripts/demo_stores_sync.sh); None when nothing failed."""
    return _read(bundles_root() / name / "failed")


#: ``<name>/requested`` once demo ``name``'s last sandbox has closed: the time its stores are
#: taken down unless it is asked for again first (``until <epoch seconds>``).
LINGER_PREFIX = "until "


def linger(name: str, until: float) -> None:
    """Demo ``name``'s last sandbox has closed: the node takes its stores down at ``until`` (epoch
    seconds) unless it is asked for again first (scripts/demo_stores_sync.sh). A demo not asked
    for is left as it is: none of its stores is up."""
    marker = bundles_root() / name / "requested"
    if marker.is_file():
        _write(marker, f"{LINGER_PREFIX}{int(until)}")


def hold(name: str) -> None:
    """Demo ``name`` is opened again: one lingering since its last sandbox closed is kept up."""
    marker = bundles_root() / name / "requested"
    if (_read(marker) or "").startswith(LINGER_PREFIX):
        _write(marker, "requested")


def record_in_use(name: str, versions: set[str]) -> None:
    """The versions of demo ``name`` something on the tier still reads (its template's, its open
    sandboxes'), so the node keeps their stores up."""
    _write(bundles_root() / name / "in-use", "\n".join(sorted(versions)))


def stores_taken_down(org_id: str) -> bool:
    """Whether ``org_id`` is the template of a bundled demo whose stores the node has not up: none
    started since the node started, or taken down after the linger (REQ-2049), its ready marker
    cleared. Its work reads them, so it waits for the next open to bring them back."""
    from provisa.core.org_ids import TEMPLATE_PREFIX, is_template_org

    if not is_template_org(org_id):
        return False
    name = org_id[len(TEMPLATE_PREFIX) :]
    return name in bundled_demos() and ready_version(name) is None


def own_demo_directory(org_id: str | None) -> Path | None:
    """The directory of the demo a sandbox-tier org is: a template's, its demo's (every version,
    when bundled); a sandbox's, the version it was opened from. None for any other org."""
    from provisa.core import org_files
    from provisa.core.org_ids import TEMPLATE_PREFIX, is_sandbox_tier_org, is_template_org

    if org_id is None or not is_sandbox_tier_org(org_id):
        return None
    if is_template_org(org_id):
        name = org_id[len(TEMPLATE_PREFIX) :]
        return (bundles_root() if bundled_demos() else named_demos_dir()) / name
    recorded = org_files.folder(org_id) / SANDBOX_DEMO_DIRECTORY
    return Path(recorded.read_text()) if recorded.is_file() else None


#: Where a sandbox records the demo directory (version) it was opened from, in its org folder.
SANDBOX_DEMO_DIRECTORY = "demo-directory"


def stores_env(directory: Path) -> dict[str, str]:
    """Where a bundle's stores are, as the node wrote it: ``stores.env`` (NAME=value lines), the
    values its configuration's ``${env:NAME}`` references take. None of them when the bundle runs
    no stores."""
    path = directory / "stores.env"
    if not path.is_file():
        if (directory / "docker-compose.run.yml").is_file():
            raise BundleError(f"{directory} runs stores but the node wrote no stores.env for them")
        return {}
    values = {}
    for line in path.read_text().splitlines():
        if line.strip():
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def store_namespaces(directory: Path) -> dict[str, str]:
    """The names of a demo's stores' data where the demo runs its stores itself -- its checkout's
    or a bundle's own containers (start-ui-install.sh --demo, the bundle build, a test instance):
    each variable a store of its run compose file names (``com.provisa.demo.ns_env``), empty. The
    sandbox tier's node sets them for its shared stores in the bundle's stores.env
    (scripts/demo_stores.py)."""
    import yaml

    run = directory / "docker-compose.run.yml"
    if not run.is_file():
        return {}
    services = (yaml.safe_load(run.read_text()) or {}).get("services") or {}
    return {
        labels["com.provisa.demo.ns_env"]: ""
        for labels in ((spec.get("labels") or {}) for spec in services.values())
        if labels.get("com.provisa.demo.ns_env")
    }


#: How long a store a demo's open asks after may take to answer: an open waits on each in turn.
_STORE_PROBE_S = 3.0


def unhealthy_stores(directory: Path) -> list[str]:
    """What is wrong with the stores bundle ``directory`` runs, each named by its service, as the
    tier reaches them now (stores.env): a store not accepting connections, and a search store whose
    indices are red -- it accepts them and refuses every search (503). Yellow is healthy: a
    single node holds no replica. None for a bundle running no stores."""
    import socket

    import yaml

    run = directory / "docker-compose.run.yml"
    if not run.is_file():
        return []
    where = stores_env(directory)
    wrong: list[str] = []
    for service, spec in (yaml.safe_load(run.read_text()).get("services") or {}).items():
        labels = spec.get("labels") or {}
        if not labels.get("com.provisa.demo.host_env"):
            continue
        host = where[labels["com.provisa.demo.host_env"]]
        port = int(where[labels["com.provisa.demo.port_env"]])
        try:
            socket.create_connection((host, port), timeout=_STORE_PROBE_S).close()
        except OSError as refused:
            wrong.append(f"{service}: not reachable: {refused}")
            continue
        if labels.get("com.provisa.demo.role") == "search":
            suffix = where[labels["com.provisa.demo.ns_env"]]
            try:
                health = httpx.get(
                    f"http://{host}:{port}/_cluster/health/*{suffix}", timeout=_STORE_PROBE_S
                )
            except httpx.HTTPError as unanswered:
                wrong.append(f"{service}: did not answer: {unanswered}")
                continue
            if health.status_code != 200:
                wrong.append(f"{service}: answered {health.status_code}")
            elif health.json()["status"] == "red":
                wrong.append(f"{service}: its data is red")
    return wrong


def pull_into(spec: str, into: Path, registry_url: str) -> Path:
    """Pull ``<name>[@<version>]`` (the version this build pins when none is named) into
    ``into/<name>/<version>``, unless that version is there already -- a version names one bundle
    forever -- and return the directory. The pull ``start-ui-install.sh --demo`` and the sandbox
    tier's node run (scripts/demo_bundle.py pull; python -m provisa.core.demo_bundles pull)."""
    name, _, version = spec.partition("@")
    registry = Registry(registry_url)
    if not version:
        version = pinned_version(name)
    target = into.expanduser() / name / version
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        registry.pull(name, version, target, running_provisa())
    check_directory(target)  # a version pulled before: still one this Provisa reads
    return target


def _main(argv: list[str] | None = None) -> int:
    """``python -m provisa.core.demo_bundles pull <name>[@<version>] --into DIR``: the pull, where
    only the package is installed (the app image, which the sandbox tier's node runs it in)."""
    import argparse
    import os
    import sys

    parser = argparse.ArgumentParser(description="Pull a named demo's bundle.")
    sub = parser.add_subparsers(dest="command", required=True)
    q = sub.add_parser("pull", help="pull a demo's bundle and print its directory")
    q.add_argument("spec", help="<name> or <name>@<version>")
    q.add_argument("--into", type=Path, required=True)
    q.add_argument("--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", PUBLISHED_AT))
    sub.add_parser("prune-engines", help="delete the engine releases this Provisa does not read")
    args = parser.parse_args(argv)
    if args.command == "prune-engines":
        from provisa.runtime_deps.pgwire_bundles import prune_releases

        for release in prune_releases():
            print(f"engine release {release} deleted")
        return 0
    try:
        print(pull_into(args.spec, args.into, args.registry))
    except BundleError as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
