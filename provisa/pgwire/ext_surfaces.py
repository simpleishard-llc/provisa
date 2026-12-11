# Copyright (c) 2026 Kenneth Stott
# Canary: 7f1a9c62-3b48-4e07-8d21-5a6c9f0b2e14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pluggable PostgreSQL extension surfaces over the federation engine (REQ-892).

Opt-in-per-deployment: the ``PROVISA_PGWIRE_EXT_SURFACES`` env var selects which
surfaces a pgwire endpoint presents (comma-separated, e.g. ``pgvector,json-ops``).
Each enabled surface (a) advertises itself in ``pg_extension`` so clients see it
"installed", (b) declares its types/OIDs through the single normalization module
(``catalog_data``), and (c) maps its operators/functions to a federation-engine
function OR rejects them loudly.

Convert-or-reject-loudly: a surface never claims a capability it does not
implement. pgvector presents the distance operators — ``<=>`` as the governed
``cosine_similarity`` search (REQ-423) — but a client cannot create an ivfflat/hnsw
index: a CREATE INDEX that asks for one is rejected with a clear error rather than
silently ignored. The only vector index is the one Provisa keeps on a replica (REQ-424).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import sqlglot.expressions as exp

from provisa.core.ir_types import SUBTYPES
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.pg_syntax import NegativeInnerProduct

_ENV_VAR = "PROVISA_PGWIRE_EXT_SURFACES"

# pg_trgm's default similarity threshold; the `%` operator is `similarity(a,b) >= 0.3`.
_PG_TRGM_THRESHOLD = 0.3

# Surface type OIDs live in a private high range (8300-8399) so they never collide
# with the 8001+ pg_catalog-table / 9001+ information_schema-view OIDs.
_VECTOR_OID = 8300
# REQ-2171: PostGIS's types are subtypes, at the OIDs the subtypes declare.
_GEOMETRY_OID = SUBTYPES["geometry"].pg_oid
_GEOGRAPHY_OID = SUBTYPES["geography"].pg_oid

# pgcrypto digest() algorithm → federation-engine hash function.
_DIGEST_FUNCS = {"md5": "md5", "sha1": "sha1", "sha256": "sha256", "sha512": "sha512"}


@dataclass(frozen=True)
class SurfaceType:
    """One type a surface declares in the single normalization module."""

    oid: int
    name: str
    # _PG_TYPE_ROWS columns: typlen, typtype, typcategory, typnotnull, typbasetype,
    # typbyval, typalign, typstorage.
    typlen: int = -1
    typtype: str = "b"
    typcategory: str = "U"
    typalign: str = "i"
    typstorage: str = "x"


@dataclass(frozen=True)
class Surface:
    """A pluggable extension surface: extensions advertised + types declared."""

    key: str
    extensions: tuple[tuple[str, str], ...]  # (extname, extversion)
    types: tuple[SurfaceType, ...] = field(default=())


_SURFACES: dict[str, Surface] = {
    # pgvector: vector type + distance operators. NO ivfflat/hnsw index acceleration.
    "pgvector": Surface(
        key="pgvector",
        extensions=(("vector", "0.7.0"),),
        types=(SurfaceType(_VECTOR_OID, "vector", typcategory="A"),),
    ),
    # PostGIS-subset: geometry/geography types + ST_* function pass-through (partial —
    # geography is presented as an alias of geometry; no SRID transforms).
    "postgis": Surface(
        key="postgis",
        extensions=(("postgis", "3.4.0"),),
        types=(
            SurfaceType(_GEOMETRY_OID, "geometry"),
            SurfaceType(_GEOGRAPHY_OID, "geography"),
        ),
    ),
    # JSON operators are core PostgreSQL, not an extension — nothing to advertise in
    # pg_extension. The surface only remaps -> ->> #> #>> to JSON_QUERY/JSON_VALUE.
    "json-ops": Surface(key="json-ops", extensions=()),
    # Compatibility functions: pg_trgm similarity(), gen_random_uuid(), pgcrypto digest().
    "compat-fns": Surface(
        key="compat-fns",
        extensions=(("pg_trgm", "1.6"), ("pgcrypto", "1.3")),
    ),
}


def enabled_surface_keys() -> frozenset[str]:
    """Return the surface keys enabled for this deployment (env opt-in)."""
    raw = os.environ.get(_ENV_VAR, "")
    keys = {k.strip().lower() for k in raw.split(",") if k.strip()}
    unknown = keys - _SURFACES.keys()
    if unknown:
        raise ValueError(
            f"{_ENV_VAR}: unknown surface(s) {sorted(unknown)}; "
            f"known surfaces are {sorted(_SURFACES)}"
        )
    return frozenset(keys)


def enabled_surfaces() -> list[Surface]:
    """Return the Surface objects enabled for this deployment."""
    return [_SURFACES[k] for k in sorted(enabled_surface_keys())]


def extension_rows() -> list[tuple]:
    """Rows for _pg_extension advertising every enabled surface's extension(s)."""
    rows: list[tuple] = []
    oid = 90000  # private extension OID range
    for surface in enabled_surfaces():
        for extname, extversion in surface.extensions:
            # oid, extname, extowner, extnamespace, extrelocatable, extversion,
            # extconfig, extcondition
            rows.append((oid, extname, 10, 11, False, extversion, None, None))
            oid += 1
    return rows


def surface_pg_type_rows() -> list[tuple]:
    """_PG_TYPE_ROWS-shaped rows for every enabled surface type (normalization module)."""
    rows: list[tuple] = []
    for surface in enabled_surfaces():
        for t in surface.types:
            rows.append(
                (
                    t.oid,
                    t.name,
                    11,
                    t.typlen,
                    t.typtype,
                    t.typcategory,
                    False,
                    0,
                    False,
                    t.typalign,
                    t.typstorage,
                )
            )
    return rows


def surface_typeinfo() -> dict[int, tuple]:
    """_TYPEINFO-shaped {oid: (ns, name, kind, base, elem, delim, range)} for enabled types."""
    info: dict[int, tuple] = {}
    for surface in enabled_surfaces():
        for t in surface.types:
            info[t.oid] = ("public", t.name, t.typtype, None, None, None, None)
    return info


# --- Convert-or-reject-loudly: unimplemented capabilities --------------------

# pgvector ANN index access methods a client cannot create. A client asking for an ANN
# index is rejected, never silently accepted (which would falsely claim one was built).
_ANN_INDEX_METHODS = frozenset({"ivfflat", "hnsw"})


def reject_unimplemented(tree: exp.Expr, keys: frozenset[str]) -> None:
    """Raise if the statement ``tree`` asks for a capability an enabled surface does not
    implement: read on the index's USING access method."""
    if "pgvector" not in keys:
        return
    for params in tree.find_all(exp.IndexParameters):
        using = params.args.get("using")
        method = using.name.lower() if using is not None else ""
        if method in _ANN_INDEX_METHODS:
            raise ValueError(
                f"pgvector surface does not create a {method} index; "
                "Provisa keeps the vector index on a table's replica. "
                "Remove the USING clause (a plain index or none)."
            )


# --- Operator / function mapping ---------------------------------------------


def _json_path(node: exp.Expression) -> str:
    """Build a SQL/JSON path (``$.a.b``) from a -> / #> right operand."""
    if isinstance(node, exp.JSONPath):
        parts = [p.name for p in node.expressions if isinstance(p, exp.JSONPathKey)]
        return "$." + ".".join(parts) if parts else "$"
    if isinstance(node, exp.Literal) and node.is_string:
        keys = [k for k in node.this.strip("{}").split(",") if k]
        return "$." + ".".join(keys) if keys else "$"
    return "$"


def _map_json(node: exp.Expression) -> exp.Expression:
    """Map JSON operators to JSON_QUERY (object/array) or JSON_VALUE (scalar text)."""
    fn = None
    if isinstance(node, (exp.JSONExtract, exp.JSONBExtract)):
        fn = "JSON_QUERY"
    elif isinstance(node, (exp.JSONExtractScalar, exp.JSONBExtractScalar)):
        fn = "JSON_VALUE"
    if fn is None:
        return node
    path = _json_path(node.expression)
    return exp.Anonymous(this=fn, expressions=[node.this, exp.Literal.string(path)])


def _cosine_similarity(node: exp.NullSafeEQ) -> exp.Anonymous:
    return exp.Anonymous(this="cosine_similarity", expressions=[node.this, node.expression])


def _map_vector(node: exp.Expression) -> exp.Expression:
    """Map parsed pgvector distance operators to engine array-distance functions.

    ``a <=> b`` (cosine distance) is the statement's own similarity search (REQ-423): it is
    written as ``cosine_similarity``, which governance completes with the column's model and
    which reads a replica's index when it orders a top-k search (REQ-424). Ordered by, it is
    the similarity in the other direction; anywhere else, one minus it."""
    if isinstance(node, exp.Ordered) and isinstance(node.this, exp.NullSafeEQ):
        return exp.Ordered(
            this=_cosine_similarity(node.this),
            desc=not node.args.get("desc"),
            nulls_first=node.args.get("nulls_first"),
        )
    if isinstance(node, NegativeInnerProduct):  # a <#> b, which pg_syntax reads
        return exp.Anonymous(
            this="array_negative_inner_product", expressions=[node.this, node.expression]
        )
    if isinstance(node, exp.Distance):  # a <-> b  (L2)
        return exp.Anonymous(this="array_distance", expressions=[node.this, node.expression])
    if isinstance(node, exp.NullSafeEQ):  # a <=> b  (cosine); sqlglot mis-tags <=>
        return exp.Paren(
            this=exp.Sub(this=exp.Literal.number(1), expression=_cosine_similarity(node))
        )
    return node


def _map_compat(node: exp.Expression) -> exp.Expression:
    """Map compatibility functions; reject an unknown digest algorithm loudly."""
    if isinstance(node, exp.Uuid):  # gen_random_uuid()
        return exp.Anonymous(this="uuid", expressions=[])
    if isinstance(node, exp.Anonymous):
        name = node.name.lower()
        if name == "similarity":  # pg_trgm trigram similarity
            return exp.Anonymous(this="jaccard", expressions=list(node.expressions))
        if name == "digest":
            return _map_digest(node)
    return node


def _map_digest(node: exp.Anonymous) -> exp.Expression:
    args = list(node.expressions)
    algo_node = args[1] if len(args) > 1 else None
    algo = algo_node.this.lower() if isinstance(algo_node, exp.Literal) else None
    engine_fn = _DIGEST_FUNCS.get(algo) if algo else None
    if engine_fn is None:
        raise ValueError(
            f"pgcrypto digest(): algorithm {algo!r} is not implemented by the "
            f"compat-fns surface; supported algorithms are {sorted(_DIGEST_FUNCS)}."
        )
    return exp.Anonymous(this=engine_fn, expressions=[args[0]])


def _map_postgis(node: exp.Expression) -> exp.Expression:
    """Map the && bbox-overlap operator to ST_Intersects (partial: bbox ≈ geometry)."""
    if isinstance(node, exp.ArrayOverlaps):
        return exp.Anonymous(this="ST_Intersects", expressions=[node.this, node.expression])
    return node


_MAPPERS = {
    "pgvector": _map_vector,
    "json-ops": _map_json,
    "compat-fns": _map_compat,
    "postgis": _map_postgis,
}


def rewrite_surface_operators(statement: ClientStatement) -> ClientStatement:
    """``statement`` with its enabled-surface operators/functions rewritten to engine equivalents,
    read and written on its tree, read where it arrived (REQ-913): never parsed here.

    Rejects loudly any request for an unimplemented capability. When no surface is enabled, or
    the statement's text could not be read, returns ``statement`` itself (passthrough).
    """
    keys = enabled_surface_keys()
    if not keys:
        return statement
    tree = statement.tree()
    if tree is None:
        return statement  # the pipeline's own reading refuses it, as it refuses any
    reject_unimplemented(tree, keys)
    mappers = [_MAPPERS[k] for k in keys if k in _MAPPERS]
    if not mappers:
        return statement

    def _transform(node: exp.Expression) -> exp.Expression:
        for mapper in mappers:
            new = mapper(node)
            if new is not node:
                return new
        return node

    # A copy: the statement's tree is shared by every step that reads it.
    return statement.written(tree.transform(_transform))
