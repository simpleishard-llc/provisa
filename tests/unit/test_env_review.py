# Copyright (c) 2026 Kenneth Stott
# Canary: 9cf28b8b-de14-43f4-9d56-0a6c3d079d6e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Who is asked to review a branch on the git host (REQ-1551): the stewards, with a git id, of
every domain the branch's changes touch."""

# Requirements: REQ-1551, REQ-609

from __future__ import annotations

from typing import Any

import pytest
from dulwich.objects import ObjectID
from sqlalchemy import insert

from provisa.core import env_repo
from provisa.core.env_files import dump
from provisa.core.env_review import branch_domains, eligible, reviewers, touched_domains
from provisa.core.schema_admin import user_profiles
from provisa.core.schema_org import domains, roles
from provisa.entitlements import store
from provisa.entitlements.owners import DOMAINS, domain_identifier

Tree = dict[str, dict[str, Any]]


def _rel(**changes: Any) -> dict[str, Any]:
    return {"id": "order_rep", "target": "hr/tables/Rep.yaml", "cardinality": "many-to-one"} | (
        changes
    )


def _model() -> Tree:
    return {
        "sales/domain.yaml": {"description": "Sales"},
        "hr/domain.yaml": {"description": "People"},
        "ops/eu/domain.yaml": {"description": "Ops EU", "parent_domain_id": "ops"},
        "sales/tables/Order.yaml": {
            "table_name": "orders",
            "columns": [{"column_name": "id"}, {"column_name": "amount"}],
            "relationships": [_rel()],
        },
        "hr/tables/Rep.yaml": {"table_name": "reps", "columns": [{"column_name": "id"}]},
        "ops/eu/tables/Site.yaml": {"table_name": "sites", "columns": []},
        "metrics/revenue.yaml": {"expression": "SUM(orders.amount)"},
        "terms/Rep.yaml": {"definition": "A rep", "domains": [{"domain_id": "hr"}]},
        "terms/Order.yaml": {"definition": "An order"},
        "data-products/kpis.yaml": {
            "domain_id": "sales",
            "tables": [{"table": "sales/tables/Order.yaml"}],
        },
        "commands/hire.yaml": {"impl_kind": "source", "domain_id": "hr"},
        "roles/analyst.yaml": {"domain_access": ["hr"]},
        "calendars/fiscal/2026.yaml": {"grain": "month"},
    }


def _touched(change) -> set[str]:
    """The domains touched by ``change`` made to the model on a branch."""
    after = _model()
    change(after)
    return touched_domains(dump(_model()), dump(after))


class TestTheDomainsAChangeTouches:
    def test_no_change_touches_none(self):
        assert _touched(lambda m: None) == set()

    def test_a_tables_own_domain(self):
        def change(m: Tree) -> None:
            m["ops/eu/tables/Site.yaml"]["description"] = "A site"

        assert _touched(change) == {"ops/eu"}

    def test_a_column_edit_beside_an_unchanged_relationship_is_its_tables_domain_alone(self):
        def change(m: Tree) -> None:
            m["sales/tables/Order.yaml"]["columns"][1]["description"] = "Total"

        assert _touched(change) == {"sales"}

    def test_a_relationship_changed_between_two_domains_touches_both(self):
        def change(m: Tree) -> None:
            m["sales/tables/Order.yaml"]["relationships"] = [_rel(cardinality="many-to-many")]

        assert _touched(change) == {"sales", "hr"}

    def test_a_relationship_added_or_removed_touches_both(self):
        def remove(m: Tree) -> None:
            del m["sales/tables/Order.yaml"]["relationships"]

        after = _model()
        remove(after)
        assert _touched(remove) == {"sales", "hr"}
        assert touched_domains(dump(after), dump(_model())) == {"sales", "hr"}

    def test_a_relationship_re_pointed_touches_the_domain_it_left_and_the_one_it_reached(self):
        def change(m: Tree) -> None:
            m["sales/tables/Order.yaml"]["relationships"] = [_rel(target="ops/eu/tables/Site.yaml")]

        assert _touched(change) == {"sales", "hr", "ops/eu"}

    def test_a_relationship_through_a_third_domains_table(self):
        def change(m: Tree) -> None:
            m["sales/tables/Order.yaml"]["relationships"] = [_rel(via="ops/eu/tables/Site.yaml")]

        assert _touched(change) == {"sales", "hr", "ops/eu"}

    def test_a_relationship_to_a_command_touches_the_commands_domain(self):
        def change(m: Tree) -> None:
            m["ops/eu/tables/Site.yaml"]["relationships"] = [
                {"id": "hires", "target_function_name": "hire"}
            ]

        assert _touched(change) == {"ops/eu", "hr"}

    def test_a_table_moved_between_domains_touches_both(self):
        def change(m: Tree) -> None:
            m["ops/eu/tables/Rep.yaml"] = m.pop("hr/tables/Rep.yaml")

        assert _touched(change) == {"hr", "ops/eu"}

    def test_a_domains_own_description_is_not_its_parents_matter(self):
        def change(m: Tree) -> None:
            m["ops/eu/domain.yaml"]["description"] = "Europe"

        assert _touched(change) == {"ops/eu"}

    def test_a_domain_moved_under_another_parent_touches_both_parents(self):
        def change(m: Tree) -> None:
            m["ops/eu/domain.yaml"]["parent_domain_id"] = "sales"

        assert _touched(change) == {"ops/eu", "ops", "sales"}

    def test_a_metric_touches_the_domains_of_the_tables_it_reads(self):
        def change(m: Tree) -> None:
            m["metrics/revenue.yaml"]["description"] = "Money in"

        assert _touched(change) == {"sales"}

    def test_a_term_touches_the_domains_it_names_and_those_of_the_tables_it_is_on(self):
        def named(m: Tree) -> None:
            m["terms/Rep.yaml"]["definition"] = "A sales representative"

        assert _touched(named) == {"hr"}

        before, after = _model(), _model()
        for tree in (before, after):
            tree["sales/tables/Order.yaml"]["glossary"] = [
                {"column_name": "id", "term": "terms/Order.yaml"}
            ]
        after["terms/Order.yaml"]["definition"] = "A purchase"
        assert touched_domains(dump(before), dump(after)) == {"sales"}

    def test_a_data_product_touches_its_domain_and_that_of_a_member_it_gains(self):
        def described(m: Tree) -> None:
            m["data-products/kpis.yaml"]["description"] = "KPIs"

        def joined(m: Tree) -> None:
            m["data-products/kpis.yaml"]["tables"].append({"table": "hr/tables/Rep.yaml"})

        assert _touched(described) == {"sales"}
        assert _touched(joined) == {"sales", "hr"}

    def test_a_command_touches_its_domain(self):
        def change(m: Tree) -> None:
            m["commands/hire.yaml"]["description"] = "Hire"

        assert _touched(change) == {"hr"}

    def test_a_role_is_not_carried_by_a_merge_and_a_calendar_is_in_no_domain(self):
        def change(m: Tree) -> None:
            m["roles/analyst.yaml"]["domain_access"] = ["sales"]
            m["calendars/fiscal/2026.yaml"]["grain"] = "week"

        assert _touched(change) == set()


class TestWhoIsAsked:
    STEWARDS = {"sales": ("ann", "bob"), "hr": ("cat",), "ops": ("dan",)}

    def test_both_domains_stewards_are_asked_for_a_relationship_between_them(self):
        asked = eligible({"sales", "hr"}, self.STEWARDS, {"ann": "ann-gh", "cat": "cat-gh"})
        assert asked == {"hr": ["cat-gh"], "sales": ["ann-gh"]}

    def test_a_steward_without_a_git_id_is_not_asked(self):
        assert eligible({"sales"}, self.STEWARDS, {"bob": "bobby"}) == {"sales": ["bobby"]}

    def test_a_domain_nobody_eligible_stewards_is_reported_with_nobody(self):
        assert eligible({"hr", "new"}, self.STEWARDS, {"ann": "ann-gh"}) == {"hr": [], "new": []}


class TestTheBranchAsTheHostShowsIt:
    """The changes under review are those since the branch last shared a commit with its target."""

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        from dulwich.repo import Repo

        repo = Repo.init_bare(str(tmp_path / "acme.git"), mkdir=True)
        monkeypatch.setattr(env_repo, "ensure_repo", lambda _org: repo)
        return repo

    @staticmethod
    def _commit(repo, tree: Tree, *parents: str) -> str:
        from dulwich.objects import Commit

        commit = Commit()
        commit.tree = env_repo._build_tree(repo, dump(tree))
        commit.parents = [ObjectID(p.encode()) for p in parents]
        commit.author = commit.committer = b"t <t@t>"
        commit.author_time = commit.commit_time = 1 + len(parents)
        commit.author_timezone = commit.commit_timezone = 0
        commit.message = b"m"
        repo.object_store.add_object(commit)
        return commit.id.decode()

    def test_the_targets_own_later_work_is_not_the_branchs(self, repo):
        shared = self._commit(repo, _model())
        ours, theirs = _model(), _model()
        ours["hr/tables/Rep.yaml"]["description"] = "ours"
        theirs["ops/eu/tables/Site.yaml"]["description"] = "theirs"
        head = self._commit(repo, ours, shared)
        base = self._commit(repo, theirs, shared)
        assert branch_domains("acme", head, base) == {"hr"}


@pytest.mark.asyncio
class TestTheOrgsStewards:
    async def test_a_domains_stewards_are_read_with_their_git_ids(self, control_plane):
        """The stewards are those the org's own entitlement rows name (REQ-609, REQ-2219), a
        parent domain's among them (REQ-1363); a steward whose record has no git id is not asked."""
        admin = control_plane.platform
        async with admin.acquire() as conn:
            for user, git_id in (("ann", "ann-gh"), ("bob", None), ("cat", "cat-gh")):
                await conn.execute_core(insert(user_profiles).values(user_id=user, git_id=git_id))
        async with control_plane.org().acquire() as conn:
            for domain, parent in (("sales", None), ("sales/eu", "sales"), ("hr", None)):
                await conn.execute_core(insert(domains).values(id=domain, parent_domain_id=parent))
            await conn.execute_core(
                insert(roles).values(
                    id="keeper", capabilities=[DOMAINS.capability], domain_access=["*"]
                )
            )
            for user, held in (("ann", "sales"), ("bob", "hr"), ("cat", "hr")):
                await store.set_list(
                    conn,
                    user,
                    "keeper",
                    DOMAINS.list_kind,
                    [domain_identifier(held)],
                    set_by="t",
                    reason="t",
                    capability=DOMAINS.capability,
                )
            asked = await reviewers(admin, conn, {"sales/eu", "hr", "new"})
        assert asked == {"hr": ["cat-gh"], "new": [], "sales/eu": ["ann-gh"]}
