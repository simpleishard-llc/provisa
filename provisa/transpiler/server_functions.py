# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c62-9d47-4b05-a7e3-5c2b8e916d04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The functions that read or act on a server outside its governed tables (REQ-001): the one list.

A statement's governance is of the tables it names. A function that runs SQL it is given, reads a
file, a large object, a setting or another session, acts on the server, or changes the session it
is called on, does what no table rule sees, as the login the statement runs under: a source's own,
or the engine's.

Three readers:

* the meta path (``metadata_functions``, ``pgwire.catalog``) writes a form for each function a
  catalog answers and refuses :data:`READS_THE_SERVER`, those with no form, by name;
* the validator (``compiler.sql_validator``) refuses :func:`refused_in_a_governed_statement` in
  a governed statement, on every surface, before it is routed;
* the engine's reads (``federation.pg_runtime``, ``api.kept_reads``) neither lend a connection to
  nor keep a statement that calls one, or one the engine does not itself define
  (:func:`acts_on_its_server`);
* the judge of what a caller's statement calls (``compiler.called_functions``) refuses, in it alone,
  :data:`ACTS_WHERE_SENT`, :data:`ACTS_WHERE_THE_TABLE_IS`, a setting not a session's, and what its
  engine ships of the kind (:data:`ENGINES_OWN`).

Of the product this module imports the names of nodes and PostgreSQL's catalog, so each may read it.
"""

# Requirements: REQ-001, REQ-2190, REQ-2404

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Mapping

import sqlglot.expressions as exp

from provisa.transpiler.node_names import pg_call_name

#: A function that would read the server, with no form on the meta path: refused by name, never
#: run on the control plane. These run SQL they are given, or read what a server keeps, on the
#: connection that calls them: the role a client's SQL runs as (metadata_settings.CLIENT_ROLE)
#: would otherwise take a statement past governance. Beside a view of meta they would answer about
#: the control plane (REQ-2190, ONLY NAMED METADATA READS THE CONTROL PLANE): the list is
#: PostgreSQL's non-immutable functions that read or change a server's own state and have no form
#: there.
READS_THE_SERVER = frozenset(
    {
        "binary_upgrade_create_empty_extension",
        "currval",
        "current_query",
        "cursor_to_xml",
        "cursor_to_xmlschema",
        "database_to_xml",
        "database_to_xml_and_xmlschema",
        "database_to_xmlschema",
        "dblink",
        "inet_client_addr",
        "inet_client_port",
        "inet_server_addr",
        "inet_server_port",
        "lastval",
        "nextval",
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_advisory_unlock",
        "pg_advisory_unlock_all",
        "pg_advisory_unlock_shared",
        "pg_advisory_xact_lock",
        "pg_advisory_xact_lock_shared",
        "pg_cancel_backend",
        "pg_column_compression",
        "pg_event_trigger_ddl_commands",
        "pg_event_trigger_dropped_objects",
        "pg_event_trigger_table_rewrite_oid",
        "pg_event_trigger_table_rewrite_reason",
        "pg_get_publication_tables",
        "pg_get_wal_replay_pause_state",
        "pg_is_wal_replay_paused",
        "pg_last_committed_xact",
        "pg_logical_slot_get_binary_changes",
        "pg_logical_slot_get_changes",
        "pg_logical_slot_peek_binary_changes",
        "pg_logical_slot_peek_changes",
        "pg_ls_logdir",
        "pg_my_temp_schema",
        "pg_notify",
        "pg_read_file_old",
        "pg_replication_origin_session_reset",
        "pg_rotate_logfile_old",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_stop_making_pinned_objects",
        "pg_terminate_backend",
        "pg_try_advisory_lock",
        "pg_try_advisory_lock_shared",
        "pg_try_advisory_xact_lock",
        "pg_try_advisory_xact_lock_shared",
        "pg_wal_replay_pause",
        "pg_wal_replay_resume",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "schema_to_xml",
        "schema_to_xml_and_xmlschema",
        "schema_to_xmlschema",
        "setval",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "table_to_xmlschema",
        "ts_rewrite",
        "ts_stat",
    }
)

#: The functions the meta path answers with a form, or never meets, that sent to a server as
#: written read or act on it. Each line says what of the server.
ACTS_ON_THE_SERVER = frozenset(
    {
        # Its files, directories and configuration.
        "pg_config",
        "pg_control_checkpoint",
        "pg_control_init",
        "pg_control_recovery",
        "pg_control_system",
        "pg_current_logfile",
        "pg_hba_file_rules",
        "pg_ident_file_mappings",
        "pg_ls_archive_statusdir",
        "pg_ls_dir",
        "pg_ls_logicalmapdir",
        "pg_ls_logicalsnapdir",
        "pg_ls_replslotdir",
        "pg_ls_summariesdir",
        "pg_ls_tmpdir",
        "pg_ls_waldir",
        "pg_read_binary_file",
        "pg_read_file",
        "pg_relation_filepath",
        "pg_show_all_file_settings",
        "pg_show_all_settings",
        # adminpack: files written, renamed and removed.
        "pg_file_rename",
        "pg_file_sync",
        "pg_file_unlink",
        "pg_file_write",
        "pg_logdir_ls",
        # Its large objects, read and written, and the files they are imported from and exported to.
        "lo_close",
        "lo_creat",
        "lo_create",
        "lo_export",
        "lo_from_bytea",
        "lo_get",
        "lo_import",
        "lo_lseek",
        "lo_lseek64",
        "lo_open",
        "lo_put",
        "lo_tell",
        "lo_tell64",
        "lo_truncate",
        "lo_truncate64",
        "lo_unlink",
        "loread",
        "lowrite",
        # The session it is called on, which a pooled connection keeps for its next caller.
        "pg_export_snapshot",
        "set_config",
        # Its other sessions.
        "pg_blocking_pids",
        "pg_cursor",
        "pg_get_backend_memory_contexts",
        "pg_get_shmem_allocations",
        "pg_listening_channels",
        "pg_lock_status",
        "pg_log_backend_memory_contexts",
        "pg_prepared_statement",
        "pg_prepared_xact",
        "pg_safe_snapshot_blocking_pids",
        # Its operation: configuration, logs, WAL, backups, recovery, replication, maintenance.
        "brin_desummarize_range",
        "brin_summarize_new_values",
        "brin_summarize_range",
        "gin_clean_pending_list",
        "pg_backup_start",
        "pg_backup_stop",
        "pg_copy_logical_replication_slot",
        "pg_copy_physical_replication_slot",
        "pg_create_logical_replication_slot",
        "pg_create_physical_replication_slot",
        "pg_create_restore_point",
        "pg_drop_replication_slot",
        "pg_extension_config_dump",
        "pg_get_replication_slots",
        "pg_import_system_collations",
        "pg_log_standby_snapshot",
        "pg_logical_emit_message",
        "pg_nextoid",
        "pg_promote",
        "pg_reload_conf",
        "pg_replication_slot_advance",
        "pg_rotate_logfile",
        "pg_show_replication_origin_status",
        "pg_switch_wal",
        "pg_sync_replication_slots",
        # Extensions that run SQL they are given as text, or reach another server.
        "connectby",
        "crosstab",
        "crosstab2",
        "crosstab3",
        "crosstab4",
        "postgres_fdw_disconnect",
        "postgres_fdw_disconnect_all",
        "postgres_fdw_get_connections",
        "xpath_table",
    }
)

#: Families refused by prefix, which covers each function a server adds under one: dblink's
#: (another server, and SQL as text), a binary upgrade's, replication origins (the session's and
#: the server's), and a server's statistics, which hold its other sessions' statements, are reset
#: by a call, and take a file's (pg_stat_file).
ACTING_PREFIXES = (
    "binary_upgrade_",
    "dblink_",
    "pg_replication_origin_",
    "pg_stat_",
    "pg_statio_",
)

#: Of :data:`READS_THE_SERVER`, the functions that run SQL they are given as text, or send it to
#: another server: what the text reads, no rule of the statement sees. Refused in every statement.
#: The rest of that list read or act on the server a statement's tables are on, and are refused
#: in a statement that names a table; with none the statement is the engine's, which answers each
#: as a server in the state every Provisa server is in (pg_forms_system.SERVER_STATE) or refuses
#: it by name (REQ-2190).
RUNS_SQL_AS_TEXT = frozenset(
    {
        "cursor_to_xml",
        "cursor_to_xmlschema",
        "database_to_xml",
        "database_to_xml_and_xmlschema",
        "database_to_xmlschema",
        "dblink",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "schema_to_xml",
        "schema_to_xml_and_xmlschema",
        "schema_to_xmlschema",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "table_to_xmlschema",
        "ts_rewrite",
        "ts_stat",
    }
)

#: PostgreSQL's functions that act on whatever server a statement is sent to, a table named or not:
#: a wait and a transaction id used up. A statement pgwire answers itself (pgwire.catalog) calls its
#: own form of each.
ACTS_WHERE_SENT = frozenset(
    {
        "pg_current_xact_id",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "txid_current",
    }
)

#: Those that act on the server a statement's tables are on, refused in a statement that names one:
#: the seed of every later random() on a source's connection, which the next caller is given. With
#: no table the statement is the engine's, which answers it; the control plane, which answers one that
#: calls a catalog function too, refuses it (``metadata_functions.refuse_server_reads``).
ACTS_WHERE_THE_TABLE_IS = frozenset({"setseed"})

#: What DuckDB ships that reads or acts on the engine: its settings (``getvariable`` one a
#: connection keeps, ``json_serialize_plan`` any its SQL text names), its storage, its log, a wait,
#: and ``stats``, the bounds of a stored column over rows the statement's own filter leaves out.
DUCKDB_SERVER = frozenset(
    {
        "current_transaction_id",
        "get_block_size",
        "getvariable",
        "index_key",
        "json_serialize_plan",
        "sleep_ms",
        "stats",
        "write_log",
    }
)

#: What ClickHouse ships that reads or acts on the engine, in lower case: with
#: ``shipped_functions.CLICKHOUSE``, each function of its ``system.functions``, on one side or the
#: other (tests/unit/test_shipped_functions.py).
CLICKHOUSE_SERVER = frozenset(
    {
        # Its files, and the addresses of its own program.
        "addresstoline",
        "addresstolinewithinlines",
        "addresstosymbol",
        "file",
        # Another server, a model's, with the credentials this one holds.
        "aiclassify",
        "aiembed",
        "aiextract",
        "aifilter",
        "aigenerate",
        "airedact",
        "aisimilarity",
        "aitranslate",
        # What it keeps outside the governed tables: dictionaries, models trained into them, the
        # geobase, Join tables, and which columns a table has.
        "dictget",
        "dictgetall",
        "dictgetchildren",
        "dictgetdate",
        "dictgetdateordefault",
        "dictgetdatetime",
        "dictgetdatetimeordefault",
        "dictgetdescendants",
        "dictgetfloat32",
        "dictgetfloat32ordefault",
        "dictgetfloat64",
        "dictgetfloat64ordefault",
        "dictgethierarchy",
        "dictgetint16",
        "dictgetint16ordefault",
        "dictgetint32",
        "dictgetint32ordefault",
        "dictgetint64",
        "dictgetint64ordefault",
        "dictgetint8",
        "dictgetint8ordefault",
        "dictgetipv4",
        "dictgetipv4ordefault",
        "dictgetipv6",
        "dictgetipv6ordefault",
        "dictgetkeys",
        "dictgetordefault",
        "dictgetornull",
        "dictgetroot",
        "dictgetstring",
        "dictgetstringordefault",
        "dictgetuint16",
        "dictgetuint16ordefault",
        "dictgetuint32",
        "dictgetuint32ordefault",
        "dictgetuint64",
        "dictgetuint64ordefault",
        "dictgetuint8",
        "dictgetuint8ordefault",
        "dictgetuuid",
        "dictgetuuidordefault",
        "dicthas",
        "dictisin",
        "hascolumnintable",
        "joinget",
        "joingetornull",
        "naivebayesclassifier",
        "naivebayesclassifierwithallprobs",
        "naivebayesclassifierwithprob",
        "regionhierarchy",
        "regionin",
        "regiontoarea",
        "regiontocity",
        "regiontocontinent",
        "regiontocountry",
        "regiontodistrict",
        "regiontoname",
        "regiontopopulation",
        "regiontotopcontinent",
        # Its settings and configuration, and what its login may use.
        "authenticateduser",
        "authuser",
        "currentprofiles",
        "currentroles",
        "currentuser",
        "defaultprofiles",
        "defaultroles",
        "displayname",
        "enabledprofiles",
        "enabledroles",
        "getmacro",
        "getmaxtablenamelengthfordatabase",
        "getmergetreesetting",
        "getserversetting",
        "getsetting",
        "getsettingordefault",
        "globalvariable",
        "hasthreadfuzzer",
        "servertimezone",
        "showcertificate",
        # Its host, its build and its state.
        "buildid",
        "chdb",
        "filesystemavailable",
        "filesystemcapacity",
        "filesystemunreserved",
        "fqdn",
        "fullhostname",
        "getoskernelversion",
        "getserverport",
        "hostname",
        "revision",
        "serveruuid",
        "shardcount",
        "shardnum",
        "tcpport",
        "tid",
        "transactionid",
        "transactionlatestsnapshot",
        "transactionoldestsnapshot",
        "uptime",
        "zookeepersessionuptime",
        # The request it was sent, whose headers hold the engine's login.
        "currenthandler",
        "currentrequesturl",
        "getclienthttpheader",
        # A wait, a line in its log, a counter it keeps.
        "generateserialid",
        "logtrace",
        "sleep",
        "sleepeachrow",
    }
)

#: ClickHouse's table functions that read a file, an address, another server or a table by name, or
#: run a query or a program they are given. Those of some builds alone (HDFS, Delta Lake) too.
CLICKHOUSE_SERVER_TABLES = frozenset(
    """
    arrowstream azureblobstorage azureblobstoragecluster bigquery cluster clusterallreplicas
    cosn deltalake deltalakeazure deltalakeazurecluster deltalakecluster deltalakelocal
    deltalakes3 deltalakes3cluster dictionary elasticsearch eval executable file filecluster
    filesystem gcs hdfs hdfscluster hudi hudicluster iceberg icebergazure icebergazurecluster
    icebergcluster iceberghdfs iceberghdfscluster iceberglocal iceberglocalcluster icebergs3
    icebergs3cluster input jdbc loop merge mergetreeanalyzeindexes mergetreeanalyzeindexesuuid
    mergetreecodecblockcounts mergetreeindex mergetreeprojection mergetreetextindex mongodb
    mysql obfuscate odbc oss paimon paimonazure paimonazurecluster paimoncluster paimonhdfs
    paimonhdfscluster paimonlocal paimons3 paimons3cluster postgresql prometheusquery
    prometheusqueryrange python redis remote remotesecure s3 s3cluster sqlite timeseriesdata
    timeseriesmetricfamilies timeseriesmetrics timeseriessamples timeseriesselector
    timeseriestags timeseriestimeranges traceview url urlcluster view viewexplain
    viewifpermitted ytsaurus
    """.split()
)

#: PostgreSQL's names for the login a session runs as, each of which ClickHouse answers with its own:
#: the engine's.
TELLS_THE_LOGIN = frozenset({"current_role", "current_user", "session_user", "system_user", "user"})

#: The functions an engine ships that a statement may not call on it, by the engine's dialect.
ENGINES_OWN = {
    "duckdb": DUCKDB_SERVER,
    "clickhouse": CLICKHOUSE_SERVER | CLICKHOUSE_SERVER_TABLES,
}

#: The settings ``current_setting`` tells of: how a session's values are read and written, and the
#: role it runs as, which ``current_user`` tells. Any other is the server's -- a path, a credential,
#: a limit -- or its login's.
SESSION_SETTINGS = frozenset(
    """
    application_name client_encoding datestyle default_transaction_read_only extra_float_digits
    integer_datetimes intervalstyle lc_monetary role search_path server_encoding server_version
    server_version_num standard_conforming_strings timezone
    """.split()
)
#: A variable of the request, which Provisa gives a value (``current_setting('provisa.region')``).
SESSION_VARIABLE_PREFIX = "provisa."


def tells_a_session_setting(setting: str | None) -> bool:
    """Whether ``current_setting`` of ``setting`` tells what a client may know; None for a name the
    statement does not say."""
    if setting is None:
        return False
    asked = setting.lower()
    return asked in SESSION_SETTINGS or asked.startswith(SESSION_VARIABLE_PREFIX)


#: The product's own functions, which an engine holds for the statements the product writes (a
#: fake's method, a keyed digest, a polyfill's helper): a client's statement names none.
OWN_PREFIX = "provisa_"
#: Those the product writes into a statement before it is governed, so the validator meets them:
#: an XML value already answered (compiler.xml_mapping), a typed column in a GraphQL read's JSON
#: (json_member), an object column in one (object_lists), what a catalog function's form raises
#: with and counts transactions by (metadata_server_forms), and SPARQL's hash functions and
#: ENCODE_FOR_URI (transpiler.digests). Each answers from its arguments alone.
WRITTEN_BEFORE_GOVERNANCE = frozenset(
    {
        "provisa_json_member",
        "provisa_next_xid",
        "provisa_object_items",
        "provisa_raise",
        "provisa_text_hash",
        "provisa_uri_encode",
        "provisa_xml",
    }
)


def refused_in_a_governed_statement(name: str, names_a_table: bool) -> str | None:
    """Why a governed statement may not call the function ``name`` (as written, any case), or None
    for a function it may: ``"server"`` for one that reads or acts on its server, ``"own"`` for
    one of the product's own. ``names_a_table``: whether the statement reads a table, and so runs
    where that table is."""
    called = name.lower()
    if called.startswith(OWN_PREFIX):
        return None if called in WRITTEN_BEFORE_GOVERNANCE else "own"
    if called in READS_THE_SERVER:
        return "server" if names_a_table or called in RUNS_SQL_AS_TEXT else None
    if called in ACTS_ON_THE_SERVER or called.startswith(ACTING_PREFIXES):
        return "server"
    return None


#: What a governed statement may call, and a read an engine keeps may not: each changes a setting
#: of the session it is called on, by a name that does not say so.
CHANGES_ITS_SESSION = frozenset({"set_limit", "setseed"})


@functools.cache
def postgres_functions() -> frozenset[str]:
    """The name of every function PostgreSQL ships."""
    from provisa.pgcatalog_core.pg17_procs import PROCS  # noqa: PLC0415

    return frozenset(proc[1] for proc in PROCS)


#: The functions of the extensions the PostgreSQL engine creates for its own statements
#: (``pg_runtime``: fuzzystrmatch, pgvector): each answers from its arguments alone.
_EXTENSIONS_OWN = frozenset(
    {
        "daitch_mokotoff",
        "difference",
        "dmetaphone",
        "dmetaphone_alt",
        "levenshtein",
        "levenshtein_less_equal",
        "metaphone",
        "soundex",
        "text_soundex",
        "binary_quantize",
        "cosine_distance",
        "hamming_distance",
        "inner_product",
        "jaccard_distance",
        "l1_distance",
        "l2_distance",
        "l2_norm",
        "l2_normalize",
        "subvector",
        "vector_dims",
        "vector_norm",
    }
)
#: pgvector's types, whose casts are its own.
_VECTOR_TYPES = frozenset({"halfvec", "sparsevec", "vector"})

#: The nodes SQLGlot writes for PostgreSQL as operators, a cast, a word of its grammar, or a
#: function PostgreSQL ships of another name than the node's. Any other whose name PostgreSQL does
#: not ship is written by that name (``hex(a)``), which a database may define.
_WRITTEN_AS_POSTGRES_OWN: frozenset[type[exp.Expr]] = frozenset(
    {
        exp.ArrayConcat,
        exp.ArrayContainedBy,
        exp.ArrayContains,
        exp.ArrayContainsAll,
        exp.ArrayOverlaps,
        exp.ArraySize,
        exp.BitwiseAndAgg,
        exp.BitwiseOrAgg,
        exp.BitwiseXorAgg,
        exp.Collate,
        exp.ConvertTimezone,
        exp.CountIf,
        exp.CurrentVersion,
        exp.DateDiff,
        exp.DateStrToDate,
        exp.DateSub,
        exp.Day,
        exp.Getbit,
        exp.If,
        exp.JSONArrayAgg,
        exp.JSONBContainsAllTopKeys,
        exp.JSONBContainsAnyTopKeys,
        exp.JSONBContainsTopKey,
        exp.JSONBDeleteAtPath,
        exp.JSONBExtract,
        exp.JSONBExtractScalar,
        exp.JSONBObjectAgg,
        exp.JSONBPathExists,
        exp.JSONCast,
        exp.JSONExtract,
        exp.JSONExtractScalar,
        exp.JSONObject,
        exp.JSONObjectAgg,
        exp.LastDay,
        exp.LogicalAnd,
        exp.LogicalOr,
        exp.Median,
        exp.Month,
        exp.Pad,
        exp.ParseJSON,
        exp.Rand,
        exp.RegexpILike,
        exp.SHA2,
        exp.SHA2Digest,
        exp.StrToDate,
        exp.StrToTime,
        exp.TimeFromParts,
        exp.TimeStrToTime,
        exp.TimeToUnix,
        exp.TimestampAdd,
        exp.TimestampFromParts,
        exp.TimestampSub,
        exp.TsOrDsToDate,
        exp.TsOrDsToTime,
        exp.TsOrDsToTimestamp,
        exp.Unicode,
        exp.UnixToTime,
        exp.Uuid,
        exp.VariancePop,
        exp.Year,
    }
)


@functools.cache
def _grammar_words() -> frozenset[str]:
    """The words of PostgreSQL's grammar no function is called by, unquoted (``coalesce``,
    ``row``). A server older than 16 may define a function by one of the JSON ones, and says so
    where it is asked what it defines (:func:`may_be_the_databases`)."""
    from provisa.pgcatalog_core.pg17_overloads import PG_KEYWORDS  # noqa: PLC0415

    return frozenset(word for word, kind, *_ in PG_KEYWORDS if kind in "RC")


@functools.cache
def _postgres_types() -> frozenset[str]:
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    return frozenset(row[1] for row in TYPES.values() if row[0] == "pg_catalog")


def _named(name: exp.Expr) -> str:
    """An identifier as PostgreSQL reads it: folded, unless quoted."""
    return name.name if isinstance(name, exp.Identifier) and name.quoted else name.name.lower()


def calls_elsewhere(node: exp.Expr) -> bool:  # REQ-2404
    """Whether ``node`` qualifies a call by a schema that is not the engine's own. SQLGlot holds the
    schema of a call in a Dot; of one in FROM, in its Table; of one with a FILTER, in a Column."""
    if isinstance(node, exp.Table):
        called, schema = node.this, [node.args.get("catalog"), node.args.get("db")]
    elif isinstance(node, exp.Column):
        called, schema = node.this, [node.args.get(part) for part in ("catalog", "db", "table")]
    elif isinstance(node, exp.Dot):
        *schema, called = node.flatten()
    else:
        return False
    if isinstance(called, (exp.Identifier, exp.Star)):
        return False
    return [_named(part) for part in schema if part is not None] not in ([], ["pg_catalog"])


def _postgres_names_call(call: exp.Func) -> bool:
    """Whether the function ``call`` names, its schema aside, is PostgreSQL's own, Provisa's, or an
    extension's Provisa creates."""
    if type(call) in _WRITTEN_AS_POSTGRES_OWN:
        return True
    quoted = isinstance(call.this, exp.Identifier) and call.this.quoted
    if isinstance(call, exp.Anonymous) and quoted:
        name = call.name  # read exactly: "Lower" is no function of PostgreSQL's
    else:
        name = pg_call_name(call)
    if isinstance(call, exp.Anonymous) and name.startswith(OWN_PREFIX):
        return True
    if name in postgres_functions() or name in _EXTENSIONS_OWN:
        return True
    return name in _grammar_words() and not (isinstance(call, exp.Anonymous) and quoted)


def postgres_names_type(data_type: exp.DataType) -> bool:
    """Whether ``data_type`` is PostgreSQL's own, or pgvector's: a cast to any other (a domain) may
    run a function of the database's."""
    if data_type.this != exp.DataType.Type.USERDEFINED:
        return True
    kind = data_type.args.get("kind")
    parts = list(kind.flatten()) if isinstance(kind, exp.Dot) else [kind]
    named = [_named(part) for part in parts if isinstance(part, exp.Identifier)]
    if len(named) != len(parts):
        return False  # a type built by its name alone, which says no schema
    *schema, name = named
    if schema == ["pg_catalog"]:
        return name in _postgres_types()
    return not schema and (name in _postgres_types() or name in _VECTOR_TYPES)


#: The set-returning functions of JSON whose columns PostgreSQL names itself.
_JSON_COLUMNS = {
    **{
        f"{kind}_each{text}": ("key", "value")
        for kind in ("json", "jsonb")
        for text in ("", "_text")
    },
    **{
        f"{kind}_array_elements{text}": ("value",)
        for kind in ("json", "jsonb")
        for text in ("", "_text")
    },
}


#: The names of a relation's columns, None in the place of one its statement does not name.
type Columns = list[str | None]
#: The most columns PostgreSQL gives a relation (MaxTupleAttributeNumber): stars over stars, past
#: which it refuses the statement, are read no further.
_MOST_COLUMNS = 1664


def _outputs(query: exp.Query, ctes: Mapping[str, Columns]) -> Columns:
    """The names of the columns ``query`` gives, None in the place of one it does not name: a
    table's under a star are not written in it."""
    given: Columns = []
    for output in query.selects:
        starred = isinstance(output, exp.Column) and isinstance(output.this, exp.Star)
        if isinstance(output, exp.Star) or starred:
            select = output.find_ancestor(exp.Select)
            assert select is not None  # a SELECT's own output
            for item in [select.args.get("from_"), *(select.args.get("joins") or [])]:
                source = item.this if item is not None else None
                if source is None or (
                    starred and _alias_of(source) != _named(output.args["table"])
                ):
                    continue
                given += _columns_of(source, ctes) or [None]
                if len(given) > _MOST_COLUMNS:
                    return []
            continue
        name = output.args.get("alias") if isinstance(output, exp.Alias) else output.this
        if isinstance(output, (exp.Alias, exp.Column)) and isinstance(name, exp.Identifier):
            given.append(_named(name))
        else:
            given.append(None)
    return given


def _alias_of(source: exp.Expr) -> str | None:
    """The name a FROM item's columns are read by."""
    alias = source.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else None
    if name is None and isinstance(source, exp.Table):
        name = source.this
    return _named(name) if isinstance(name, exp.Identifier) else None


def _columns_of(source: exp.Expr, ctes: Mapping[str, Columns]) -> Columns | None:
    """The names of the columns a FROM item or a CTE gives, None in the place of one its statement
    does not name; None for a table, whose columns the statement does not say."""
    alias = source.args.get("alias")
    declared: Columns = []
    if isinstance(alias, exp.TableAlias):
        declared = [
            _named(column.this if isinstance(column, exp.ColumnDef) else column)
            for column in alias.args.get("columns") or []
        ]
    of = source.this
    given: Columns
    if isinstance(source, exp.Table) and isinstance(of, exp.Identifier):
        cte = None if source.args.get("db") else ctes.get(_named(of))
        if cte is None:
            return None
        given = cte
    elif isinstance(source, (exp.CTE, exp.Subquery)) or isinstance(of, exp.Subquery):
        query = of.unnest() if isinstance(of, exp.Subquery) else of
        given = _outputs(query, ctes) if isinstance(query, exp.Query) else []
    else:  # a function's rows, or VALUES
        called = pg_call_name(of) if isinstance(of, exp.Func) else ""
        given = list(_JSON_COLUMNS.get(called, (_alias_of(source),)))
    return declared + given[len(declared) :]


def _reads_only_columns(tree: exp.Expr) -> bool:
    """Whether each ``x.name`` of ``tree`` reads a column: where ``x`` has none of that name,
    PostgreSQL calls the function ``name`` with the row (``SELECT x.f FROM (...) x`` is ``f(x)``).
    A table's columns are the validator's to know, which refuses one it has not (V003)."""
    read = [column for column in tree.find_all(exp.Column) if column.args.get("table")]
    if not read:
        return True
    ctes: dict[str, Columns] = {}
    for cte in tree.find_all(exp.CTE, bfs=False):
        name = _named(cte.args["alias"].this)
        # Of two of one name, which a FROM item reads is not told: neither's columns are known.
        ctes[name] = [] if name in ctes else _columns_of(cte, ctes) or []
    given: dict[tuple[int, str], list[Columns | None]] = {}
    for source in tree.find_all(exp.Table, exp.Subquery, exp.Unnest, exp.Lateral, exp.Values):
        name = _alias_of(source)
        if name is not None:
            place = (id(source.find_ancestor(exp.Select)), name)
            given.setdefault(place, []).append(_columns_of(source, ctes))
    for column in read:
        if isinstance(column.this, exp.Star):
            continue
        # The innermost SELECT around it that reads a relation of the name.
        of, scope = _named(column.args["table"]), column.find_ancestor(exp.Select)
        while scope is not None and (id(scope), of) not in given:
            scope = scope.find_ancestor(exp.Select)
        if scope is None:
            return False
        name = _named(column.this)
        if any(columns is not None and name not in columns for columns in given[id(scope), of]):
            return False
    return True


def postgres_defines(tree: exp.Expr) -> bool:  # REQ-2404
    """Whether all ``tree`` calls is PostgreSQL's own, Provisa's, or an extension's Provisa creates:
    each function, each type's checks, each operator written with its schema. False when one may be
    the engine's database's, which may do anything."""
    for node in tree.walk():
        if isinstance(node, exp.Operator):
            if not str(node.args["operator"]).lower().startswith("pg_catalog."):
                return False
        elif isinstance(node, exp.DataType):
            if not postgres_names_type(node):
                return False
        elif isinstance(node, exp.Dot):
            # (row).name reads a field, or calls the function ``name`` with the row.
            head, *_, last = node.flatten()
            if isinstance(last, exp.Identifier) and not isinstance(head, exp.Identifier):
                return False
        elif isinstance(node, exp.Func) and not _postgres_names_call(node):
            return False
    return _reads_only_columns(tree)


#: The extensions Provisa creates that give a function a name PostgreSQL ships too, of types that
#: are the extension's (``sum`` of a vector).
OWN_EXTENSIONS = ("fuzzystrmatch", "pg_duckdb", "vector")


def may_be_the_databases(tree: exp.Expr, own: Collection[str | None]) -> bool:  # REQ-2404
    """Whether a call of ``tree``, all of whose names :func:`postgres_defines`, may be the
    database's: PostgreSQL calls the function whose argument types fit best, so a database's
    ``lower(integer)`` answers ``lower(1)``. ``own``: the names of the functions the database
    defines, None for an operator, whose name the tree does not always say."""
    if None in own:
        return True
    shares = not postgres_functions().isdisjoint(name for name in own if name is not None)
    return any(
        pg_call_name(call) in own or (shares and type(call) in _WRITTEN_AS_POSTGRES_OWN)
        for call in tree.find_all(exp.Func)
    )


def acts_on_its_server(tree: exp.Expr, defines: Callable[[exp.Expr], bool]) -> bool:  # REQ-2404
    """Whether the statement ``tree``, lowered for an engine, may leave something on the session it
    runs on, or act on the engine's server: it calls a function that does, or anything the engine
    does not itself define (``defines``, asked of the tree: :func:`postgres_defines`,
    ``EngineRuntime.defines``), whose body nothing here has read. What one leaves (a setting, an
    advisory lock, a temporary table) lasts until the session is wiped, which a connection lent to
    the compiled adapter is not between its reads."""
    for node in tree.walk():
        if calls_elsewhere(node):
            return True
        if isinstance(node, exp.Anonymous) and (
            node.name.lower() in CHANGES_ITS_SESSION
            or refused_in_a_governed_statement(node.name, names_a_table=True) == "server"
        ):
            return True
    return not defines(tree)
