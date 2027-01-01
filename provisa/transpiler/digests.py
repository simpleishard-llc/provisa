# Copyright (c) 2026 Kenneth Stott
# Canary: e81c5b06-94f7-4d2a-b3a8-67d0f19c2e54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SPARQL's hash functions and ENCODE_FOR_URI (REQ-2135), each written once in the semantic SQL as
a call of its own -- ``provisa_text_hash(x, 'sha256')``, ``provisa_uri_encode(x)`` -- and lowered
by ``transpile`` to the target's own functions, with one answer on every engine: a hash is the
lower-case hexadecimal of the digest of the text's UTF-8 bytes, and a URI encoding is RFC 3986's,
its unreserved characters (letters, digits, ``-._~``) kept and every other byte ``%XX``.

``FORMS`` holds, for each dialect, the functions it has a form of, each form replayed on the
engine over tests/unit/text_digest_values.py (tests/unit/test_text_digests.py,
tests/integration/test_text_digests_on_engines.py). A function with no form is refused by name,
and a source that has none of it leaves the statement to the engine (dialect_capabilities)."""

# Requirements: REQ-2135

from __future__ import annotations

from collections.abc import Iterator, Mapping

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill

HASH = "provisa_text_hash"
URI_ENCODE = "provisa_uri_encode"
HASHES = frozenset({"MD5", "SHA1", "SHA256", "SHA384", "SHA512"})
ENCODE_FOR_URI = "ENCODE_FOR_URI"

#: PostgreSQL has no URI encoding: each character of the text, kept or its bytes' hexadecimal.
_POSTGRES_URI = r"""(
    SELECT string_agg(
        CASE WHEN provisa_char ~ '^[A-Za-z0-9._~-]$' THEN provisa_char
        ELSE upper(regexp_replace(encode(convert_to(provisa_char, 'UTF8'), 'hex'), '(..)', '%\1', 'g'))
        END, '' ORDER BY provisa_at)
    FROM regexp_split_to_table(__x, '') WITH ORDINALITY AS provisa_chars(provisa_char, provisa_at)
)"""
_TRINO = {
    "MD5": "lower(to_hex(md5(to_utf8(__x))))",
    "SHA1": "lower(to_hex(sha1(to_utf8(__x))))",
    "SHA256": "lower(to_hex(sha256(to_utf8(__x))))",
    "SHA512": "lower(to_hex(sha512(to_utf8(__x))))",
    # Trino's url_encode is an HTML form's: a space is +, ~ is escaped and * kept.
    ENCODE_FOR_URI: "replace(replace(replace(url_encode(__x), '+', '%20'), '%7E', '~'), '*', '%2A')",
}


def _hashbytes(algorithm: str) -> str:
    """SQL Server's digest of the text as UTF-8, which an nvarchar holds as UTF-16."""
    text = "CAST(__x COLLATE Latin1_General_100_BIN2_UTF8 AS VARCHAR(MAX))"
    # REQ-913: template a form authored at import from constants, parsed once (cached)
    return f"LOWER(CONVERT(VARCHAR(128), HASHBYTES('{algorithm}', {text}), 2))"


#: Each dialect's forms, in its own SQL, of the text ``__x``. Oracle and Exasol read the empty
#: text as NULL, so neither can answer its digest, and neither is listed.
FORMS: Mapping[str, Mapping[str, str]] = {
    "duckdb": {
        "MD5": "md5(__x)",
        "SHA1": "sha1(__x)",
        "SHA256": "sha256(__x)",
        # The crypto extension's; encode, for a cast to BLOB reads \x41 as an escape.
        "SHA384": "lower(hex(crypto_hash('sha2-384', encode(__x))))",
        "SHA512": "lower(hex(crypto_hash('sha2-512', encode(__x))))",
        ENCODE_FOR_URI: "url_encode(__x)",
    },
    "postgres": {  # no SHA-1 of its own: pgcrypto's
        "MD5": "md5(convert_to(__x, 'UTF8'))",
        "SHA256": "encode(sha256(convert_to(__x, 'UTF8')), 'hex')",
        "SHA384": "encode(sha384(convert_to(__x, 'UTF8')), 'hex')",
        "SHA512": "encode(sha512(convert_to(__x, 'UTF8')), 'hex')",
        ENCODE_FOR_URI: _POSTGRES_URI,
    },
    "trino": _TRINO,
    "athena": _TRINO,  # the engine Athena runs
    "clickhouse": {
        "MD5": "lower(hex(MD5(__x)))",
        "SHA1": "lower(hex(SHA1(__x)))",
        "SHA256": "lower(hex(SHA256(__x)))",
        "SHA384": "lower(hex(SHA384(__x)))",
        "SHA512": "lower(hex(SHA512(__x)))",
        ENCODE_FOR_URI: "encodeURLComponent(__x)",
    },
    "mysql": {
        "MD5": "MD5(CONVERT(__x USING utf8mb4))",
        "SHA1": "SHA1(CONVERT(__x USING utf8mb4))",
        "SHA256": "SHA2(CONVERT(__x USING utf8mb4), 256)",
        "SHA384": "SHA2(CONVERT(__x USING utf8mb4), 384)",
        "SHA512": "SHA2(CONVERT(__x USING utf8mb4), 512)",
    },
    "tsql": {  # SQL Server 2019 and later; HASHBYTES has no SHA-384
        "MD5": _hashbytes("MD5"),
        "SHA1": _hashbytes("SHA1"),
        "SHA256": _hashbytes("SHA2_256"),
        "SHA512": _hashbytes("SHA2_512"),
    },
}
#: The products that share a dialect and not its forms, by engine kind or source type. openGauss
#: reads the empty text as NULL; Greenplum has no SHA-2; CockroachDB's hashes answer hexadecimal.
#: Fabric and Synapse are not replayed.
PRODUCTS: Mapping[str, Mapping[str, str]] = {
    "opengauss": {},
    "greenplum": {f: FORMS["postgres"][f] for f in ("MD5", ENCODE_FOR_URI)},
    "cockroachdb": {
        "MD5": "md5(convert_to(__x, 'UTF8'))",
        # By its schema, for sqlglot writes a bare sha1 as SHA, which CockroachDB has not.
        "SHA1": "pg_catalog.sha1(convert_to(__x, 'UTF8'))",
        "SHA256": "sha256(convert_to(__x, 'UTF8'))",
        "SHA384": "sha384(convert_to(__x, 'UTF8'))",
        "SHA512": "sha512(convert_to(__x, 'UTF8'))",
        ENCODE_FOR_URI: _POSTGRES_URI,
    },
    "fabric": {},
    "synapse": {},
}
#: What DuckDB answers with an extension that the engine's own connection loads and a DuckDB
#: source's does not.
_OF_AN_EXTENSION = frozenset({"SHA384", "SHA512"})


def _forms(dialect: str, product: str | None) -> Mapping[str, str]:
    if product is not None and product in PRODUCTS:
        return PRODUCTS[product]
    return FORMS.get(dialect, {})


def _algorithm(call: exp.Anonymous) -> str:
    """The hash function ``call`` names; the call's own name, which no engine has a form of, where
    a client's SQL wrote it naming none."""
    if len(call.expressions) == 2 and isinstance(call.expressions[1], exp.Literal):
        named = call.expressions[1].name.upper()
        if named in HASHES:
            return named
    return HASH


def _called(tree: exp.Expr, said: str) -> Iterator[tuple[exp.Anonymous, str]]:
    """Each call of ``tree`` (``said`` its text), an inner one after the one it is in, with the
    SPARQL function it is."""
    lowered = said.lower()  # REQ-913: walk-test, decides only the walk
    if HASH not in lowered and URI_ENCODE not in lowered:
        return
    for node in list(tree.find_all(exp.Anonymous)):
        name = node.name.lower()
        if name == URI_ENCODE:
            yield node, ENCODE_FOR_URI if len(node.expressions) == 1 else URI_ENCODE
        elif name == HASH:
            yield node, _algorithm(node)


def uncomputed(said: str, tree: exp.Expr, dialect: str, source_type: str) -> str | None:
    """The first function ``tree`` calls that a source of ``dialect`` (of ``source_type``) does
    not compute, or None."""
    held = _forms(dialect, source_type)
    for _, function in _called(tree, said):
        if function not in held or (dialect == "duckdb" and function in _OF_AN_EXTENSION):
            return function
    return None


def lower(said: str, tree: exp.Expr, dialect: str, engine_kind: str | None) -> exp.Expr:
    """``tree`` with each call written in ``dialect``'s form, the innermost first, or refused by
    name where the engine has none."""
    from provisa.transpiler.function_macros import FunctionRefused

    held = _forms(dialect, engine_kind)
    for node, function in reversed(list(_called(tree, said))):
        if function not in held:
            if engine_kind is not None and engine_kind in PRODUCTS:
                raise FunctionRefused(function, engine_kind)
            raise FunctionRefused(function, dialect)
        node.replace(fill(held[function], x=node.expressions[0], dialect=dialect))
    return tree
