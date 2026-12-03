# Copyright (c) 2026 Kenneth Stott
# Canary: 8c90d6a7-4028-4006-9fb3-5d731539b9e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A visitor's demo sandbox is released soon after its tab closes (REQ-2065): the tab says it is
closing, the sandbox is reaped unless a request reaches it within the grace period, a request
clears the mark, and a named sandbox is never marked."""

# Requirements: REQ-2065

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from provisa.api import demo_sandbox, demo_sandbox_router
from provisa.api.errors import ApiError
from provisa.core import schema_admin

VISITOR_ORG = "sbx-visitor"
NAMED_ORG = "sbx-named"


@pytest.fixture
def plane(control_plane, monkeypatch):
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: control_plane.platform)
    monkeypatch.setattr(demo_sandbox, "_touched", {})
    with control_plane.engine().begin() as conn:
        for org, kind, user in (
            (VISITOR_ORG, "visitor", demo_sandbox.visitor_user_id(VISITOR_ORG)),
            (NAMED_ORG, "named", "alice"),
        ):
            conn.execute(sa.insert(schema_admin.orgs).values(id=org, name=org))
            conn.execute(
                sa.insert(schema_admin.demo_sandboxes).values(
                    org_id=org, demo="sonnets", kind=kind, user_id=user
                )
            )
    return control_plane


def _closing_at(plane, org: str):
    with plane.engine().connect() as conn:
        return conn.execute(
            sa.select(schema_admin.demo_sandboxes.c.closing_at).where(
                schema_admin.demo_sandboxes.c.org_id == org
            )
        ).scalar_one()


async def test_closing_marks_a_visitors_sandbox_and_never_a_named_one(plane):
    await demo_sandbox.mark_closing(VISITOR_ORG)
    await demo_sandbox.mark_closing(NAMED_ORG)
    assert _closing_at(plane, VISITOR_ORG) is not None
    assert _closing_at(plane, NAMED_ORG) is None


async def test_a_request_after_closing_clears_the_mark_without_waiting_out_the_throttle(plane):
    await demo_sandbox.touch(VISITOR_ORG)  # a request just before: the next is throttled...
    await demo_sandbox.mark_closing(VISITOR_ORG)
    await demo_sandbox.touch(VISITOR_ORG)  # ...unless the tab said it was closing
    assert _closing_at(plane, VISITOR_ORG) is None


async def test_a_marked_sandbox_is_reaped_after_the_grace_and_not_within_it(plane):
    await demo_sandbox.mark_closing(VISITOR_ORG)
    now = datetime.now(UTC)
    assert VISITOR_ORG not in await demo_sandbox.expired(now)
    later = now + timedelta(seconds=demo_sandbox.CLOSE_GRACE_S + 1)
    assert VISITOR_ORG in await demo_sandbox.expired(later)
    assert NAMED_ORG not in await demo_sandbox.expired(later)  # idle_ttl still its backstop


@pytest.fixture
def endpoint(plane, monkeypatch):
    monkeypatch.setattr("provisa.api.sandbox_tier.serves_sandboxes", lambda: True)
    monkeypatch.setattr("provisa.api.sandbox_tier.is_sandbox_tier_org", lambda _org: True)
    monkeypatch.setattr("provisa.api.sandbox_tier.is_template_org", lambda _org: False)
    bound = {"org": VISITOR_ORG}
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: bound["org"])

    def call(org: str, user_id: str):
        bound["org"] = org
        request = SimpleNamespace(state=SimpleNamespace(identity=SimpleNamespace(user_id=user_id)))
        return demo_sandbox_router.closing(request)  # type: ignore[arg-type]

    return call


async def test_the_endpoint_marks_the_sandbox_its_visitor_closes(plane, endpoint):
    await endpoint(VISITOR_ORG, demo_sandbox.visitor_user_id(VISITOR_ORG))
    assert _closing_at(plane, VISITOR_ORG) is not None


async def test_the_endpoint_refuses_anyone_but_the_visitor_of_a_visitors_sandbox(plane, endpoint):
    with pytest.raises(ApiError) as refused:
        await endpoint(VISITOR_ORG, "someone-else")
    assert refused.value.status_code == 403
    assert _closing_at(plane, VISITOR_ORG) is None


async def test_the_endpoint_marks_nothing_on_a_named_sandbox(plane, endpoint):
    await endpoint(NAMED_ORG, "alice")
    assert _closing_at(plane, NAMED_ORG) is None


def _release(monkeypatch, tmp_path, reaped: list[str]) -> dict[str, str]:
    """The release the tier runs, which the test changes, its mark under ``tmp_path``; each reap
    recorded in ``reaped``."""

    async def _reap(org_id: str) -> None:
        reaped.append(org_id)

    release = {"now": "0.1.0a500", "ddl": "0123456789abcdef"}
    monkeypatch.setattr(demo_sandbox, "reap", _reap)
    monkeypatch.setattr("provisa.core.org_files.data_dir", lambda: tmp_path)
    monkeypatch.setattr("provisa.core.demo_bundles.running_provisa", lambda: release["now"])
    monkeypatch.setattr("provisa.core.schema_org.ddl_fingerprint", lambda: release["ddl"])
    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    return release


def _opened_at(plane, org: str, at: datetime) -> None:
    with plane.engine().begin() as conn:
        conn.execute(
            sa.update(schema_admin.demo_sandboxes)
            .where(schema_admin.demo_sandboxes.c.org_id == org)
            .values(created_at=at)
        )


async def test_a_release_change_reaps_the_open_visitors_sandboxes_and_keeps_named_ones(
    plane, monkeypatch, tmp_path
):
    """A visitor's sandbox opened under the release before has its schema (no migrations): the
    tier's start reaps it, once, and records this release; a named sandbox is kept."""
    reaped: list[str] = []
    _release(monkeypatch, tmp_path, reaped)
    started = datetime.now(UTC) + timedelta(seconds=1)  # both opened before this start
    (tmp_path / "sandbox-release").write_text("0.1.0a499\n")
    assert await demo_sandbox.reap_visitors_of_another_release(started) == [VISITOR_ORG]
    assert reaped == [VISITOR_ORG]
    assert (tmp_path / "sandbox-release").read_text().strip() == "0.1.0a500@0123456789abcdef"
    # The same release starting again reaps nothing.
    assert await demo_sandbox.reap_visitors_of_another_release(started) == []
    assert reaped == [VISITOR_ORG]


async def test_a_patch_of_the_same_table_shape_keeps_the_visitors_sandboxes(
    plane, monkeypatch, tmp_path
):
    """REQ-2006: a cloud patch restarts the tier on new code of the same release. A sandbox
    provisioned under the same table shape (schema_org.ddl_fingerprint) is served as it is; only
    code of another shape, whose reads of the old tables fail (no migrations), reaps it."""
    reaped: list[str] = []
    release = _release(monkeypatch, tmp_path, reaped)
    started = datetime.now(UTC) + timedelta(seconds=1)
    (tmp_path / "sandbox-release").write_text("0.1.0a500@0123456789abcdef\n")
    assert await demo_sandbox.reap_visitors_of_another_release(started) == []
    assert reaped == []
    release["ddl"] = "fedcba9876543210"
    assert await demo_sandbox.reap_visitors_of_another_release(started) == [VISITOR_ORG]
    assert (tmp_path / "sandbox-release").read_text().strip() == "0.1.0a500@fedcba9876543210"


async def test_a_visitors_sandbox_opened_since_the_tier_started_is_never_reaped_as_another_releases(
    plane, monkeypatch, tmp_path
):
    """REQ-2006 (amended 2026-11-30): under a supervisor the release's reap runs at the designated
    process's first housekeeping pass, a minute or more after the tier started, when visitors may
    be opening sandboxes. One opened since the tier started is this release's, whatever the mark
    says: reaping it mid-open dropped its schema, folder and record under the open (demo walk run
    46489292208: FileNotFoundError, ProgrammingError, its process exiting 3 for want of its record)."""
    reaped: list[str] = []
    _release(monkeypatch, tmp_path, reaped)
    started = datetime.now(UTC)
    _opened_at(plane, VISITOR_ORG, started - timedelta(hours=1))
    opening = "sbx-opening"
    with plane.engine().begin() as conn:
        conn.execute(sa.insert(schema_admin.orgs).values(id=opening, name=opening))
        conn.execute(
            sa.insert(schema_admin.demo_sandboxes).values(
                org_id=opening,
                demo="sonnets",
                kind="visitor",
                user_id=demo_sandbox.visitor_user_id(opening),
                created_at=started + timedelta(seconds=5),
            )
        )
    # No mark yet: the tier's first start of this release.
    assert await demo_sandbox.reap_visitors_of_another_release(started) == [VISITOR_ORG]
    assert reaped == [VISITOR_ORG]
