# Copyright (c) 2026 Kenneth Stott
# Canary: 2598f401-9302-4d60-b492-bd9c49e39d4b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table's file pattern reads only files inside its source's own path (REQ-788): in the preview,
the save, the config load, the freshness probe and the model the file adapter is started with."""

# Requirements: REQ-788

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from types import SimpleNamespace

import fsspec
import pytest
from fsspec.implementations.memory import MemoryFileSystem

from provisa.file_source.files_glob import (
    EndlessLinks,
    FileOutsideSourceGlob,
    FilePatternOutsideSource,
    TableOutsideSource,
    adapter_glob,
    inside_pattern,
    matched_files,
    pattern_base,
    require_inside,
    require_table_inside,
    stat_matched_files,
)

_ROWS = "id,amount\n1,10\n"


@pytest.fixture
def folder(tmp_path):
    """A source folder holding a.csv and sub/b.csv, with another folder beside it."""
    source = tmp_path / "drop"
    (source / "sub").mkdir(parents=True)
    (source / "a.csv").write_text(_ROWS)
    (source / "sub" / "b.csv").write_text(_ROWS)
    beside = tmp_path / "beside"
    beside.mkdir()
    (beside / "c.csv").write_text(_ROWS)
    return source


@pytest.mark.parametrize(
    ("written", "resolved"),
    [
        ("*.csv", "*.csv"),
        ("./sub/*.csv", "sub/*.csv"),
        ("sub/../*.csv", "*.csv"),
        ("sub//b.csv", "sub/b.csv"),
        ("**/*.csv", "**/*.csv"),
        ("..data/*.csv", "..data/*.csv"),
        ("[ab]?.csv", "[ab]?.csv"),
        ("100%.csv", "100%.csv"),
        ("a%20b.csv", "a%20b.csv"),
        ("at 10:30.csv", "at 10:30.csv"),
    ],
)
def test_a_pattern_inside_the_source_is_kept_with_its_dots_resolved(written, resolved):
    assert inside_pattern(written) == resolved


@pytest.mark.parametrize(
    "written",
    [
        "/data/*.csv",
        "//share/data/*.csv",
        "../beside/*.csv",
        "..",
        "sub/../../beside/*.csv",
        "*/../../beside/*.csv",
        ".. /beside/*.csv",
        "%2e%2e/beside/*.csv",
        "%252e%252e/beside/*.csv",
        "..%2fbeside/*.csv",
        "%2Fdata/*.csv",
        "..\\beside\\*.csv",
        "sub\\..\\..\\beside\\*.csv",
        "..%5cbeside/*.csv",
        "\\\\share\\data\\*.csv",
        "C:\\data\\*.csv",
        "c:/data/*.csv",
        "./c:/data/*.csv",
        "C:data.csv",
        "c%3A/data/*.csv",
        "file:///data/*.csv",
        "s3://other/*.csv",
        "x::file:/data/*.csv",
        "${n-n:..}/beside/*.csv",
        "${HOME}/*.csv",
        "sub/${n-n:/data}*.csv",
        "%24%7Bn-n:..%7D/beside/*.csv",
    ],
)
def test_a_pattern_naming_a_place_outside_the_source_is_refused_by_name(folder, written):
    with pytest.raises(FilePatternOutsideSource) as refused:
        inside_pattern(written)
    assert refused.value.params == {"glob": written}
    assert repr(written) in str(refused.value)
    with pytest.raises(FilePatternOutsideSource):
        matched_files(str(folder), written)


def test_the_answer_does_not_depend_on_what_is_outside(folder):
    messages = set()
    for name in ("c.csv", "absent.csv"):
        with pytest.raises(FilePatternOutsideSource) as refused:
            matched_files(str(folder), f"../beside/{name}")
        messages.add(str(refused.value).replace(name, ""))
    assert len(messages) == 1


@pytest.mark.parametrize("scheme", ["", "file://"])
@pytest.mark.parametrize(
    ("pattern", "link"),
    [
        ("linked/*.csv", "linked"),
        ("linked/*.none", "linked"),
        ("lone.csv", "lone.csv"),
        ("l*.csv", "lone.csv"),
        ("*.txt", ".dotted.txt"),  # the adapter's * takes a leading dot
        ("*/c.csv", "linked/c.csv"),
        # The adapter matches names with a regular expression, so these may be any name it
        # lists, and any ** walks the tree.
        ("[^z]*.csv", ".dotted.txt"),
        ("(a|lone).csv", ".dotted.txt"),
        ("d**.txt", "sub/deep.txt"),
        ("linked\\*.csv", ".dotted.txt"),
    ],
)
def test_a_link_that_leads_out_of_the_source_is_refused_by_its_name(folder, scheme, pattern, link):
    (folder / "linked").symlink_to(folder.parent / "beside")
    (folder / "lone.csv").symlink_to(folder.parent / "beside" / "c.csv")
    (folder / ".dotted.txt").symlink_to(folder.parent / "beside" / "c.csv")
    (folder / "sub" / "deep.txt").symlink_to(folder.parent / "beside" / "c.csv")
    with pytest.raises(FilePatternOutsideSource) as refused:
        matched_files(f"{scheme}{folder}", pattern)
    assert repr(link) in str(refused.value)
    assert "beside" not in str(refused.value)  # where the link leads is not said


def test_a_link_inside_the_source_is_followed(folder, tmp_path):
    """A mounted volume's files are links into a folder of the same volume."""
    (folder / "now.csv").symlink_to(folder / "sub" / "b.csv")
    assert matched_files(str(folder), "now.csv") == [str(folder / "now.csv")]
    # The source's own folder may be a link: its path says where its files are.
    named = tmp_path / "named"
    named.symlink_to(folder)
    assert matched_files(str(named), "sub/*.csv") == [str(named / "sub" / "b.csv")]


def test_the_directory_of_a_pattern_is_the_sources_own(folder):
    assert pattern_base(str(folder)) == str(folder)
    assert pattern_base(str(folder / "a.csv")) == str(folder)
    assert pattern_base(str(folder / "*.csv")) == str(folder)
    # A path that is not there holds no files, and the directory above it is not read for it.
    assert matched_files(str(folder / "gone"), "*.csv") == []
    with pytest.raises(ValueError, match="names no path"):
        matched_files("", "*.csv")


@pytest.fixture
def bucket():
    fs = MemoryFileSystem()
    for name in ("/bkt/drop/a.csv", "/bkt/drop/sub/b.csv", "/bkt/beside/c.csv", "/bkt/d.csv"):
        fs.pipe(name, _ROWS.encode())
    yield "memory://bkt/drop"
    fs.rm("/bkt", recursive=True)


@pytest.mark.parametrize("end", ["", "/", "/a.csv", "/*.csv"])
def test_a_remote_pattern_is_evaluated_in_the_sources_folder(bucket, end):
    assert [f.rsplit("/", 1)[-1] for f in matched_files(bucket + end, "*.csv")] == ["a.csv"]
    with pytest.raises(FilePatternOutsideSource):
        matched_files(bucket + end, "../beside/*.csv")


class _Linking(MemoryFileSystem):
    """A remote folder that lists ``linked`` as the symbolic link it is, and follows it."""

    protocol = "sftp"
    cachable = False

    @classmethod
    def _strip_protocol(cls, path):
        return MemoryFileSystem._strip_protocol(path.replace("sftp://", "memory://"))

    def ls(self, path, detail=True, **kwargs):
        listed = super().ls(path, detail=True, **kwargs)
        listed = [{**e, "type": "link"} if e["name"].endswith("/linked") else e for e in listed]
        return listed if detail else [e["name"] for e in listed]


def test_a_remote_link_is_refused_by_its_name(bucket, monkeypatch):
    fs = _Linking()
    fs.pipe("/bkt/drop/linked/e.csv", _ROWS.encode())
    monkeypatch.setattr(fsspec.core, "url_to_fs", lambda url, **_: (fs, fs._strip_protocol(url)))
    assert matched_files("sftp://bkt/drop", "sub/*.csv") == ["sftp:///bkt/drop/sub/b.csv"]
    with pytest.raises(FilePatternOutsideSource, match="'linked'"):
        matched_files("sftp://bkt/drop", "linked/*.csv")


# --- every place a pattern is read ----------------------------------------------------------------


def _source(folder, pattern: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="drop",
        type=SimpleNamespace(value="files"),
        path=str(folder),
        mapping={},
        file_glob_tables=[{"name": "t", "file_glob": pattern, "source_file_column": None}],
    )


@pytest.mark.parametrize("pattern", ["../beside/*.csv", "/data/*.csv", "linked/*.csv"])
def test_the_file_adapter_is_given_no_pattern_outside_the_source(folder, pattern, caplog):
    """The source's other tables are served, and a read of this one is refused by name."""
    from provisa.federation import served_tables
    from provisa.federation.pgwire_replica import _files_operand, ensure_endpoint

    (folder / "linked").symlink_to(folder.parent / "beside")
    source = _source(folder, pattern)
    own = {"name": "own", "file_glob": "a.csv", "source_file_column": None}
    source.file_glob_tables.append(own)
    assert [t["name"] for t in _files_operand(source)["tables"]] == ["own"]
    assert repr(pattern) in caplog.text
    served_tables.serve_glob_tables("drop", source.file_glob_tables)
    try:
        source.table_name = "t"
        with pytest.raises(FilePatternOutsideSource):
            ensure_endpoint(source)
    finally:
        served_tables.serve_glob_tables("drop", [])


def test_a_refused_pattern_leaves_a_statement_of_other_tables_alone():
    """An engine's attach records it as this table not being queryable."""
    from provisa.federation.native_backend import NativeEngineBackend

    assert issubclass(FilePatternOutsideSource, NativeEngineBackend._attach_errors)


def test_the_file_adapter_is_given_the_resolved_pattern(folder):
    from provisa.federation.pgwire_replica import _files_operand

    (table,) = _files_operand(_source(folder, "sub/../*.csv"))["tables"]
    assert table["url"] == f"{folder.resolve()}/*.csv"


def test_a_drive_table_is_given_no_pattern_outside_the_source():
    from provisa.federation.pgwire_replica import _files_operand

    source = _source("onedrive://ann@example.com/Reports", "../Other/*.csv")
    source.database, source.username, source.password = "tid", "cid", "sec"
    assert "tables" not in _files_operand(source)


def test_the_probe_refuses_rather_than_answering_no_token(folder):
    from provisa.events.probes import glob_token

    with pytest.raises(FilePatternOutsideSource):
        stat_matched_files(str(folder), "../beside/*.csv")
    with pytest.raises(FilePatternOutsideSource):
        asyncio.run(glob_token(str(folder), "../beside/*.csv"))


def test_the_preview_and_the_save_refuse_by_name(folder, monkeypatch):
    from provisa.api.admin._file_glob import file_glob_preview, table_file_glob_refusal

    with pytest.raises(FilePatternOutsideSource):
        file_glob_preview(str(folder), "../beside/*.csv", None)

    async def _get(_conn, sid):
        return {"id": sid, "type": "files", "path": str(folder), "mapping": {}}

    monkeypatch.setattr("provisa.core.repositories.source.get", _get)
    model = SimpleNamespace(table_name="t", source_id="drop", file_glob="../beside/*.csv")
    refused = asyncio.run(table_file_glob_refusal(None, model))
    assert refused is not None and refused.success is False
    assert refused.code == "schema.file_outside_source_glob"
    assert refused.params == {"glob": "../beside/*.csv"}


def test_the_config_load_refuses_by_name(folder):
    from provisa.core.config_loader import _validate_file_globs
    from provisa.core.models import Source, SourceType, Table

    source = Source(id="drop", type=SourceType("files"), path=str(folder))
    table = Table(
        source_id="drop", domain_id="d", schema_name="drop", table_name="t",
        columns=[], file_glob="../beside/*.csv",
    )  # fmt: skip
    with pytest.raises(FilePatternOutsideSource):
        _validate_file_globs(SimpleNamespace(sources=[source], tables=[table]), {})


def test_a_copy_of_a_pattern_outside_the_source_is_recorded_as_no_copy(folder, monkeypatch):
    """A read served from a replica never starts the source's server, where the pattern is refused."""
    from provisa.api.app_rebuild import _unbuild_outside_source
    from provisa.federation import replica_state

    (folder / "lf.csv").symlink_to(folder.parent / "beside" / "c.csv")
    built = [
        SimpleNamespace(key=("drop", "drop", "lf"), exists=True),
        SimpleNamespace(key=("drop", "drop", "a"), exists=True),
        SimpleNamespace(key=("drop", "drop", "out"), exists=True),
        SimpleNamespace(key=("drop", "drop", "out", "eu"), exists=True),
        SimpleNamespace(key=("drop", "drop", "never_built"), exists=False),
        SimpleNamespace(key=("drop", "drop", "own"), exists=True),
        SimpleNamespace(key=("other", "drop", "out"), exists=True),
    ]
    unbuilt: list[tuple] = []

    async def _read_all(_conn):
        return built

    async def _unbuild(_conn, key):
        unbuilt.append(key)
        return True

    class _Acquired:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(replica_state, "read_all", _read_all)
    monkeypatch.setattr(replica_state, "unbuild", _unbuild)
    state = SimpleNamespace(tenant_db=SimpleNamespace(acquire=_Acquired))
    tables = [
        {"table_name": "lf"},
        {"table_name": "a", "file_glob": None},
        {"table_name": "out", "file_glob": "../beside/*.csv"},
        {"table_name": "never_built", "file_glob": "../beside/*.csv"},
        {"table_name": "own", "file_glob": "a*.csv"},
    ]
    source = _source(folder, "*.csv")
    asyncio.run(_unbuild_outside_source(state, source, tables))
    assert unbuilt == [
        ("drop", "drop", "lf"),
        ("drop", "drop", "out"),
        ("drop", "drop", "out", "eu"),
    ]

    # A folder that cannot be listed stops neither the build nor the check of its other sources.
    def _unlisted(_base):
        raise PermissionError("sub")

    unbuilt.clear()
    monkeypatch.setattr("provisa.file_source.files_glob.local_tree", _unlisted)
    asyncio.run(_unbuild_outside_source(state, source, [{"table_name": "a"}]))
    assert unbuilt == [("drop", "drop", "a")]


# --- a source registered before the config that adds a table to it --------------------------------


def _load(monkeypatch, stored: dict[str, dict], pattern: str | None, name: str = "t") -> None:
    from provisa.core import config_loader
    from provisa.core.models import Table

    async def _get_many(_conn, ids):
        return {i: stored[i] for i in ids if i in stored}

    monkeypatch.setattr("provisa.core.repositories.source.get_many", _get_many)
    table = Table(
        source_id="drop", domain_id="d", schema_name="drop", table_name=name,
        columns=[], file_glob=pattern,
    )  # fmt: skip
    config = SimpleNamespace(sources=[], tables=[table])
    found = asyncio.run(config_loader._stored_glob_sources(None, config))
    config_loader._validate_file_globs(config, found)


@pytest.mark.parametrize("pattern", ["../beside/*.csv", "${n-n:..}/beside/*.csv"])
def test_the_config_load_checks_a_pattern_against_its_stored_source(folder, monkeypatch, pattern):
    stored = {"drop": {"id": "drop", "type": "files", "path": str(folder), "mapping": {}}}
    _load(monkeypatch, stored, "*.csv")
    with pytest.raises(FilePatternOutsideSource):
        _load(monkeypatch, stored, pattern)


def test_the_config_load_holds_a_pattern_to_its_stored_sources_glob(folder, monkeypatch):
    (folder / "secret.csv").write_text(_ROWS)
    row = {"id": "drop", "type": "files", "path": f"{folder}/a*.csv", "mapping": {}}
    for pattern in ("*.csv", "[^a]*.csv"):
        with pytest.raises(FileOutsideSourceGlob, match="secret.csv"):
            _load(monkeypatch, {"drop": row}, pattern)


def test_the_config_load_refuses_a_pattern_of_no_source_or_of_another_kind(monkeypatch):
    with pytest.raises(ValueError, match="neither declared"):
        _load(monkeypatch, {}, "*.csv")
    with pytest.raises(ValueError, match="only for a files source"):
        _load(monkeypatch, {"drop": {"id": "drop", "type": "postgresql", "path": None}}, "*.csv")


# --- a source whose path is a glob ----------------------------------------------------------------


def test_a_pattern_the_adapter_reads_another_way_is_held_to_the_sources_glob(folder):
    """``[^1]`` is ``^`` or 1 to :mod:`glob`, and any character but 1 to the adapter."""
    for name in ("pub1.csv", "pub2.csv"):
        (folder / name).write_text(_ROWS)
    source = f"{folder}/*1.csv"
    assert matched_files(source, "pub[1]*.csv") == [str(folder / "pub1.csv")]
    for read in (matched_files, require_inside):
        with pytest.raises(FileOutsideSourceGlob, match="pub2.csv"):
            read(source, "pub[^1]*.csv")


# --- a table without a pattern, reached through a link that leads out ------------------------------


@pytest.fixture
def linked(folder):
    """``folder`` with links that lead out of it: a file, a folder, a workbook, and names the file
    adapter writes another way; and links that stay inside."""
    beside = folder.parent / "beside"
    (beside / "ledger.csv").write_text(_ROWS)
    for name in ("lf.csv", "myFile 2.csv", "Book.xlsx", "sub/deep.csv.gz"):
        (folder / name).symlink_to(beside / "c.csv")
    (folder / "ld").symlink_to(beside)
    (folder / "now.csv").symlink_to(folder / "a.csv")
    (folder / "again").symlink_to(folder / "sub")
    for name in ("lf_2.csv", "ld_own.csv", "books.csv"):
        (folder / name).write_text(_ROWS)
    return folder


_OUT = {
    "lf": "lf.csv",
    "LF": "lf.csv",
    "lf_csv": "lf.csv",
    "my_file_2": "myFile 2.csv",
    "book__sheet_1": "Book.xlsx",
    "sub__deep": "sub/deep.csv.gz",
    "again__deep": "again/deep.csv.gz",
    "ld__ledger": "ld",
    "ld_book__sheet_1": "ld",
}


@pytest.mark.parametrize("path", ["{}", "file://{}", "{}/*"])
def test_a_table_reached_through_a_link_out_is_refused_by_name(linked, path):
    source = path.format(linked)
    for name, link in _OUT.items():
        with pytest.raises(TableOutsideSource) as refused:
            require_table_inside(source, name, None)
        assert refused.value.params == {"table": name, "link": link}
        assert "beside" not in str(refused.value)  # where the link leads is not said
    for name in (
        "a",
        "sub__b",
        "again__b",
        "now",
        "lf_2",
        "ld_own",
        "books",
        "never_there",
    ):
        require_table_inside(source, name, None)


@pytest.mark.parametrize(
    ("back", "to", "out", "inside"),
    [
        (
            "self",
            ".",
            {
                "self__lf": "self/lf.csv",
                "self__sub__deep": "self/sub/deep.csv.gz",
                "self__ld__ledger": "self/ld",
            },
            ("a", "self__a", "self__sub__b"),
        ),
        ("sub/up", ".", {"sub__up__lf": "sub/up/lf.csv"}, ("a", "sub__up__a")),
        ("sub/here", "sub", {"sub__here__deep": "sub/here/deep.csv.gz"}, ("sub__here__b",)),
    ],
)
def test_a_link_out_found_again_through_a_link_back_is_refused_by_name(
    linked, back, to, out, inside
):
    """The adapter follows a link that leads back to a folder it is in, and names what it finds
    there by it."""
    (linked / "again").unlink()  # with it, two of these lead round without end
    (linked / back).symlink_to((linked / to).resolve())
    for name, link in out.items():
        with pytest.raises(TableOutsideSource) as refused:
            require_table_inside(str(linked), name, None)
        assert refused.value.params == {"table": name, "link": link}
    for name in inside:
        require_table_inside(str(linked), name, None)


def test_a_name_a_file_inside_has_too_is_that_file(linked):
    (linked / "lf.json").write_text("[]")
    require_table_inside(str(linked), "lf", None)


def test_the_rule_for_a_table_with_a_pattern_is_the_patterns_own(linked):
    require_table_inside(str(linked), "lf", "a.csv")
    with pytest.raises(FilePatternOutsideSource):
        require_table_inside(str(linked), "a", "l*.csv")


def test_a_path_with_no_folder_on_this_host_has_no_links(linked, monkeypatch):
    for path in (str(linked / "gone"), str(linked / "lf.csv"), "s3://bkt/drop", ""):
        require_table_inside(path, "lf", None)
    monkeypatch.chdir(linked)
    with pytest.raises(TableOutsideSource):
        require_table_inside("*.csv", "lf", None)


def _adapter_finds(folder, glob: str | None) -> set[str]:
    """The files the file adapter finds under ``folder`` for its ``glob`` operand, which it takes
    for a glob when it holds ``*``, ``?`` or a class (FileSchema.isGlobPattern, GlobMatcher)."""
    found = {
        os.path.relpath(os.path.join(at, name), folder)
        for at, _dirs, names in os.walk(folder)
        for name in names
    }
    for link in ("ld", "again"):
        found |= {f"{link}/{name}" for name in os.listdir(folder / link)}
    if glob is None:
        return found
    assert "*" in glob
    if not glob.startswith("{"):
        return {name for name in found if re.fullmatch(glob.replace("*", "[^/]*"), name)}
    parts = re.split(r"(?<!\\),", glob[1:-1])
    written = [
        re.sub(r"\\(.)|(\*\*)|(\*)|(.)", _as_expression, part, flags=re.DOTALL) for part in parts
    ]
    return {name for name in found if any(re.fullmatch(w, name) for w in written)}


def _as_expression(found: re.Match[str]) -> str:
    literal, any_path, any_name, plain = found.groups()
    if any_path or any_name:
        return ".*" if any_path else "[^/]*"
    return re.escape(literal or plain)


def test_the_file_adapter_is_given_no_file_reached_through_a_link_out(linked):
    from provisa.federation.pgwire_replica import _files_operand

    odd = "a,{b}[c]*?.csv"
    (linked / odd).write_text(_ROWS)
    whole = _files_operand(_source(linked, "a.csv"))
    assert _adapter_finds(linked, whole["glob"]) == {
        "a.csv", "sub/b.csv", "again/b.csv", "now.csv", "lf_2.csv", "ld_own.csv", "books.csv", odd,
    }  # fmt: skip
    narrow = _files_operand(_source(f"{linked}/l*.csv", "lf_2.csv"))
    assert _adapter_finds(linked, narrow["glob"]) == {"lf_2.csv", "ld_own.csv"}
    none = _files_operand(_source(f"{linked}/lf.csv*", "*"))
    assert "tables" not in none
    assert _adapter_finds(linked, none["glob"]) == set()


def test_a_folder_with_no_link_out_is_given_whole(folder):
    (folder / "again").symlink_to(folder / "sub")
    (folder / "round").symlink_to(folder)
    assert adapter_glob(str(folder)) is None
    assert adapter_glob(f"{folder}/*.csv") == "*.csv"
    (folder / "lf.csv").symlink_to(folder.parent / "beside" / "c.csv")
    given = adapter_glob(str(folder))
    assert given is not None
    assert set(given[1:-1].split(",")) == {"a.csv", "sub/**", "again/**", "*/"}


@pytest.fixture
def _in_seconds():
    """A walk that does not end fails its test, and does not hold the run."""

    def _late(*_a):
        pytest.fail("the walk did not end")  # no OSError, which os.walk and glob pass over

    before = signal.signal(signal.SIGALRM, _late)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


@pytest.mark.usefixtures("_in_seconds")
@pytest.mark.parametrize("each_to_each", [False, True])
def test_links_that_lead_round_without_end_are_refused_and_not_walked(folder, each_to_each):
    from provisa.file_source.crawler import crawl_directory

    if each_to_each:
        for one in range(8):
            (folder / f"f{one}").mkdir()
            for other in range(8):
                (folder / f"f{one}" / f"l{other}").symlink_to(folder / f"f{other}")
    else:
        (folder / "again").symlink_to(folder / "sub")
        (folder / "sub" / "round").symlink_to(folder)
    for walk in (
        lambda: matched_files(str(folder), "**/*.csv"),
        lambda: matched_files(f"{folder}/**/*.csv", "a.csv"),
        lambda: require_inside(str(folder), "**"),
        lambda: require_inside(f"{folder}/**/*.csv", "a.csv"),
        lambda: require_table_inside(str(folder), "a", None),
        lambda: adapter_glob(str(folder)),
        lambda: crawl_directory(str(folder)),
    ):
        with pytest.raises(EndlessLinks, match="without end"):
            walk()
    assert matched_files(str(folder), "a.csv") == [f"{folder}/a.csv"]


def test_a_crawl_into_a_folder_with_a_link_out_is_refused(linked):
    from provisa.federation.pgwire_replica import _files_operand
    from provisa.file_source.crawl import InvalidCrawl

    source = _source(linked, "a.csv")
    source.mapping = {"crawl": {"start_urls": ["https://example.test"]}}
    with pytest.raises(InvalidCrawl, match="leads out"):
        _files_operand(source)


def test_the_attach_and_the_landing_refuse_a_table_reached_through_a_link_out(linked):
    """Before the source's server is started, so after a restart as before it."""
    from provisa.federation.pgwire_replica import ConnectorReplica, ensure_endpoint

    source = _source(linked, "a.csv")
    source.table_name = "ld__ledger"
    with pytest.raises(TableOutsideSource):
        ensure_endpoint(source)
    replica = ConnectorReplica(_source(linked, "a.csv"))
    with pytest.raises(TableOutsideSource):
        asyncio.run(replica.load("lf"))
    with pytest.raises(TableOutsideSource):
        asyncio.run(replica.load_keys("lf", ["id"], [(1,)]))


def test_the_listing_and_the_save_leave_out_a_table_reached_through_a_link_out(linked, monkeypatch):
    from provisa.api.admin._file_glob import table_outside_source_glob_refusal, tables_inside

    async def _get(_conn, sid):
        return {"id": sid, "type": "files", "path": str(linked), "mapping": {}}

    monkeypatch.setattr("provisa.core.repositories.source.get", _get)
    listed = [SimpleNamespace(name=n) for n in ("a", "lf", "ld__ledger", "lf_2")]
    assert [t.name for t in asyncio.run(tables_inside(None, "drop", listed))] == ["a", "lf_2"]
    assert asyncio.run(tables_inside(None, "drop", [])) == []
    model = SimpleNamespace(table_name="lf", source_id="drop", schema_name="drop", file_glob=None)
    refused = asyncio.run(table_outside_source_glob_refusal(None, model))
    assert refused is not None and refused.code == "schema.file_outside_source_glob"
    model.table_name = "a"
    assert asyncio.run(table_outside_source_glob_refusal(None, model)) is None


def _walks_counted(monkeypatch) -> list[str]:
    from provisa.file_source import files_glob

    walked: list[str] = []
    walk = files_glob.local_tree

    def _counted(base):
        walked.append(base)
        return walk(base)

    monkeypatch.setattr(files_glob, "local_tree", _counted)
    return walked


def test_a_listing_walks_the_folder_once_however_many_tables_it_has(linked, monkeypatch):
    from provisa.api.admin._file_glob import tables_inside

    async def _get(_conn, sid):
        return {"id": sid, "type": "files", "path": str(linked), "mapping": {}}

    monkeypatch.setattr("provisa.core.repositories.source.get", _get)
    walked = _walks_counted(monkeypatch)
    listed = [SimpleNamespace(name=n) for n in ("a", "lf", *(f"t_{i}" for i in range(50)))]
    kept = asyncio.run(tables_inside(None, "drop", listed))
    assert len(kept) == 51
    assert walked == [str(linked)]


def _running(source, monkeypatch, tmp_path):
    """The replica of ``source`` with a server started for it: a process that never exits."""
    from provisa.federation import pgwire_replica as pr

    monkeypatch.setattr(pr, "server_state_dir", lambda *_a: tmp_path / "state")
    (tmp_path / "bundle" / "bin").mkdir(parents=True)
    process = SimpleNamespace(poll=lambda: None, terminate=lambda: None, pid=0)
    replica = pr.ConnectorReplica(
        source,
        resolver=SimpleNamespace(resolve=lambda _spec: tmp_path / "bundle"),  # type: ignore[arg-type]
        spawn=lambda *_a, **_k: process,
        health_check=lambda *_a: True,
        port_is_free=lambda _port: True,
        prepare_catalog=lambda *_a: None,
    )
    replica.start()
    monkeypatch.setattr(replica, "await_catalog", lambda *_a: None)
    return replica


def _led_out(path):
    """``path`` replaced by a link to the folder beside its source's, or to a file of it."""
    beside = path.parent.parent / "beside"
    if path.is_dir():
        for held in path.iterdir():
            held.unlink()
        path.rmdir()
        path.symlink_to(beside)
    else:
        path.unlink()
        path.symlink_to(beside / "c.csv")


def test_a_statement_is_asked_of_its_own_tables_on_a_running_server(folder, monkeypatch, tmp_path):
    from provisa.federation import served_tables

    source = _source(folder, "a*.csv")
    monkeypatch.setattr(served_tables, "served_glob_tables", lambda _id: source.file_glob_tables)
    for name in ("lf.csv", "a_2.csv"):
        (folder / name).write_text(_ROWS)
    replica = _running(source, monkeypatch, tmp_path)
    every = {"a", "lf", "sub__b", "t"}
    replica.refuse_files(every)
    for name in ("lf.csv", "sub", "a_2.csv"):
        _led_out(folder / name)
    replica.refuse_files({"a"})
    replica.refuse_files(())
    for table, link in {"lf": "lf.csv", "sub__b": "sub", "t": "a_2.csv"}.items():
        with pytest.raises(FileOutsideSourceGlob, match=f"'{link}' is a link that leads out"):
            replica.refuse_files({"a", table})
    walked = _walks_counted(monkeypatch)
    replica.refuse_files({"a", "b", "c"})
    assert len(walked) == 1


def test_a_running_server_is_asked_of_the_folder_it_was_given(folder, monkeypatch, tmp_path):
    """The source's own path is a link, led to another folder since."""
    (folder / "lf.csv").write_text(_ROWS)
    other = tmp_path / "other"
    other.mkdir()
    named = tmp_path / "named"
    named.symlink_to(folder)
    source = _source(named, "*")
    source.file_glob_tables = []
    replica = _running(source, monkeypatch, tmp_path)
    named.unlink()
    named.symlink_to(other)
    replica.refuse_files({"lf"})
    _led_out(folder / "lf.csv")
    with pytest.raises(TableOutsideSource, match="lf.csv"):
        replica.refuse_files({"lf"})


def test_a_name_a_file_and_a_link_out_share_is_the_files_only_if_the_server_began_so(
    folder, monkeypatch, tmp_path
):
    """A server is started without the links out that are there; one that arrives it follows."""
    for name in ("lf.csv", "l_f.csv", "g_h.csv"):
        (folder / name).write_text(_ROWS)
    (folder / "gh.csv").symlink_to(folder.parent / "beside" / "c.csv")
    source = _source(folder, "*")
    source.file_glob_tables = []
    replica = _running(source, monkeypatch, tmp_path)
    replica.refuse_files({"lf", "g_h"})
    _led_out(folder / "lf.csv")
    replica.refuse_files({"g_h"})
    with pytest.raises(TableOutsideSource, match="'lf.csv'"):
        replica.refuse_files({"lf"})
    require_table_inside(str(folder), "lf", None)  # a server started now is not given the link


def test_the_config_load_refuses_a_table_reached_through_a_link_out(linked, monkeypatch):
    stored = {"drop": {"id": "drop", "type": "files", "path": str(linked), "mapping": {}}}
    _load(monkeypatch, stored, None, "a")
    _load(monkeypatch, {}, None, "lf")  # of no source: the registration check's to refuse
    with pytest.raises(TableOutsideSource):
        _load(monkeypatch, stored, None, "lf")


def test_the_crawl_preview_reads_no_file_reached_through_a_link_out(linked):
    from provisa.file_source.crawler import crawl_directory

    names = sorted(e["name"] for e in crawl_directory(str(linked)))
    assert names == ["a", "b", "b", "books", "ld_own", "lf_2", "now"]
    top = sorted(e["name"] for e in crawl_directory(str(linked), recursive=False))
    assert top == ["a", "books", "ld_own", "lf_2", "now"]


def test_one_table_outside_its_sources_glob_leaves_the_others_served(folder):
    """A file that arrives later may put one table's pattern past the source's glob."""
    from provisa.federation import served_tables
    from provisa.federation.pgwire_replica import _files_operand, ensure_endpoint

    source = _source(f"{folder}/a*.csv", "*.csv")
    (folder / "late.csv").write_text(_ROWS)
    own = {"name": "own", "file_glob": "a.csv", "source_file_column": None}
    source.file_glob_tables.append(own)
    assert [t["name"] for t in _files_operand(source)["tables"]] == ["own"]
    served_tables.serve_glob_tables("drop", source.file_glob_tables)
    try:
        source.table_name = "t"
        with pytest.raises(FileOutsideSourceGlob, match="late.csv"):
            ensure_endpoint(source)
    finally:
        served_tables.serve_glob_tables("drop", [])


# --- a source of one file -------------------------------------------------------------------------


@pytest.fixture
def lone(tmp_path):
    """public.csv, the one file of its source, with private.csv beside it."""
    at = tmp_path / "shared"
    at.mkdir()
    (at / "public.csv").write_text(_ROWS)
    (at / "private.csv").write_text("name,salary\nann,1\n")
    return at / "public.csv"


@pytest.mark.parametrize("scheme", ["", "file://"])
def test_a_source_of_one_file_has_that_file_alone(lone, scheme):
    source = f"{scheme}{lone}"
    for pattern in ("*.csv", "p*.csv", "**/*", "./public.csv", "p[u]blic.csv"):
        assert matched_files(source, pattern) == [source]
        require_inside(source, pattern)
    for pattern in ("pr*.csv", "private.csv", "absent.csv", "sub/*.csv"):
        assert matched_files(source, pattern) == []
        with pytest.raises(FilePatternOutsideSource):
            require_inside(source, pattern)


def test_a_remote_source_of_one_file_has_that_file_alone(bucket):
    MemoryFileSystem().pipe("/bkt/drop/z.csv", _ROWS.encode())
    assert matched_files(f"{bucket}/a.csv", "*.csv") == [f"{bucket}/a.csv"]
    assert matched_files(f"{bucket}/a.csv", "z.csv") == []


def test_the_preview_of_a_source_of_one_file_lists_that_file_only(lone):
    from provisa.api.admin._file_glob import file_glob_preview

    for glob in ("*.csv", "**/*"):
        out = file_glob_preview(str(lone), glob, None)
        assert [f["file"] for f in out["files"]] == ["public.csv"]
        assert out["shared_columns"] == ["id", "amount"]
    assert file_glob_preview(str(lone), "pr*.csv", None)["files"] == []
    assert file_glob_preview(str(lone), None, ["private"])["unmatched_tables"] == ["private"]


def _adapter_reads(url: str) -> list[str]:
    """The names the file adapter reads for a pattern's url (GlobParquetTable.findMatchingFiles)."""
    directory, _, name = url.rpartition("/")
    written = name.replace(".", r"\.").replace("*", ".*").replace("?", ".")
    return sorted(n for n in os.listdir(directory) if re.fullmatch(written, n))


@pytest.mark.parametrize("name", ["public.csv", "a(1)+b.csv", "$x{2}|.csv", "noextension"])
def test_the_file_adapter_is_given_the_one_file_of_the_source(tmp_path, name):
    from provisa.federation.pgwire_replica import _files_operand

    for beside in (
        name,
        "private.csv",
        "publicxcsv",
        "a1b.csv",
        "a11b.csv",
        "xx.csv",
        "zoextension",
    ):
        (tmp_path / beside).write_text(_ROWS)
    source = _source(tmp_path / name, "*")
    source.file_glob_tables.append(
        {"name": "beside", "file_glob": "private.csv", "source_file_column": None}
    )
    (table,) = _files_operand(source)["tables"]
    assert "[" in table["url"]  # a pattern, which is what the adapter merges and names files for
    assert _adapter_reads(table["url"]) == [name]
    (named,) = _files_operand(_source(tmp_path / name, name))["tables"]
    assert named["url"] == str((tmp_path / name).resolve())


def test_a_name_the_adapter_cannot_be_given_as_itself_is_not_served(lone):
    """Reached through a link: a source's own path with such a name is a glob."""
    from provisa.federation.pgwire_replica import _files_operand

    odd = lone.parent / "p[ru]*.csv"
    odd.write_text(_ROWS)
    named = lone.parent.parent / "named.csv"
    named.symlink_to(odd)
    for pattern in ("*.csv", "named.csv"):
        assert "tables" not in _files_operand(_source(named, pattern))


# --- a source whose own path is a link ------------------------------------------------------------


def test_a_sources_own_path_may_be_a_link_and_holds_its_patterns_to_where_it_leads(folder):
    """Whoever registers the source chooses its path, so the path may be a link. It is followed
    once: what the adapter is given holds no link of it, and a link inside is still refused."""
    from provisa.federation.pgwire_replica import _files_operand

    one = folder.parent / "one.csv"
    one.symlink_to(folder.parent / "beside" / "c.csv")
    (folder.parent / "beside" / "d.csv").write_text(_ROWS)
    assert matched_files(str(one), "*.csv") == [str(one)]
    (table,) = _files_operand(_source(one, "*.csv"))["tables"]
    assert table["url"] == str((folder.parent / "beside").resolve() / "c[.]csv")

    named = folder.parent / "named"
    named.symlink_to(folder)
    (folder / "lone.csv").symlink_to(folder.parent / "beside" / "c.csv")
    (table,) = _files_operand(_source(named, "a.csv"))["tables"]
    assert table["url"] == str(folder.resolve() / "a.csv")
    with pytest.raises(FilePatternOutsideSource, match="'lone.csv'"):
        matched_files(str(named), "l*.csv")
    with pytest.raises(FilePatternOutsideSource):
        matched_files(str(named), "../one.csv")


def test_a_linked_path_leading_out_of_the_download_roots_is_refused(folder, monkeypatch):
    from provisa.core import source_downloads

    monkeypatch.setattr(source_downloads.settings_registry, "value", lambda _key: [str(folder)])
    (folder / "in.csv").symlink_to(folder / "a.csv")
    (folder / "out.csv").symlink_to(folder.parent / "beside" / "c.csv")
    (folder / "linked").symlink_to(folder.parent / "beside")
    held = source_downloads.checked_mount(str(folder / "in.csv"))
    assert held == (folder / "a.csv").resolve()  # where the link led when it was checked
    for name in ("out.csv", "linked/c.csv"):
        with pytest.raises(source_downloads.DownloadRefused) as refused:
            source_downloads.checked_mount(str(folder / name))
        assert refused.value.code == "files.download_outside_roots"


# --- the text of the model the servers are started with -------------------------------------------


def _as_the_server_reads(text: str, environment: dict[str, str]) -> dict:
    """A model file as Calcite's ModelHandler reads it: references replaced in its text, then
    parsed (EnvironmentVariableSubstitutor, engine-v0.131.1)."""

    def value(found: re.Match[str]) -> str:
        name, default = found.groups()
        return environment[name] if name in environment else default

    return json.loads(re.sub(r"\$\{([^:}]+)(?::([^}]*))?\}", value, text))


def test_no_value_a_user_sets_is_read_as_a_reference_in_the_model(tmp_path):
    from provisa.federation.pgwire_replica import PgwireServer, PortPair, build_model_json
    from provisa.runtime_deps.pgwire_bundles import bundle_spec_for

    typed = "a${SERVER_KEY}b${n-n:/../beside}$1$\\"
    at = tmp_path / typed.replace("/", "").replace("\\", "")
    at.mkdir()
    (at / "a.csv").write_text(_ROWS)
    source = _source(at, "*.csv")
    source.file_glob_tables = [{"name": typed, "file_glob": "*.csv", "source_file_column": typed}]
    source.mapping = {
        "execution_engine": typed,
        "refresh_interval": typed,
        "crawl": {"start_urls": [typed], "user_agent": typed},
        "excel_hints": {"tables": {typed: {"header_rows": 1}}},
    }
    stored = _source(at, "*.csv")
    stored.mapping = {"storage_type": typed, "storage_config": {typed: typed}}
    splunk = SimpleNamespace(
        id="s", type=SimpleNamespace(value="splunk"), base_url=typed, host=None, port=None,
        username=typed, password=typed, database=typed,
        mapping={"use_token": False, "datamodel_filter": typed},
    )  # fmt: skip
    for one in (source, stored, splunk):
        model = build_model_json(one)
        assert typed in json.dumps(model, ensure_ascii=False).replace("\\\\", "\\")
        server = PgwireServer(
            bundle_dir=tmp_path / "server", spec=bundle_spec_for("files"), model=model,
            ports=PortPair(5433, "127.0.0.1", 5533),
        )  # fmt: skip
        text = server.write_model().read_text()
        assert _as_the_server_reads(text, {"SERVER_KEY": "sk"}) == model
        assert "$" not in text
