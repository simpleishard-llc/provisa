# Copyright (c) 2026 Kenneth Stott
# Canary: f3c5f955-837c-47bc-82e9-742ab45c2384
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQLAlchemy Core metadata for the **platform control plane**.

Also referred to as the admin data model. This is the global registry shared
across all tenants/orgs; it must live in a single logical location (not
duplicated per-org schema). Its counterpart is the **tenant control plane**
(per-org), defined in ``provisa/core/schema_org.py``.

Contents (shared across all orgs, single logical location):

- Org registry and membership: ``orgs``, ``user_profiles``,
  ``user_org_memberships``, ``local_users``, ``org_invites``
- Per-org encrypted config: ``org_config``

The SaaS billing facts are NOT here. The plan/limit/Lemon-Squeezy/KMS columns on ``orgs`` and the
``org_usage_hour`` meter belong to the commercial plugin, which attaches them to this module's
``metadata`` and ``REGISTRY_TABLES`` when it loads (``provisa.core.commerce``). A deployment without
the plugin has no billing subject and no meter, which is the correct shape for the open-source and
demo distributions.

Mirrors the post-migration shape of the corresponding tables in
``provisa/core/schema.sql`` with portable types (see ``provisa/core/schema_org.py``
for the type mapping).

Cross-model references to the per-org ``roles`` table (``org_invites.role_id``)
are kept as plain columns, not ForeignKeys, since the org model may live in a
separate schema/engine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    select,
    text,
    true,
)

if TYPE_CHECKING:
    from provisa.core.database import Database

metadata = MetaData()


# REQ-1476: the provisioning_state a commercial deployment registers an org in before its
# subscription exists. It holds the id and the creator's membership and nothing else — no schema, no
# engine, no demo seed — so an org in this state is not somewhere anyone can work: it is excluded
# from session bindings, from /auth/me's memberships and from auto-join.
AWAITING_CHECKOUT = "awaiting_checkout"


orgs = Table(
    "orgs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("created_by", Text),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # REQ-1266: async provisioning lifecycle. server_default="ready" keeps every pre-existing
    # org queryable (V1 re-runs create_all, no migration); a self-service create inserts
    # "provisioning" and a background task flips it to "ready" or "failed" (+ provisioning_error,
    # persisted not swallowed).
    Column("provisioning_state", Text, nullable=False, server_default="ready"),
    Column("provisioning_error", Text),
    # REQ-1266: whether this org was seeded with the shared demo config. The per-request org
    # router reads it to rebuild the org's data-plane runtime after a process restart (registry
    # is in-memory, no TTL) — a demo org reloads the demo sources, an empty org stays empty.
    Column("seeded_demo", Boolean, nullable=False, server_default=false()),
    # REQ-1268: optional email-address rule (a regular expression, e.g. "@acme\\.com$"). When set,
    # a user redeeming an invite to join this org must have an authenticated email that matches, or
    # the join is rejected. NULL means no restriction (any email may join). Validated as a
    # compilable regex at org-creation time.
    Column("email_rule", Text),
    # REQ-1269: when true, a newly authenticated user whose email matches email_rule (or any user
    # if email_rule is NULL) is auto-granted membership with auto_join_role — no invite needed.
    # When false (default), joining requires an explicit invite. auto_join_role is the tenant-plane
    # role granted on auto-join (e.g. a low-privilege "analyst"); it must exist in the org schema.
    Column("auto_join", Boolean, nullable=False, server_default=false()),
    Column("auto_join_role", Text),
    # REQ-1043/REQ-1067/REQ-1244: when true this org runs on its OWN federation-engine instance
    # (a dedicated Trino coordinator / per-org embedded engine) instead of the shared/pooled
    # engine. Chosen at org creation (pre-billing surface: the onboarding create-org checkbox);
    # the org-runtime builder reads it to bind a dedicated EngineRuntime.
    Column("isolated_engine", Boolean, nullable=False, server_default=false()),
    # REQ-1450: which shared shard a pooled-lane org queries. The shared lane is not one
    # coordinator but a set of them ("shared_1", "shared_2", …), each a Deployment on its own node
    # pool; the org row is what says which. Meaningless when isolated_engine is true — that org has
    # a coordinator of its own and no shard to be placed on. server_default is the first shard, so
    # an org that predates sharding is on it rather than on nothing (V1 re-runs create_all).
    Column("shard", Text, nullable=False, server_default="shared_1"),
    # REQ-1412: an org may instead point its federation at a coordinator IT operates (bring your
    # own engine). Set means EXTERNAL: the org's runtime binds a terminal at this host/port rather
    # than the shared coordinator or a SaaS-dedicated one. NULL means the mode is decided by
    # isolated_engine (true = isolated, false = shared) — the three modes are derived from these
    # two columns, never stored twice.
    Column("external_engine_host", Text),
    Column("external_engine_port", Integer),
    # REQ-1418: which engine KIND the org's own coordinator is. NULL means the deployment's kind
    # (PROVISA_ENGINE / persisted federation_engine) — the case every shared-lane and isolated org
    # is in. An external org may instead run a kind of its own: the value is an _ENGINE_BUILDERS
    # key, so an org can point Provisa at Databricks, Snowflake, BigQuery, ClickHouse, Fabric,
    # Synapse or any SQLAlchemy URL while the deployment stays on Trino.
    Column("engine_kind", Text),
    # REQ-1418: the DSN for a URL-addressed engine kind (databricks:// snowflake:// …), encrypted
    # at rest with the same process-wide service as api_sources.auth (REQ-686) because it carries
    # the org's warehouse token. Host/port kinds (trino-byo) use the two columns above instead —
    # which of the two an org fills is decided by the chosen kind's ENGINE_REGISTRY config_fields,
    # never by sniffing the value.
    Column("engine_url_enc", LargeBinary),
    # REQ-1048: the org's OWN materialization store (bring-your-own storage), encrypted at rest
    # like engine_url_enc above and for the same reason — it is a credential to a system the
    # platform does not own. Set means every MV output and landed table for this org is written
    # there, on the org's bill, and its footprint is neither metered nor capped by REQ-1046. NULL
    # means the org materializes into the platform's store, where the tier quota applies.
    Column("storage_url_enc", LargeBinary),
    # REQ-1486: the org's own light branding — a JSON document of display_name, primary_color,
    # accent_color, welcome_message and invite_message, written only through
    # provisa.core.org_branding.validate_branding. NULL means the org set none and the product's
    # own presentation stands. The logo travels beside it as bytes rather than a URL: the sign-in
    # page must render it before any session exists, and a tenant-supplied remote URL would make
    # that page fetch from a host the platform does not control.
    Column("branding", Text),
    # REQ-1992: whether the org's file folder is encrypted on each node, and the reference into
    # the org's own secrets vault that names its key (${secret:NAME}). The key itself is never
    # stored: it is read from the vault when a node mounts the folder.
    Column("files_encrypted", Boolean, nullable=False, server_default=false()),
    Column("files_key_reference", Text),
    Column("branding_logo", LargeBinary),
    Column("branding_logo_media_type", Text),
    # REQ-1527: where this org's environment repository (REQ-1524) is mirrored, and where the
    # projection's outcome is reported. Both NULL is the ordinary case and the airgapped one: the
    # org commits, merges and approves with no remote and no CI at all. The remote is stored as
    # written, secret references included (${env:GIT_TOKEN}), and resolved only at push time, so
    # the token a push needs never enters the control plane.
    Column("repo_remote", Text),
    Column("repo_status_webhook", Text),
    # REQ-1066 (amended 2026-10-20): the org's subscription tier, which every tier-gated feature
    # reads (provisa.control_plane.entitlements). Stored with the org so it holds on a single-org
    # install and across restarts; set by a platform administrator (Admin > Orgs). NULL: no tier
    # has been set, and no tier-gated feature is entitled.
    Column("tier", Text),
    # REQ-1250: whether a signed-in person who is not invited may ask to join. False is
    # invite_only, the default: a request to such an org is refused without saying so, so the
    # answer reveals nothing about whether the org exists. True is open_to_requests: a request is
    # logged in org_join_requests for an org admin to decide.
    Column("open_to_requests", Boolean, nullable=False, server_default=false()),
    CheckConstraint(
        "tier IS NULL OR tier IN ('free', 'standard', 'premium')", name="orgs_tier_check"
    ),
)

user_profiles = Table(
    "user_profiles",
    metadata,
    Column("user_id", Text, primary_key=True),
    Column("email", Text),
    # REQ-2219 (amended 2026-11-18): whether the identity provider verified ``email`` at the
    # person's latest sign-in; only a verified address names this person in a write by email.
    Column("email_verified", Boolean, nullable=False, server_default=false()),
    Column("display_name", Text),
    # User-owned profile details (REQ-1266). display_name/email mirror the IdP token on every
    # request (_upsert_profile); given_name/family_name are entered by the user via PATCH
    # /auth/profile and are NEVER overwritten by the IdP mirror (excluded from its update_columns),
    # because Firebase/OIDC ID tokens do not carry a first/last split.
    Column("given_name", Text),
    Column("family_name", Text),
    # REQ-1551: the person's username on the org's git host, set on the Team page. Only a person
    # with one is an eligible approver there. Like the names above, never written by the mirror.
    Column("git_id", Text),
    Column("provider", Text),
    Column("last_seen", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# REQ-1263, REQ-2219: what each person's last sign-in with the identity provider said that a personal
# access token of theirs is held to (provisa/auth/owner_sign_ins.py): the role claims and the
# entitlement lists it carried, the lists NULL when they could not be read, until ``ends_at``; and
# the name they signed in by, which a directory that can be asked again is asked by. ``read_by`` is
# the digest of the provider settings it was read under, ``said`` of what it said. ``issued_at``
# says which of two sign-ins is the later one, NULL where the credential does not say when it was
# issued. Kept where the credential is validated, on every transport; never administered.
user_sign_ins = Table(
    "user_sign_ins",
    metadata,
    Column("user_id", Text, primary_key=True),
    Column("provider", Text, nullable=False),
    Column("read_by", Text, nullable=False),
    Column("said", Text, nullable=False),
    Column("login_name", Text),
    Column("roles", JSON, nullable=False),
    Column("lists", JSON(none_as_null=True)),
    Column("issued_at", DateTime(timezone=True)),
    Column("ends_at", DateTime(timezone=True)),
)

user_org_memberships = Table(
    "user_org_memberships",
    metadata,
    Column("user_id", Text, nullable=False),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # REQ-1478: how the membership came about, and whether the member has been told about it. A
    # person can be joined to an org by an email-rule match or by an administrator — neither is an
    # act they performed — so the membership carries what to say when they next sign in. NULL
    # joined_via is a membership written before this column existed; it explains nothing and is
    # announced as nothing.
    Column("joined_via", Text),
    Column("acknowledged_at", DateTime(timezone=True)),
    # REQ-1596: the ONE environment this membership may be served by, or NULL for the ordinary
    # membership that may be served by any environment its role permits. A pinned member naming no
    # environment is served this one rather than prod, and naming a different one is refused — which
    # is what makes a sandbox visitor's whole session live inside the environment minted for them
    # instead of in the org's production data. Nullable because a pin is the exception: every
    # membership written before an open invite existed, and every ordinary member, has none.
    Column("env_name", Text),
    # REQ-2076: an IdP-signed caller that named a role it does not hold, over MCP or a non-HTTP
    # transport (pgwire, Bolt, Flight, gRPC), loses that token access in this org -- those
    # transports, refused -- until an administrator lifts it. Nothing lifts it on a timer. The
    # browser shares its bearer with the HTTP API, so that API is not suspended.
    Column("token_access_suspended_at", DateTime(timezone=True)),
    Column("token_access_suspended_reason", Text),
    PrimaryKeyConstraint("user_id", "org_id"),
)

# REQ-1306: a deliberate departure must not be undone by the next sign-in. When a user leaves an
# org whose auto_join rule still matches their email, the resolver would re-add them immediately;
# this row records the refusal. It is keyed to the (user, org) pair, so it suppresses only that
# org's auto-join and only for that person. An invitation or an explicit add clears it — those are
# affirmative acts, unlike a rule match.
org_auto_join_optouts = Table(
    "org_auto_join_optouts",
    metadata,
    Column("user_id", Text, nullable=False),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("user_id", "org_id"),
)

local_users = Table(
    "local_users",
    metadata,
    Column("id", Text, primary_key=True),
    Column("username", Text, nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("email", Text),
    Column("display_name", Text),
    Column("roles", JSON, nullable=False, default=list),
    Column("attributes", JSON, nullable=False, default=dict),
    Column("is_active", Boolean, nullable=False, server_default=true()),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# The simple provider's users are named in config, not stored, so their id is assigned here: a
# GUID at first sign-in, read back on every later one. The username never becomes the user id —
# records keep the id after a soft delete, so it must say nothing about the person. The primary
# key on username is what makes two nodes signing the same new user in at once agree on one id.
simple_user_ids = Table(
    "simple_user_ids",
    metadata,
    Column("username", Text, primary_key=True),
    Column("user_id", Text, nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# REQ-1266: single-administrator bootstrap (limited Firebase/IdP mode). A fixed single-row
# lock (id always 1) that atomically records which authenticated user_id claimed the sole
# super-admin slot. The first login INSERTs id=1 (first writer wins the race — see
# AuthMiddleware bootstrap gate); every later, unrecorded user is denied. No multi-org, no
# second admin. The row IS the claim; the CheckConstraint forbids a second slot.
# REQ-1250: membership asked for, the inverse of org_invites. Every attempt writes one row, and only
# an attempt an org admin is to decide is ``pending``: one to an invite_only org, to no org at all,
# from a member, or repeating a live pending request is ``rejected``. Recording the refused ones is
# what lets the per-requester rate limit count every attempt alike, so the limit cannot be used to
# tell an open org from an invite_only or missing one. For the same reason ``org_id`` carries no
# foreign key: a refused attempt may name an org that does not exist, and destroy_org deletes the
# rows explicitly, as it does every registry row of the org.
org_join_requests = Table(
    "org_join_requests",
    metadata,
    Column("id", Text, primary_key=True),
    Column("user_id", Text, nullable=False),
    Column("org_id", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False),
    # The invite TTL at the time of asking, fixed on the row: a pending request past it is expired.
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("decided_by", Text),
    Column("decided_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'rejected', 'expired', 'approved', 'denied')",
        name="ck_org_join_requests_status",
    ),
    # At most one open request per (user, org). The control plane is PostgreSQL (REQ-2014).
    Index(
        "uq_org_join_requests_open",
        "user_id",
        "org_id",
        unique=True,
        postgresql_where=text("status = 'pending'"),
    ),
    # The rate limit counts one requester's attempts in a recent window.
    Index("ix_org_join_requests_user_time", "user_id", "requested_at"),
)

superadmin_bootstrap = Table(
    "superadmin_bootstrap",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("user_id", Text, nullable=False),
    Column("claimed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("id = 1", name="superadmin_bootstrap_singleton"),
)

# REQ-1312: the accounts that were removed, by the tombstone that stands for each, and when. What
# is written after a removal of what was recorded before it (an audit record a stopped server kept,
# REQ-2410) takes the tombstone from here. A person who registers again is recorded as themselves
# from then on.
erased_accounts = Table(
    "erased_accounts",
    metadata,
    Column("tombstone", Text, primary_key=True),
    Column("erased_at", DateTime(timezone=True), nullable=False),
)

org_invites = Table(
    "org_invites",
    metadata,
    Column("token", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("role_id", Text),  # cross-model ref -> org.roles
    # REQ-1287: the invitee's email, when the inviter addressed the invite to a person rather than
    # minting a shareable link. Nullable because a link invite is addressed to nobody. This is what
    # lets a just-authenticated user with no membership be TOLD they have a pending invitation
    # instead of having to already possess the token.
    Column("email", Text),
    Column("created_by", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    # REQ-1594: an invite is redeemable ``max_uses`` times, and ``uses`` counts how many of those
    # have been spent. ``max_uses`` defaults to 1, which is the addressed invitation every existing
    # caller mints — so the ordinary invite is still burnt by its first redeemer, expressed as a
    # count rather than as a timestamp. NULL max_uses is unlimited: the "Try it Out" link on the
    # marketing site cannot know in advance how many people will click it.
    Column("uses", Integer, nullable=False, server_default=text("0")),
    Column("max_uses", Integer, server_default=text("1")),
    # ``used_at``/``used_by`` are the LAST redemption, not the only one. Kept as scalars because the
    # account-deletion tombstone (auth_router) rewrites used_by, and because a single-use invite --
    # still the common case -- has exactly one, so nothing about the addressed invite changed.
    Column("used_at", DateTime(timezone=True)),
    Column("used_by", Text),
    # REQ-1595: what the redeemer is given to work in. ``none`` is the ordinary invitation: the
    # person joins the org and is served by it as any member is. ``per_visitor`` mints a fresh
    # environment for each redemption, expiring ``env_ttl_seconds`` later, which is the sandbox --
    # the visitor gets real machinery and a real model, and nothing they do outlives the hour.
    # ``shared`` seats every redeemer in the ONE environment ``env_name`` names, which is the
    # branded read-only data portal an org publishes to people it has never met.
    #
    # Three values rather than a sandbox boolean because the portal and the sandbox differ only in
    # these fields; a boolean would have to be joined by a second one later.
    Column("env_policy", Text, nullable=False, server_default=text("'none'")),
    Column("env_ttl_seconds", Integer),
    Column("env_name", Text),
    CheckConstraint(
        "env_policy IN ('none', 'per_visitor', 'shared')", name="ck_org_invites_env_policy"
    ),
    # A per_visitor environment with no TTL would never be reaped and would accumulate one schema
    # per click, so the TTL is not optional there; a shared environment with no name names nothing.
    CheckConstraint(
        "(env_policy <> 'per_visitor' OR env_ttl_seconds IS NOT NULL) AND "
        "(env_policy <> 'shared' OR env_name IS NOT NULL)",
        name="ck_org_invites_env_policy_fields",
    ),
    CheckConstraint(
        "uses >= 0 AND (max_uses IS NULL OR max_uses >= 1)", name="ck_org_invites_uses"
    ),
)

# REQ-1263: personal access tokens — the long-lived credential every non-browser protocol
# accepts. A token is shown once at issuance and stored only as a SHA-256 hash, so a registry
# read cannot recover a working credential; ``token_hash`` is the primary key because lookup is
# always by presented secret. ``prefix`` is the token's leading public characters, kept solely so
# the owner can tell their tokens apart in the UI — it is not a credential.
#
# The row carries its own org and role rather than deriving them from the owner at validation
# time: a token is a scoped grant, so narrowing or revoking it must not require touching the
# user, and a user's later membership changes must not silently widen a token already issued.
personal_access_tokens = Table(
    "personal_access_tokens",
    metadata,
    Column("token_hash", Text, primary_key=True),
    Column("prefix", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("user_id", Text, nullable=False),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    # REQ-1263: the roles the token may act as, by name (cross-model ref -> org.roles). Never
    # empty: a token is issued for roles its issuer holds, and acts only as one its owner still
    # holds when it is used.
    Column("scopes", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # Null expiry is a non-expiring token — an explicit choice at issuance, not an absent value.
    Column("expires_at", DateTime(timezone=True)),
    Column("last_used_at", DateTime(timezone=True)),
    # Revocation is a tombstone rather than a DELETE so an audit of a compromised token still
    # resolves its owner and issuance time after the credential stops working.
    Column("revoked_at", DateTime(timezone=True)),
    # REQ-1503: the ONE environment of that org the token addresses. Issued into it and carried by
    # it, so a request presenting the token is served by this environment whatever header it
    # sends, and a header naming another is refused. No default: a token addresses an environment
    # because somebody issued it into one.
    Column("env_name", Text, nullable=False),
    # REQ-2076: a token that named a role its owner does not hold is suspended -- refused like a
    # revoked one -- until an administrator lifts it. Nothing lifts it on a timer. The reason names
    # the event (the org's admin trail holds its detail).
    Column("suspended_at", DateTime(timezone=True)),
    Column("suspended_reason", Text),
)

# REQ-2226: the token a code source's function reads its table with, one per call: bound to the
# calling role and retired when the call ends (provisa/pgwire/minted.py). In the control plane
# because a connection reaches any process of any node (REQ-1900). Only the token's hash is kept.
minted_call_tokens = Table(
    "minted_call_tokens",
    metadata,
    Column("token_hash", Text, primary_key=True),
    Column("call_id", Text, nullable=False),
    Column("role_id", Text, nullable=False),
    Column("members", JSON, nullable=False),
    Column("qualifiers", JSON, nullable=False),
    Column("user_id", Text, nullable=False),
    Column("org_id", Text),
    # REQ-1503, REQ-1596: the environment the call's caller is served by, where its reads are made.
    Column("env", Text, nullable=False),
    Column("tables", JSON, nullable=False),
    Column("session_vars", JSON, nullable=False),
    Column("entitlements", JSON(none_as_null=True)),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

# REQ-2006: the demo sandboxes. Each is an org of its own (``orgs``, id ``sbx<hex>``) cloned from
# its demo's template org; this row is what makes it a sandbox -- the demo it is a copy of, who it
# was opened for, and when a request last reached it. A sandbox that no request has reached for
# ``sandbox.idle_ttl`` seconds is deleted with its org (provisa/api/demo_sandbox.py), and its
# visitor's token with it (personal_access_tokens cascades from orgs).
#
# kind: ``visitor`` -- opened by an anonymous visitor from the live demos page, whose identity is
# a user minted for it and a token held by the browser; ``named`` -- a "Try it Out" sandbox opened
# for a signed-in person, who may use it from several devices at once.
demo_sandboxes = Table(
    "demo_sandboxes",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("demo", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("user_id", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("last_active_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # REQ-2065: when the visitor's tab said it was closing; cleared by the next request.
    Column("closing_at", DateTime(timezone=True)),
    CheckConstraint("kind IN ('visitor','named')", name="demo_sandboxes_kind_check"),
)

# REQ-2006: the demo each visitor's sandbox that has ended was of. Deleting a sandbox deletes its org
# and everything that names it; this one row is what its address is answered from afterwards, so a
# visitor who comes back to it is offered the demo again and not a sign-in. No foreign key: the org is
# gone. Kept for good, as the address may be opened at any time; a sandbox's id is never minted twice.
ended_sandboxes = Table(
    "ended_sandboxes",
    metadata,
    Column("org_id", Text, primary_key=True),
    Column("demo", Text, nullable=False),
    Column("ended_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# REQ-2006: one row for each visit to a live demo, counted by demo, by the link that brought it and by
# whether a query was run (provisa/api/demo_visits.py). It says nothing of who the visitor was, and has
# no foreign key: it outlives the sandbox, whose org is deleted when the visit is over.
demo_visits = Table(
    "demo_visits",
    metadata,
    Column("org_id", Text, primary_key=True),
    Column("demo", Text, nullable=False),
    Column("came_from", Text, nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    # When the visit's first query was run; null when none was.
    Column("queried_at", DateTime(timezone=True)),
)

# REQ-2006: when each sandbox tier on the sandbox VM was last in use, by the region it serves (the
# ordinary tier's is the default region). The VM is one for every tier on it and each tier stops it
# when idle, but a tier's use is in its own process (an open under way, a template built ahead, the
# last request to a sandbox reaped since): each records its own here every minute, and counts the
# others' (provisa.scheduler.jobs.stop_idle_sandbox_vm).
sandbox_tier_use = Table(
    "sandbox_tier_use",
    metadata,
    Column("tier", Text, primary_key=True),
    Column("last_used_at", DateTime(timezone=True), nullable=False),
)

# REQ-2006: a demo template that finished building, recorded so the sandbox tier's next start can
# serve it at once: the demo version, Provisa release and DDL fingerprint it was built from
# (``version``, demo_templates.readiness_version), and the rows each of its replicas and views
# holds in its store. A start that finds the same version and the same rows on disk trusts it;
# anything else rebuilds it (demo_templates.warm_ready).
demo_template_readiness = Table(
    "demo_template_readiness",
    metadata,
    Column("template_org", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("version", Text, nullable=False),
    Column("ready_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("replicas", JSON, nullable=False),
    Column("views", JSON, nullable=False),
)

# REQ-1394: SCRAM-SHA-256 verifiers, the credential PostgreSQL clients negotiate over pgwire.
#
# A separate table from ``local_users`` rather than another column on it, because the two are
# derived at the same moment but answer different questions and have different lifetimes: the
# bcrypt hash proves a password to the HTTP surface, the verifier lets pgwire prove knowledge
# without either side transmitting one. A user has a verifier only from the first time they set a
# password after SCRAM is turned on — a bcrypt hash cannot be converted — so its absence is normal
# and must not make the user row look incomplete.
#
# The verifier is stored in PostgreSQL's own pg_authid spelling,
# ``SCRAM-SHA-256$<iterations>:<b64 salt>$<b64 StoredKey>:<b64 ServerKey>``. It is not a password
# equivalent: a reader of this table cannot authenticate with what it holds.
scram_credentials = Table(
    "scram_credentials",
    metadata,
    Column("user_id", Text, primary_key=True),
    # pgwire's startup packet names the user and nothing else, so lookup is by username.
    Column("username", Text, nullable=False, unique=True),
    Column("verifier", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# Per-org encrypted configuration — formerly ``tenant_config``, keyed by the ``tenants`` UUID.
# REQ-1355: org == tenant, so the key is the org slug and the billing columns it used to carry
# live on ``orgs`` itself.
org_config = Table(
    "org_config",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", Text, nullable=False),
    Column("encrypted_dek", LargeBinary, nullable=False),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("iv", LargeBinary, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("org_id", "entity_type", "entity_id"),
)


# REQ-1488: the environments an org holds. An environment is physically a schema (REQ-1488) and
# the schema is what holds its model, so this row is deliberately only what the schema CANNOT hold:
# the plan ceiling's countable unit, the expiry that reaps it, whether a merge into it needs an
# approval, and whether its repository projection has fallen behind. Per-source boundness
# (REQ-1491) is per SOURCE and lives in the org schema beside the source; the environment a
# credential addresses (REQ-1503) lives on the credential. Neither is duplicated here.
#
# ``prod`` HAS A ROW. REQ-1487 gives prod to the org at creation rather than by a load, so
# provisioning writes its row with the schema, the role and the stores — an org whose prod is
# absent from this table would be an org whose environments cannot be counted and whose prod
# cannot be protected. It is the one row REQ-1488's create-by-loading rule does not write.
environments = Table(
    "environments",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    # Validated by provisa.core.environments.validate_env_name against THIS org's id before
    # anything is provisioned (REQ-1523) — the length a name may reach depends on the id it is
    # suffixed onto, so the check cannot live in a column type.
    Column("name", Text, primary_key=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("created_by", Text),
    # REQ-1523: opt-in. NULL means permanent — an environment is never reaped for being idle,
    # because a quiet pre-prod is not an abandoned one. prod can carry none.
    Column("expires_at", DateTime(timezone=True)),
    # REQ-1600: how long this environment may go UNUSED before it is reaped, when its lifetime is
    # measured from the last request that was served by it rather than from its creation. NULL is
    # REQ-1523's fixed deadline: `expires_at` stands where it was written and nothing moves it. A
    # value makes `expires_at` a sliding one — `provisa.api.env_routing` pushes it out by this many
    # seconds each time the environment serves — which is what an environment handed to a visitor
    # by an invitation needs: an hour of quiet ends it, an hour of work does not.
    Column("idle_ttl_seconds", Integer),
    # REQ-1504: a merge into a protected environment waits for an approval by someone other than
    # the requester. prod is protected once the org has more than one member; any environment can
    # be protected by an org_admin.
    Column("protected", Boolean, nullable=False, server_default=false()),
    # REQ-1524: the repository is a projection, and a failed commit must not fail the change it
    # observes. A change whose commit did not land sets this instead; rebuilding re-serializes
    # every carried class and clears it.
    Column("drifted", Boolean, nullable=False, server_default=false()),
    # REQ-1543: WHERE THE ENVIRONMENT IS in its own history, and where an undo departed from.
    # ``deployed_sha`` is the commit whose tree the environment's model equals -- written by the
    # write-through that committed it and by the deploy that applied it, and NOT the same as the
    # branch tip once an undo has happened. ``redo_sha`` is the position the first undo of a run
    # departed from, so a redo can step forward along the path back to it; it is cleared by any
    # deploy or write-through that is not itself an undo, because a new edit makes the abandoned
    # future unreachable in intent. Neither column can lose work: both name commits that stay in
    # the object store and stay deployable by sha.
    Column("deployed_sha", Text),
    # The model stamp (REQ-1914) the model stood at when ``deployed_sha`` was committed from it —
    # set only when that is exact (the stamp did not move while the tree was read), NULL otherwise.
    # A statement governed at this stamp ran on the model this commit holds: its audit row may name
    # the commit (provisa/audit/provenance.py). Any other stamp, or NULL, and it may not.
    Column("deployed_stamp", BigInteger),
    # WHERE THIS ENVIRONMENT'S OWN LINE BEGINS: the last commit that belongs to the environment it
    # was created from. A branch is seeded at its source's tip so the two share an object history
    # and ordinary git can move between them, which means the commits below that point are the
    # SOURCE's -- trees this environment never held. An undo that walked into them would deploy a
    # model the environment was never running, so it stops here instead: one change made after a
    # branch is created gives exactly one undo. NULL for an environment with nothing behind it,
    # which is prod.
    Column("origin_sha", Text),
    Column("redo_sha", Text),
    # REQ-1942: the environment this one was created from, whatever its data mode -- NULL for prod
    # alone. Its sources inherit through it by reference (REQ-1491, REQ-1529), each as its own
    # ``binding`` says, so any environment can be switched back to Inherit at any time; and it is
    # where a merge goes back to. RESTRICT: a parent cannot be dropped while an environment
    # resolves through it.
    Column("parent", Text),
    # REQ-1942: where the environment's data comes from -- inherit | unbound | test_fake |
    # test_synthetic -- and what a mutation in it does: refused (the default), reversible (kept in
    # its own change log over data it never changes) or direct (changes data it owns). prod has
    # no data mode: it is always real.
    Column("data_mode", Text),
    Column("mutation_handling", Text, nullable=False, server_default="refused"),
    # REQ-1942, Test (synthetic): its whole-model generation -- generating | ready | failed, the
    # reason it failed, and the dataset it generated.
    Column("data_status", Text),
    Column("data_error", Text),
    Column("synthetic_dataset", Text),
    # REQ-2261: the stage the environment declares -- production | preprod | test | development --
    # a label for reporting and display that no authorization path reads. Any number of
    # environments may share a stage. The server default is REQ-2261's own rule, not a fallback:
    # "a new environment starts as development". The org's original environment is the one
    # exception, and its writers (env_store.ensure_prod, the bootstrap below) state production.
    Column("stage", Text, nullable=False, server_default="development"),
    ForeignKeyConstraint(
        ["org_id", "parent"],
        ["environments.org_id", "environments.name"],
        ondelete="RESTRICT",
        name="environments_parent_fkey",
    ),
    CheckConstraint(
        "(name = 'prod') = (parent IS NULL) AND (name = 'prod') = (data_mode IS NULL)",
        name="environments_parent_and_mode_check",
    ),
    CheckConstraint(
        "data_mode IN ('inherit', 'unbound', 'test_fake', 'test_synthetic')",
        name="environments_data_mode_check",
    ),
    CheckConstraint(
        "mutation_handling IN ('refused', 'reversible', 'direct')",
        name="environments_mutation_handling_check",
    ),
    CheckConstraint(
        "data_status IN ('generating', 'ready', 'failed')",
        name="environments_data_status_check",
    ),
    CheckConstraint(
        "stage IN ('production', 'preprod', 'test', 'development')",
        name="environments_stage_check",
    ),
)


# REQ-1504: a proposed merge from one environment of an org into another, held as a ROW because the
# approver is by definition someone other than the requester and is therefore not present when the
# request is made. An ephemeral confirmation would force the approval into the requester's own
# session, which is the one arrangement the requirement forbids.
#
# It sits beside ``environments`` rather than inside an org schema for the same reason that table
# does: the request names TWO environments, so a row inside either one of them would be a row only
# half its subject can see.
#
# The report is stored as it was READ. REQ-1504 makes a request whose source has moved on STALE
# rather than applicable, and staleness is only decidable against the report the approver actually
# saw — recomputing it at approval time would silently approve a different merge than the one
# reviewed.
env_merge_requests = Table(
    "env_merge_requests",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    # Where the model comes from and where it is going. A MERGE names an environment within the
    # same org_id -- a merge across orgs is never a legal operation (REQ-1524), so one org_id
    # covers both. A LOAD (REQ-1496) names a git ref instead, and pins the sha that ref resolved to
    # at request time: an approver approves a TREE, and a branch that moves afterwards is a
    # different tree that has not been approved.
    Column("source_env", Text),
    Column("source_ref", Text),
    Column("source_sha", Text),
    Column("target_env", Text, nullable=False),
    Column("requested_by", Text, nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # The requester's own words. Together with ``report`` these ARE the review (REQ-1504): the
    # report is the squash, at object granularity rather than line granularity.
    Column("message", Text, nullable=False, server_default=""),
    # REQ-1490's report as the approver read it: added, changed, removed, left alone.
    Column("report", JSON, nullable=False),
    # Whether the request asked for removals. Carried on the row because it changes what applying
    # does, and an approver approves a specific operation rather than a direction.
    Column("removals", Boolean, nullable=False, server_default=false()),
    # REQ-1506: the objects a SCOPED merge carries, by path; null for a merge of the whole model.
    # On the row for the reason ``removals`` is: it changes what applying does.
    Column("selection", JSON(none_as_null=True)),
    # REQ-1542: whether applying this merge also RETIRES the environment it came from -- its
    # schemas, its row and its branch. Carried on the row for the same reason ``removals`` is: an
    # approver approves a specific operation, and "merge this" and "merge this and end the feature
    # environment" are two of them.
    Column("retire_source", Boolean, nullable=False, server_default=false()),
    # REQ-1549: and whether it also deletes the source's branch ON THE REMOTE. A separate column
    # from ``retire_source`` because it is a separate ask (REQ-1546): the remote copy is what
    # survives a lost volume, so ending an environment locally never implies ending it there.
    Column("retire_remote", Boolean, nullable=False, server_default=false()),
    # requested -> approved | rejected, and approved -> applied. ``stale`` is derived rather than
    # written: a request is stale when re-planning no longer produces the stored report.
    Column("state", Text, nullable=False, server_default="requested"),
    Column("decided_by", Text),
    Column("decided_at", DateTime(timezone=True)),
    Column("decision_note", Text),
    Column("applied_at", DateTime(timezone=True)),
    # A load also carries whether it SEEDS -- REQ-1539's creation-only classes -- because that
    # changes what applying does, exactly as ``removals`` does for a merge.
    Column("seed", Boolean, nullable=False, server_default=false()),
    CheckConstraint(
        "state IN ('requested', 'approved', 'rejected', 'applied')",
        name="ck_env_merge_requests_state",
    ),
    # Exactly one source. A row naming both would leave applying to a preference, and a row naming
    # neither describes nothing.
    CheckConstraint(
        "(source_env IS NULL) <> (source_ref IS NULL)",
        name="ck_env_merge_requests_one_source",
    ),
    CheckConstraint(
        "(source_ref IS NULL) = (source_sha IS NULL)",
        name="ck_env_merge_requests_ref_pinned",
    ),
)


# REQ-1466: the deployment-wide maintenance notice. One row, id ``current``, written only by a
# holder of ``platform_settings`` and read by every signed-in client so a planned outage — the
# engine-cluster topology switch is the one that forces it, since flipping
# ``var.engine_cluster_mode`` REPLACES the cluster — reads as scheduled work rather than as the
# product being broken. Registry-resident rather than an env var because it is turned on and off
# while the control plane is running, and it must survive the restart it often accompanies.
platform_notice = Table(
    "platform_notice",
    metadata,
    Column("id", Text, primary_key=True),
    Column("active", Boolean, nullable=False, server_default=false()),
    # NULL means the deployment's standard wording, composed by the API from ``ends_at``. A
    # platform_admin overrides it only when there is something specific to say.
    Column("message", Text, nullable=True),
    # When the work is expected to be over. NULL means "no estimate", which the banner says in as
    # many words rather than inventing one.
    Column("ends_at", DateTime(timezone=True), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-1910: the operator's debug-trace windows. One row is one window: debug tracing is on for an
# org, a role in an org, or a source in an org until ``expires_at``, after which the row covers
# nothing (it ends on its own; nothing has to turn it off). Registry-resident so every worker
# process and every instance resolves the same windows — process memory would turn debug on for
# whichever worker happened to serve the admin call.
debug_trace_windows = Table(
    "debug_trace_windows",
    metadata,
    Column("id", Text, primary_key=True),
    Column("scope", Text, nullable=False),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    # The role id or source id the window covers; NULL for an org-wide window.
    Column("target", Text, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_by", Text, nullable=True),
    CheckConstraint("scope IN ('org', 'role', 'source')", name="ck_debug_trace_windows_scope"),
    CheckConstraint("(scope = 'org') = (target IS NULL)", name="ck_debug_trace_windows_target"),
)


# REQ-165, REQ-1900: deployment-wide settings changed at runtime (`PUT /admin/settings`). A row is
# one setting's current value, as JSON. Registry-resident so every worker process and every
# instance resolves the same value and a restart keeps it — the endpoint used to write the
# environment of the one process that served the request (provisa/core/deployment_settings.py).
deployment_settings = Table(
    "deployment_settings",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-1914: the config stamp of the platform plane -- one row per kind ("settings"), advanced by
# trigger in the same transaction as any write to a table of that kind (see
# provisa/core/config_stamp.py).
config_stamp = Table(
    "config_stamp",
    metadata,
    Column("kind", Text, primary_key=True),
    Column("stamp", BigInteger, nullable=False),
)


# REQ-1910: the roles the operator permits the per-request debug-trace hint. A row is the
# permission; no row means a request from that role carrying the hint is rejected (REQ-030).
debug_trace_hint_roles = Table(
    "debug_trace_hint_roles",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("role_id", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
    PrimaryKeyConstraint("org_id", "role_id"),
)


# REQ-1557, REQ-1558: the org's own secrets, when no central secrets service is connected. One
# row is one NAME the org can write ``${secret:NAME}`` against; ``value`` is the envelope blob
# (REQ-685), so the authority to read it is the encryption master key the process holds rather
# than any key of this table's own -- a registry copied without that key yields nothing. There is
# deliberately no plaintext column and no read path back out: a value goes in and is only ever
# resolved (REQ-1558).
# REQ-1560: the OWNER is part of the key, not a permission checked around it. ``owner_id`` is the
# user whose personal vault holds the row, or ``ORG_OWNER`` ("*") for the org vault every member
# shares. Two people may therefore each hold a GIT_TOKEN of their own, and ${user:GIT_TOKEN}
# resolves to whichever of them is acting -- there is no way to write down someone else's secret.
secrets_store = Table(
    "secrets_store",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("owner_id", Text, primary_key=True),
    Column("name", Text, primary_key=True),
    Column("value", LargeBinary, nullable=False),
    # What the secret is for, in the org's own words. Never the value, and never derived from it.
    Column("description", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-1574: the org's OWN encryption key -- a RING, one row per key the org has ever set. The
# active key is the row with ``retired_at IS NULL``; the rest stay so that a payload wrapped under
# one still decrypts, which is what makes rotation immediate rather than a re-encryption of
# everything stored. ``wrapped_key`` is the org's 32-byte master key wrapped by the DEPLOYMENT's
# encryption service (REQ-685), for the same reason secrets_store holds an envelope blob: a copy of
# this table without the deployment master key is not the org's key.
# There is NO plaintext column and NO read path back out. ``fingerprint`` -- the first 16 hex of
# SHA-256 over the raw key -- is what an operator is shown instead: enough to tell which key is
# active and whether a key they just set is the one they meant, and nothing about the key itself.
org_encryption_keys = Table(
    "org_encryption_keys",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    # Stamped into every envelope blob this key wraps (REQ-1574), so it is ASCII and short.
    Column("key_id", Text, primary_key=True),
    Column("wrapped_key", LargeBinary, nullable=False),
    Column("fingerprint", Text, nullable=False),
    # Whether the org supplied the key material or asked the server to generate it. Recorded
    # because it is the difference between a key the org can also hold elsewhere and one that
    # exists only here.
    Column("supplied", Boolean, nullable=False, server_default=false()),
    # REQ-1574: this entry adopts blobs written before the org held a ring (envelope v1, which
    # names no key). True on at most one row per org -- the first key set for an org that already
    # had data, which was written under the deployment key and is decrypted by it thereafter.
    Column("adopts_unkeyed", Boolean, nullable=False, server_default=false()),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("created_by", Text),
    # NULL is the ACTIVE key. Exactly one row per org has it.
    Column("retired_at", DateTime(timezone=True)),
)


# REQ-684, REQ-1802: WHICH master key this deployment's secrets are written under -- its
# fingerprint (first 16 hex of SHA-256 over the raw key, the REQ-1574 convention), never the key.
# One row per key id (``master`` is the host-held deployment key ``secrets_store`` falls to),
# written in the same transaction as the first secret stored under that key. It is what lets a
# worker that holds a DIFFERENT key, or none, find that out before it encrypts or decrypts
# anything -- workers on separate hosts share no key store, so nothing else would tell them --
# and what stops any worker minting a key once the deployment has one.
deployment_encryption_key = Table(
    "deployment_encryption_key",
    metadata,
    Column("key_id", Text, primary_key=True),
    Column("fingerprint", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


# The org/user/invite registry. ``org_config`` is bootstrapped separately by the billing
# module, so it is excluded here.
# REQ-1576: what the mail transport actually did. A configured transport says nothing about
# whether mail is arriving -- the failures that matter (a rejected key, an expired relay
# credential, an unverified sender domain) exist only at send time -- so every attempt is written
# here, failures included, and the Email settings page reports the counts and the last failure out
# of this table rather than out of the config. Registry-resident because it is platform-wide: the
# transport belongs to the deployment, not to any org, even though a row usually names the org
# whose invitation was being sent.
mail_events = Table(
    "mail_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("sent_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # The transport this attempt went through, by registry key. Kept per row rather than read
    # from config at display time, because the question an operator asks after switching
    # transports is which of them was failing.
    Column("provider", Text, nullable=False),
    # What was being sent: "invite" (REQ-1330) or "test" (the operator's own check).
    Column("kind", Text, nullable=False),
    Column("recipient", Text, nullable=False),
    Column("org_id", Text, nullable=True),
    Column("succeeded", Boolean, nullable=False),
    # The transport's own words on failure, kept verbatim -- an operator fixes a rejected sender
    # identity from the provider's message, not from a rephrasing of it. NULL on success.
    Column("error", Text, nullable=True),
    Column("requested_by", Text, nullable=True),
)

# REQ-1916: the PLATFORM STATE STORE's node list (provisa/core/platform_state/nodes.py): the nodes
# now in the cluster, each beating while it runs. Per deployment; never an org's model.
cluster_nodes = Table(
    "cluster_nodes",
    metadata,
    Column("node_id", Text, primary_key=True),
    Column("host", Text, nullable=False),
    Column("pid", Integer, nullable=False),
    Column("mode", Text, nullable=False),  # every | query | coordinator
    Column("region", Text, nullable=True),  # REQ-1922: NULL when the platform declares none
    # REQ-1916 (amended 2026-11-02): the address a client reaches this node at (server.node_url);
    # NULL when the launch set none, and such a node is never offered to the UI as a data address.
    Column("address", Text, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
)

# REQ-812: the PLATFORM STATE STORE's client-started Kafka sinks now running
# (provisa/core/platform_state/sinks.py), each on whichever process of whichever node started it,
# beating while it runs. Its owner (user, org, and the roles it acts as) is what caps how many sinks
# one principal holds across the deployment. Per deployment; never an org's model.
running_sinks = Table(
    "running_sinks",
    metadata,
    Column("sink_id", Text, primary_key=True),
    Column("user_id", Text, nullable=False),
    Column("org_id", Text, nullable=True),
    Column("roles", JSON, nullable=False),
    Column("topic", Text, nullable=False),
    Column("table_name", Text, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
)

# REQ-1900: the PLATFORM STATE STORE's open MCP sessions (provisa/core/platform_state/mcp_sessions.py).
# A client's requests reach any worker of any node, so what a session holds is here and not in the
# worker that opened it. Per deployment; never an org's model.
mcp_sessions = Table(
    "mcp_sessions",
    metadata,
    Column("session_id", Text, primary_key=True),
    # Who opened it: only that principal's requests are served in it. NULL for a local client,
    # which presents no credential.
    Column("user_id", Text, nullable=True),
    Column("tool_groups", JSON, nullable=False),  # REQ-2246: the groups the session added
    Column("log_level", Text, nullable=True),  # NULL until the client sets one
    Column("license_noticed", Boolean, nullable=False),  # REQ-1137: sent once in a session
    Column("last_used", DateTime(timezone=True), nullable=False, index=True),
)

# The PLATFORM STATE STORE's record of each coordinator's system catalogs
# (provisa/core/platform_state/catalogs.py): the hash of the spec a catalog was last created
# from, by coordinator address and catalog name. Trino cannot read a catalog's properties back,
# so this is how a registrar knows the live catalog already is what it would create and leaves
# it alone. Per deployment; never an org's model.
engine_system_catalogs = Table(
    "engine_system_catalogs",
    metadata,
    Column("coordinator", Text, primary_key=True),
    Column("name", Text, primary_key=True),
    Column("spec_hash", Text, nullable=False),
    Column("registered_at", DateTime(timezone=True), nullable=False),
)


# REQ-1923: a sign-in to a source's issuer that an operator started and the issuer has not yet
# answered. The operator's browser leaves for the issuer and comes back with a ``state`` value;
# this row is what that value is checked against, and it is kept here, not in a process, so the
# answer may arrive at any process or host of the deployment. Only the digest of the state is
# kept. A row is used once: ``used_at`` is set by the one statement that consumes it.
# ``verifier`` is the PKCE code verifier sealed by the vault's cipher (``secrets_store.seal``).
# The two ``*_name`` columns are the vault entries this sign-in wrote, which is all a sweep of
# an abandoned sign-in may remove.
source_sign_ins = Table(
    "source_sign_ins",
    metadata,
    Column("state_digest", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
    Column("env", Text, nullable=False),
    Column("user_id", Text, nullable=False),
    Column("source_id", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("account", Text, nullable=False),
    Column("scopes", Text, nullable=False),  # space separated, as the issuer is asked
    Column("client_id", Text, nullable=False),
    # Of an earlier design, which named vault entries: read by nothing and written empty. Kept
    # because an existing control plane holds them NOT NULL and a schema is only ever added to.
    Column("client_secret_name", Text, nullable=False),
    Column("refresh_token_name", Text, nullable=False),
    Column("verifier", LargeBinary, nullable=False),
    Column("redirect_address", Text, nullable=False),
    # What of the source's own settings the issuer's addresses depend on (a tenant), as JSON.
    Column("settings", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=True),
)


# REQ-1923: the mail platforms an organisation's sources sign in to (Google Workspace,
# Microsoft 365): the client the organisation's administrator registered with the platform,
# entered once for the organisation and used by every source of it. The client's secret is not
# here: it is in the organisation's vault (``core.mail_platforms.secret_name``). ``settings`` is
# what else the platform's addresses depend on (Microsoft's tenant), as JSON.
org_mail_platforms = Table(
    "org_mail_platforms",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("platform", Text, primary_key=True),
    # NULL: no client entered, which only a platform that reads the organisation's mailboxes
    # with a credential of its own allows (core/mail_platforms.put).
    Column("client_id", Text, nullable=True),
    # The reference that names the client's secret in the organisation's vault, as text, so the
    # vault's reference search (core/secret_references.py) finds the entry and refuses to let
    # the secret go while the entry stands. NULL with the client.
    Column("client_secret", Text, nullable=True),
    Column("settings", Text, nullable=False),
    # REQ-1923: whether the organisation's administrator allows sources that read the
    # organisation's mailboxes with this client's own credential, nobody signing in. Off until
    # the administrator turns it on.
    Column("organisation_mailboxes", Boolean, nullable=False, server_default=false()),
    # REQ-1923: the reference that names, in the organisation's vault, the credential of its own
    # a platform reads the organisation's mailboxes with where that is not the client's (Google:
    # a service account's key). As text, for the vault's reference search. NULL: none entered.
    Column("organisation_key", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-1984: the package registries every Node install of an organisation goes through -- npm
# registries (an address, an optional scope, a credential; one may be the mirror every install
# goes through) and Git hosts (a host and a credential). One set per organisation, outside every
# environment. Every field is text holding what was entered, the value or a reference the
# administrator typed, resolved at use (core/package_registries.resolved); as text, the vault's
# reference search (core/secret_references.py) finds a reference here.
org_package_registries = Table(
    "org_package_registries",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("id", Text, primary_key=True),
    # "npm", "pypi" or "git".
    Column("kind", Text, nullable=False),
    # An npm registry's URL, a PyPI index's simple-index URL, or a Git host.
    Column("address", Text, nullable=False),
    # An npm registry's scope ("@acme"); NULL for a registry with none, and for a Git host.
    Column("scope", Text, nullable=True),
    Column("credential", Text, nullable=False),
    # Whether this npm registry (or PyPI index) is the mirror every npm (or Python) install goes
    # through: at most one of each kind per organisation (core/package_registries.put).
    Column("mirror", Boolean, nullable=False, server_default=false()),
    # REQ-2088: the PEM certificate authority the entry's TLS certificate chains to (a private
    # proxy's or Git server's own CA), as entered: the PEM or a reference to one. NULL: the
    # publicly trusted authorities alone.
    Column("ca_bundle", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-2098: the container registries a code source's built image may be pushed to, entered by the
# organisation's administrator beside its package registries. Each field as entered: the value or a
# ${secret:...} / ${env:...} reference, resolved at use (core/container_registries.resolved).
org_container_registries = Table(
    "org_container_registries",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("id", Text, primary_key=True),
    # Where images are pushed: a registry host with an optional port and a repository namespace
    # ("ghcr.io/acme", "registry.acme.com:5000/data").
    Column("address", Text, nullable=False),
    Column("username", Text, nullable=False),
    Column("credential", Text, nullable=False),
    # Whether a build pushes here unless it names another: at most one per organisation.
    Column("is_default", Boolean, nullable=False, server_default=false()),
    # The PEM certificate authority the registry's TLS chains to, as entered; NULL: the publicly
    # trusted authorities alone.
    Column("ca_bundle", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-2225: the organisation's default Spark cluster, entered by its administrator: where a Spark
# script runs and is validated when its source names no cluster of its own. One row per
# organisation; the credential only ever a ${secret:...} reference, resolved at use
# (core/spark_cluster.resolved).
org_spark_clusters = Table(
    "org_spark_clusters",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    # A Spark Connect address: sc://host[:port][/;param=value...].
    Column("address", Text, nullable=False),
    # A ${secret:NAME} reference to the token the cluster is called with; NULL: it takes none.
    Column("credential", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_by", Text, nullable=True),
)


# REQ-1984, REQ-1993: the archives uploaded to Provisa as code sources' code, kept per organisation
# by the content hash of the bundle they unpack to (provisa/codesource/bundle.content_hash) -- the hash a
# source records. Outside every environment: one store per organisation.
org_code_bundles = Table(
    "org_code_bundles",
    metadata,
    Column("org_id", Text, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("content_hash", Text, primary_key=True),
    # The name it was uploaded with, which says how it is unpacked (.zip, .tgz, .tar.gz).
    Column("filename", Text, nullable=False),
    Column("archive", LargeBinary, nullable=False),
    Column("uploaded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("uploaded_by", Text, nullable=True),
)


REGISTRY_TABLES = [
    orgs,
    org_encryption_keys,
    user_profiles,
    user_sign_ins,
    user_org_memberships,
    org_auto_join_optouts,
    local_users,
    simple_user_ids,
    org_invites,
    org_join_requests,
    superadmin_bootstrap,
    erased_accounts,
    environments,
    env_merge_requests,
    org_config,
    secrets_store,
    source_sign_ins,
    org_mail_platforms,
    org_package_registries,
    org_container_registries,
    org_spark_clusters,
    org_code_bundles,
    deployment_encryption_key,
    personal_access_tokens,
    minted_call_tokens,
    demo_sandboxes,
    ended_sandboxes,
    demo_visits,
    sandbox_tier_use,
    demo_template_readiness,
    scram_credentials,
    platform_notice,
    mail_events,
    debug_trace_windows,
    debug_trace_hint_roles,
    deployment_settings,
    config_stamp,
    cluster_nodes,
    engine_system_catalogs,
    running_sinks,
    mcp_sessions,
]


# REQ-1900: the advisory-lock key serializing the registry DDL across worker processes. Any fixed
# bigint works; this is "PROVISA2" as ASCII bytes so it reads as app-specific in pg_locks.
_REGISTRY_DDL_LOCK_KEY = 0x50524F5649534132


async def init_registry_schema(db: "Database", org_id: str) -> None:  # REQ-696, REQ-1286, REQ-1900
    """Create the platform registry tables on the platform control-plane engine.

    Uses portable SQLAlchemy metadata (dialect-appropriate DDL) so the platform
    control plane can be backed by any SQLAlchemy URI, not just PostgreSQL. The
    tenant control plane keeps its raw ``schema.sql`` bootstrap (PostgreSQL).

    Seeds the default org (the on-prem/single-tenant namespace), which was previously
    seeded by ``schema.sql`` when the registry lived per-org. REQ-1286: *org_id* is the
    control plane's resolved org id — the same value that names the tenant schema
    ``org_<id>``. Seeding a different literal here strands the registry row on an org
    whose schema does not exist, and every org-runtime resolution for it then fails."""
    from provisa.core import database

    with database.bounded_connection(db.engine, begin=True) as conn:
        # REQ-1900: `uvicorn --workers N` runs this in N processes at once. PostgreSQL's
        # CREATE TABLE IF NOT EXISTS is not atomic across sessions — two of them race in the
        # catalog and the loser dies on pg_type_typname_nsp_index — so the registry DDL runs under
        # a transaction-scoped advisory lock (released at commit): the first worker creates the
        # tables, the rest find them. Other control-plane dialects are single-writer file stores.
        # REQ-2006: waited for and held within the control plane's bounds.
        if conn.dialect.name == "postgresql":
            database.take_pg_transaction_lock(
                conn,
                _REGISTRY_DDL_LOCK_KEY,
                database.CONTROL_PLANE_LOCK_WAIT_S,
                database.CONTROL_PLANE_LOCK_HOLD_S,
            )
        metadata.create_all(conn, tables=REGISTRY_TABLES)
        # V1 no-migrations: the metadata is the registry's schema, but ``create_all`` skips tables
        # that already exist, so a column added here never reaches a deployment whose registry
        # predates it (REQ-1412's external-engine columns are the case that surfaced it).
        from provisa.core.db import add_missing_columns

        add_missing_columns(conn, REGISTRY_TABLES)
        # REQ-1914: the platform plane's stamp rows and the triggers that advance them.
        from provisa.core import config_stamp as _config_stamp

        _config_stamp.install(conn, _config_stamp.PLATFORM_TABLES)
    # REQ-1919 (DEMO ORGANISATIONS ARE THEIR CONFIG): the deployment's own org is a demo
    # organisation only when the deployment is a demo, and then every build of it rebuilds its
    # model from the deployment's file. Otherwise its store is seeded once and owns its model.
    from provisa.core.demo import is_demo

    demo = is_demo()
    async with db.acquire() as conn:
        result = await conn.execute_core(select(orgs.c.id).where(orgs.c.id == org_id))
        if result.scalar() is None:
            # Insert-if-absent (DO NOTHING): seed the default org idempotently.
            await conn.upsert(
                orgs,
                {"id": org_id, "name": "Enterprise", "seeded_demo": demo},
                index_elements=["id"],
                update_columns=[],
            )
        else:
            # The deployment decides it at every start: a deployment that stops being a demo
            # stops rebuilding its org from the file, and one that becomes a demo starts.
            await conn.execute_core(
                orgs.update().where(orgs.c.id == org_id).values(seeded_demo=demo)
            )
        # REQ-1487: every org has prod from its creation, the bootstrap org included. Written here
        # rather than left to the first environment request, because an org absent from this table
        # is an org whose environments cannot be counted against its plan ceiling (REQ-1523).
        await conn.upsert(
            environments,
            # REQ-2261: the org's original environment starts as production.
            {"org_id": org_id, "name": "prod", "stage": "production"},
            index_elements=["org_id", "name"],
            update_columns=[],
        )
