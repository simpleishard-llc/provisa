# Copyright (c) 2026 Kenneth Stott
# Canary: d3583806-78e5-4ecb-b37f-8b830c682e7b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2282: republish spaCy's English model wheel on PyPI under a Provisa name.

spaCy's models are published only as GitHub release assets (explosion/spacy-models), which
enterprise package proxies usually refuse; a pip install of Provisa takes everything from PyPI
(maintainer 2026-12-01). This takes the pinned upstream wheel, checks its sha256, and writes the
same files as the distribution ``provisa-spacy-en-core-web-sm`` (stage_model.DISTRIBUTION): only
the dist-info directory, the ``Name`` in METADATA (and its Markdown description's content type) and
RECORD change, so it installs as
``en_core_web_sm`` exactly as the upstream wheel does. The model is MIT licensed; its LICENSE and
LICENSES_SOURCES travel with it. The output is reproducible: the same upstream wheel gives the same
bytes.

The release's packages leg runs it, and the orchestrator's publish-pypi uploads the wheel.

  python packaging/spacy-model/repack.py <out-dir> [<upstream-wheel>]

Without ``<upstream-wheel>`` the pinned release asset is downloaded.
"""

from __future__ import annotations

import base64
import hashlib
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from provisa.entities.text.stage_model import DISTRIBUTION, MODEL_NAME, MODEL_VERSION

UPSTREAM_WHEEL = f"{MODEL_NAME}-{MODEL_VERSION}-py3-none-any.whl"
UPSTREAM_URL = (
    "https://github.com/explosion/spacy-models/releases/download/"
    f"{MODEL_NAME}-{MODEL_VERSION}/{UPSTREAM_WHEEL}"
)
UPSTREAM_SHA256 = "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85"

#: Every entry is written with this timestamp, so the wheel's bytes depend only on its files.
_EPOCH = (1980, 1, 1, 0, 0, 0)


class UpstreamMismatch(Exception):
    """The upstream wheel is not the pinned one."""


def verify(wheel: Path) -> None:
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest != UPSTREAM_SHA256:
        raise UpstreamMismatch(f"{wheel.name}: sha256 {digest}, pinned {UPSTREAM_SHA256}")


def _record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return f"sha256={digest}"


def _metadata(text: str) -> str:
    head, sep, body = text.partition("\n\n")
    lines = [
        f"Name: {DISTRIBUTION}" if line.startswith("Name: ") else line for line in head.splitlines()
    ]
    if f"Name: {DISTRIBUTION}" not in lines:
        raise UpstreamMismatch("the upstream METADATA has no Name field")
    # The pinned upstream's description is its Markdown README with no content type, which PyPI
    # reads as reStructuredText and twine check refuses (release 516, run 48795516364).
    if any(line.startswith("Description-Content-Type:") for line in lines):
        raise UpstreamMismatch("the upstream METADATA names a Description-Content-Type already")
    lines.append("Description-Content-Type: text/markdown")
    return "\n".join(lines) + "\n" + sep.removeprefix("\n") + body


def repack(upstream: Path, out_dir: Path) -> Path:
    """Write ``upstream`` as DISTRIBUTION into ``out_dir``; return the new wheel's path."""
    old_info = f"{MODEL_NAME}-{MODEL_VERSION}.dist-info/"
    normalized = DISTRIBUTION.replace("-", "_")
    new_info = f"{normalized}-{MODEL_VERSION}.dist-info/"
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(upstream) as source:
        for name in source.namelist():
            if name.endswith("/") or name == f"{old_info}RECORD":
                continue
            data = source.read(name)
            if name.startswith(old_info):
                name = new_info + name.removeprefix(old_info)
                if name == f"{new_info}METADATA":
                    data = _metadata(data.decode()).encode()
            files[name] = data
    if f"{new_info}METADATA" not in files:
        raise UpstreamMismatch(f"{upstream.name} has no {old_info}METADATA")
    record = "".join(f"{n},{_record_hash(d)},{len(d)}\n" for n, d in files.items())
    files[f"{new_info}RECORD"] = (record + f"{new_info}RECORD,,\n").encode()
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel = out_dir / f"{normalized}-{MODEL_VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in files.items():
            entry = zipfile.ZipInfo(name, date_time=_EPOCH)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            target.writestr(entry, data)
    return wheel


def main(argv: list[str]) -> int:
    match argv:
        case [out]:
            with tempfile.TemporaryDirectory() as work:
                upstream = Path(work) / UPSTREAM_WHEEL
                urllib.request.urlretrieve(UPSTREAM_URL, upstream)
                verify(upstream)
                wheel = repack(upstream, Path(out))
        case [out, given]:
            verify(Path(given))
            wheel = repack(Path(given), Path(out))
        case _:
            print(__doc__)
            return 2
    print(f"{wheel} sha256 {hashlib.sha256(wheel.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
