# Copyright (c) 2026 Kenneth Stott
# Canary: 270d2847-7551-48da-bb8f-2b90b44148b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1575: no log line and no raised message carries a credential embedded in a URL.

A connection URL -- Redis, PostgreSQL, Trino, an S3 endpoint, a webhook -- can hold a password in
its userinfo or a token in its query. Every logging call, and every exception message, that formats
a URL routes it through ``redact_url_password`` first; the guards below keep a new one from
formatting it raw.
"""

from __future__ import annotations

import ast
import hashlib
import logging
import re
from collections import Counter
from pathlib import Path

import httpx
import pytest

from provisa.api.admin.secret_redaction import redact_url_password

SECRET = "s3cr3t-pw-value"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"redis://user:{SECRET}@cache.internal:6379/0", "redis://user@cache.internal:6379/0"),
        (f"redis://:{SECRET}@cache.internal:6379/0", "redis://@cache.internal:6379/0"),
        (f"rediss://default:{SECRET}@cache.internal/0", "rediss://default@cache.internal/0"),
        (
            f"postgresql://app:{SECRET}@db.internal:5432/provisa?sslmode=require",
            "postgresql://app@db.internal:5432/provisa?sslmode=require",
        ),
        (f"https://hooks.example.com/in?token={SECRET}", "https://hooks.example.com/in"),
        (
            f"https://hooks.example.com/in?a=1&password={SECRET}&b=2",
            "https://hooks.example.com/in?a=1&b=2",
        ),
        (f"https://api.example.com/v1?key={SECRET}", "https://api.example.com/v1"),
        (f"https://api.example.com/v1?api_key={SECRET}#frag", "https://api.example.com/v1#frag"),
        ("redis://cache.internal:6379/0", "redis://cache.internal:6379/0"),
        (
            "https://example.com/path?keyspace=a&page=2",
            "https://example.com/path?keyspace=a&page=2",
        ),
        ("http://localhost:3000/?tour=1", "http://localhost:3000/?tour=1"),
        # A signed address: its signature alone lets whoever holds it in.
        (
            f"https://b.s3.amazonaws.com/k?X-Amz-Expires=60&X-Amz-Signature={SECRET}",
            "https://b.s3.amazonaws.com/k?X-Amz-Expires=60",
        ),
        (
            f"https://b.s3.amazonaws.com/k?X-Amz-Security-Token={SECRET}&X-Amz-Expires=60",
            "https://b.s3.amazonaws.com/k?X-Amz-Expires=60",
        ),
        (
            f"https://b.s3.amazonaws.com/k?Expires=1&Signature={SECRET}",
            "https://b.s3.amazonaws.com/k?Expires=1",
        ),
        (
            f"https://storage.googleapis.com/b/k?X-Goog-Expires=60&X-Goog-Signature={SECRET}",
            "https://storage.googleapis.com/b/k?X-Goog-Expires=60",
        ),
        (
            f"https://acct.blob.core.windows.net/c/b?sv=2024-11-04&sp=r&sig={SECRET}",
            "https://acct.blob.core.windows.net/c/b?sv=2024-11-04&sp=r",
        ),
        (
            f"https://b.oss-cn-beijing.aliyuncs.com/k?x-oss-expires=60&x-oss-signature={SECRET}",
            "https://b.oss-cn-beijing.aliyuncs.com/k?x-oss-expires=60",
        ),
        ("https://example.com/p?design=a&sigma=2", "https://example.com/p?design=a&sigma=2"),
        # An address whose port does not read, as several hosts or a raw "/" in a password make it.
        (
            f"postgresql://app:{SECRET}@h1:5432,h2:5432/db?sslmode=require",
            "postgresql://app@h1:5432,h2:5432/db?sslmode=require",
        ),
        (f"postgresql://app:p/{SECRET}@db.internal/db", "postgresql://app@db.internal/db"),
        (
            f"postgresql://h1:5432,h2:5432/db?password={SECRET}",
            "postgresql://h1:5432,h2:5432/db",
        ),
    ],
)
def test_redact_url_password_cases(url: str, expected: str) -> None:
    assert redact_url_password(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://{SECRET}@git.internal/a", "https://git.internal/a"),
        (f"https://ci:{SECRET}@git.internal:8443/a?b=1", "https://git.internal:8443/a?b=1"),
        (f"https://ci:p/{SECRET}@git.internal/a", "https://git.internal/a"),
        (f"ci:{SECRET}@git.internal/a", "git.internal/a"),
        (f"https://h.example/a?b=1&sig={SECRET}", "https://h.example/a?b=1"),
        (f"jdbc:oracle:thin:scott/{SECRET}@//db.internal:1521/x", "jdbc:oracle:…"),
        (f"jdbc:sqlserver://db.internal;user=a;password={SECRET}", "jdbc:sqlserver:…"),
        ("postgresql+psycopg:///provisa?host=/dir", "postgresql+psycopg:///provisa?host=/dir"),
        ("/files/a@b.proto", "/files/a@b.proto"),
        ("C:\\files\\a@b.proto", "C:\\files\\a@b.proto"),
        ("provisa://acme/sales/tables/orders/pk=a@b", "provisa://acme/sales/tables/orders/pk=a@b"),
    ],
)
def test_shown_address_cases(url: str, expected: str) -> None:
    from provisa.core.url_redaction import shown_address

    assert shown_address(url) == expected


def test_apq_cache_log_line_carries_no_redis_password(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from provisa.api import app_startup
    from provisa.api.app import state

    monkeypatch.setattr(state, "redis_url", f"redis://default:{SECRET}@cache.internal:6379/0")
    monkeypatch.setattr(state, "apq_ttl", 60)
    monkeypatch.setattr(state, "apq_cache", None)
    log = logging.getLogger("test.apq.redaction")
    with caplog.at_level(logging.INFO, logger=log.name):
        app_startup._start_apq_cache(log)

    lines = [r.getMessage() for r in caplog.records if r.name == log.name]
    assert any(line.startswith("APQ cache initialized") for line in lines), lines
    assert all(SECRET not in line for line in lines), lines
    # The user part of an address is where a credential stands, so it is replaced (REQ-2087); where
    # the cache is stays readable.
    assert any("@cache.internal:6379/0, ttl=60s" in line for line in lines), lines


def test_a_rate_limited_download_names_its_mirror_without_the_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """PROVISA_MAVEN_REPOSITORY may be a private mirror with a login in its URL: neither the retry
    line nor the final refusal prints it."""
    from provisa.runtime_deps import rate_limit

    monkeypatch.setattr(rate_limit.time, "sleep", lambda _seconds: None)
    waiter = rate_limit.RateLimitWaiter(f"https://ci:{SECRET}@maven.internal/a.gz", max_retries=1)
    waiter.wait(429, "1")
    with pytest.raises(rate_limit.RateLimited) as refused:
        waiter.wait(429, "1")
    printed = capsys.readouterr().err
    assert printed == "https://ci@maven.internal/a.gz: HTTP 429; retry 1 of 1 in 1s\n"
    assert str(refused.value).startswith("https://ci@maven.internal/a.gz: HTTP 429")
    assert SECRET not in str(refused.value)


_MIRROR = f"https://ci:{SECRET}@maven.internal/a.tar.gz"


def _answer_with(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Every ``httpx`` request is answered by ``handler``, through httpx's own client."""

    def stream(method: str, url: str, **_kwargs: object):
        return httpx.Client(transport=httpx.MockTransport(handler)).stream(method, url)

    def get(url: str, **_kwargs: object) -> httpx.Response:
        return httpx.Client(transport=httpx.MockTransport(handler)).get(url)

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(httpx, "get", get)


def _refuse_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    ("handler", "said"),
    [
        (lambda _request: httpx.Response(404), "https://ci@maven.internal/a.tar.gz: HTTP 404"),
        (
            _refuse_connection,
            "could not fetch https://ci@maven.internal/a.tar.gz: connection refused",
        ),
        (
            lambda _request: httpx.Response(200, content=b"tampered"),
            "https://ci@maven.internal/a.tar.gz has SHA-256 "
            + hashlib.sha256(b"tampered").hexdigest(),
        ),
    ],
    ids=["http-status", "transport-failure", "digest-mismatch"],
)
def test_a_failed_bundle_download_names_its_mirror_without_the_password(
    handler, said: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from provisa.runtime_deps import maven_bundles
    from provisa.runtime_deps.pgwire_bundles import BundleUnavailable

    _answer_with(monkeypatch, handler)
    with pytest.raises(BundleUnavailable) as refused:
        maven_bundles._download(_MIRROR, tmp_path / "a.tar.gz", "0" * 64)
    assert str(refused.value).startswith(said)
    assert SECRET not in str(refused.value)


def test_a_failed_runtime_download_names_its_registry_without_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``npm_config_registry`` may be a private registry with a login in its URL."""
    from provisa.runtime_deps import code_runtimes

    _answer_with(monkeypatch, lambda _request: httpx.Response(404))
    with pytest.raises(code_runtimes.RuntimeUnavailable) as status:
        code_runtimes.fetch_https(_MIRROR)
    assert str(status.value) == "failed to download https://ci@maven.internal/a.tar.gz: HTTP 404"

    with pytest.raises(code_runtimes.RuntimeUnavailable) as scheme:
        code_runtimes.fetch_https(_MIRROR.replace("https://", "http://"))
    assert str(scheme.value).endswith("runtime URL: http://ci@maven.internal/a.tar.gz")

    with pytest.raises(code_runtimes.RuntimeUnavailable) as digest:
        code_runtimes.Asset("a.tar.gz", "0" * 64, "bin/a").check(_MIRROR, b"tampered")
    assert str(digest.value).startswith("a.tar.gz from https://ci@maven.internal/a.tar.gz has")


# --- guard: no logging call formats a URL-named value without the redaction helper -----------

_PROVISA = Path(__file__).resolve().parents[2] / "provisa"
_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
_URL_TOKENS = {"url", "urls", "uri", "uris", "dsn", "dsns"}
_URL_SUFFIX = re.compile(r"(url|uri|dsn)s?$", re.IGNORECASE)
#: Attributes of a parsed URL that hold no credential: reading one of them is not a URL.
_SAFE_ATTRS = {"path", "host", "hostname", "scheme", "port", "drivername", "get_backend_name"}
_HELPER = "shown_address"
#: The functions of provisa.core.url_redaction that give an address, or a text, as it may be shown.
_HELPERS = {"redact_url_password", "shown_address", "shown_text"}
#: (path relative to provisa/, line) of a logging call allowed to format a URL-named value raw.
#: This list only shrinks.
_ALLOWED: set[tuple[str, int]] = set()


def _url_named(name: str) -> bool:
    if name.lower().endswith("_scheme"):  # the scheme an address must have, not an address
        return False
    return bool(_URL_TOKENS & set(name.lower().split("_"))) or bool(_URL_SUFFIX.search(name))


def _receiver(func: ast.Attribute) -> str:
    value = func.value
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Attribute):
        return value.attr
    if isinstance(value, ast.Call):
        inner = value.func
        return inner.attr if isinstance(inner, ast.Attribute) else getattr(inner, "id", "")
    return ""


def _is_log_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    return (
        isinstance(func, ast.Attribute)
        and func.attr in _LOG_METHODS
        and "log" in _receiver(func).lower()
    )


def _raw_urls(node: ast.AST) -> list[str]:
    found: list[str] = []

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Call):
            callee = n.func
            name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
            if name in _HELPERS or name == "len":  # a count of URLs holds none of them
                return
        if isinstance(n, ast.Attribute) and n.attr in _SAFE_ATTRS:
            return
        if isinstance(n, ast.Name) and _url_named(n.id):
            found.append(n.id)
            return
        if isinstance(n, ast.Attribute) and _url_named(n.attr):
            found.append(ast.unparse(n))
            return
        if (
            isinstance(n, ast.Subscript)
            and isinstance(n.slice, ast.Constant)
            and isinstance(n.slice.value, str)
            and _url_named(n.slice.value)
        ):
            found.append(ast.unparse(n))
            return
        for child in ast.iter_child_nodes(n):
            walk(child)

    walk(node)
    return found


def _offenders() -> dict[tuple[str, int], list[str]]:
    out: dict[tuple[str, int], list[str]] = {}
    for path in sorted(_PROVISA.rglob("*.py")):
        rel = path.relative_to(_PROVISA).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if not (isinstance(node, ast.Call) and _is_log_call(node)):
                continue
            formatted = [*node.args] + [
                k.value for k in node.keywords if k.arg not in {"exc_info", "stack_info", "extra"}
            ]
            raw = [u for arg in formatted for u in _raw_urls(arg)]
            if raw:
                out[(rel, node.lineno)] = raw
    return out


def test_no_log_call_formats_a_url_without_redaction() -> None:
    offenders = {k: v for k, v in _offenders().items() if k not in _ALLOWED}
    assert not offenders, "\n".join(
        f"provisa/{rel}:{line}: {names} -- wrap in {_HELPER}()"
        for (rel, line), names in sorted(offenders.items())
    )


def test_allow_list_has_no_stale_entries() -> None:
    assert _ALLOWED <= set(_offenders()), sorted(_ALLOWED - set(_offenders()))


def test_guard_catches_a_raw_url_and_passes_a_redacted_one() -> None:
    raw = ast.parse('log.info("at %s", self.redis_url)', mode="eval").body
    wrapped = ast.parse('log.info("at %s", redact_url_password(self.redis_url))', mode="eval").body
    assert isinstance(raw, ast.Call) and isinstance(wrapped, ast.Call)
    assert _is_log_call(raw) and _raw_urls(raw) == ["self.redis_url"]
    assert _raw_urls(wrapped) == []


# --- guard: no raised message formats a URL-named value without the redaction helper ---------

#: The package whose raised messages were the first all redacted: its URLs are a machine's mirrors.
_RAISES_REDACTED = "runtime_deps/"
#: Raises outside it that format a URL-named value raw, by file (path relative to provisa/): how
#: many each file has. Every file is redacted now, so a new raise goes through the helper.
_RAISED_ELSEWHERE: dict[str, int] = {}


def _message_parts(raised: ast.Raise) -> list[ast.expr]:
    """What a ``raise X(...)`` puts in its message: the first argument, and any text built in
    another one (``X("code", f"...")``). A bare URL passed besides is the exception's attribute."""
    if not isinstance(raised.exc, ast.Call):
        return []
    rest = [*raised.exc.args[1:], *(k.value for k in raised.exc.keywords)]
    built = [a for a in rest if isinstance(a, (ast.JoinedStr, ast.BinOp, ast.Call))]
    return [*raised.exc.args[:1], *built]


def _raise_offenders() -> dict[tuple[str, int], list[str]]:
    out: dict[tuple[str, int], list[str]] = {}
    for path in sorted(_PROVISA.rglob("*.py")):
        rel = path.relative_to(_PROVISA).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if isinstance(node, ast.Raise):
                raw = [u for part in _message_parts(node) for u in _raw_urls(part)]
                if raw:
                    out[(rel, node.lineno)] = raw
    return out


def test_no_raised_message_formats_a_url_without_redaction() -> None:
    offenders = _raise_offenders()
    found = Counter(rel for rel, _line in offenders)
    added = {rel for rel, count in found.items() if count > _RAISED_ELSEWHERE.get(rel, 0)}
    assert not added, "\n".join(
        f"provisa/{rel}:{line}: {names} -- wrap in {_HELPER}()"
        for (rel, line), names in sorted(offenders.items())
        if rel in added
    )
    stale = {rel: found[rel] for rel, count in _RAISED_ELSEWHERE.items() if found[rel] < count}
    assert not stale, f"lower these counts in _RAISED_ELSEWHERE: {stale}"


def test_the_raise_list_names_no_file_of_the_redacted_package() -> None:
    assert not [rel for rel in _RAISED_ELSEWHERE if rel.startswith(_RAISES_REDACTED)]


@pytest.mark.parametrize(
    ("source", "raw"),
    [
        ('raise Refused(f"{url}: HTTP 404")', ["url"]),
        ('raise Refused("at %s" % self.base_url)', ["self.base_url"]),
        ('raise Refused("code", f"no answer from {url}", url=url)', ["url"]),
        ("raise Refused(url)", ["url"]),
        ('raise Refused(f"{redact_url_password(url)}: HTTP 404") from exc', []),
        ('raise Refused(f"{shown_address(url)}: HTTP 404")', []),
        ('raise Refused(f"{url.get_backend_name()} is not {HOOK_URL_SCHEME}")', []),
        ('raise Refused(f"{len(urls)} assets listed", asset.web_url)', []),
        ("raise", []),
    ],
)
def test_raise_guard_catches_a_raw_url_and_passes_a_redacted_one(
    source: str, raw: list[str]
) -> None:
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.Raise)
    assert [u for part in _message_parts(node) for u in _raw_urls(part)] == raw
