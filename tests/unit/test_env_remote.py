# Copyright (c) 2026 Kenneth Stott
# Canary: 8c5b2e10-71a4-4d6f-9b3c-0e4a17d5f682
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The configure-time probe of an org's mirror, and the creation it offers (REQ-1537)."""

import pytest

from provisa.core import env_remote


class TestLocalPath:
    def test_a_directory_holding_no_repository_is_reported_missing_and_creatable(self, tmp_path):
        """The airgapped mirror (REQ-294): no API, so creation is always within reach."""
        probe = env_remote.probe(str(tmp_path / "mirror.git"))

        assert probe.exists is False
        assert probe.kind == env_remote.PATH
        assert probe.creatable is True

    def test_creating_a_local_remote_makes_a_bare_repository_the_next_probe_finds(self, tmp_path):
        target = str(tmp_path / "mirror.git")

        after = env_remote.create(target)

        assert after.exists is True
        assert (tmp_path / "mirror.git" / "HEAD").exists()
        assert env_remote.probe(target).exists is True

    def test_a_working_clone_counts_as_a_repository(self, tmp_path):
        """A push can reach either layout, so refusing the non-bare one would report a mirror that
        works as one that does not."""
        (tmp_path / "clone" / ".git").mkdir(parents=True)
        (tmp_path / "clone" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

        assert env_remote.probe(str(tmp_path / "clone")).exists is True

    def test_creating_over_an_existing_repository_is_refused(self, tmp_path):
        target = str(tmp_path / "mirror.git")
        env_remote.create(target)

        with pytest.raises(env_remote.RemoteError, match="already holds"):
            env_remote.create(target)

    def test_a_file_url_is_the_same_local_path(self, tmp_path):
        env_remote.create(f"file://{tmp_path}/mirror.git")

        assert (tmp_path / "mirror.git" / "HEAD").exists()


class TestHostedProbe:
    def test_a_missing_github_repository_carrying_a_credential_is_offered(self, monkeypatch):
        monkeypatch.setenv("GIT_TOKEN", "ghp_secret")
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: False)

        probe = env_remote.probe("https://${env:GIT_TOKEN}@github.com/acme/model.git")

        assert probe.exists is False
        assert probe.kind == env_remote.GITHUB
        assert probe.creatable is True
        assert probe.target == "acme/model"

    def test_a_reachable_repository_is_never_offered_for_creation(self, monkeypatch):
        monkeypatch.setenv("GIT_TOKEN", "ghp_secret")
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: True)

        probe = env_remote.probe("https://${env:GIT_TOKEN}@github.com/acme/model.git")

        assert probe.exists is True
        assert probe.creatable is False

    def test_a_host_whose_api_is_not_spoken_is_reported_but_not_offered(self, monkeypatch):
        """Guessing that a self-hosted domain speaks the GitLab API would send the org's token to
        an endpoint chosen by pattern-matching a hostname."""
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: False)

        probe = env_remote.probe("https://user:tok@git.acme.internal/acme/model.git")

        assert probe.exists is False
        assert probe.kind == env_remote.OTHER
        assert probe.creatable is False

    def test_a_credential_free_url_cannot_be_offered(self, monkeypatch):
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: False)

        probe = env_remote.probe("https://github.com/acme/model.git")

        assert probe.creatable is False

    def test_no_resolved_credential_reaches_the_caller(self, monkeypatch):
        """The stored value is a reference; the resolved token is used and never reported
        (REQ-125, REQ-1525)."""
        monkeypatch.setenv("GIT_TOKEN", "ghp_secret")
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: False)

        probe = env_remote.probe("https://${env:GIT_TOKEN}@github.com/acme/model.git")

        assert "ghp_secret" not in str(probe.as_dict())
        assert "github.com/acme/model.git" in probe.detail

    def test_a_url_naming_no_repository_is_an_error_rather_than_a_probe(self):
        with pytest.raises(env_remote.RemoteError, match="names no repository"):
            env_remote.probe("https://github.com/acme")

    def test_an_unreachable_remote_is_missing_rather_than_an_exception(self, monkeypatch):
        """Absent repository, wrong credential and dead host all mean the mirror is not working,
        which is what the operator is being shown."""

        def _boom(_url):
            raise OSError("connection refused")

        monkeypatch.setattr(
            "dulwich.porcelain.ls_remote", lambda url, **kw: _boom(url), raising=True
        )

        assert env_remote._refs_reachable("https://github.com/acme/model.git") is False


class TestHostedCreate:
    def test_an_unknown_host_is_refused_with_the_repository_named(self, monkeypatch):
        with pytest.raises(env_remote.RemoteError, match="git.acme.internal is neither"):
            env_remote.create("https://user:tok@git.acme.internal/acme/model.git")

    def test_a_credential_free_url_is_refused(self):
        with pytest.raises(env_remote.RemoteError, match="carries no credential"):
            env_remote.create("https://github.com/acme/model.git")

    def test_an_org_owned_repository_uses_the_organization_endpoint(self, monkeypatch):
        """``/user/repos`` would create ``thetokenowner/model`` instead — the right name at the
        wrong address."""
        calls = _fake_github(monkeypatch, login="somebody-else", status=201)
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: True)

        env_remote.create("https://user:tok@github.com/acme/model.git")

        assert calls["post_url"] == "https://api.github.com/orgs/acme/repos"
        assert calls["json"] == {"name": "model", "private": True}

    def test_a_repository_in_the_tokens_own_account_uses_the_user_endpoint(self, monkeypatch):
        calls = _fake_github(monkeypatch, login="acme", status=201)
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: True)

        env_remote.create("https://user:tok@github.com/acme/model.git")

        assert calls["post_url"] == "https://api.github.com/user/repos"

    def test_a_refused_creation_raises_rather_than_reporting_success(self, monkeypatch):
        _fake_github(monkeypatch, login="acme", status=422)

        with pytest.raises(env_remote.RemoteError, match="422"):
            env_remote.create("https://user:tok@github.com/acme/model.git")

    def test_a_rejected_credential_is_named_as_such(self, monkeypatch):
        _fake_github(monkeypatch, login="acme", status=201, me_status=401)

        with pytest.raises(env_remote.RemoteError, match="rejected the remote's credential"):
            env_remote.create("https://user:tok@github.com/acme/model.git")

    def test_gitlab_creates_into_the_namespace_the_url_names(self, monkeypatch):
        calls = _fake_gitlab(monkeypatch, namespace_status=200, status=201)
        monkeypatch.setattr(env_remote, "_refs_reachable", lambda url: True)

        env_remote.create("https://oauth2:tok@gitlab.com/acme/model.git")

        assert calls["json"]["namespace_id"] == 77
        assert calls["json"]["path"] == "model"
        assert calls["json"]["visibility"] == "private"

    def test_an_unresolvable_gitlab_namespace_is_refused(self, monkeypatch):
        """Falling back to the token's personal namespace would put the org's mirror somewhere
        nobody agreed to."""
        _fake_gitlab(monkeypatch, namespace_status=404, status=201)

        with pytest.raises(env_remote.RemoteError, match="could not resolve the namespace"):
            env_remote.create("https://oauth2:tok@gitlab.com/acme/model.git")


class _Resp:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self) -> dict:
        return self._payload


def _client(monkeypatch, get, post):
    """Replace ``httpx.Client`` with one whose GET and POST are the callables given."""
    import httpx

    class _C:
        def __init__(self, **_kw):
            # Bound per instance: a class body cannot see the enclosing function's names.
            self.get = get
            self.post = post

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(httpx, "Client", _C)


def _fake_github(monkeypatch, *, login: str, status: int, me_status: int = 200) -> dict:
    calls: dict = {}

    def _get(url, headers=None, **_kw):
        calls["get_url"] = url
        return _Resp(me_status, {"login": login})

    def _post(url, headers=None, json=None, **_kw):
        calls["post_url"] = url
        calls["json"] = json
        return _Resp(status, {"full_name": "acme/model"})

    _client(monkeypatch, _get, _post)
    return calls


def _fake_gitlab(monkeypatch, *, namespace_status: int, status: int) -> dict:
    calls: dict = {}

    def _get(url, headers=None, **_kw):
        calls["get_url"] = url
        return _Resp(namespace_status, {"id": 77})

    def _post(url, headers=None, json=None, **_kw):
        calls["post_url"] = url
        calls["json"] = json
        return _Resp(status, {"id": 1})

    _client(monkeypatch, _get, _post)
    return calls


class TestAnExistingReviewIsFoundForTheSamePair:
    """REQ-1551: re-asking for a review returns the OPEN request for the same pair -- the same
    branch into the same base. A branch open against two bases has two requests, and the one for
    another base is not where this review is happening."""

    def _github(self, monkeypatch, existing: list[dict]) -> dict:
        calls: dict = {}

        def _get(url, headers=None, params=None, **_kw):
            calls["params"] = params
            return _Resp(200, existing)  # type: ignore[arg-type]

        def _post(url, headers=None, json=None, **_kw):
            return _Resp(422, {"message": "A pull request already exists"})

        _client(monkeypatch, _get, _post)
        return calls

    def test_the_lookup_names_the_base_as_well_as_the_branch(self, monkeypatch):
        calls = self._github(
            monkeypatch, [{"html_url": "https://github.com/acme/model/pull/9", "number": 9}]
        )
        found = env_remote._pr_github(
            "acme", "model", "tok", head="feature", base="staging", title="t", body="b"
        )
        assert calls["params"] == {"state": "open", "head": "acme:feature", "base": "staging"}
        assert found == {"url": "https://github.com/acme/model/pull/9", "number": 9, "new": False}

    def test_a_refusal_with_no_open_request_for_the_pair_is_reported(self, monkeypatch):
        # 422 is also what GitHub answers for other reasons; with nothing open for this pair
        # there is no request to return, and the refusal is what there is to say.
        self._github(monkeypatch, [])
        with pytest.raises(env_remote.RemoteError, match="422"):
            env_remote._pr_github(
                "acme", "model", "tok", head="feature", base="staging", title="t", body="b"
            )


class _Host:
    """A git host's API behind ``httpx.Client``: every request recorded, answered by the first
    route its method and address match."""

    def __init__(self, monkeypatch, routes: list[tuple[str, str, int, object]]):
        import httpx

        self.calls: list[tuple[str, str, object]] = []
        host = self

        class _C:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def get(self, url, headers=None, params=None):
                return host.answer("GET", url, params)

            def post(self, url, headers=None, json=None):
                return host.answer("POST", url, json)

            def put(self, url, headers=None, json=None):
                return host.answer("PUT", url, json)

        self.routes = routes
        monkeypatch.setattr(httpx, "Client", _C)

    def answer(self, method: str, url: str, sent: object) -> _Resp:
        self.calls.append((method, url, sent))
        for verb, end, status, payload in self.routes:
            if verb == method and url.endswith(end):
                if callable(payload):
                    payload = payload(sent)
                return _Resp(status, payload)  # type: ignore[arg-type]
        raise AssertionError(f"unexpected {method} {url}")

    def sent(self, method: str, end: str) -> list[object]:
        return [body for verb, url, body in self.calls if verb == method and url.endswith(end)]


def _open(remote: str, reviewers: list[str]) -> dict:
    return env_remote.open_pull_request(
        remote, head="feature", base="staging", title="t", body="b", reviewers=reviewers
    )


class TestGitHubIsAskedForReviewers:
    """REQ-1551: the touched domains' stewards are requested on the pull request."""

    REMOTE = "https://user:tok@github.com/acme/model.git"
    URL = "https://github.com/acme/model/pull/4"

    def _host(self, monkeypatch, *, create: int = 201, ask: int = 201) -> _Host:
        pull = {"html_url": self.URL, "number": 4, "user": {"login": "provisa-bot"}}
        return _Host(
            monkeypatch,
            [
                ("POST", "/repos/acme/model/pulls/4/requested_reviewers", ask, {"message": "no"}),
                ("POST", "/repos/acme/model/pulls", create, pull),
                ("GET", "/repos/acme/model/pulls/4", 200, pull),
                ("GET", "/repos/acme/model/pulls", 200, [pull]),
            ],
        )

    def test_the_reviewers_are_requested_on_the_request_just_opened(self, monkeypatch):
        host = self._host(monkeypatch)
        opened = _open(self.REMOTE, ["ann-gh", "cat-gh"])
        assert host.sent("POST", "/requested_reviewers") == [{"reviewers": ["ann-gh", "cat-gh"]}]
        assert opened == {
            "url": self.URL,
            "number": 4,
            "new": True,
            "reviewers": ["ann-gh", "cat-gh"],
        }

    def test_they_are_requested_on_a_request_already_open(self, monkeypatch):
        host = self._host(monkeypatch, create=422)
        opened = _open(self.REMOTE, ["ann-gh"])
        assert host.sent("POST", "/requested_reviewers") == [{"reviewers": ["ann-gh"]}]
        assert opened["new"] is False

    def test_the_pull_requests_own_author_is_not_asked(self, monkeypatch):
        # GitHub refuses the whole list when it names the author.
        host = self._host(monkeypatch)
        opened = _open(self.REMOTE, ["Provisa-Bot", "cat-gh"])
        assert host.sent("POST", "/requested_reviewers") == [{"reviewers": ["cat-gh"]}]
        assert opened["reviewers"] == ["cat-gh"]

    def test_nobody_to_ask_asks_nobody(self, monkeypatch):
        host = self._host(monkeypatch)
        assert _open(self.REMOTE, [])["reviewers"] == []
        assert host.sent("POST", "/requested_reviewers") == []

    def test_a_refusal_names_the_open_request_and_the_reason(self, monkeypatch):
        self._host(monkeypatch, ask=422)
        with pytest.raises(env_remote.RemoteError, match="ann-gh.*422") as refused:
            _open(self.REMOTE, ["ann-gh"])
        assert self.URL in str(refused.value)


class TestGitLabIsAskedForReviewers:
    """REQ-1551: GitLab takes its users' numeric ids, on the merge request itself."""

    REMOTE = "https://oauth2:tok@gitlab.com/acme/model.git"
    URL = "https://gitlab.com/acme/model/-/merge_requests/7"
    IDS = {"ann-gl": 11, "cat-gl": 12}

    def _host(
        self, monkeypatch, *, create: int = 201, held: list[int] | None = None, limit: int = 9
    ) -> _Host:
        merge = {"web_url": self.URL, "iid": 7}
        current = {**merge, "reviewers": [{"id": i} for i in held or []]}

        def users(params):
            name = params["username"]
            return [{"id": self.IDS[name], "username": name}] if name in self.IDS else []

        def assigned(sent):
            return {**merge, "reviewers": [{"id": i} for i in sent["reviewer_ids"][:limit]]}

        return _Host(
            monkeypatch,
            [
                ("GET", "/users", 200, users),
                ("POST", "/merge_requests", create, merge),
                ("GET", "/merge_requests", 200, [merge]),
                ("GET", "/merge_requests/7", 200, current),
                ("PUT", "/merge_requests/7", 200, assigned),
            ],
        )

    def test_the_reviewers_are_set_by_their_ids(self, monkeypatch):
        host = self._host(monkeypatch)
        opened = _open(self.REMOTE, ["ann-gl", "cat-gl"])
        assert host.sent("PUT", "/merge_requests/7") == [{"reviewer_ids": [11, 12]}]
        assert opened == {
            "url": self.URL,
            "number": 7,
            "new": True,
            "reviewers": ["ann-gl", "cat-gl"],
        }

    def test_the_reviewers_an_open_request_already_has_are_kept(self, monkeypatch):
        # GitLab replaces the list it is sent.
        host = self._host(monkeypatch, create=409, held=[5, 11])
        opened = _open(self.REMOTE, ["ann-gl", "cat-gl"])
        assert host.sent("PUT", "/merge_requests/7") == [{"reviewer_ids": [5, 11, 12]}]
        assert opened["new"] is False

    def test_a_git_id_gitlab_does_not_know_is_refused_before_anything_is_opened(self, monkeypatch):
        host = self._host(monkeypatch)
        with pytest.raises(env_remote.RemoteError, match="nobody"):
            _open(self.REMOTE, ["ann-gl", "nobody"])
        assert host.sent("POST", "/merge_requests") == []

    def test_a_reviewer_gitlab_leaves_out_is_reported(self, monkeypatch):
        # A project whose plan allows one reviewer keeps the first and drops the rest unsaid.
        self._host(monkeypatch, limit=1)
        with pytest.raises(env_remote.RemoteError, match="cat-gl") as refused:
            _open(self.REMOTE, ["ann-gl", "cat-gl"])
        assert self.URL in str(refused.value)

    def test_nobody_to_ask_asks_nobody(self, monkeypatch):
        host = self._host(monkeypatch)
        assert _open(self.REMOTE, [])["reviewers"] == []
        assert host.sent("PUT", "/merge_requests/7") == []
