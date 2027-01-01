# Copyright (c) 2026 Kenneth Stott
# Canary: 73e8e844-0342-4a8d-be30-3d9e39f4519e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CVE-2026-111497: the Calcite file adapter's DuckDB (1.5.6) has the unfixed Brotli decoder, so a
Brotli Parquet file is refused by name before the adapter is given it; embedded ClickHouse is
locked at the first release with the fixed decoder and reads one."""

from __future__ import annotations

import asyncio
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from provisa.core.models import Source, SourceType
from provisa.federation import pgwire_replica as pr
from provisa.file_source import parquet_brotli
from provisa.file_source.crawl import CRAWLED_EXTENSIONS, InvalidCrawl, crawl_operand
from provisa.file_source.parquet_brotli import (
    CHECKED_TYPES,
    BrotliParquetRefused,
    ParquetNotChecked,
    may_match_parquet,
    refuse_brotli,
)

ROOT = Path(__file__).resolve().parents[2]


def _write(path: Path, codec: str | dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"id": [1, 2], "name": ["a", "b"]}), path, compression=codec)
    return path


def _files(path: Path | str, **fields) -> Source:
    return Source(id="drop", type=SourceType.files, path=str(path), **fields)


@pytest.mark.parametrize("codec", ["zstd", "snappy", "gzip", "lz4", "none"])
def test_a_file_with_no_brotli_column_is_given_to_the_adapter(tmp_path, codec):
    _write(tmp_path / "a.parquet", codec)
    (tmp_path / "b.csv").write_text("id\n1\n")
    refuse_brotli(_files(tmp_path), same_host=True)


def test_a_brotli_column_is_refused_by_name_with_the_way_out(tmp_path):
    held = _write(tmp_path / "2026" / "a.parquet", {"id": "zstd", "name": "brotli"})
    with pytest.raises(BrotliParquetRefused) as refused:
        refuse_brotli(_files(tmp_path), same_host=True)
    assert refused.value.params == {"source": "drop", "file": str(held), "column": "name"}
    said = str(refused.value)
    assert "'name'" in said and str(held) in said
    assert "zstd or snappy" in said and "DuckDB 2.0.1" in said


def test_every_parquet_named_file_is_read(tmp_path):
    _write(tmp_path / "a.parquet", "zstd")
    _write(tmp_path / "z.PARQUET", "brotli")
    with pytest.raises(BrotliParquetRefused):
        refuse_brotli(_files(tmp_path), same_host=True)


@pytest.mark.parametrize("scheme", ["", "file://"])
@pytest.mark.parametrize("link", ["linked", "one.parquet"])
def test_the_check_opens_only_files_inside_the_source(tmp_path, monkeypatch, scheme, link):
    """The adapter follows a link, so a Parquet file one leads out to is refused by name, whatever
    its codec, and is not opened to say so. A link that stays inside is followed."""
    folder = tmp_path / "drop"
    kept = _write(folder / "a.parquet", "zstd")
    (folder / "same.parquet").symlink_to(kept)
    outside = _write(tmp_path / "beside" / "b.parquet", "zstd")
    opened = []
    column_of = parquet_brotli.brotli_column
    monkeypatch.setattr(
        parquet_brotli, "brotli_column", lambda f: opened.append(f.name) or column_of(f)
    )
    refuse_brotli(_files(f"{scheme}{folder}"), same_host=True)
    assert sorted(Path(name).name for name in opened) == ["a.parquet", "same.parquet"]
    (folder / link).symlink_to(outside if link.endswith(".parquet") else outside.parent)
    with pytest.raises(ParquetNotChecked, match="it is a link that leads out") as refused:
        refuse_brotli(_files(f"{scheme}{folder}"), same_host=True)
    assert link in refused.value.params["file"]
    assert all(Path(name).parent == folder for name in opened)
    # One that the source's own glob leaves out stops nothing.
    refuse_brotli(_files(f"{folder}/a.*"), same_host=True)


def test_a_file_that_is_not_readable_as_parquet_is_refused(tmp_path):
    (tmp_path / "a.parquet").write_text("not a parquet file")
    with pytest.raises(ParquetNotChecked, match="a.parquet"):
        refuse_brotli(_files(tmp_path), same_host=True)


def test_a_file_that_arrives_or_is_replaced_later_is_refused(tmp_path):
    source = _files(tmp_path)
    kept = _write(tmp_path / "a.parquet", "zstd")
    refuse_brotli(source, same_host=True)
    later = _write(tmp_path / "b.parquet", "brotli")
    with pytest.raises(BrotliParquetRefused):
        refuse_brotli(source, same_host=True)
    later.unlink()
    refuse_brotli(source, same_host=True)
    _write(kept, "brotli")
    with pytest.raises(BrotliParquetRefused):
        refuse_brotli(source, same_host=True)


def test_an_unchanged_file_is_not_opened_again(tmp_path, monkeypatch):
    _write(tmp_path / "a.parquet", "zstd")
    refuse_brotli(_files(tmp_path), same_host=True)
    monkeypatch.setattr(parquet_brotli, "brotli_column", lambda _file: pytest.fail("read again"))
    refuse_brotli(_files(tmp_path), same_host=True)


def test_only_the_files_the_sources_glob_decides_are_checked(tmp_path):
    _write(tmp_path / "in" / "a.parquet", "zstd")
    _write(tmp_path / "out" / "b.parquet", "brotli")
    refuse_brotli(_files(tmp_path / "in" / "*.parquet"), same_host=True)
    refuse_brotli(_files(f"{tmp_path}/**/a*.parquet"), same_host=True)
    refuse_brotli(_files(f"{tmp_path}/**/*.csv"), same_host=True)
    for glob in ("**/*.parquet", "*/[b]*", "o?t/*", "*/{a,b}.parquet"):
        with pytest.raises(BrotliParquetRefused):
            refuse_brotli(_files(f"{tmp_path}/{glob}"), same_host=True)


@pytest.mark.parametrize(
    "pattern, may",
    [
        ("*.csv", False),
        ("*.csv.gz", False),
        ("*.parquet", True),
        ("*.PARQUET.gz", True),
        ("*", True),
        ("*.{csv,parquet}", True),
        ("*.parque[t]", True),
    ],
)
def test_what_a_glob_may_match(pattern, may):
    assert may_match_parquet(pattern) is may


def test_a_path_only_the_engine_sees_is_refused_unless_it_names_no_parquet(tmp_path):
    missing = tmp_path / "engine-only"
    refuse_brotli(_files(missing), same_host=True)  # the adapter on this host finds nothing there
    refuse_brotli(_files(missing / "*.csv"), same_host=False)
    csv = Source(id="c", type=SourceType.csv, path=str(missing / "c.csv"))
    refuse_brotli(csv, same_host=False)
    one = Source(id="p", type=SourceType.parquet, path=str(missing / "p.parquet"))
    for source in (_files(missing), _files(missing / "*"), one):
        with pytest.raises(ParquetNotChecked):
            refuse_brotli(source, same_host=False)


def test_a_remote_file_is_checked_through_its_transport():
    import fsspec

    fs = fsspec.filesystem("memory")
    with fs.open("/brotli-check/a.parquet", "wb") as out:
        pq.write_table(pa.table({"id": [1]}), out, compression="zstd")
    source = _files("memory://brotli-check")
    try:
        refuse_brotli(source, same_host=False)
        with fs.open("/brotli-check/b.parquet", "wb") as out:
            pq.write_table(pa.table({"id": [1]}), out, compression="brotli")
        with pytest.raises(BrotliParquetRefused):
            refuse_brotli(source, same_host=False)
    finally:
        fs.rm("/brotli-check", recursive=True)


def test_a_store_provisa_does_not_list_is_refused():
    source = _files("", mapping={"storage_type": "sftp", "storage_config": {}})
    with pytest.raises(ParquetNotChecked, match="sftp"):
        refuse_brotli(source, same_host=True)


def test_a_file_is_parquet_by_what_it_is_and_not_by_its_ending(tmp_path):
    folder = tmp_path / "drop"
    folder.mkdir()
    (folder / "a.csv").write_text("id\n1\n")
    (folder / "empty.csv").write_text("")
    refuse_brotli(_files(folder), same_host=True)
    held = _write(folder / "b.csv", "zstd")
    for path in (folder, f"{folder}/*.csv", held, f"file://{folder}"):
        refuse_brotli(_files(path), same_host=True)
    _write(held, "brotli")
    for path in (folder, f"{folder}/*.csv", held, f"file://{folder}"):
        with pytest.raises(BrotliParquetRefused, match="b.csv"):
            refuse_brotli(_files(path), same_host=True)
    refuse_brotli(_files(f"{folder}/a*.csv"), same_host=True)


def test_a_link_out_that_is_not_named_parquet_stops_no_other_table(tmp_path):
    """The adapter is not given it, and it is not opened."""
    folder = tmp_path / "drop"
    _write(folder / "a.parquet", "zstd")
    (folder / "lf.csv").symlink_to(_write(tmp_path / "beside" / "b.parquet", "brotli"))
    refuse_brotli(_files(folder), same_host=True)


@pytest.mark.parametrize("at", ["ld", "sub/ld"])
def test_a_folder_reached_through_a_link_out_is_refused_by_the_link_alone(tmp_path, at):
    folder, beside = tmp_path / "drop", tmp_path / "beside"
    (folder / "sub").mkdir(parents=True)
    _write(beside / "deep" / "held.parquet", "zstd")
    (folder / at).symlink_to(beside)
    with pytest.raises(ParquetNotChecked) as refused:
        refuse_brotli(_files(folder), same_host=True)
    assert refused.value.params["file"] == str(folder / at)
    assert "leads out of the source's folder" in str(refused.value)
    (beside / "deep" / "held.parquet").unlink()
    (beside / "deep").chmod(0)
    try:
        with pytest.raises(ParquetNotChecked, match="cannot be listed") as refused:
            refuse_brotli(_files(folder), same_host=True)
    finally:
        (beside / "deep").chmod(0o755)
    for told in (str(refused.value), *refused.value.params.values()):
        assert "deep" not in told and "held" not in told
    assert str(folder / at) in str(refused.value)


def test_a_file_already_read_is_not_opened_again_whatever_it_is(tmp_path, monkeypatch):
    (tmp_path / "a.csv").write_text("id\n1\n")
    refuse_brotli(_files(tmp_path), same_host=True)
    monkeypatch.setattr(parquet_brotli, "_opened", lambda _file: pytest.fail("opened again"))
    refuse_brotli(_files(tmp_path), same_host=True)


# -- where it is asked ---------------------------------------------------------


class _Unresolved:
    def resolve(self, spec):
        pytest.fail("the bundle was resolved for a refused source")


def test_the_files_server_is_not_started_on_a_brotli_file(tmp_path):
    _write(tmp_path / "a.parquet", "brotli")
    replica = pr.ConnectorReplica(_files(tmp_path), resolver=_Unresolved())
    for use in (replica.start, replica.endpoint, replica.require_serving):
        with pytest.raises(BrotliParquetRefused):
            use()
    with pytest.raises(BrotliParquetRefused):
        asyncio.run(replica.load("a"))


def test_a_statement_is_refused_when_a_brotli_file_arrives_on_a_running_server(tmp_path):
    replica = pr.ConnectorReplica(_files(tmp_path), resolver=_Unresolved())
    replica.require_serving()  # no server yet, nothing refused
    _write(tmp_path / "a.parquet", "brotli")
    with pytest.raises(BrotliParquetRefused):
        replica.require_serving()


class _Bundle:
    def __init__(self, at: Path) -> None:
        (at / "bin").mkdir(parents=True)
        self.at = at

    def resolve(self, _spec):
        return self.at


def _replica(tmp_path: Path, monkeypatch, path: Path) -> pr.ConnectorReplica:
    """A files replica on ``path`` whose server is a process that never exits."""
    monkeypatch.setattr(pr, "server_state_dir", lambda *_a: tmp_path / "state")
    process = SimpleNamespace(poll=lambda: None, terminate=lambda: None, pid=0)
    return pr.ConnectorReplica(
        _files(path),
        resolver=_Bundle(tmp_path / "bundle"),
        spawn=lambda *_a, **_k: process,
        health_check=lambda *_a: True,
        port_is_free=lambda _port: True,
    )


def test_the_file_a_one_file_sources_link_leads_to_is_what_is_checked(tmp_path, monkeypatch):
    good = tmp_path / "good.csv"
    good.write_text("id\n1\n")
    link = tmp_path / "link.csv"
    link.symlink_to(good)
    refuse_brotli(_files(link), same_host=True)
    link.unlink()
    link.symlink_to(_write(tmp_path / "real.parquet", "brotli"))
    replica = pr.ConnectorReplica(_files(link), resolver=_Unresolved())
    for use in (replica.start, replica.endpoint, replica.require_serving):
        with pytest.raises(BrotliParquetRefused):
            use()


@pytest.mark.parametrize("folder", [False, True])
def test_a_running_server_is_asked_of_the_file_it_reads(tmp_path, monkeypatch, folder):
    """It was given where the source's link led when it started, and reads that."""
    first, second = tmp_path / "first", tmp_path / "second"
    read, other = _write(first / "a.parquet", "zstd"), _write(second / "a.parquet", "zstd")
    link = tmp_path / ("link" if folder else "link.csv")
    link.symlink_to(first if folder else read)
    replica = _replica(tmp_path, monkeypatch, link)
    replica.start()
    link.unlink()
    link.symlink_to(second if folder else other)
    _write(read, "brotli")
    with pytest.raises(BrotliParquetRefused, match="first"):
        replica.require_serving()


def test_a_link_led_elsewhere_between_the_check_and_the_start_is_refused(tmp_path, monkeypatch):
    good = tmp_path / "good.csv"
    good.write_text("id\n1\n")
    link = tmp_path / "link.csv"
    link.symlink_to(good)
    replica = _replica(tmp_path, monkeypatch, link)
    bad = _write(tmp_path / "bad.parquet", "brotli")
    resolve = replica._resolver.resolve

    def _moved(spec):
        link.unlink()
        link.symlink_to(bad)
        return resolve(spec)

    monkeypatch.setattr(replica._resolver, "resolve", _moved)
    with pytest.raises(BrotliParquetRefused):
        replica.start()
    assert replica._server is None


def test_an_attach_skips_a_refused_source_by_name():
    assert issubclass(BrotliParquetRefused, pr.server_start_errors())


def test_trino_is_given_no_catalog_over_a_brotli_file(tmp_path, monkeypatch):
    from provisa.core import catalog
    from provisa.federation.backend import TrinoBackend
    from provisa.federation.engine import build_trino_engine

    made: list[str] = []
    monkeypatch.setattr(catalog, "create_catalog", lambda _conn, s, *_a, **_k: made.append(s.id))
    backend = TrinoBackend(build_trino_engine())
    state = SimpleNamespace(engine_conn=object(), engine_conn_kwargs=None)
    monkeypatch.setattr("provisa.api.org_runtime.attach_record_of", lambda _state: None)
    held = _write(tmp_path / "p.parquet", "zstd")
    sources = (_files(tmp_path), Source(id="p", type=SourceType.parquet, path=str(held)))
    for source in sources:
        backend.register_source(state, source, "", made_at=1)
    assert made == ["drop", "p"]
    _write(held, "brotli")
    for source in sources:
        with pytest.raises(BrotliParquetRefused):
            backend.register_source(state, source, "", made_at=1)
    assert made == ["drop", "p"]


def test_a_statement_is_checked_on_the_engine_that_holds_the_adapter_only(tmp_path, monkeypatch):
    from provisa.federation import bundled_duckdb, registry_view
    from provisa.federation.engine import build_duckdb_engine, build_trino_engine

    _write(tmp_path / "a.parquet", "brotli")

    async def registered(_state):
        return [_files(tmp_path)]

    monkeypatch.setattr(registry_view, "registered_sources", registered)

    def state(engine):
        return SimpleNamespace(
            federation_engine=SimpleNamespace(engine=engine), source_types={"drop": "files"}
        )

    ask = bundled_duckdb.refuse_brotli_on_engine
    asyncio.run(ask(state(build_duckdb_engine()), ["drop"]))  # its pgwire server is asked instead
    asyncio.run(ask(state(build_trino_engine()), ["other"]))
    with pytest.raises(BrotliParquetRefused):
        asyncio.run(ask(state(build_trino_engine()), ["drop"]))
    assert not bundled_duckdb.reads_in_the_engine(build_duckdb_engine(), "parquet")
    adapters = {
        t for t, c in build_trino_engine().connectors.items() if c.reads_with_bundled_duckdb
    }
    assert adapters <= CHECKED_TYPES


def test_a_statement_is_not_checked_against_a_source_moved_since_its_model(tmp_path, monkeypatch):
    """REQ-1914: the check reads the files where the source's row says they are, so the row is one
    of the model the statement was compiled under."""
    from provisa.api.errors import SourceBeingRebuilt
    from provisa.api.org_runtime import OrgRuntime
    from provisa.federation import bundled_duckdb, registry_view
    from provisa.federation.engine import build_trino_engine

    runtime = OrgRuntime(org_id="default")
    runtime.sources_at = 5

    class _State:
        federation_engine = SimpleNamespace(engine=build_trino_engine())
        source_types = {"drop": "files"}

        def _active_runtime(self):
            return runtime

    async def registered(_state):
        return [_files(tmp_path)]

    checked: list[str] = []
    monkeypatch.setattr(registry_view, "registered_sources", registered)
    monkeypatch.setattr(
        bundled_duckdb, "refuse_brotli_read_by", lambda _engine, source: checked.append(source.id)
    )
    runtime.source_versions_now = {"drop": 7}
    with pytest.raises(SourceBeingRebuilt):
        asyncio.run(bundled_duckdb.refuse_brotli_on_engine(_State(), ["drop"]))
    assert checked == []


def test_a_crawl_lands_no_parquet_file():
    crawl = {"start_urls": ["https://example.test/a"]}
    operand = crawl_operand("wiki", {"crawl": crawl})
    assert operand is not None
    assert operand["allowedFileExtensions"] == list(CRAWLED_EXTENSIONS)
    assert "parquet" not in CRAWLED_EXTENSIONS
    with pytest.raises(InvalidCrawl, match="does not land Parquet"):
        crawl_operand("wiki", {"crawl": {**crawl, "allowed_file_extensions": ["csv", ".Parquet"]}})


def test_a_source_saved_with_a_parquet_crawl_is_not_queryable_and_stops_nothing_else(tmp_path):
    """A Wikipedia source saved before the check names Parquet in its stored crawl: an engine's
    attach skips it by name, as any source whose server cannot start."""
    from provisa.federation.native_backend import NativeEngineBackend
    from provisa.federation.pgwire_replica import build_model_json

    saved = {
        "start_urls": ["https://example.test/a"],
        "allowed_file_extensions": ["csv", "parquet"],
    }
    source = Source(id="wiki", type=SourceType.files, path=str(tmp_path), mapping={"crawl": saved})
    with pytest.raises(NativeEngineBackend._attach_errors, match="allowed_file_extensions"):
        build_model_json(source)


def test_the_adapter_this_stands_in_for_is_the_pinned_one():
    """The check goes when the adapter's DuckDB is 2.0.1 or later: a new release is looked at."""
    from provisa.runtime_deps.pgwire_bundles import RELEASE_TAG

    assert RELEASE_TAG == "engine-v0.131.1", "read its duckdb_jdbc version (parquet_brotli)"


# -- embedded ClickHouse -------------------------------------------------------


def test_every_lock_holds_a_chdb_with_the_fixed_brotli():
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    mirror = (ROOT / "packaging/pypi/requirements-embedded.lock").read_text()
    held = [p["version"] for p in packages if p["name"] == "chdb-core"]
    held += re.findall(r"^chdb-core==([\d.]+)", mirror, re.M)
    assert len(held) == 2
    for version in held:
        assert tuple(map(int, version.split("."))) >= (26, 11, 1), "26.11.1 has Brotli 1.2.1"


@pytest.mark.parametrize("codec", ["brotli", "zstd"])
def test_embedded_clickhouse_is_a_fixed_one_and_reads_the_file(tmp_path, codec):
    chdb = pytest.importorskip("chdb")  # no Windows wheel
    held = _write(tmp_path / "a.parquet", codec)
    version = str(chdb.query("SELECT version()", "TabSeparatedRaw")).strip()
    assert tuple(int(n) for n in version.split(".")[:2]) >= (26, 11)
    rows = chdb.query(f"SELECT id, name FROM file('{held}', Parquet) ORDER BY id", "CSV")
    assert str(rows) == '1,"a"\n2,"b"\n'
