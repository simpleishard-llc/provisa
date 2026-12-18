# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.token (rust/ops/token), the token check.

from typing import final

#: The seconds one reading of the access stamps serves requests for.
BOUND_S: int

@final
class Rules:
    """How one provider's tokens are checked. ``keys`` holds ``(kid, algorithm, material)`` each:
    an HS256 secret's bytes, or an RS256 public key as DER RSAPublicKey (PKCS #1). ``unusable``
    holds ``(kid, algorithm, text)`` for each key whose tokens are all refused with ``text``.

    Without ``keys_valid_until`` the rules are a deployment's one HS256 secret. With it they are a
    JWKS's RS256 keys, each with its kid, until that instant; a JWKS not read yet is no key, valid
    until 0. ValueError for anything else."""

    def __new__(
        cls,
        generation: int,
        keys: list[tuple[str | None, str, bytes]],
        *,
        unusable: list[tuple[str | None, str, str]] = ...,
        keys_valid_until: int | None = None,
        audience: list[str] | None = None,
        issuer: str | None = None,
        required: list[str] = ...,
        leeway_s: int = 0,
    ) -> Rules: ...
    @property
    def generation(self) -> int: ...
    @property
    def keys_valid_until(self) -> int | None: ...
    def check(self, token: str, now: int) -> Verdict:
        """The token's verdict at ``now``, in seconds since the epoch."""

@final
class Verdict:
    """The result of one check: a ``payload``, a ``refusal``, or ``keys_stale``."""

    @property
    def payload(self) -> bytes | None:
        """A valid token's payload, JSON text."""
    @property
    def refusal(self) -> tuple[str, str] | None:
        """The PyJWT exception's name and its text."""
    @property
    def missing(self) -> str | None:
        """The claim a MissingRequiredClaimError names."""
    @property
    def not_json(self) -> int | None:
        """0 for a header that is not JSON, 1 for a payload. The refusal's text leaves out why."""
    @property
    def keys_stale(self) -> bool:
        """The JWKS must be read before this token can be checked."""
    @property
    def kid(self) -> bytes | None:
        """The kid a token with stale keys names, as UTF-8."""

def role_names(header: str) -> list[str]:
    """The roles an ``X-Provisa-Role`` value names: comma-separated, trimmed, each once, in order."""

@final
class PrincipalKey:
    """What a kept principal is found by: the credential, the org the host names, and the role and
    environment headers, each None when absent. A digest: none of them is held."""

    def __new__(
        cls, credential: str, *, org: str | None, roles: str | None, env: str | None
    ) -> PrincipalKey: ...

@final
class Reading:
    """The ``access`` stamps of the control plane's schemas, and its clock when they were read, in
    seconds since the epoch."""

    def __new__(cls, *, platform: int, home: int, org: int, at: int) -> Reading: ...
    @property
    def at(self) -> int: ...
    @property
    def platform(self) -> int: ...
    @property
    def home(self) -> int: ...
    @property
    def org(self) -> int: ...

@final
class Planes:
    """The schemas whose ``access`` stamps one org's principals rest on: the platform plane's, the
    deployment's own org's and the org's."""

    def __new__(cls, *, platform: str, home: str, org: str) -> Planes: ...
    @property
    def schemas(self) -> tuple[str, str, str]: ...

@final
class Moment:
    """An instant of this machine's clocks: now, or ``ago`` seconds before."""

    def __new__(cls, *, ago: float = 0.0) -> Moment: ...

@final
class Watch:
    """The access stamps this worker has read, each with the moment its read began."""

    def __new__(cls) -> Watch: ...
    def current(self, planes: Planes) -> Reading | None:
        """The stamps of ``planes``; None when they were not read within the bound."""
    def saw(self, schema: str, stamp: int, at: int, began: Moment) -> None:
        """A read that ``began`` then gave ``schema`` this stamp, by the control plane's clock
        ``at``."""
    def watched(self) -> list[str]:
        """The schemas to read now: those asked about lately."""
    def forget(self, schema: str) -> None:
        """``schema`` is gone."""

@final
class Principal:
    """What a credential was resolved to."""

    @property
    def user_id(self) -> str: ...
    @property
    def org_id(self) -> str | None: ...
    @property
    def role_id(self) -> str: ...
    @property
    def session(self) -> list[tuple[str, str]]:
        """The session values, by name."""
    @property
    def valid_until(self) -> int | None: ...

@final
class Candidate:
    """A kept principal not yet held against its stamps: it says nothing until it is."""

    @property
    def org_id(self) -> str | None: ...
    @property
    def planes(self) -> Planes: ...

@final
class Principals:
    """One worker's kept principals, at most ``max``: the one found longest ago gives up its
    place."""

    def __new__(cls, max: int) -> Principals: ...
    def __len__(self) -> int: ...
    def find(self, key: PrincipalKey) -> Candidate | None: ...
    def settle(
        self,
        candidate: Candidate,
        reading: Reading,
        *,
        rules: int,
        model: int,
        now: int,
    ) -> Principal | None:
        """``candidate``'s principal when nothing it rests on differs from ``reading``; None, and
        it is dropped, when anything moved or it has ended. ``rules`` and ``model``: the
        authentication configuration's generation and the org's model stamp this process serves."""
    def keep(
        self,
        key: PrincipalKey,
        planes: Planes,
        reading: Reading,
        *,
        user_id: str,
        org_id: str,
        role_id: str,
        session: list[tuple[str, str]],
        rules: int,
        model: int,
        valid_until: int,
    ) -> None:
        """Keep what ``key`` was resolved to. ``reading``: what ``planes`` gave before the resolving
        began."""
