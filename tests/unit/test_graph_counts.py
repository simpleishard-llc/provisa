# Copyright (c) 2026 Kenneth Stott
# Canary: 7cdde748-3be2-4c51-9488-c99dac6aec7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-392: the schema-wide graph-count sweep must exclude PARAMETERIZED nodes (native-filter
columns) — they are functions with no snapshot, so ``MATCH (n:Label) RETURN count(n)`` cannot be
satisfied and (because the counter re-raises) would zero the whole node/rel panel."""

from __future__ import annotations

from types import SimpleNamespace

from provisa.api.rest.cypher_router import _countable_labels
from provisa.security.selected_domains import wildcards_within


def _node(label, domain_id="d", nf=None, required=True):
    """A label; ``nf``: its parameter columns, each required unless ``required`` is False."""
    nf = nf or {}
    return SimpleNamespace(
        label=label,
        table_id=1,  # a registered table's, never a Class's
        domain_id=domain_id,
        native_filter_columns=nf,
        # REQ-1986: what its table's metadata states a read must give.
        required_parameters=[name.removeprefix("_nf_") for name in nf] if required else [],
    )


def _rel(source_label, target_label, rel_type):
    return SimpleNamespace(source_label=source_label, target_label=target_label, rel_type=rel_type)


def _READS_ALL(domain_id):
    return True


def _label_map(nodes, rels):
    return SimpleNamespace(
        nodes={nm.label: nm for nm in nodes},
        relationships={i: r for i, r in enumerate(rels)},
    )


def test_excludes_parameterized_nodes_and_their_relationships():
    lm = _label_map(
        nodes=[
            _node("Breeds"),
            _node("Breed", nf={"_nf_name": "text"}),  # requires a parameter → excluded
            _node("Employees"),
        ],
        rels=[
            _rel("Employees", "Breeds", "WORKS_WITH"),  # both countable → kept
            _rel("Breed", "Employees", "BREED_OF"),  # touches it → excluded
        ],
    )
    node_labels, rel_types = _countable_labels(lm, _READS_ALL)
    assert node_labels == ["Breeds", "Employees"]
    assert rel_types == ["WORKS_WITH"]


def test_domain_filter_applies_alongside_parameterized_exclusion():
    lm = _label_map(
        nodes=[
            _node("A", domain_id="keep"),
            _node("B", domain_id="drop"),
            _node("P", domain_id="keep", nf={"_nf_k": "text"}),  # requires one → excluded
        ],
        rels=[],
    )
    # REQ-2376: the sweep counts only the domain filter's selection bound for the request.
    with wildcards_within(frozenset({"keep"})):
        node_labels, rel_types = _countable_labels(lm, _READS_ALL)
    assert node_labels == ["A"]
    assert rel_types == []


def test_a_label_whose_parameters_are_all_optional_is_counted_with_its_relationships():
    """REQ-1986: only a required parameter leaves a label uncounted."""
    lm = _label_map(
        nodes=[
            _node("Pets"),
            _node("PetsByStatus", nf={"_nf_status": "text"}, required=False),
        ],
        rels=[_rel("PetsByStatus", "Pets", "IS")],
    )
    node_labels, rel_types = _countable_labels(lm, _READS_ALL)
    assert node_labels == ["Pets", "PetsByStatus"]
    assert rel_types == ["IS"]


def test_a_domain_the_role_reaches_only_by_traversal_is_not_counted():
    """A count is a direct read of the label's table: the meta domain, for a role not granted it,
    is refused (V001) on every surface, so neither its labels nor a relationship touching them is
    counted."""
    lm = _label_map(
        nodes=[_node("Orders", domain_id="sales"), _node("DerivedTags", domain_id="meta")],
        rels=[_rel("Orders", "DerivedTags", "TAGGED")],
    )
    node_labels, rel_types = _countable_labels(lm, lambda d: d == "sales")
    assert node_labels == ["Orders"]
    assert rel_types == []


def test_with_no_selection_every_domain_is_counted():
    """REQ-2376: a request sending no selection (an API client) is narrowed by nothing."""
    lm = _label_map(
        nodes=[_node("A", domain_id="keep"), _node("B", domain_id="drop")],
        rels=[_rel("A", "B", "LINKS")],
    )
    node_labels, rel_types = _countable_labels(lm, _READS_ALL)
    assert node_labels == ["A", "B"]
    assert rel_types == ["LINKS"]


def test_a_selection_counts_system_domains_and_only_relationships_within_it():
    """REQ-2376: the system domains are always counted; a relationship is counted only when the
    sweep counts both of its ends."""
    lm = _label_map(
        nodes=[
            _node("A", domain_id="keep"),
            _node("B", domain_id="drop"),
            _node("Terms", domain_id="ontology"),
        ],
        rels=[
            _rel("A", "B", "CROSSES"),
            _rel("A", "Terms", "MEANS"),
        ],
    )
    with wildcards_within(frozenset({"keep"})):
        node_labels, rel_types = _countable_labels(lm, _READS_ALL)
    assert node_labels == ["A", "Terms"]
    assert rel_types == ["MEANS"]


def _counts_selection(monkeypatch, domains: list[str] | None) -> frozenset[str] | None:
    """The wildcard selection the sweep counted within, for a request sending ``domains``."""
    import asyncio

    from provisa.api.app import state
    from provisa.api.rest import cypher_router
    from provisa.security.selected_domains import wildcard_selection

    seen: dict = {}

    def countable(label_map, reads):
        seen["selection"] = wildcard_selection()
        return [], []

    monkeypatch.setattr(state, "contexts", {"analyst": object()}, raising=False)
    monkeypatch.setattr(state, "roles", {"analyst": {"domain_access": ["*"]}}, raising=False)
    monkeypatch.setattr(cypher_router, "_resolve_role_id", lambda request, st: "analyst")
    monkeypatch.setattr(cypher_router, "_build_label_map", lambda ctx, role, st: None)
    monkeypatch.setattr(cypher_router, "_countable_labels", countable)
    request = SimpleNamespace(query_params={})
    response = asyncio.run(cypher_router.graph_counts(request, domains=domains))  # type: ignore[arg-type]
    assert response.status_code == 200
    return seen["selection"]


def test_the_requests_domains_bind_the_sweep(monkeypatch):
    """REQ-2376: repeated ``domains=`` is the selection the sweep counts within."""
    assert _counts_selection(monkeypatch, ["sales", "crm"]) == frozenset({"sales", "crm"})


def test_a_request_sending_no_domains_binds_no_selection(monkeypatch):
    assert _counts_selection(monkeypatch, None) is None
