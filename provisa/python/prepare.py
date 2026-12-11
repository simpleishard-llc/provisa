# Copyright (c) 2026 Kenneth Stott
# Canary: a3f7c2e9-61d4-4b58-8e05-2c9b7d4f1a86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a Python source is made ready to run (REQ-1993): its code installed, its functions read,
and how its host starts (provisa/codesource/languages.py)."""

# Requirements: REQ-1993
from __future__ import annotations

from typing import Any

from provisa.codesource.install import Lockfile
from provisa.codesource.manifest import discovered_handlers
from provisa.codesource.source import CodeConfig, Context, Prepared, granted


def package_code(package: str, version: str) -> Any:  # a PypiCode
    from provisa.python.install import PypiCode

    return PypiCode(package, version)


def prepare(
    source_id: str, config: CodeConfig, code: Any, lock: Lockfile | None, ctx: Context
) -> Prepared:
    from provisa.python.install import ensure_installed, environment_python
    from provisa.python.source import code_path, entry_module, host_command, read_code
    from provisa.runtime_deps.code_runtimes import (
        CodeRuntimeResolver,
        running_interpreter,
        uv_executable,
    )

    resolver = CodeRuntimeResolver(cache_root=ctx.cache_root)
    # The interpreter Provisa runs on and uv from its PyPI wheel; nothing fetched from GitHub on
    # the pip path (maintainer 2026-11-22, docs/arch/fetch-sources.md).
    runtime = running_interpreter()
    python, uv = runtime.executable, uv_executable()
    installed = ensure_installed(
        source_id=source_id,
        code=code,
        expected_hash=config.content_hash,
        registries=ctx.registries,
        python=python,
        uv=uv,
        bundles=ctx.bundles,
        lockfile=lock,
    )
    root = code_path(installed.path)
    entry = entry_module(root, config.entry)
    interpreter = environment_python(installed.path)
    home = runtime.home
    manifest = read_code(
        python=interpreter, python_home=home, code=root, entry=entry, egress=ctx.egress
    )
    # The host's pyarrow, pinned and fetched as the runtime is (REQ-2098): <home>/pyarrow/.
    host_lib = resolver.resolve("pyarrow").parent.parent
    command = host_command(
        python=interpreter,
        python_home=home,
        code=root,
        entry=entry,
        egress=ctx.egress,
        host_lib=host_lib,
        discovered=discovered_handlers(manifest),
    )
    return Prepared(
        source_id,
        installed.content_hash,
        manifest,
        granted(command, source_id, config, ctx),
        ctx.org_id,
        workers=config.workers,
    )


def entered_files(source: str, dependencies: list[str]) -> dict[str, str]:
    """REQ-1993 (amended 2026-11-25): entered code is the single module ``main``; a dependency
    list, each line a PEP 508 requirement, is its project's dependencies, installed from the
    lockfile given beside it as any project's are."""
    import json

    files = {"main.py": source}
    if dependencies:
        listed = "".join(f"    {json.dumps(d)},\n" for d in dependencies)
        files["pyproject.toml"] = (
            f'[project]\nname = "entered"\nversion = "0.0.0"\ndependencies = [\n{listed}]\n'
        )
    return files
