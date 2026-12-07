# Copyright (c) 2026 Kenneth Stott
# Canary: f9575d5b-aaee-4549-9589-680c96576556
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in for GitHub's release REST API, for the shell installers' ``download_release_asset``.

``serve_release`` writes one release's API documents (the release, its paged asset listing, each
asset's bytes) into a directory; ``CURL_STUB`` is a bash ``curl`` that answers from it and logs what
was asked to ``$FETCHED`` as ``release <repo> <tag>`` and ``asset <name>``. Any other address, a
github.com ``releases/download`` one included, is logged as ``unexpected <url>`` and refused (HTTP 22),
as github.com's cached redirect is the failure the installers must not depend on (HTTP 618)."""

from __future__ import annotations

import json
from pathlib import Path

API = "https://api.github.com"

CURL_STUB = r"""
curl() {
  local out="" url=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -o) out="$2"; shift ;;
      -H | --retry | --retry-delay | --connect-timeout | --speed-limit | --speed-time) shift ;;
      -*) ;;
      *) url="$1" ;;
    esac
    shift
  done
  case "$url" in
    https://api.github.com/repos/*/releases/tags/*)
      local rest="${url#https://api.github.com/repos/}"
      printf 'release %s %s\n' "${rest%%/releases/tags/*}" "${rest##*/releases/tags/}" >> "$FETCHED"
      [ -f "$API_DIR/release.json" ] || return 22
      cat "$API_DIR/release.json" ;;
    https://api.github.com/repos/*/releases/*/assets?per_page=100\&page=*)
      if [ -f "$API_DIR/page-${url##*page=}.json" ]; then
        cat "$API_DIR/page-${url##*page=}.json"
      else
        echo '[]'
      fi ;;
    https://api.github.com/repos/*/releases/assets/*)
      local id="${url##*/}"
      [ -f "$API_DIR/asset-$id" ] || return 22
      printf 'asset %s\n' "$(cat "$API_DIR/asset-$id.name")" >> "$FETCHED"
      cp "$API_DIR/asset-$id" "$out" ;;
    *)
      printf 'unexpected %s\n' "$url" >> "$FETCHED"
      return 22 ;;
  esac
}
"""


def serve_release(
    api_dir: Path, repo: str, tag: str, assets: dict[str, bytes], page_size: int = 2
) -> None:
    """Write the API documents of ``repo``'s release ``tag`` holding ``assets`` into ``api_dir``.

    The release is named like its first asset and lists its assets, and each asset carries an
    uploader with its own ``url``, as GitHub's documents do: an asset is found by its own ``name``
    and API ``url``."""
    api_dir.mkdir(parents=True, exist_ok=True)
    names = list(assets)
    entries = []
    for number, name in enumerate(names, start=100):
        (api_dir / f"asset-{number}").write_bytes(assets[name])
        (api_dir / f"asset-{number}.name").write_text(name)
        entries.append(
            {
                "url": f"{API}/repos/{repo}/releases/assets/{number}",
                "id": number,
                "name": name,
                "uploader": {"login": "bot", "url": f"{API}/users/bot"},
                "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
            }
        )
    release = {
        "url": f"{API}/repos/{repo}/releases/1",
        "assets_url": f"{API}/repos/{repo}/releases/1/assets",
        "id": 1,
        "name": names[0] if names else tag,
        "tag_name": tag,
        "assets": entries,
    }
    (api_dir / "release.json").write_text(json.dumps(release, indent=2))
    for page, start in enumerate(range(0, len(entries), page_size), start=1):
        (api_dir / f"page-{page}.json").write_text(
            json.dumps(entries[start : start + page_size], indent=2)
        )


def serve_directory(api_dir: Path, repo: str, tag: str, assets_dir: Path) -> None:
    """``serve_release`` for the files of ``assets_dir`` (none when it does not exist)."""
    files = sorted(assets_dir.iterdir()) if assets_dir.is_dir() else []
    serve_release(api_dir, repo, tag, {f.name: f.read_bytes() for f in files})
