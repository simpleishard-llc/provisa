# Copyright (c) 2026 Kenneth Stott
# Canary: ee79a2b2-a7cb-4690-af99-a3d89eead80c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The setup-effort comparison's pieces that need no stack (REQ-2396, claim 4): each product's
manifest says a step-by-step path the harness can carry out, the tally counts what a new user
writes, types and clicks, the committed report states that tally, Provisa's config file loads
through the server's own loader, and every product spells every form. The steps are carried out
end to end in tests/integration/test_bench_setup_effort_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH / "setup-effort"))

import setup_effort as se  # noqa: E402

REPORT = BENCH / "results" / "setup-effort-2026-12-22.md"
MANIFESTS = {p: se.load_manifest(p) for p in se.PRODUCTS}
UI_MANIFESTS = {p: se.load_manifest(p) for p in se.UI_PATHS}


def test_every_product_has_a_manifest_with_one_start_step() -> None:
    for product, manifest in MANIFESTS.items():
        assert manifest.product == product
        assert [s.phase for s in manifest.steps].count("start") == 1
        assert manifest.docs, f"{product} names no documentation for its path"


def test_the_committed_report_states_the_tally_of_the_committed_manifests() -> None:
    every = {**MANIFESTS, **UI_MANIFESTS}
    table = se.tally_table(se.tally(every[p]) for p in se.PRODUCTS + se.UI_PATHS)
    assert REPORT.is_file(), f"no report at {REPORT}"
    assert table in REPORT.read_text(), "the report's tally is not the manifests' (run count)"
    console = se.console_table(
        se.tally(m) for m in every.values() if any(s.kind == "console" for s in m.steps)
    )
    assert console in REPORT.read_text(), "the report's console table is not the manifests'"


def test_the_ui_path_is_counted_by_input_and_page_beside_hasuras_console() -> None:
    hasura = se.tally(MANIFESTS["hasura"])
    assert (hasura.clicks, hasura.typed, hasura.picks) == (19, 5, 6)
    assert hasura.clicks + hasura.typed + hasura.picks == hasura.console_actions
    assert hasura.pages is None  # its pages were not measured
    ui = UI_MANIFESTS["provisa-ui"]
    assert ui.spelling == "provisa"  # it serves the API the config-file path serves
    assert ui.root_prefix == ""  # a fresh install has domains off: no domain prefix
    assert all(m.root_prefix == "" for m in MANIFESTS.values())
    tally = se.tally(ui)
    assert tally.clicks + tally.typed + tally.picks == tally.console_actions > 0
    assert tally.pages is not None and tally.pages[0] == "/sources"
    assert tally.hand_lines == 0
    assert se.console_steps("provisa-ui")[0] == {
        "action": ui.steps[[s.kind for s in ui.steps].index("console")].raw["action"],
        "input": "click",
        "page": tally.pages[0],
    }


def test_a_console_step_without_its_input_kind_is_refused(tmp_path: Path) -> None:
    (tmp_path / "hasura").mkdir()
    raw = yaml.safe_load((MANIFESTS["hasura"].directory / "steps.yaml").read_text())
    del next(s for s in raw["steps"] if s["kind"] == "console")["input"]
    (tmp_path / "hasura" / "steps.yaml").write_text(yaml.safe_dump(raw))
    with pytest.raises(se.ManifestError, match="input None"):
        se.load_manifest("hasura", root=tmp_path)


def test_the_ui_path_is_asked_only_the_forms_of_one_source_and_its_tables() -> None:
    every = tuple(f.id for f in se.forms())
    assert all(m.forms == every for m in MANIFESTS.values())
    # Maintainer 2026-12-22: the admin UI's measure stops at the source and its tables, so the
    # relationship's form and the restricted role's are not asked of it, nor of Hasura's console
    # path to the same place.
    for ui in UI_MANIFESTS.values():
        assert ui.forms == ("point_lookup", "filtered_list", "aggregate"), ui.product


def test_hasura_starts_with_only_its_metadata_database_and_no_source() -> None:
    """Maintainer 2026-12-22: Provisa's start names no database, so Hasura's names none either; the
    source is connected in the console, by its URL, as Provisa's admin UI connects it."""
    for manifest in (MANIFESTS["hasura"], UI_MANIFESTS["hasura-ui"]):
        [start] = [s for s in manifest.steps if s.phase == "start"]
        for command in (start.raw["text"], start.raw["run"]):
            assert "HASURA_GRAPHQL_METADATA_DATABASE_URL=" in command
            assert "HASURA_GRAPHQL_DATABASE_URL" not in command
        assert "{metadata_url_network}" in start.raw["run"]
        assert "{database_url_network}" not in start.raw["run"]


def test_hasuras_console_path_is_the_hasura_manifests_through_the_tracking() -> None:
    """The measured console path (hasura-ui) is the timed manifest's, command for command and step
    for step, up to the save that tracks both tables; only the relationship and the permission
    follow it there."""
    full, ui = MANIFESTS["hasura"], UI_MANIFESTS["hasura-ui"]
    assert ui.spelling == "hasura"
    assert ui.graphql_path == full.graphql_path
    assert [s.raw for s in ui.steps] == [s.raw for s in full.steps[: len(ui.steps)]]
    *_, last = ui.steps
    assert last.raw["api"]["type"] == "bulk"
    assert {a["args"]["table"] for a in last.raw["api"]["args"]} == {"taxi_zones", "taxi_trips"}
    saves = [s.raw["api"]["type"] for s in ui.steps if "api" in s.raw]
    assert saves == ["pg_add_source", "bulk"]


def test_the_side_by_side_puts_the_two_console_paths_action_by_action() -> None:
    table = se.side_by_side_table("provisa-ui", "hasura-ui")
    left = [s["action"] for s in se.console_steps("provisa-ui")]
    right = [s["action"] for s in se.console_steps("hasura-ui")]
    assert table.splitlines()[-1] == f"| **{len(left)} actions** | **{len(right)} actions** |"
    assert len(table.splitlines()) == 2 + max(len(left), len(right)) + 1
    assert table in REPORT.read_text(), (
        "the report's side-by-side is not the manifests' (run count)"
    )


def test_a_replayed_save_is_filled_from_the_stack(tmp_path: Path) -> None:
    stack = se.Stack(tmp_path, "net", "pg", 1, "db", "u", "p", 2, "x")
    [api] = [
        s.raw["api"]
        for s in UI_MANIFESTS["hasura-ui"].steps
        if s.raw.get("api", {}).get("type") == "pg_add_source"
    ]
    filled = se.fill_api(api, stack)
    assert filled["type"] == "pg_add_source"
    assert filled["args"]["configuration"]["connection_info"] == {
        "database_url": "postgres://u:p@pg:5432/db"
    }
    assert api["args"]["configuration"]["connection_info"]["database_url"] == (
        "{database_url_network}"
    )
    assert stack.metadata_url_network == "postgres://u:p@pg:5432/postgres"


def test_a_manifest_naming_a_form_the_bench_has_not_is_refused(tmp_path: Path) -> None:
    (tmp_path / "provisa-ui").mkdir()
    raw = yaml.safe_load((UI_MANIFESTS["provisa-ui"].directory / "steps.yaml").read_text())
    raw["forms"] = ["point_lookup", "no_such_form"]
    (tmp_path / "provisa-ui" / "steps.yaml").write_text(yaml.safe_dump(raw))
    with pytest.raises(se.ManifestError, match="no_such_form"):
        se.load_manifest("provisa-ui", root=tmp_path)


def test_a_prefixed_api_is_asked_its_root_field_prefixed_and_read_back_unprefixed() -> None:
    by_id = {f.id: f for f in se.forms()}
    nested = by_id["nested_one_to_many"].spellings["provisa"].query
    named = se.prefixed_query(nested, "t__")
    assert named.startswith("query($zone: Int!) { t__taxiZones(")
    assert " taxiTrips(" in named  # the nested field is not a root field
    assert se.prefixed_query(nested, "") == nested
    with pytest.raises(ValueError, match="no root field"):
        se.prefixed_query("{ taxiTrips { tripId } }", "t__")


def test_lines_skip_blank_and_comment_only_lines() -> None:
    text = "# a comment\n\nkey: value  # trailing comment counts\n  - item\n   \n"
    assert se.code_lines(text, ("#",)) == 2
    assert se.code_lines("// x\nconst a = 1;\n-- not a js comment\n", ("//",)) == 2


def test_a_file_with_no_comment_rule_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("x\n")
    with pytest.raises(ValueError, match="no comment rule"):
        se.file_lines(path)


def test_the_tally_counts_written_lines_edits_commands_and_console_actions() -> None:
    tallies = {p: se.tally(MANIFESTS[p]) for p in se.PRODUCTS}
    hasura = tallies["hasura"]
    assert hasura.console_actions == 30
    assert hasura.hand_lines == 0
    assert hasura.commands == 2
    apollo = tallies["apollo"]
    assert apollo.edited_lines == 3  # DATABASE_URL in .env, the two relation fields in the schema
    assert [f for f, _ in apollo.files_written] == ["server.ts"]
    provisa = tallies["provisa"]
    assert [f for f, _ in provisa.files_written] == ["provisa.yaml"]
    assert provisa.console_actions == 0
    assert provisa.hand_lines == se.file_lines(MANIFESTS["provisa"].directory / "provisa.yaml")


def test_every_hasura_save_is_replayed_as_a_metadata_call() -> None:
    saves = [s.raw["api"] for s in MANIFESTS["hasura"].steps if "api" in s.raw]
    assert [a["type"] for a in saves] == [
        "pg_add_source",
        "bulk",
        "pg_create_array_relationship",
        "pg_create_select_permission",
    ]
    assert saves[0]["args"]["configuration"]["connection_info"] == {
        "database_url": "{database_url_network}"
    }
    relationship = saves[2]["args"]["using"]["manual_configuration"]
    assert relationship["column_mapping"] == {"location_id": "pickup_zone_id"}
    permission = saves[3]["args"]
    assert permission["role"] == se.RESTRICTED_ROLE
    assert permission["permission"]["filter"] == {"payment_type": {"_eq": 1}}


def test_provisa_yaml_loads_through_the_servers_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes

    for name, value in {
        "TLC_PG_HOST": "127.0.0.1",
        "TLC_PG_PORT": "5432",
        "TLC_PG_DATABASE": "provisa_bench",
        "TLC_PG_USER": "provisa",
        "TLC_PG_PASSWORD": "provisa",
    }.items():
        monkeypatch.setenv(name, value)
    config = parse_config_dict(
        read_config_with_includes(MANIFESTS["provisa"].directory / "provisa.yaml")
    )
    assert sorted(t.table_name for t in config.tables) == ["taxi_trips", "taxi_zones"]
    trips = next(t for t in config.tables if t.table_name == "taxi_trips")
    assert trips.enable_aggregates
    # The server refuses an untyped column at startup, so each one carries its type.
    assert all(c.data_type for t in config.tables for c in t.columns)
    [rel] = config.relationships
    assert (rel.source_table_id, rel.target_table_id) == ("taxi_zones", "taxi_trips")
    [rule] = config.rls_rules
    assert (rule.role_id, rule.filter) == (se.RESTRICTED_ROLE, "payment_type = 1")
    assert config.sources[0].port == 5432


def test_provisa_yaml_writes_nothing_the_server_already_assumes() -> None:
    """The config path counts the least a new user writes: no line states what the server does
    without it. An unsecured server takes X-Provisa-Role at face value, so no auth section; a
    registered table serves aggregates by default (REQ-2400); and no key of a source, table,
    column, relationship, role or row rule restates its field's default."""
    from provisa.core.models import RLSRule, Relationship, Role, Source, Table
    from provisa.core.models import Column as ConfigColumn

    raw = yaml.safe_load((MANIFESTS["provisa"].directory / "provisa.yaml").read_text())
    assert "auth" not in raw, "an unsecured server needs no auth section"

    def restated(model: type, entry: dict, where: str) -> list[str]:
        out = []
        for key, value in entry.items():
            field = next(
                (
                    f
                    for name, f in model.model_fields.items()
                    if key == name or key in getattr(f.validation_alias, "choices", ())
                ),
                None,
            )
            assert field is not None, f"{where}: {key!r} is not a field of {model.__name__}"
            if not field.is_required() and field.get_default(call_default_factory=True) == value:
                out.append(f"{where}.{key}")
        return out

    found = []
    for kind, model in (
        ("sources", Source),
        ("roles", Role),
        ("relationships", Relationship),
        ("rls_rules", RLSRule),
    ):
        for i, entry in enumerate(raw.get(kind) or []):
            found += restated(model, entry, f"{kind}[{i}]")
    for i, table in enumerate(raw["tables"]):
        found += restated(Table, {k: v for k, v in table.items() if k != "columns"}, f"tables[{i}]")
        for j, col in enumerate(table["columns"]):
            found += restated(ConfigColumn, col, f"tables[{i}].columns[{j}]")
    assert found == [], f"lines that restate a default: {found}"


def test_every_product_spells_every_form_with_only_the_probe_variables() -> None:
    names = {f.id for f in se.forms()}
    assert names == {
        "point_lookup",
        "filtered_list",
        "nested_one_to_many",
        "aggregate",
        "restricted_role",
    }
    for form in se.forms():
        assert set(form.spellings) == set(se.PRODUCTS), form.id
        for product, spelling in form.spellings.items():
            declared = set(re.findall(r"\$(\w+):", spelling.query))
            used = set(re.findall(r"\$(\w+)\b(?!:)", spelling.query))
            assert declared == used <= {"trip", "zone"}, (form.id, product)


def test_the_restricted_form_reads_the_filtered_list_as_the_restricted_role() -> None:
    by_id = {f.id: f for f in se.forms()}
    assert by_id["restricted_role"].restricted
    assert by_id["restricted_role"].spellings == by_id["filtered_list"].spellings
    assert "payment_type = 1" in by_id["restricted_role"].sql
    for manifest in MANIFESTS.values():
        assert se.RESTRICTED_ROLE in manifest.role_header.values()


def test_extracts_reduce_each_products_answer_to_the_same_rows() -> None:
    trip = {"trip_id": 7, "pickup_zone_id": 79, "payment_type": 1, "total_amount": "12.5"}
    camel = {"tripId": 7, "pickupZoneId": 79, "paymentType": 1, "totalAmount": 12.5}
    answers = {
        "provisa": {"taxiTrips": [camel]},
        "hasura": {"taxi_trips": [trip]},
        "postgraphile": {"allTaxiTrips": {"nodes": [camel]}},
        "apollo": {"taxi_trips": [trip]},
    }
    filtered = next(f for f in se.forms() if f.id == "filtered_list")
    rows = {
        p: [tuple(se.norm(v) for v in r) for r in filtered.spellings[p].extract(answers[p])]
        for p in se.PRODUCTS
    }
    assert len({json.dumps(r, default=str) for r in rows.values()}) == 1


def test_an_edit_inserts_after_its_anchor_and_replaces_its_line(tmp_path: Path) -> None:
    path = tmp_path / "schema.prisma"
    path.write_text("model a {\n  id Int\n  name String?\n}\nDATABASE_URL=old\n")
    stack = se.Stack(
        workdir=tmp_path,
        network="n",
        pg_container="pg",
        pg_port=1,
        database="db",
        user="u",
        password="p",
        port=2,
        name="x",
    )
    se.apply_edit(
        path,
        {
            "insert": [{"after": r"^\s+name\s", "line": "  rel b[]"}],
            "replace": [
                {"match": "^DATABASE_URL=.*$", "line": "X", "run": "U={database_url_network}"}
            ],
        },
        stack,
    )
    assert path.read_text() == (
        "model a {\n  id Int\n  name String?\n  rel b[]\n}\nU=postgres://u:p@pg:5432/db\n"
    )
    with pytest.raises(RuntimeError, match="no line matches"):
        se.apply_edit(path, {"insert": [{"after": "^nothing$", "line": "x"}]}, stack)


def test_a_manifest_with_an_unknown_step_kind_is_refused(tmp_path: Path) -> None:
    (tmp_path / "hasura").mkdir()
    raw = yaml.safe_load((MANIFESTS["hasura"].directory / "steps.yaml").read_text())
    raw["steps"].append({"kind": "wish", "text": "make it work"})
    (tmp_path / "hasura" / "steps.yaml").write_text(yaml.safe_dump(raw))
    with pytest.raises(se.ManifestError, match="kind 'wish'"):
        se.load_manifest("hasura", root=tmp_path)


def test_node_commands_run_as_the_host_user_on_the_stacks_network(tmp_path: Path) -> None:
    stack = se.Stack(tmp_path, "net", "pg", 1, "db", "u", "p", 4000, "se-apollo")
    argv = se._node(stack, "npx tsx server.ts", background=True)  # noqa: SLF001
    assert argv[:4] == ["docker", "run", "--network", "net"]
    assert f"{os.getuid()}:{os.getgid()}" in argv
    assert "127.0.0.1:4000:4000" in argv
    assert argv[-4:] == [se.NODE_IMAGE, "sh", "-c", "npx tsx server.ts"]


# /proc/net/if_inet6 on a runner with a docker bridge and a veth just up: their link-local addresses
# still tentative (flags 0x40 with IFA_F_PERMANENT 0x80: c0), eth0's and lo's settled.
IF_INET6_WITH_TENTATIVE = """\
00000000000000000000000000000001 01 80 10 80       lo
fe80000000000000020d3afffe1b2c3d 02 40 20 80     eth0
fe8000000000000000420cfffe7a8b9c 05 40 20 c0 br-4f1e2a3b
fe80000000000000a8c1abfffe010203 07 40 20 c0 veth1a2b3c4
"""


def test_the_tentative_addresses_are_those_whose_duplicate_detection_has_not_ended() -> None:
    assert se.tentative_addresses(IF_INET6_WITH_TENTATIVE) == ["br-4f1e2a3b", "veth1a2b3c4"]
    settled = IF_INET6_WITH_TENTATIVE.replace(" c0 ", " 80 ")
    assert se.tentative_addresses(settled) == []


def test_the_harness_returns_only_once_the_hosts_addresses_are_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if_inet6 = tmp_path / "if_inet6"
    if_inet6.write_text(IF_INET6_WITH_TENTATIVE)
    monkeypatch.setattr(se, "IF_INET6", if_inet6)
    reads: list[int] = []

    def settle(_seconds: float) -> None:
        reads.append(1)
        if len(reads) == 3:
            if_inet6.write_text(IF_INET6_WITH_TENTATIVE.replace(" c0 ", " 80 "))

    monkeypatch.setattr(se.time, "sleep", settle)
    se.wait_addresses_settled(se.time.monotonic() + 60)
    assert len(reads) == 3
    if_inet6.write_text(IF_INET6_WITH_TENTATIVE)
    with pytest.raises(TimeoutError, match=r"br-4f1e2a3b"):
        se.wait_addresses_settled(se.time.monotonic() - 1)
