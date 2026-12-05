# Copyright (c) 2026 Kenneth Stott
# Canary: 56ca00ea-1552-470c-9376-195e9fc785f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Static PostgreSQL catalog data (pg_type/pg_settings/pg_roles rows, typeinfo, GUCs).

This is the single type/OID normalization module (REQ-127, REQ-892): every type
Provisa presents over pgwire — the built-in pg_catalog types plus any opt-in
extension-surface type — is declared here. Enabled-surface types are merged in
through ``typeinfo()`` / ``pg_type_rows()`` so all OID resolution flows one path.
"""

from __future__ import annotations

from provisa.core.pg_money import LC_MONETARY
from provisa.core.ir_types import SUBTYPES
from provisa.pgcatalog_core.pg17 import RELATIONS, TYPES
from provisa.pgcatalog_core.types import NAMESPACE_OIDS, pg_type_fields, storage
from provisa.pgwire.catalog_pg17_tables import (
    CLIENT_RELATIONS,
    OBJECT_TYPE_RELATIONS,
    STATISTICS_RELATIONS,
    served_table,
)
from provisa.pgwire.catalog_types import CATALOG_TYPE_OIDS
from provisa.pgwire.ext_surfaces import surface_pg_type_rows, surface_typeinfo
from provisa.pgcatalog_core.pg17_acl import PG17_ROLE_MEMBERS, PG17_ROLES


#: The types every catalog lists first, as PostgreSQL 17 records them (pgcatalog_core.types):
#: the IR's types, then REQ-2171's subtypes' types.
_LISTED_TYPE_OIDS = (
    16,
    17,
    20,
    21,
    23,
    25,
    114,
    700,
    701,
    1043,
    1082,
    1083,
    1114,
    1184,
    1700,
    3802,
    2950,
    26,
    142,
    143,
    600,
    650,
    790,
    829,
    869,
    774,
    628,
    601,
    603,
    602,
    604,
    718,
    3904,
    3926,
    3906,
    3908,
    3910,
    3912,
    4451,
    4536,
    4532,
    4533,
    4534,
    4535,
    1560,
    1562,
    3614,
)
_PG_TYPE_ROWS = [
    *(pg_type_fields(oid) for oid in _LISTED_TYPE_OIDS),
    # PostGIS's types, at Provisa's own OIDs (ir_types.SUBTYPES); present whether or not the
    # PostGIS surface is enabled, since a registered column may be one.
    (8310, "geometry", 11, -1, "b", "U", False, 0, False, "d", "m"),
    (8311, "geography", 11, -1, "b", "U", False, 0, False, "d", "m"),
]

# OID → (attlen, attbyval, attalign, attstorage)
_PG_OID_ATTR_META: dict[int, tuple[int, bool, str, str]] = {
    **{oid: storage(oid) for oid in _LISTED_TYPE_OIDS},
    8310: (-1, False, "d", "m"),  # geometry
    8311: (-1, False, "d", "m"),  # geography
}

_TYPEINFO_COLS = [
    "oid",
    "ns",
    "name",
    "kind",
    "basetype",
    "elemtype",
    "elemdelim",
    "range_subtype",
    "attrtypoids",
    "attrnames",
    "depth",
    "basetype_name",
    "elemtype_name",
    "range_subtype_name",
]
# Declare attrtypoids/attrnames as VARCHAR so asyncpg uses built-in text OID (25)
# and doesn't recurse into array-type introspection for the schema.
_TYPEINFO_COL_TYPES = [
    "INTEGER",
    "VARCHAR",
    "VARCHAR",
    "VARCHAR",
    "INTEGER",
    "INTEGER",
    "VARCHAR",
    "INTEGER",
    "VARCHAR",
    "VARCHAR",
    "INTEGER",
    "VARCHAR",
    "VARCHAR",
    "VARCHAR",
]

# ns, name, kind, basetype_oid, elemtype_oid, elemdelim, range_subtype_oid
_TYPEINFO: dict[int, tuple] = {
    16: ("pg_catalog", "bool", "b", None, None, None, None),
    17: ("pg_catalog", "bytea", "b", None, None, None, None),
    18: ("pg_catalog", "char", "b", None, None, None, None),
    19: ("pg_catalog", "name", "b", None, None, None, None),
    20: ("pg_catalog", "int8", "b", None, None, None, None),
    21: ("pg_catalog", "int2", "b", None, None, None, None),
    23: ("pg_catalog", "int4", "b", None, None, None, None),
    25: ("pg_catalog", "text", "b", None, None, None, None),
    26: ("pg_catalog", "oid", "b", None, None, None, None),
    114: ("pg_catalog", "json", "b", None, None, None, None),
    700: ("pg_catalog", "float4", "b", None, None, None, None),
    701: ("pg_catalog", "float8", "b", None, None, None, None),
    705: ("pg_catalog", "unknown", "b", None, None, None, None),
    1042: ("pg_catalog", "bpchar", "b", None, None, None, None),
    1043: ("pg_catalog", "varchar", "b", None, None, None, None),
    1082: ("pg_catalog", "date", "b", None, None, None, None),
    1083: ("pg_catalog", "time", "b", None, None, None, None),
    1114: ("pg_catalog", "timestamp", "b", None, None, None, None),
    1184: ("pg_catalog", "timestamptz", "b", None, None, None, None),
    1700: ("pg_catalog", "numeric", "b", None, None, None, None),
    2950: ("pg_catalog", "uuid", "b", None, None, None, None),
    3802: ("pg_catalog", "jsonb", "b", None, None, None, None),
    # REQ-2171: the subtypes' types (oid is above)
    142: ("pg_catalog", "xml", "b", None, None, None, None),
    600: ("pg_catalog", "point", "b", None, None, None, None),
    650: ("pg_catalog", "cidr", "b", None, None, None, None),
    790: ("pg_catalog", "money", "b", None, None, None, None),
    829: ("pg_catalog", "macaddr", "b", None, None, None, None),
    869: ("pg_catalog", "inet", "b", None, None, None, None),
    774: ("pg_catalog", "macaddr8", "b", None, None, None, None),
    628: ("pg_catalog", "line", "b", None, None, None, None),
    601: ("pg_catalog", "lseg", "b", None, None, None, None),
    603: ("pg_catalog", "box", "b", None, None, None, None),
    602: ("pg_catalog", "path", "b", None, None, None, None),
    604: ("pg_catalog", "polygon", "b", None, None, None, None),
    718: ("pg_catalog", "circle", "b", None, None, None, None),
    # A range type names the type of its bounds.
    3904: ("pg_catalog", "int4range", "r", None, None, None, 23),
    3926: ("pg_catalog", "int8range", "r", None, None, None, 20),
    3906: ("pg_catalog", "numrange", "r", None, None, None, 1700),
    3908: ("pg_catalog", "tsrange", "r", None, None, None, 1114),
    3910: ("pg_catalog", "tstzrange", "r", None, None, None, 1184),
    3912: ("pg_catalog", "daterange", "r", None, None, None, 1082),
    4451: ("pg_catalog", "int4multirange", "m", None, None, None, None),
    4536: ("pg_catalog", "int8multirange", "m", None, None, None, None),
    4532: ("pg_catalog", "nummultirange", "m", None, None, None, None),
    4533: ("pg_catalog", "tsmultirange", "m", None, None, None, None),
    4534: ("pg_catalog", "tstzmultirange", "m", None, None, None, None),
    4535: ("pg_catalog", "datemultirange", "m", None, None, None, None),
    1560: ("pg_catalog", "bit", "b", None, None, None, None),
    1562: ("pg_catalog", "varbit", "b", None, None, None, None),
    3614: ("pg_catalog", "tsvector", "b", None, None, None, None),
    8310: ("public", "geometry", "b", None, None, None, None),
    8311: ("public", "geography", "b", None, None, None, None),
    # Array types
    199: ("pg_catalog", "_json", "b", None, 114, ",", None),
    1000: ("pg_catalog", "_bool", "b", None, 16, ",", None),
    1001: ("pg_catalog", "_bytea", "b", None, 17, ",", None),
    1002: ("pg_catalog", "_char", "b", None, 18, ",", None),
    1003: ("pg_catalog", "_name", "b", None, 19, ",", None),
    1005: ("pg_catalog", "_int2", "b", None, 21, ",", None),
    1007: ("pg_catalog", "_int4", "b", None, 23, ",", None),
    1009: ("pg_catalog", "_text", "b", None, 25, ",", None),
    1015: ("pg_catalog", "_varchar", "b", None, 1043, ",", None),
    1016: ("pg_catalog", "_int8", "b", None, 20, ",", None),
    1021: ("pg_catalog", "_float4", "b", None, 700, ",", None),
    1022: ("pg_catalog", "_float8", "b", None, 701, ",", None),
    1028: ("pg_catalog", "_oid", "b", None, 26, ",", None),
    1115: ("pg_catalog", "_timestamp", "b", None, 1114, ",", None),
    1182: ("pg_catalog", "_date", "b", None, 1082, ",", None),
    1183: ("pg_catalog", "_time", "b", None, 1083, ",", None),
    1185: ("pg_catalog", "_timestamptz", "b", None, 1184, ",", None),
    1231: ("pg_catalog", "_numeric", "b", None, 1700, ",", None),
    2951: ("pg_catalog", "_uuid", "b", None, 2950, ",", None),
    3807: ("pg_catalog", "_jsonb", "b", None, 3802, ",", None),
}

_KNOWN_SETTINGS = {
    "server_version": "14.0.provisa",
    "server_version_num": "140000",
    "server_encoding": "UTF8",
    "client_encoding": "UTF8",
    "datestyle": "ISO, MDY",
    "timezone": "UTC",
    "integer_datetimes": "on",
    "standard_conforming_strings": "on",
    "intervalstyle": "postgres",
    "search_path": 'public, "$user"',
    "extra_float_digits": "0",
    "application_name": "",
    "lc_monetary": LC_MONETARY,  # REQ-2171: money is read and written under it, and no other
    "is_superuser": "on",
    "session_authorization": "org_admin",
    # PG-14 startup ParameterStatus fields (see PG protocol §54.2).
    "default_transaction_read_only": "off",
    "in_hot_standby": "off",
}

#: PostgreSQL 17's predefined roles and their memberships (pg17_acl).
_PG_SYSTEM_ROLES: list[tuple] = list(PG17_ROLES)
PG_SYSTEM_ROLE_MEMBERS = PG17_ROLE_MEMBERS

_PG_SETTINGS_ROWS: list[tuple] = [
    (
        "server_version",
        "14.0.provisa",
        None,
        "Preset Options",
        "Shows the server version.",
        None,
        "internal",
        "string",
        "default",
        None,
        None,
        None,
        "14.0.provisa",
        "14.0.provisa",
        None,
        None,
        False,
    ),
    (
        "server_version_num",
        "140000",
        None,
        "Preset Options",
        "Shows the server version as an integer.",
        None,
        "internal",
        "integer",
        "default",
        None,
        None,
        None,
        "140000",
        "140000",
        None,
        None,
        False,
    ),
    (
        "server_encoding",
        "UTF8",
        None,
        "Preset Options",
        "Sets the server character set encoding.",
        None,
        "internal",
        "string",
        "default",
        None,
        None,
        None,
        "UTF8",
        "UTF8",
        None,
        None,
        False,
    ),
    (
        "client_encoding",
        "UTF8",
        None,
        "Client Connection Defaults",
        "Sets the client character set encoding.",
        None,
        "user",
        "string",
        "default",
        None,
        None,
        None,
        "SQL_ASCII",
        "UTF8",
        None,
        None,
        False,
    ),
    (
        "DateStyle",
        "ISO, MDY",
        None,
        "Client Connection Defaults",
        "Sets the display format for date and time values.",
        None,
        "user",
        "string",
        "default",
        None,
        None,
        None,
        "ISO, MDY",
        "ISO, MDY",
        None,
        None,
        False,
    ),
    (
        "TimeZone",
        "UTC",
        None,
        "Client Connection Defaults",
        "Sets the time zone for displaying and interpreting time stamps.",
        None,
        "user",
        "string",
        "default",
        None,
        None,
        None,
        "GMT",
        "UTC",
        None,
        None,
        False,
    ),
    (
        "max_connections",
        "100",
        None,
        "Connections and Authentication",
        "Sets the maximum number of concurrent connections.",
        None,
        "postmaster",
        "integer",
        "default",
        "1",
        "262143",
        None,
        "100",
        "100",
        None,
        None,
        False,
    ),
    (
        "standard_conforming_strings",
        "on",
        None,
        "Version and Platform Compatibility",
        "Causes strings to treat backslashes literally.",
        None,
        "user",
        "bool",
        "default",
        None,
        None,
        None,
        "on",
        "on",
        None,
        None,
        False,
    ),
    (
        "integer_datetimes",
        "on",
        None,
        "Preset Options",
        "Datetimes are integer based.",
        None,
        "internal",
        "bool",
        "default",
        None,
        None,
        None,
        "on",
        "on",
        None,
        None,
        False,
    ),
    (
        "IntervalStyle",
        "postgres",
        None,
        "Client Connection Defaults",
        "Sets the display format for interval values.",
        None,
        "user",
        "string",
        "default",
        None,
        None,
        None,
        "postgres",
        "postgres",
        None,
        None,
        False,
    ),
    (
        "lc_monetary",
        LC_MONETARY,
        None,
        "Client Connection Defaults / Locale and Formatting",
        "Sets the locale for formatting monetary amounts.",
        None,
        "user",
        "string",
        "default",
        None,
        None,
        None,
        LC_MONETARY,
        LC_MONETARY,
        None,
        None,
        False,
    ),
]


_TABLE_MAP: dict[tuple[str, str], str] = {
    ("information_schema", "schemata"): "_is_schemata",
    ("information_schema", "tables"): "_is_tables",
    ("information_schema", "columns"): "_is_columns",
    ("information_schema", "views"): "_is_views",
    ("pg_catalog", "pg_namespace"): "_pg_namespace",
    ("pg_catalog", "pg_class"): "_pg_class",
    ("pg_catalog", "pg_attribute"): "_pg_attribute",
    ("pg_catalog", "pg_type"): "_pg_type",
    ("pg_catalog", "pg_attrdef"): "_pg_attrdef",
    ("pg_catalog", "pg_description"): "_pg_description",
    ("pg_catalog", "pg_index"): "_pg_index",
    ("pg_catalog", "pg_constraint"): "_pg_constraint",
    ("pg_catalog", "pg_proc"): "_pg_proc",
    ("pg_catalog", "pg_roles"): "_pg_roles",
    ("pg_catalog", "pg_user"): "_pg_user",
    ("pg_catalog", "pg_auth_members"): "_pg_auth_members",
    ("pg_catalog", "pg_database"): "_pg_database",
    ("pg_catalog", "pg_settings"): "_pg_settings",
    ("pg_catalog", "pg_tables"): "_pg_tables",
    ("pg_catalog", "pg_stat_user_tables"): "_pg_stat_user_tables",
    ("pg_catalog", "pg_statio_user_tables"): "_pg_statio_user_tables",
    ("pg_catalog", "pg_am"): "_pg_am",
    ("pg_catalog", "pg_tablespace"): "_pg_tablespace",
    ("pg_catalog", "pg_conversion"): "_pg_conversion",
    ("pg_catalog", "pg_shdescription"): "_pg_shdescription",
    ("pg_catalog", "pg_extension"): "_pg_extension",
    ("pg_catalog", "pg_enum"): "_pg_enum",
    ("pg_catalog", "pg_stat_activity"): "_pg_stat_activity",
    ("pg_catalog", "pg_trigger"): "_pg_trigger",
    ("pg_catalog", "pg_inherits"): "_pg_inherits",
    ("pg_catalog", "pg_rewrite"): "_pg_rewrite",
    ("pg_catalog", "pg_depend"): "_pg_depend",
    ("pg_catalog", "pg_shdepend"): "_pg_shdepend",
    ("pg_catalog", "pg_aggregate"): "_pg_aggregate",
    ("pg_catalog", "pg_language"): "_pg_language",
    ("pg_catalog", "pg_operator"): "_pg_operator",
    ("pg_catalog", "pg_opfamily"): "_pg_opfamily",
    ("pg_catalog", "pg_opclass"): "_pg_opclass",
    ("pg_catalog", "pg_amop"): "_pg_amop",
    ("pg_catalog", "pg_amproc"): "_pg_amproc",
    ("pg_catalog", "pg_cast"): "_pg_cast",
    ("pg_catalog", "pg_collation"): "_pg_collation",
    ("pg_catalog", "pg_range"): "_pg_range",
    ("pg_catalog", "pg_foreign_table"): "_pg_foreign_table",
    ("pg_catalog", "pg_foreign_server"): "_pg_foreign_server",
    ("pg_catalog", "pg_user_mapping"): "_pg_user_mapping",
    ("pg_catalog", "pg_user_mappings"): "_pg_user_mappings",
    ("pg_catalog", "pg_foreign_data_wrapper"): "_pg_foreign_data_wrapper",
    ("pg_catalog", "pg_sequence"): "_pg_sequence",
    ("pg_catalog", "pg_policy"): "_pg_policy",
    ("pg_catalog", "pg_partitioned_table"): "_pg_partitioned_table",
    ("pg_catalog", "pg_publication"): "_pg_publication",
    ("pg_catalog", "pg_subscription"): "_pg_subscription",
    ("pg_catalog", "pg_event_trigger"): "_pg_event_trigger",
    ("pg_catalog", "pg_stat_user_indexes"): "_pg_stat_user_indexes",
    ("pg_catalog", "pg_locks"): "_pg_locks",
    ("pg_catalog", "pg_stat_ssl"): "_pg_stat_ssl",
    ("pg_catalog", "pg_timezone_names"): "_pg_timezone_names",
    ("pg_catalog", "pg_timezone_abbrevs"): "_pg_timezone_abbrevs",
    ("information_schema", "key_column_usage"): "_is_key_column_usage",
    ("information_schema", "table_constraints"): "_is_table_constraints",
    ("information_schema", "referential_constraints"): "_is_referential_constraints",
    ("information_schema", "role_table_grants"): "_is_role_table_grants",
    ("information_schema", "role_column_grants"): "_is_role_column_grants",
    ("information_schema", "triggers"): "_is_triggers",
    ("information_schema", "sequences"): "_is_sequences",
    ("information_schema", "routines"): "_is_routines",
    ("information_schema", "parameters"): "_is_parameters",
    ("information_schema", "enabled_roles"): "_is_enabled_roles",
    ("information_schema", "applicable_roles"): "_is_applicable_roles",
}

# REQ-2167: the PostgreSQL 17-shaped relations clients browse with (catalog_pg17_tables).
_TABLE_MAP.update(
    {
        key: served_table(*key)
        for key in (*CLIENT_RELATIONS, *STATISTICS_RELATIONS, *OBJECT_TYPE_RELATIONS)
    }
)

# Every other PostgreSQL 17 relation (catalog_pg17_tables, tier 4).
UNQUERIED_RELATIONS: tuple[tuple[str, str], ...] = tuple(
    key for key in RELATIONS if key not in _TABLE_MAP
)
_TABLE_MAP.update({key: served_table(*key) for key in UNQUERIED_RELATIONS})


def _array_element(oid: int) -> int:
    """An array type's element type (oidvector's and int2vector's too); 0 for any other type."""
    _ns, _name, _len, _kind, category, *_, element, _delim, _fmt = TYPES[oid]
    return element if category == "A" else 0


def _with_underlying_types(oids: set[int]) -> set[int]:
    """The types, with the types they are domains over and arrays of."""
    under = {TYPES[oid][6] for oid in oids} | {_array_element(oid) for oid in oids}
    under.discard(0)
    return oids if under <= oids else _with_underlying_types(oids | under)


# REQ-2167: every type a PostgreSQL 17 catalog column has, and the types under them, listed as
# PostgreSQL 17 records them, so a client that looks up the type of a catalog column it was sent
# (in pg_type, or by asyncpg's type introspection) finds it.
_DESCRIBED_TYPE_OIDS = sorted(
    _with_underlying_types(
        {oid for columns in RELATIONS.values() for _, _, oid in columns}
        | set(CATALOG_TYPE_OIDS.values())
        # The types a result column is sent as besides: a cast's (cast_types) and an object
        # identifier's (catalog_regs).
        | {1042, 2205, 2206, 4089}
        # REQ-2171: a registered column of a built-in type is sent as it.
        | {sub.pg_oid for sub in SUBTYPES.values() if sub.pg_oid in TYPES}
    )
    - {row[0] for row in _PG_TYPE_ROWS}
)
for _oid in _DESCRIBED_TYPE_OIDS:
    _ns, _name, _len, _kind, _category, _notnull, _base, _byval, _align, _storage, *_ = TYPES[_oid]
    _PG_TYPE_ROWS.append(
        (_oid, _name, NAMESPACE_OIDS[_ns], _len, _kind, _category, _notnull, _base, _byval)
        + (_align, _storage)
    )
    _element = _array_element(_oid)
    _TYPEINFO.setdefault(
        _oid,
        (_ns, _name, _kind, _base or None, _element or None, TYPES[_oid][11] if _element else None)
        + (None,),
    )

# REQ-2171: a registered column of a built-in type is stored as PostgreSQL 17 stores it.
for _sub in SUBTYPES.values():
    if _sub.pg_oid in TYPES:
        _, _, _len, _, _, _, _, _byval, _align, _storage, *_ = TYPES[_sub.pg_oid]
        _PG_OID_ATTR_META.setdefault(_sub.pg_oid, (_len, _byval, _align, _storage))


def typeinfo() -> dict[int, tuple]:
    """Built-in typeinfo merged with enabled extension-surface types (REQ-892)."""
    return {**_TYPEINFO, **surface_typeinfo()}


def pg_type_rows() -> list[tuple]:
    """Built-in _pg_type rows merged with enabled extension-surface type rows (REQ-892)."""
    # REQ-2171: the PostGIS surface declares types the subtypes already hold; each OID once.
    held = {row[0] for row in _PG_TYPE_ROWS}
    return [*_PG_TYPE_ROWS, *(row for row in surface_pg_type_rows() if row[0] not in held)]


def served_database_name(state) -> str:  # REQ-1235
    """The database a pgwire client is connected to. Under multi-tenancy that is the bound org,
    which the client named (database name or TLS hostname); a single-tenant deployment has one
    database, ``provisa``."""
    from provisa.api.org_resolve import DEFAULT_DATABASE
    from provisa.core.request_context import require_current_org

    if getattr(state, "multitenancy", False):
        return require_current_org()
    return DEFAULT_DATABASE
