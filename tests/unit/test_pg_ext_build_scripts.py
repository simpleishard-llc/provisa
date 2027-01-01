# Copyright (c) 2026 Kenneth Stott
# Canary: 64971a5a-8b09-4027-8807-e921d4186359
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""The pg extension build and smoke scripts (REQ-898) against the root causes of dry run
46744098356: each test names the failure it keeps from coming back."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "scripts/ci/build_pg_extensions.sh"
SMOKE_WRAPPER = REPO / "scripts/ci/smoke_pg_ext_bundle.sh"
WORKFLOW = REPO / ".github/workflows/build-pg-extensions.yml"


def _smoke():
    spec = importlib.util.spec_from_file_location(
        "smoke_pg_extensions", REPO / "scripts/ci/smoke_pg_extensions.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["smoke_pg_extensions"] = module
    spec.loader.exec_module(module)
    return module


def test_two_preloaded_libraries_are_two_list_entries():
    """One 'pg_duckdb,pg_analytics' literal is stored as one library of that name: every bundle
    shipping pg_analytics failed to start ("could not access file "pg_duckdb,pg_analytics")."""
    sql = _smoke().preload_sql(["pg_duckdb", "pg_analytics"])
    assert sql == "ALTER SYSTEM SET shared_preload_libraries = 'pg_duckdb', 'pg_analytics';"


def test_pg_analytics_is_created_in_its_own_schema():
    """pg_analytics and parquet_fdw both define parquet_fdw_handler(): in one schema the second
    CREATE EXTENSION fails (dry run 47841488112, every darwin bundle: pg_analytics "did not
    register it", "function parquet_fdw_handler() is already a member of extension
    "parquet_fdw"")."""
    smoke = _smoke()
    assert smoke.create_sql("pg_analytics") == (
        "CREATE SCHEMA IF NOT EXISTS analytics; "
        "CREATE EXTENSION IF NOT EXISTS pg_analytics SCHEMA analytics CASCADE;"
    )
    assert smoke.create_sql("parquet_fdw") == "CREATE EXTENSION IF NOT EXISTS parquet_fdw CASCADE;"


def test_no_own_schema_takes_the_reserved_pg_prefix():
    """Postgres refuses a schema named pg_*: "unacceptable schema name "pg_analytics"" (dry run
    47962297710, all eight pg_analytics bundles)."""
    for schema in _smoke().OWN_SCHEMA.values():
        assert not schema.startswith("pg_"), schema


def test_the_smoke_places_extensions_where_the_product_does():
    """The smoke proves the product's own install only while both use the same schemas: the product
    kept the refused schema name after the smoke's was fixed. (The smoke holds its own copy: on
    Windows it runs without the product's dependencies.)"""
    from provisa.pg_extensions import external_install

    smoke = _smoke()
    assert smoke.OWN_SCHEMA == external_install.OWN_SCHEMA
    assert set(smoke.PRELOAD) == external_install.PRELOAD


def test_the_clean_install_creates_extensions_as_the_product_does():
    """The clean install created every extension in one schema: "function parquet_fdw_handler() is
    already a member of extension "parquet_fdw"" at pg_analytics (dry run 48886655603, verify
    attached linux-x64 and darwin-arm64)."""
    text = (BUILD.parent / "pg_ext_clean_staging.py").read_text()
    assert "c.execute(create_sql(ext))" in text
    assert "preload_sql(sorted(PRELOAD & set(extensions)))" in text
    assert "CREATE EXTENSION {ext}" not in text


def test_a_plain_server_passes_psql_errors_on(tmp_path, monkeypatch, capsys):
    """A plain-mode run dropped psql's stderr, so its log never said why an extension failed."""
    smoke = _smoke()
    server = object.__new__(smoke.PlainServer)
    server.bin = tmp_path
    server.sock = tmp_path

    def run(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 0, stdout="", stderr="ERROR:  boom\n")

    monkeypatch.setattr(smoke.subprocess, "run", run)
    server.psql("SELECT 1")
    assert "ERROR:  boom" in capsys.readouterr().err


def test_one_preloaded_library_is_one_literal():
    assert (
        _smoke().preload_sql(["pg_duckdb"])
        == "ALTER SYSTEM SET shared_preload_libraries = 'pg_duckdb';"
    )


def test_darwin_dependency_lists_never_read_the_dylib_id_as_a_dependency():
    """`otool -L` lists a dylib's own install name first; the vendoring loop took pg_analytics'
    builder-path id for a dependency, rewrote it with -change (a no-op) and looped until the
    6-hour job limit. Dependencies come from the load commands only."""
    text = BUILD.read_text()
    assert 'otool -L "$f" | tail -n +2' not in text
    assert not re.search(r"otool -L [^|\n]*\| tail -n \+2", text)
    assert re.search(r"dylib_deps\(\) \{\n\s+otool -l .*LC_\(LOAD\|", text)


def test_a_darwin_module_built_as_a_dylib_is_named_by_rpath():
    text = BUILD.read_text()
    relocate = text[text.index("relocate() {") : text.index("# manifest rows")]
    assert "LC_ID_DYLIB" in relocate
    assert 'install_name_tool -id "@rpath/$(basename "$f")" "$f"' in relocate


def test_intel_macos_is_never_built():
    """Intel (x86_64) macOS is not a supported platform (REQ-227, REQ-898; maintainer
    2026-12-11): no workflow leg runs on an Intel macOS runner and the build script refuses an
    Intel Mac by name instead of producing a darwin-x64 bundle."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    for name, job in workflow["jobs"].items():
        matrix = job.get("strategy", {}).get("matrix", {})
        rows = list(matrix.get("include", [])) + list(matrix.get("target", []))
        for row in rows:
            assert "intel" not in str(row.get("runner", "")), (name, row)
            assert not (row.get("os") == "darwin" and row.get("arch") == "x64"), (name, row)
            assert "darwin-x64" not in str(row.get("bundle", row.get("platform", ""))), (name, row)
    text = BUILD.read_text()
    assert "x86_64-apple-darwin" not in text
    guard = text[text.index('case "$(uname -m)"') : text.index('BUNDLE="$OS-$ARCH"')]
    assert 'if [ "$OS-$ARCH" = darwin-x64 ]; then' in guard
    assert "Intel (x86_64) macOS is not a supported platform" in guard
    assert "exit 1" in guard


def test_a_vendored_librarys_rpath_dependencies_ship_beside_it():
    """Homebrew's libbrotlidec loads @rpath/libbrotlicommon.1.dylib: the core darwin bundles
    failed "loads @rpath/libbrotlicommon.1.dylib, which the bundle does not ship"."""
    text = BUILD.read_text()
    assert "rpath_source()" in text
    loop = text[text.index("rpath_source()") : text.index("echo '' >> \"$manifest\"")]
    assert "@rpath/*)" in loop and 'vendor "$src" "$dir"' in loop


def test_arrow_fdws_compile_as_cpp20_against_the_result_returning_file_reader():
    """vcpkg's Arrow needs C++20 of its users and FileReader::Make returns a Result."""
    text = BUILD.read_text()
    fdw = text[text.index("arrow_fdw() {") : text.index(': > "$XLOG"')]
    assert r"s/-std=c\+\+17/-std=c++20/" in fdw
    assert "FileReader::Make($1, $2)" in fdw
    assert "out-parameter calls the edit did not rewrite" in fdw


def test_the_file_reader_edit_rewrites_the_out_parameter_form(tmp_path):
    """The perl edit arrow_fdw applies, run on the call form parquet_fdw d15664eb uses."""
    text = BUILD.read_text()
    edit = re.search(r"-exec perl -0pi -e '\n(.*?)' \{\} \+", text, re.S)
    assert edit is not None
    src = tmp_path / "reader.cpp"
    src.write_text(
        "        status = parquet::arrow::FileReader::Make(\n"
        "                        arrow::default_memory_pool(),\n"
        "                        parquet::ParquetFileReader::OpenFile(filename, use_mmap),\n"
        "                        &reader);\n"
    )
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(src)], check=True)  # noqa: S603,S607
    out = src.read_text()
    assert "&reader" not in out
    assert (
        "auto made = parquet::arrow::FileReader::Make(arrow::default_memory_pool(), "
        "parquet::ParquetFileReader::OpenFile(filename, use_mmap));" in out
    )
    assert "reader = std::move(made).ValueUnsafe();" in out
    # Idempotent: a cached, already-edited checkout is left as it is.
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(src)], check=True)  # noqa: S603,S607
    assert src.read_text() == out


def test_parquet_s3_fdw_links_aws_sdk_from_its_cmake_config():
    """vcpkg deletes aws-sdk-cpp's pkg-config files: "No package 'aws-cpp-sdk-s3' found"."""
    text = BUILD.read_text()
    s3 = text[text.index("  parquet_s3_fdw)\n    echo") : text.index("  pg_analytics)")]
    assert "pkg-config" not in s3
    assert 'link="$(cmake_link ' in s3
    assert "find_package(aws-cpp-sdk-s3 CONFIG REQUIRED)" in s3
    assert "aws-cpp-sdk-s3 aws-cpp-sdk-core" in s3


def test_the_arrow_fdws_link_parquet_and_its_dependencies_from_cmake():
    """parquet.pc leaves out thrift: parquet_fdw linux-x64 failed to load, "undefined symbol:
    _ZTIN6apache6thrift8protocol9TProtocolE" (dry run 47196720668)."""
    text = BUILD.read_text()
    assert "pkg-config --static" not in text
    probe = text[text.index("cmake_link() {") : text.index("arrow_fdw() {")]
    assert "target_link_libraries(probe PRIVATE $2)" in probe
    for ext in ("  parquet_fdw)\n    echo", "  parquet_s3_fdw)\n    echo"):
        case = text[text.index(ext) :]
        case = case[: case.index(";;")]
        assert "find_package(Parquet CONFIG REQUIRED)" in case
        assert "Parquet::parquet_static Arrow::arrow_static" in case


def test_a_linux_arrow_fdw_may_not_leave_static_library_symbols_undefined():
    """Linux links a module with unresolved symbols; the missing thrift showed only at load."""
    fdw = BUILD.read_text()
    fdw = fdw[fdw.index("arrow_fdw() {") : fdw.index(': > "$XLOG"')]
    assert 'nm -DC --undefined-only "$so"' in fdw
    assert "apache|arrow|parquet|Aws" in fdw


def test_the_arrow_fdw_makefile_keeps_pgxs_bundle_loader(tmp_path):
    """A command-line SHLIB_LINK drops PGXS's `SHLIB_LINK += $(BE_DLLLIBS)`, macOS's
    -bundle_loader: parquet_fdw darwin failed "_pg_strerror ... symbol(s) not found"."""
    text = BUILD.read_text()
    fdw = text[text.index("arrow_fdw() {") : text.index(': > "$XLOG"')]
    assert " SHLIB_LINK=" not in fdw
    assert 'PROVISA_SHLIB_LINK="-lm $symbolic $link $cxxlib"' in fdw
    edit = re.search(r"perl -0pi -e '(s/\^SHLIB_LINK.*?)' \\\n", fdw, re.S)
    assert edit is not None
    mk = tmp_path / "Makefile"
    mk.write_text(
        "MODULE_big = parquet_s3_fdw\n"
        "SHLIB_LINK = -lm -lstdc++ -lparquet -larrow\n"
        "# Add libraries for S3\n"
        "SHLIB_LINK += -laws-cpp-sdk-core -laws-cpp-sdk-s3\n"
        "include $(PGXS)\n"
    )
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(mk)], check=True)  # noqa: S603,S607
    out = mk.read_text()
    assert [line for line in out.splitlines() if line.startswith("SHLIB_LINK")] == [
        "SHLIB_LINK = $(PROVISA_SHLIB_LINK)"
    ]
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(mk)], check=True)  # noqa: S603,S607
    assert mk.read_text() == out


def _source_edit(tmp_path, source: str) -> str:
    text = BUILD.read_text()
    edit = re.search(r"-exec perl -0pi -e '\n(.*?)' \{\} \+", text, re.S)
    assert edit is not None
    src = tmp_path / "x.cpp"
    src.write_text(source)
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(src)], check=True)  # noqa: S603,S607
    out = src.read_text()
    subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(src)], check=True)  # noqa: S603,S607
    assert src.read_text() == out, "the edit is not idempotent"
    return out


def test_the_open_file_edit_rewrites_both_out_parameter_forms(tmp_path):
    """parquet::arrow::OpenFile lost its out-parameter: parquet_s3_fdw failed "too many
    arguments to function 'parquet::arrow::OpenFile'" (dry run 47196720668)."""
    out = _source_edit(
        tmp_path,
        "            status = parquet::arrow::OpenFile(input, pool, &reader);\n"
        "\t\tarrow::Status status = parquet::arrow::OpenFile(input, entry->pool, &reader);\n",
    )
    assert "&reader" not in out
    assert (
        "{ auto opened = parquet::arrow::OpenFile(input, pool); status = opened.status(); "
        "if (status.ok()) reader = std::move(opened).ValueUnsafe(); }" in out
    )
    assert (
        "auto opened = parquet::arrow::OpenFile(input, entry->pool); "
        "arrow::Status status = opened.status(); "
        "if (status.ok()) reader = std::move(opened).ValueUnsafe();" in out
    )


def test_the_pg17_edits_pass_the_new_arguments_behind_the_version_check(tmp_path):
    """parquet_fdw *-pg17 failed "too few arguments to function call, expected 3, have 2"."""
    out = _source_edit(
        tmp_path,
        "\tret = context->methods->alloc(context, size);\n"
        "    path = (Path *) create_foreignscan_path(root, baserel,\n"
        "                                            NULL,\t/* no outer rel either */\n"
        "                                            NULL,\t/* no extra plan */\n"
        "                                            (List *) fdw_private);\n"
        "\t\ttuplestore_donestoring(tupstore);\n"
        "\treturn;\n",
    )
    assert (
        "alloc(context, size\n#if PG_VERSION_NUM >= 170000\n, MCXT_ALLOC_NO_OOM\n#endif\n);" in out
    )
    assert (
        "/* no extra plan */\n#if PG_VERSION_NUM >= 170000\nNIL, /* no fdw_restrictinfo list */\n"
        "#endif\n" in out
    )
    assert "tuplestore_donestoring" not in out
    assert "\treturn;\n" in out


def test_macos_extras_put_homebrew_bison_first_on_path():
    """Xcode's bison 2.3 cannot build vcpkg's thrift (an Arrow dependency)."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    step = next(s for s in jobs["extras"]["steps"] if s.get("name") == "Install build deps (macOS)")
    assert re.search(r"brew install [^\n]*\bbison\b", step["run"])
    assert 'echo "$(brew --prefix bison)/bin" >> "$GITHUB_PATH"' in step["run"]


def test_a_plain_darwin_runtime_loads_its_own_libpq():
    """initdb failed "Library not loaded: .../pg1712/lib/libpq.5.dylib": the build prefix is moved
    aside for the smoke, so the runtime's client programs are pointed at the runtime's libpq."""
    text = SMOKE_WRAPPER.read_text()
    plain = text[text.index("  plain)") : text.index("  *) echo")]
    assert "@executable_path/../lib/" in plain
    assert "codesign -f -s -" in plain


def _extras_step(steps, name):
    return next(s for s in steps if s.get("name") == name)


FETCH = REPO / "scripts/ci/vcpkg_fetch.sh"
_ARROW = "https://archive.apache.org/dist/arrow/arrow-27.0.0/apache-arrow-27.0.0.tar.gz"
_BYTES = b"arrow's source"
_SHA = hashlib.sha512(_BYTES).hexdigest()

# curl: each call takes the next line of $STUB/curl: an exit code, or the body to write.
_CURL = r"""#!/usr/bin/env bash
echo "curl ${@: -1}" >> "$STUB/calls"
n=$(grep -c '^curl' "$STUB/calls"); line="$(sed -n "${n}p" "$STUB/curl")"
case "$line" in exit*) exit "${line#exit }" ;; esac
while [ "$1" != -o ]; do shift; done
printf '%s' "$line" > "$2"
"""
# gh: the held assets are the files of $STUB/held. "refuse-<command>" makes that command fail, and
# "race" has another target hold the file while this one uploads it.
_GH = r"""#!/usr/bin/env bash
echo "gh $2" >> "$STUB/calls"
[ "$1 $3" = "release vcpkg-sources" ] || exit 9
[[ " $* " == *" --repo o/r "* ]] || exit 9
[ ! -e "$STUB/refuse-$2" ] || exit 1
case "$2" in
  view) ls "$STUB/held" ;;
  download)
    while [ $# -gt 0 ]; do
      case "$1" in --pattern) sha="$2" ;; --output) out="$2" ;; esac; shift
    done
    cp "$STUB/held/$sha" "$out" ;;
  upload)
    name="$(basename "$4")"
    if [ -e "$STUB/race" ]; then cp "$4" "$STUB/held/$name"; fi
    if [ -e "$STUB/held/$name" ]; then echo "already_exists" >&2; exit 1; fi
    cp "$4" "$STUB/held/$name" ;;
esac
"""


class _Fetch:
    """vcpkg_fetch.sh run as vcpkg runs it, against a stand-in curl and gh."""

    def __init__(self, tmp: Path):
        self.stub = tmp
        self.dst = tmp / "apache-arrow.tar.gz.123.part"
        self.held = tmp / "held"
        self.held.mkdir()
        (tmp / "bin").mkdir()
        for name, text in (("curl", _CURL), ("gh", _GH)):
            (tmp / "bin" / name).write_text(text)
            (tmp / "bin" / name).chmod(0o755)

    def __call__(self, url: str = _ARROW, curl: tuple[str, ...] = ()) -> int:
        (self.stub / "curl").write_text("".join(f"{line}\n" for line in curl))
        (self.stub / "calls").write_text("")
        env = {
            **os.environ,
            "PATH": f"{self.stub / 'bin'}:{os.environ['PATH']}",
            "STUB": str(self.stub),
            "GITHUB_REPOSITORY": "o/r",
            "VCPKG_FETCH_LOG": str(self.stub / "log"),
            "VCPKG_FETCH_PAUSE": "0",
        }
        run = subprocess.run(["bash", str(FETCH), url, _SHA, str(self.dst)], env=env, check=False)
        return run.returncode

    @property
    def calls(self) -> list[str]:
        return (self.stub / "calls").read_text().splitlines()

    @property
    def log(self) -> str:
        return (self.stub / "log").read_text()


@pytest.fixture
def fetch(tmp_path):
    return _Fetch(tmp_path)


def test_a_held_source_never_asks_apache(fetch):
    """archive.apache.org answered curl's error 35, which vcpkg does not try again: run 52559601953
    lost parquet_fdw on linux-arm64-pg17 (arrow) and darwin-arm64-pg17 (thrift)."""
    (fetch.held / _SHA).write_bytes(_BYTES)
    assert fetch() == 0
    assert fetch.dst.read_bytes() == _BYTES
    assert fetch.calls == ["gh view", "gh download"]
    assert f"held: {_ARROW}" in fetch.log


def test_a_source_not_held_is_tried_again_and_then_held(fetch):
    assert fetch(curl=("exit 35", "exit 35", _BYTES.decode())) == 0
    assert fetch.dst.read_bytes() == _BYTES
    assert (fetch.held / _SHA).read_bytes() == _BYTES
    assert fetch.calls.count(f"curl {_ARROW}") == 3
    assert f"now held: {_ARROW}" in fetch.log


def test_a_site_that_never_answers_fails_and_holds_nothing(fetch):
    assert fetch(curl=("exit 35",) * 9) == 1
    assert list(fetch.held.iterdir()) == []
    assert fetch.calls.count(f"curl {_ARROW}") == 5
    assert f"FAIL: {_ARROW}" in fetch.log


def test_a_file_with_another_sha512_is_never_held(fetch):
    assert fetch(curl=("an error page",) * 9) == 1
    assert list(fetch.held.iterdir()) == []


def test_an_unreadable_set_is_a_failure_not_an_empty_set(fetch):
    (fetch.stub / "refuse-view").touch()
    assert fetch(curl=(_BYTES.decode(),)) == 1
    assert f"curl {_ARROW}" not in fetch.calls
    assert "FAIL: cannot read the held sources" in fetch.log


def test_two_targets_holding_one_source_at_once(fetch):
    (fetch.stub / "race").touch()
    assert fetch(curl=(_BYTES.decode(),)) == 0
    assert (fetch.held / _SHA).read_bytes() == _BYTES
    assert "::warning" not in fetch.log


def test_a_source_that_could_not_be_held_is_said(fetch):
    (fetch.stub / "refuse-upload").touch()
    assert fetch(curl=(_BYTES.decode(),)) == 0
    assert "::warning title=vcpkg source not held::" in fetch.log


def test_a_github_source_comes_from_github(fetch):
    url = "https://github.com/facebook/zstd/archive/v1.5.7.tar.gz"
    assert fetch(url, curl=("exit 35", _BYTES.decode())) == 0
    assert fetch.calls == [f"curl {url}", f"curl {url}"]
    assert list(fetch.held.iterdir()) == []


def test_every_vcpkg_build_reads_the_held_sources():
    """One held set for every target. The downloads were kept in the Actions cache per target, and
    never saved: this workflow runs on release branches and tags, which save no cache."""
    text = BUILD.read_text()
    source = (
        'export X_VCPKG_ASSET_SOURCES="x-script,'
        'bash $ROOT/scripts/ci/vcpkg_fetch.sh {url} {sha512} {dst}"'
    )
    assert text.index(source) < text.index('bash "$ROOT/scripts/build_pg_duckdb.sh"')
    assert text.index(source) < text.index("\nvcpkg_install() {")
    assert "vcpkg-downloads" not in WORKFLOW.read_text()

    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    (ensure,) = [s for s in jobs["sources"]["steps"] if "ensure-release" in s["uses"]]
    assert f"STORE={ensure['with']['tag']}\n" in FETCH.read_text()
    assert ensure["with"]["draft"] == "true"
    for job in ("extras", "unix"):
        assert "sources" in jobs[job]["needs"]
        (build,) = [
            s for s in jobs[job]["steps"] if "ci/build_pg_extensions.sh" in s.get("run", "")
        ]
        assert build["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_a_proof_run_reads_and_saves_no_cache_and_builds_no_bundle():
    """A restored vcpkg tree already holds arrow built: the proof would download nothing."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    steps = jobs["extras"]["steps"]
    cached = [s for s in steps if str(s.get("uses", "")).startswith("actions/cache/")]
    assert len(cached) == 4
    assert all("!inputs.apache_blocked" in s["if"] for s in cached)
    block = _extras_step(steps, "Block Apache's download sites (proof run)")
    assert block["if"] == "inputs.apache_blocked"
    assert steps.index(block) < steps.index(_extras_step(steps, "Build ${{ matrix.ext }}"))
    for job in ("unix", "windows"):
        assert "!inputs.apache_blocked" in jobs[job]["if"]


def _gnu_find_exec_plus_error(exec_args: list[str]) -> str | None:
    """GNU find's rule for `-exec <cmd> ... {} +`: the command ends at a "+" right after a bare
    "{}", and no other argument may hold "{}" (findutils counts substrings). BSD find checks only
    the bare "{}" before "+", so a script passing on macOS can fail on linux."""
    if exec_args[-2:] != ["{}", "+"]:
        return "the command does not end in a bare {} +"
    if sum("{}" in arg for arg in exec_args[:-1]) > 1:
        return "Only one instance of {} is supported with -exec ... +"
    return None


def _find_exec_plus_commands(text: str) -> list[list[str]]:
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    joined = code.replace("\\\n", " ")
    return [
        shlex.split(m.group(1))
        for m in re.finditer(r"\bfind [^\n]*?-exec\b(.*?\{\} \+)", joined, re.S)
    ]


def test_every_find_exec_plus_holds_one_brace_pair_as_gnu_find_requires():
    """Every linux parquet_fdw and parquet_s3_fdw extras job failed "find: Only one instance of {}
    is supported with -exec ... +" (dry run 47841488112): the arrow_fdw source edit's perl script
    held `s{...}{}mg`, a second "{}" GNU find rejects and macOS's BSD find accepts."""
    commands = _find_exec_plus_commands(BUILD.read_text())
    assert len(commands) >= 2  # the arrow_fdw source edit and its out-parameter check
    for args in commands:
        assert _gnu_find_exec_plus_error(args) is None, args[0:3]
    # The rule flags the form that failed.
    old = ["perl", "-0pi", "-e", "s{^x\\n}{}mg", "{}", "+"]
    assert _gnu_find_exec_plus_error(old) == (
        "Only one instance of {} is supported with -exec ... +"
    )


def _arrow_fdw_snippet(pattern: str) -> str:
    text = BUILD.read_text()
    fdw = text[text.index("arrow_fdw() {") : text.index(': > "$XLOG"')]
    found = re.search(pattern, fdw, re.S)
    assert found is not None, pattern
    return found.group(0)


_EDIT = r"  find \"\$src\" -maxdepth 2 -name '\*\.cpp' -exec perl -0pi -e '\n.*?' \{\} \+\n"
_CHECK = r"  left=\"\$\(find \"\$src\".*?\n  \[ -z \"\$left\" \] \|\| \{[^\n]*\}\n"
_OUT_PARAM = "    status = parquet::arrow::FileReader::Make(pool, reader_src, &reader);\n"


def _run_arrow_fdw_snippets(src: Path, *snippets: str) -> subprocess.CompletedProcess[str]:
    script = 'set -euo pipefail\nsrc="$1"\n' + "".join(snippets)
    return subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(src)],  # noqa: S607
        capture_output=True,
        text=True,
    )


def test_the_out_parameter_check_passes_a_rewritten_tree(tmp_path):
    """The check arrow_fdw runs after its edit, run by the system find on a temp tree."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "reader.cpp").write_text(
        "status = parquet::arrow::FileReader::Make(\n"
        "    arrow::default_memory_pool(),\n"
        "    parquet::ParquetFileReader::OpenFile(filename, use_mmap),\n"
        "    &reader);\n"
    )
    (tmp_path / "sub" / "s3.cpp").write_text(
        "arrow::Status status = parquet::arrow::OpenFile(input, entry->pool, &reader);\n"
    )
    done = _run_arrow_fdw_snippets(tmp_path, _arrow_fdw_snippet(_EDIT), _arrow_fdw_snippet(_CHECK))
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr == ""
    assert "&reader" not in (tmp_path / "reader.cpp").read_text()
    assert "&reader" not in (tmp_path / "sub" / "s3.cpp").read_text()


def test_the_out_parameter_check_fails_on_a_call_the_edit_left(tmp_path):
    """A call form the edit does not rewrite still fails the build, naming the file."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "clean.cpp").write_text("int main() { return 0; }\n")
    left = tmp_path / "sub" / "left.cpp"
    left.write_text(_OUT_PARAM)
    done = _run_arrow_fdw_snippets(tmp_path, _arrow_fdw_snippet(_EDIT), _arrow_fdw_snippet(_CHECK))
    assert left.read_text() == _OUT_PARAM
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr == ""
    assert done.stdout.startswith(
        "FAIL: FileReader::Make/OpenFile out-parameter calls the edit did not rewrite: "
    )
    assert str(left) in done.stdout
    assert str(tmp_path / "clean.cpp") not in done.stdout


# ---- wheel size: dry run 47962297710, "provisa_pg_ext-0.3.0-py3-none-manylinux_2_35_x86_64.whl is
# 101.3 MB, at or over PyPI's 100 MB limit". The linux-x64 bundle shipped every binary unstripped
# (libduckdb.so 87.7 MB, parquet_s3_fdw.so 43.8 MB, parquet_fdw.so 31.1 MB per major).

_STRIP_STEP = '"== strip: each binary keeps only what the loader reads =="'
_VERIFY_STEP = '"== verify: the bundle loads only the OS\'s libraries and its own =="'
_CHECKSUM_STEP = '"== manifest checksums: of the files as they ship =="'


def _strip_function() -> str:
    text = BUILD.read_text()
    step = text[text.index(_STRIP_STEP) : text.index(_VERIFY_STEP)]
    return step[step.index("strip_binaries() {") : step.index("\n}\n") + 3]


def test_every_bundled_binary_is_stripped_before_its_checksum_is_taken():
    """The strip runs on every build (core bundle and each extra alone, so a merged extra arrives
    stripped), over lib/ and pgduck/, after relocation and before the manifest checksums."""
    text = BUILD.read_text()
    strip_at = text.index(_STRIP_STEP)
    assert text.index("echo '' >> \"$manifest\"; echo ']}' >> \"$manifest\"") < strip_at
    assert strip_at < text.index(_VERIFY_STEP) < text.index(_CHECKSUM_STEP)
    step = text[strip_at : text.index(_VERIFY_STEP)]
    assert 'for d in "$OUT/lib" "$OUT/pgduck"; do' in step
    assert '[ ! -d "$d" ] || strip_binaries "$d"' in step
    fn = _strip_function()
    assert 'ELF*) strip --strip-unneeded "$f" ;;' in fn
    # An ad-hoc signature no longer matches a stripped Mach-O file: it is signed again.
    assert 'Mach-O*) strip -x "$f"; codesign -f -s - "$f" ;;' in fn


def _symbols(lib: Path) -> str:
    listed = subprocess.run(["nm", str(lib)], capture_output=True, text=True)  # noqa: S603,S607
    return listed.stdout


def test_a_stripped_library_loses_its_local_symbols_and_still_loads(tmp_path):
    """The strip function itself, run on a shared library built here with debug info: its local
    symbols are gone, the loader still opens it, and its exported function still answers."""
    import ctypes

    suffix = "dylib" if sys.platform == "darwin" else "so"
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = tmp_path / "answer.c"
    src.write_text(
        "static int helper(int x) { return x * 2; }\nint answer(void) { return helper(21); }\n"
    )
    # Built outside lib/: macOS cc -g leaves a .dSYM bundle beside its output, which no bundle ships.
    built_lib = tmp_path / f"answer.{suffix}"
    built = subprocess.run(  # noqa: S603
        ["cc", "-g", "-O0", "-shared", "-fPIC", "-o", str(built_lib), str(src)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    lib = lib_dir / built_lib.name
    built_lib.rename(lib)
    (lib_dir / "answer.control").write_text("comment = 'not a binary'\n")
    assert "helper" in _symbols(lib)
    script = "set -euo pipefail\n" + _strip_function() + 'strip_binaries "$1"\n'
    done = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(lib_dir)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    # The local symbol is gone; the exported one is still found by the loader.
    assert "helper" not in _symbols(lib)
    assert (lib_dir / "answer.control").read_text() == "comment = 'not a binary'\n"
    assert ctypes.CDLL(str(lib)).answer() == 42


def test_a_wheel_one_byte_under_the_limit_passes_and_at_the_limit_fails(tmp_path):
    """The wheel job's size gate (collect.py check-wheels): PyPI's per-file limit read as decimal
    megabytes, the stricter reading, so 100,000,000 bytes is already refused."""
    spec = importlib.util.spec_from_file_location(
        "pg_ext_collect", REPO / "packaging/pg-ext/collect.py"
    )
    collect = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(collect)
    assert collect.MAX_WHEEL_BYTES == 100 * 1000 * 1000
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = dist / "provisa_pg_ext-0.3.0-py3-none-manylinux_2_35_x86_64.whl"
    with wheel.open("wb") as f:  # sparse: no 100 MB written
        f.truncate(collect.MAX_WHEEL_BYTES - 1)
    assert collect.check_wheels(dist) == 0
    with wheel.open("r+b") as f:
        f.truncate(collect.MAX_WHEEL_BYTES)
    assert collect.check_wheels(dist) == 1


def test_the_wheel_build_makes_one_wheel_per_platform_per_major_and_ships_them_all():
    """REQ-898 (amended 2026-12-07): a pg16+pg17 linux-x64 wheel was about 120 MB stripped. The
    build stages and builds each platform's majors as separate projects, the size gate runs on
    them, and the release attaches every project's wheel, not only provisa-pg-ext's."""
    script = (REPO / "scripts/ci/build_pg_ext_wheels.sh").read_text()
    assert 'for major in $(python "$collect" majors "$root" "$platform"); do' in script
    assert 'python "$collect" stage "$root" "$platform" "$major" "$work/project"' in script
    wheel_job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["wheel"]
    steps = [s.get("run", "") for s in wheel_job["steps"]]
    build_at = next(i for i, run in enumerate(steps) if "build_pg_ext_wheels.sh" in run)
    gate_at = next(i for i, run in enumerate(steps) if "collect.py check-wheels" in run)
    assert build_at < gate_at
    attach = next(
        s for s in wheel_job["steps"] if s.get("uses") == "./.github/actions/attach-release-assets"
    )
    files = attach["with"]["files"].split()
    assert "dist-pg-ext/provisa_pg_ext-*.whl" in files
    assert "dist-pg-ext/provisa_pg_ext_pg*-*.whl" in files


def test_parquet_s3_fdw_defines_no_guc_of_parquet_fdw(tmp_path):
    """parquet_s3_fdw v1.1.1 registers parquet_fdw.enable_multifile(_merge): with both modules in
    one backend the second load failed "attempt to redefine parameter
    \"parquet_fdw.enable_multifile\"" (Build PG Extensions run 48704291557, verify attached on
    every platform)."""
    fdw = BUILD.read_text()
    fdw = fdw[fdw.index("arrow_fdw() {") : fdw.index(': > "$XLOG"')]
    edit = re.search(r'if \[ "\$name" = parquet_s3_fdw \]; then\n\s*perl -pi -e \'(.*?)\'', fdw)
    assert edit is not None
    src = tmp_path / "parquet_fdw.c"
    src.write_text(
        'DefineCustomBoolVariable("parquet_s3_fdw.use_threads",\n'
        'DefineCustomBoolVariable("parquet_fdw.enable_multifile",\n'
        'DefineCustomBoolVariable("parquet_fdw.enable_multifile_merge",\n'
    )
    for _ in range(2):  # idempotent on a cached, already-edited checkout
        subprocess.run(["perl", "-pi", "-e", edit.group(1), str(src)], check=True)  # noqa: S603,S607
        assert src.read_text() == (
            'DefineCustomBoolVariable("parquet_s3_fdw.use_threads",\n'
            'DefineCustomBoolVariable("parquet_s3_fdw.enable_multifile",\n'
            'DefineCustomBoolVariable("parquet_s3_fdw.enable_multifile_merge",\n'
        )


def test_parquet_fdw_handler_is_not_named_as_pg_analytics_own(tmp_path):
    """pg_analytics v0.3.7 takes any foreign table whose handler function is named
    parquet_fdw_handler for its own, whatever its schema (src/fdw/handler.rs), so its event trigger
    fails parquet_fdw's CREATE FOREIGN TABLE with "files option is required". parquet_fdw's SQL
    function takes another name over the same C symbol."""
    fdw = BUILD.read_text()
    fdw = fdw[fdw.index("arrow_fdw() {") : fdw.index(': > "$XLOG"')]
    edit = re.search(
        r'if \[ "\$name" = parquet_fdw \]; then\n\s*perl -0pi -e "(.*?)" \\\n', fdw, re.DOTALL
    )
    assert edit is not None
    script = tmp_path / "parquet_fdw--0.1.sql"
    script.write_text(  # upstream's text at the pinned ref
        "CREATE FUNCTION parquet_fdw_handler()\n"
        "RETURNS fdw_handler\n"
        "AS 'MODULE_PATHNAME'\n"
        "LANGUAGE C STRICT;\n\n"
        "CREATE FUNCTION parquet_fdw_validator(text[], oid)\n"
        "RETURNS void\n"
        "AS 'MODULE_PATHNAME'\n"
        "LANGUAGE C STRICT;\n\n"
        "CREATE FOREIGN DATA WRAPPER parquet_fdw\n"
        "  HANDLER parquet_fdw_handler\n"
        "  VALIDATOR parquet_fdw_validator;\n"
    )
    for _ in range(2):  # idempotent on a cached, already-edited checkout
        subprocess.run(["perl", "-0pi", "-e", edit.group(1), str(script)], check=True)  # noqa: S603,S607
        assert script.read_text() == (
            "CREATE FUNCTION adjust_parquet_fdw_handler()\n"
            "RETURNS fdw_handler\n"
            "AS 'MODULE_PATHNAME', 'parquet_fdw_handler'\n"
            "LANGUAGE C STRICT;\n\n"
            "CREATE FUNCTION parquet_fdw_validator(text[], oid)\n"
            "RETURNS void\n"
            "AS 'MODULE_PATHNAME'\n"
            "LANGUAGE C STRICT;\n\n"
            "CREATE FOREIGN DATA WRAPPER parquet_fdw\n"
            "  HANDLER adjust_parquet_fdw_handler\n"
            "  VALIDATOR parquet_fdw_validator;\n"
        )


def test_a_linux_arrow_fdw_binds_its_own_symbols():
    """parquet_fdw and parquet_s3_fdw define the same symbols; PostgreSQL loads modules
    RTLD_GLOBAL, so on Linux each is linked -Bsymbolic to keep its references to itself."""
    fdw = BUILD.read_text()
    fdw = fdw[fdw.index("arrow_fdw() {") : fdw.index(': > "$XLOG"')]
    assert '[ "$OS" = linux ] && symbolic="-Wl,-Bsymbolic"' in fdw
    assert fdw.count('PROVISA_SHLIB_LINK="-lm $symbolic $link $cxxlib"') == 2


def test_the_clean_install_reads_both_parquet_fdws_in_one_backend():
    """Each extra's smoke test loads it alone; only the clean install loads both parquet modules
    into one backend, so it reads through each there."""
    text = (BUILD.parent / "pg_ext_clean_staging.py").read_text()
    assert 'for fdw in ("parquet_fdw", "parquet_s3_fdw"):' in text


# ---- CVE-2026-111497: every Parquet reader the bundle ships decodes Brotli with the fixed decoder


BROTLI_PATCH = REPO / "packaging/pg-ext/patches/duckdb-1.1.1-brotli-cve-2026-111497.patch"


def test_pg_duckdb_is_built_from_a_release_whose_duckdb_has_the_fixed_brotli():
    tag = r"v(\d+)\.(\d+)\.(\d+)"
    build = BUILD.read_text()
    duck = (REPO / "scripts/build_pg_duckdb.sh").read_text()
    workflow = WORKFLOW.read_text()
    tags = re.findall(r"PG_DUCKDB_TAG:-" + tag, build + duck)
    tags += re.findall(r"PG_DUCKDB_TAG: '" + tag, workflow)
    tags += re.findall(r"-pgduckdb-" + tag, workflow)
    assert len(tags) == 5
    assert {tuple(map(int, t)) for t in tags} == {(1, 2, 3)}, "v1.2.1 is the first with 2.0.1"


def test_a_pg_duckdb_with_the_unfixed_brotli_fails_the_smoke():
    faults = _smoke().pg_duckdb_faults
    linked = "core_functions,avro,httpfs,iceberg,icu,json,parquet"
    assert faults("v2.0.1", linked) == []
    assert faults("v1.4.3", linked) == ["pg_duckdb: DuckDB v1.4.3 has the unfixed Brotli decoder"]
    assert faults("v2.0.1", "core_functions,parquet,json,icu") == [
        "pg_duckdb: not linked in: ['avro', 'httpfs', 'iceberg']"
    ]


def test_pg_duckdb_links_in_every_extension_it_loads():
    """DuckDB 2.0 only builds what duckdb_extension_load names: left out of the link line, httpfs
    and iceberg would be downloaded at run time."""
    text = (REPO / "scripts/build_pg_duckdb.sh").read_text()
    loaded = set(re.findall(r"^duckdb_extension_load\((\w+)", text, re.M))
    (linked,) = re.findall(r"^duckdb_extension_statically_link\(([^)]*)\)", text, re.M)
    assert loaded == set(linked.split()) == _smoke().LINKED_IN
    assert linked.split().index("avro") < linked.split().index("iceberg")
    assert linked.split().index("parquet") < linked.split().index("iceberg")


def test_pg_analytics_builds_the_patched_duckdb():
    text = BUILD.read_text()
    case = text[text.index("  pg_analytics)\n    echo") : text.index("== collect + relocate")]
    assert BROTLI_PATCH.relative_to(REPO).as_posix() in case
    assert "--fuzz=0" in case
    assert case.index("BROTLI_DECODER_ERROR_FORMAT_BLOCK_SWITCH") < case.index("cargo pgrx install")
    patch = BROTLI_PATCH.read_text()
    assert "https://github.com/google/brotli/releases/tag/v1.2.1" in patch
    assert "+  BROTLI_ERROR_CODE(_ERROR_FORMAT_, BLOCK_SWITCH, -17) SEPARATOR" in patch


def _require_fixed_brotli(version: str) -> subprocess.CompletedProcess[str]:
    text = BUILD.read_text()
    body = text[text.index("require_fixed_brotli() {") : text.index("cmake_link() {")]
    return subprocess.run(  # noqa: S603
        ["bash", "-c", f"set -euo pipefail\n{body}\nrequire_fixed_brotli Arrow '{version}'"],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("version", ["1.2.1", "1.2.10", "1.3.0"])
def test_a_fixed_brotli_is_built_in(version):
    assert _require_fixed_brotli(version).returncode == 0


@pytest.mark.parametrize("version", ["1.1.0", "1.2.0", "1.0.9", ""])
def test_an_unfixed_or_unread_brotli_fails_the_build(version):
    done = _require_fixed_brotli(version)
    assert done.returncode == 1
    assert "FAIL" in done.stdout


def test_the_arrow_fdws_take_a_pinned_vcpkg_and_check_its_brotli():
    text = BUILD.read_text()
    for ext in ("  parquet_fdw)\n    echo", "  parquet_s3_fdw)\n    echo"):
        case = text[text.index(ext) :]
        case = case[: case.index(";;")]
        installed = case.index("vcpkg_install")
        assert installed < case.index("require_fixed_brotli") < case.index("arrow_fdw ")
    assert re.fullmatch(r"[0-9a-f]{40}\n", (BUILD.parent / "vcpkg.commit").read_text())
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    for job in ("extras", "unix"):
        steps = {s.get("name", ""): s for s in jobs[job]["steps"]}
        assert "$(cat scripts/ci/vcpkg.commit)" in steps["Ensure vcpkg"]["run"]
        trees = [s for s in jobs[job]["steps"] if (s.get("with") or {}).get("path") == "~/vcpkg"]
        assert len(trees) == 2
        for tree in trees:
            assert "hashFiles('scripts/ci/vcpkg.commit')" in tree["with"]["key"]


def test_a_vendored_brotli_is_checked():
    """The darwin bundle ships Homebrew's Brotli, which its libcurl loads (pg_clickhouse)."""
    text = BUILD.read_text()
    vendor = text[text.index("  vendor() {") : text.index("  rpath_source() {")]
    assert "libbrotli*" in vendor and "require_fixed_brotli" in vendor


def test_the_smoke_reads_ordinary_zstd_and_brotli_files_through_every_reader():
    smoke = _smoke()
    asked: list[str] = []

    class Db:
        def psql(self, sql: str) -> str:
            asked.append(sql)
            codec = "BROTLI" if "brotli" in sql else "ZSTD"
            return f"codec={codec}" if "parquet_metadata" in sql else "got=7x"

    created = ["parquet_fdw", "parquet_s3_fdw", "pg_analytics", "pg_duckdb"]
    assert smoke._parquet_reads(Db(), created, "/b") == []
    for codec in ("zstd", "brotli"):
        path = f"/b/smoke_{codec}.parquet"
        assert sum(path in sql for sql in asked) == 2 + len(
            created
        )  # written, checked, read by each
