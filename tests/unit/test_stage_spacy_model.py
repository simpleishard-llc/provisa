# Copyright (c) 2026 Kenneth Stott
# Canary: 63fac2f1-e881-47cb-805a-c9afd38be4b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""REQ-2282: the spaCy model is staged like the other runtime assets, from the package index pip is
configured for (PyPI, or an enterprise proxy of it), never from spaCy's GitHub model releases.

The model is republished on PyPI as provisa-spacy-en-core-web-sm (packaging/spacy-model/repack.py,
built by the release's packages leg and uploaded by the orchestrator's publish-pypi), importable as
en_core_web_sm exactly as the upstream wheel is."""

# Requirements: REQ-2282, REQ-294

from __future__ import annotations

import base64
import hashlib
import importlib.util
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

from provisa.entities.text import stage_model
from provisa.runtime_deps import stage_assets

REPO = Path(__file__).resolve().parents[2]
_REPACK = REPO / "packaging" / "spacy-model" / "repack.py"


def _load_repack():
    spec = importlib.util.spec_from_file_location("spacy_model_repack", _REPACK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digest(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


#: Shaped as the pinned upstream's description: its Markdown README, which as reStructuredText (the
#: default when METADATA names no content type) has an inline literal with no end string.
_UPSTREAM_README = (
    "### Details: https://spacy.io/models/en#en_core_web_sm\n\n"
    "English pipeline optimized for CPU.\n\n"
    "| Feature | Description |\n| --- | --- |\n| **Name** | `en_core_web_sm` |\n\n"
    "``tok2vec`` and ``tagger are listed here\n"
)


def _upstream_wheel(directory: Path) -> Path:
    """A wheel shaped as spaCy's en_core_web_sm-3.8.0 release asset, with a tiny payload."""
    name, version = stage_model.MODEL_NAME, stage_model.MODEL_VERSION
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": b"def load(**overrides):\n    return 'loaded'\n",
        f"{name}/meta.json": b'{"name": "core_web_sm"}\n',
        f"{name}/{name}-{version}/config.cfg": b"[nlp]\n",
        f"{info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            "Summary: English pipeline optimized for CPU.\nLicense: MIT\n\n" + _UPSTREAM_README
        ).encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: setuptools\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": f"[spacy_models]\n{name} = {name}\n".encode(),
        f"{info}/top_level.txt": f"{name}\n".encode(),
        f"{info}/LICENSE": b"MIT\n",
    }
    record = "".join(f"{path},{_digest(data)},{len(data)}\n" for path, data in files.items())
    files[f"{info}/RECORD"] = (record + f"{info}/RECORD,,\n").encode()
    wheel = directory / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return wheel


# --- staging: the configured index, never spacy download -----------------------------------------


def test_staging_installs_the_pinned_distribution_from_the_configured_index(monkeypatch):
    ran: list[list[str]] = []
    staged = iter([False, True])
    monkeypatch.setattr(stage_model, "spacy_installed", lambda: True)
    monkeypatch.setattr(stage_model, "model_staged", lambda: next(staged))
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_kw: ran.append(cmd))
    assert stage_model.main([]) == 0
    assert ran == [
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--only-binary=:all:",
            f"{stage_model.DISTRIBUTION}=={stage_model.MODEL_VERSION}",
        ]
    ]


def test_a_failed_install_names_the_distribution_and_the_index(monkeypatch, capsys):
    monkeypatch.setattr(stage_model, "spacy_installed", lambda: True)
    monkeypatch.setattr(stage_model, "model_staged", lambda: False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_kw: None)
    assert stage_model.main([]) == 1
    err = capsys.readouterr().err
    assert f"{stage_model.DISTRIBUTION}=={stage_model.MODEL_VERSION}" in err
    assert "index" in err and "spacy download" not in err


def test_nothing_on_the_pip_path_runs_spacy_download():
    for path in sorted((REPO / "provisa").rglob("*.py")):
        if "_ui" in path.parts:
            continue
        assert "spacy download" not in path.read_text(encoding="utf-8"), path
        assert '"download", MODEL_NAME' not in path.read_text(encoding="utf-8"), path


def test_the_one_stage_command_stages_the_model(tmp_path):
    ran: list[tuple[str, ...]] = []
    stage_assets.stage(tmp_path, runner=lambda args, _env: ran.append(args))
    assert ran[-1][-1] == "provisa.entities.text.stage_model"


# --- packaging: the upstream wheel republished under a Provisa name ------------------------------


def test_repack_renames_the_distribution_and_keeps_the_importable_model(tmp_path):
    repack = _load_repack()
    upstream = _upstream_wheel(tmp_path)
    out = tmp_path / "dist"
    wheel = repack.repack(upstream, out)
    normalized = stage_model.DISTRIBUTION.replace("-", "_")
    assert wheel == out / f"{normalized}-{stage_model.MODEL_VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        info = f"{normalized}-{stage_model.MODEL_VERSION}.dist-info"
        assert f"{stage_model.MODEL_NAME}/__init__.py" in names
        assert not any(n.startswith(f"{stage_model.MODEL_NAME}-") for n in names)
        metadata = archive.read(f"{info}/METADATA").decode()
        assert f"Name: {stage_model.DISTRIBUTION}\n" in metadata
        assert f"Version: {stage_model.MODEL_VERSION}\n" in metadata
        record = archive.read(f"{info}/RECORD").decode().splitlines()
        listed = {line.split(",")[0]: line.split(",")[1] for line in record}
        assert set(listed) == set(names)
        for name in names:
            if name != f"{info}/RECORD":
                assert listed[name] == _digest(archive.read(name)), name
    # Reproducible: the same upstream wheel gives the same bytes.
    again = repack.repack(upstream, tmp_path / "again")
    assert again.read_bytes() == wheel.read_bytes()


def test_the_repacked_wheel_passes_twine_check(tmp_path):
    # Release 516 (run 48795516364): twine check refused the wheel, "line 25: Inline literal
    # start-string without end-string" and "long_description_content_type missing", so the
    # publish step (which runs twine check first) uploaded nothing.
    import email.parser

    repack = _load_repack()
    wheel = repack.repack(_upstream_wheel(tmp_path), tmp_path / "dist")
    normalized = stage_model.DISTRIBUTION.replace("-", "_")
    with zipfile.ZipFile(wheel) as archive:
        raw = archive.read(f"{normalized}-{stage_model.MODEL_VERSION}.dist-info/METADATA")
    metadata = email.parser.BytesParser().parsebytes(raw)
    assert metadata.get_all("Description-Content-Type") == ["text/markdown"]
    assert metadata.get_payload() == _UPSTREAM_README
    checked = subprocess.run(
        [sys.executable, "-m", "twine", "check", "--strict", str(wheel)],
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_the_repacked_wheel_installs_as_en_core_web_sm(tmp_path):
    repack = _load_repack()
    wheel = repack.repack(_upstream_wheel(tmp_path), tmp_path / "dist")
    target = tmp_path / "site"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--target",
            str(target),
            str(wheel),
        ],
        check=True,
        capture_output=True,
    )
    assert (target / stage_model.MODEL_NAME / "__init__.py").is_file()
    infos = [p.name for p in target.glob("*.dist-info")]
    assert infos == [
        f"{stage_model.DISTRIBUTION.replace('-', '_')}-{stage_model.MODEL_VERSION}.dist-info"
    ]


def test_repack_refuses_an_upstream_wheel_whose_hash_is_not_the_pin(tmp_path):
    repack = _load_repack()
    upstream = _upstream_wheel(tmp_path)
    try:
        repack.verify(upstream)
    except repack.UpstreamMismatch as refused:
        assert repack.UPSTREAM_SHA256 in str(refused)
    else:
        raise AssertionError("a wheel not matching the pinned sha256 was accepted")


# --- the release builds it and publish-pypi uploads it --------------------------------------------


def test_the_release_builds_the_model_wheel_and_publish_pypi_uploads_it():
    workflows = REPO / ".github" / "workflows"
    packages = yaml.safe_load((workflows / "release-packages.yml").read_text())["jobs"]
    job = packages["build-spacy-model"]
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "packaging/spacy-model/repack.py" in runs
    uploads = [s for s in job["steps"] if "upload-artifact" in s.get("uses", "")]
    # REQ-1989 (amended 2026-12-08, PUBLISH ONLY WHAT PASSED): the wheel and its recorded SHA-256.
    assert sorted(s["with"]["name"] for s in uploads) == [
        "provisa-spacy-model-dist",
        "provisa-spacy-model-dist-sha256",
    ]
    assert all("if" not in s for s in uploads)
    publish = yaml.safe_load((workflows / "build-dmg.yml").read_text())["jobs"][
        "publish-spacy-model-pypi"
    ]
    assert "packages" in publish["needs"]
    [download] = [s for s in publish["steps"] if s.get("uses") == "actions/download-artifact@v4"]
    # This run's: the packages leg's build, or build-dmg.yml publish-source's rebuild for a release
    # that publishes an earlier run's builds (publish_from_run).
    assert download["with"]["pattern"] == (
        "{provisa-spacy-model-dist,provisa-spacy-model-dist-sha256,"
        "provisa-spacy-model-rebuilt-dist,provisa-spacy-model-rebuilt-dist-sha256}"
    )
    [check] = [
        s for s in publish["steps"] if "stage_local_registries.py collect" in str(s.get("run"))
    ]
    [upload_pypi] = [s for s in publish["steps"] if "gh-action-pypi-publish" in str(s.get("uses"))]
    order = publish["steps"]
    assert order.index(download) < order.index(check) < order.index(upload_pypi)


# --- loading: through the importable package, whatever the distribution is named ------------------


def test_the_detector_loads_the_model_through_its_importable_package(monkeypatch):
    """spacy.load(name) finds a model by its distribution name, which the staged wheel renames;
    the detector imports the model package and calls its load(), as spaCy documents."""
    import types

    from provisa.entities.text import matcher

    class _Nlp:
        meta = {"name": "core_web_sm", "version": stage_model.MODEL_VERSION}

        def get_pipe(self, name):
            return name

    def refuse(_name):
        raise OSError("[E050] Can't find model")

    monkeypatch.setattr(
        matcher, "spacy_module", lambda: types.SimpleNamespace(load=refuse, __version__="3.8.0")
    )
    model = types.ModuleType(stage_model.MODEL_NAME)
    model.load = lambda: _Nlp()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, stage_model.MODEL_NAME, model)
    detector = matcher.SpacyDetector(stage_model.MODEL_NAME)
    assert isinstance(detector._nlp, _Nlp)


def test_the_detector_refuses_an_unstaged_model_naming_the_stage_command(monkeypatch):
    import types

    from provisa.entities.text import matcher

    monkeypatch.setattr(matcher, "spacy_module", lambda: types.SimpleNamespace())
    try:
        matcher.SpacyDetector("provisa_no_such_spacy_model")
    except matcher.TextScanUnavailable as refused:
        assert "python -m provisa.entities.text.stage_model" in str(refused)
    else:
        raise AssertionError("an unstaged model was not refused")
