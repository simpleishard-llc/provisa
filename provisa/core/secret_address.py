# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f3d52-9f0e-4c57-8f43-7f2f2d9a61be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The hosts an address connects to, as the driver it is handed to reads it (REQ-2457 rule 4).

Drivers do not agree on what an address means: a parameter can name another host than the one
written first, an ``@`` after a ``#`` ends the user name for one and nothing for another, and a
name in another script has two encodings. So an address is read by its scheme's own grammar, and
only when that leaves one reading: a parameter counts as harmless only when it is listed here for
the scheme, one that names a host adds that host, and every other makes the address unreadable
(:func:`read` answers None). A secret held to a host is not sent to an address nobody can read.
"""

# Requirements: REQ-2457

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote_plus, urlsplit

#: Schemes whose authority is a store's name and no host: shown with the scheme.
STORE_SCHEMES = frozenset(
    {"s3", "s3a", "s3n", "gs", "az", "abfs", "abfss", "wasb", "wasbs", "gdrive", "onedrive"}
)
#: The words that name a host in a driver's connection text, or among the hints a driver is given.
#: Compared without spaces, underscores and case.
HOST_PARAMETERS = frozenset(
    {
        "host",
        "hostaddr",
        "hostname",
        "pghost",
        "pghostaddr",
        "server",
        "servername",
        "address",
        "addr",
        "networkaddress",
        "datasource",
        "failoverpartner",
        "proxy",
        "proxyhost",
        "proxyserver",
        "proxyservername",
        "cfproxyhost",
        "httpproxy",
        "httpsproxy",
        "socksproxy",
        "socksproxyhost",
        "althosts",
        "clientreroutealternateservername",
        "s3endpoint",
    }
)
#: Schemes an HTTP client is given: it connects to the authority, whatever the parameters say.
_HTTP = frozenset({"http", "https", "ws", "wss"})

_POSTGRES = frozenset(
    "sslmode sslnegotiation sslcert sslkey sslrootcert sslcrl sslpassword ssl_min_protocol_version "
    "ssl connect_timeout application_name fallback_application_name target_session_attrs options "
    "client_encoding keepalives keepalives_idle keepalives_interval keepalives_count "
    "tcp_user_timeout channel_binding gssencmode load_balance_hosts port user password dbname "
    "applicationname connecttimeout logintimeout sockettimeout canceltimeout tcpkeepalive "
    "currentschema preparethreshold defaultrowfetchsize rewritebatchedinserts stringtype "
    "binarytransfer readonly targetservertype loadbalancehosts assumeminserverversion "
    "prepared_statement_cache_size pgport pgdbname".split()
)
_MYSQL = frozenset(
    "charset ssl ssl_mode sslmode ssl_ca ssl_cert ssl_key ssl_verify_cert ssl_verify_identity "
    "connect_timeout read_timeout write_timeout usessl requiressl verifyservercertificate "
    "allowpublickeyretrieval servertimezone connectiontimezone characterencoding useunicode "
    "zerodatetimebehavior autocommit sql_mode tinyint1isbit rewritebatchedstatements "
    "usecursorfetch usecompression connecttimeout sockettimeout autoreconnect user password".split()
)
_SQLSERVER = frozenset(
    "database databasename encrypt trustservercertificate trusted_connection integratedsecurity "
    "logintimeout querytimeout sockettimeout applicationname applicationintent app instancename "
    "port portnumber multisubnetfailover sendstringparametersasunicode selectmethod driver "
    "hostnameincertificate packetsize connecttimeout user username uid password pwd".split()
)
_MONGODB = frozenset(
    "authsource authmechanism replicaset ssl tls tlscafile tlscertificatekeyfile tlsinsecure "
    "tlsallowinvalidcertificates tlsallowinvalidhostnames retrywrites retryreads w wtimeoutms "
    "journal readpreference readpreferencetags readconcernlevel maxpoolsize minpoolsize "
    "maxidletimems connecttimeoutms sockettimeoutms serverselectiontimeoutms heartbeatfrequencyms "
    "localthresholdms appname directconnection loadbalanced compressors "
    "zlibcompressionlevel uuidrepresentation".split()
)
_ORACLE = frozenset("service_name sid mode encoding nencoding arraysize".split())
_TRINO = frozenset(
    "ssl sslverification sslkeystorepath sslkeystorepassword sslkeystoretype ssltruststorepath "
    "ssltruststorepassword ssltruststoretype catalog schema source clienttags clientinfo "
    "tracetoken sessionproperties applicationnameprefix http_scheme timezone roles user password "
    "verify assumeliteralunderscoreinmetadatacallsfornonconformingclients".split()
)
_DATABRICKS = frozenset(
    "httppath http_path authmech transportmode ssl uid pwd user password conncatalog connschema "
    "catalog schema enablearrow useragententry useragent defaultstringcolumnlength "
    "rowsfetchedperblock sockettimeout usenativequery".split()
)
_SNOWFLAKE = frozenset(
    "warehouse role db database schema application tracing timezone ocsp_fail_open user password "
    "client_session_keep_alive login_timeout logintimeout network_timeout networktimeout "
    "querytimeout validate_default_parameters autocommit protocol port".split()
)
_DB2 = frozenset(
    "user password uid pwd security sslconnection sslversion currentschema logintimeout "
    "connecttimeout blockingreadconnectiontimeout retrievemessagesfromserverongetmessage "
    "currentlocktimeout protocol authentication clientreroutealternateportnumber".split()
)
_CLICKHOUSE = frozenset(
    "secure verify ssl sslmode compress compression connect_timeout send_receive_timeout "
    "sync_request_timeout socket_timeout connection_timeout protocol user username password "
    "database ca_cert ca_certs client_name".split()
)
_EXASOL = frozenset("encryption autocommit fingerprint schema connecttimeout clientname".split())
_GENERIC = frozenset(
    "ssl tls timeout connect_timeout connection_timeout socket_timeout db database policy "
    "heartbeat protocol encoding".split()
)
#: DuckDB and the lake libraries read these from a store's address; ``s3_endpoint`` is a host.
_STORE = frozenset(
    "versionid s3_region s3_url_style s3_use_ssl s3_access_key_id s3_secret_access_key "
    "s3_session_token".split()
)

#: Spark Connect's own parameters (``sc://host:15002/;token=...``).
_SPARK_CONNECT = frozenset(
    "token user_id use_ssl session_id user_agent grpc_max_message_size".split()
)

#: By the scheme before any ``+driver``: the parameters that name no host.
_HARMLESS: dict[str, frozenset[str]] = {
    "postgresql": _POSTGRES,
    "postgres": _POSTGRES,
    "redshift": _POSTGRES,
    "cockroachdb": _POSTGRES,
    "mysql": _MYSQL,
    "mariadb": _MYSQL,
    "mssql": _SQLSERVER,
    "sqlserver": _SQLSERVER,
    "mongodb": _MONGODB,
    "oracle": _ORACLE,
    "trino": _TRINO,
    "presto": _TRINO,
    "databricks": _DATABRICKS,
    "spark": _DATABRICKS,
    "hive2": _DATABRICKS,
    "hive": _DATABRICKS,
    "snowflake": _SNOWFLAKE,
    "db2": _DB2,
    "ibm_db_sa": _DB2,
    "clickhouse": _CLICKHOUSE,
    "clickhousedb": _CLICKHOUSE,
    "exa": _EXASOL,
    "exasol": _EXASOL,
    "sc": _SPARK_CONNECT,
}
#: The jdbc: drivers whose URL is ``//authority/database`` and whose parameters are read here.
_JDBC = frozenset(
    "postgresql redshift mysql mariadb sqlserver trino presto databricks spark hive2 snowflake "
    "db2 clickhouse".split()
)
#: Snowflake signs in at its own address for these; any other value is the address to sign in at.
_SNOWFLAKE_SIGN_INS = frozenset(
    "snowflake externalbrowser oauth snowflake_jwt username_password_mfa "
    "programmatic_access_token".split()
)
SNOWFLAKE_DOMAIN = ".snowflakecomputing.com"

_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+._\-]*)://")
_HOST = re.compile(r"[a-z0-9_](?:[a-z0-9_.\-]*[a-z0-9_])?")
_CONTROL = re.compile(
    r"[\x00-\x20\x7f\u0085\u00a0\u1680\u2000-\u200f\u2028-\u202f\u2060\u3000\ufeff]"
)
_REFERENCE = re.compile(r"\$\{[A-Za-z]+:[^{}]*\}")
_ENV_REFERENCE = re.compile(r"\$\{env:[A-Za-z_][A-Za-z0-9_]*\}")
#: The characters that stand for an address's references while the text around them is read, one
#: each. No host and no address holds one (they are Unicode's private use area).
_STAND_INS = range(0xE000, 0xE100)
_STAND_IN = re.compile("([\ue000-\ue0ff])(?::\\d+)?")
#: ``jdbc:oracle:thin:`` and what may follow it: the EZConnect and SID forms alone. A descriptor, a
#: TNS alias, an LDAP or configuration-store address name their hosts somewhere else.
_ORACLE_THIN = re.compile(
    r"oracle:(?:thin|oci):[^@/?#]*(?:/[^@?#/]*)?@(?:(?:tcps?:)?//)?"
    r"([^/:@?#()=]+)(?::\d+(?::[\w.$#]+)?(?:/[\w.$#]+)?|/[\w.$#]+)"
)
_INSTANCE = re.compile(r"[A-Za-z0-9_$#\-]+(?:,\d+|:\d+)?")


def host(written: str) -> str | None:
    """The host of ``host``, ``host:port`` or ``[ipv6]:port``, or None when it is none of them. A
    name in another script is given as DNS is asked for it."""
    if _CONTROL.search(written) or "%" in written or "\\" in written:
        return None
    if written.endswith(":"):
        return None  # a port that is not there: the start of another address ("a,https://b")
    try:
        parts = urlsplit(f"//{written}")
        parts.port  # noqa: B018  (raises on a port that is none)
        name = parts.hostname
    except ValueError:
        return None
    if name is None or "@" in written or parts.path or parts.query or parts.fragment:
        return None
    if ":" in name:
        return name  # an IPv6 address, which urlsplit has validated
    name = name.rstrip(".")
    if not name.isascii():
        encoded = _encoded(name)
        if encoded is None:
            return None
        name = encoded
    name = name.lower()
    return name if _HOST.fullmatch(name) else None


def _encoded(name: str) -> str | None:
    """``name`` as DNS is asked for it, or None when the two encodings in use give two names
    (``fa\u00df.de``: Python's own gives fass.de, an HTTP client's xn--fa-hia.de)."""
    import idna

    try:
        ours = name.encode("idna").decode("ascii").lower()
        clients = idna.encode(name.lower()).decode("ascii").lower()
    except UnicodeError:  # idna.IDNAError is one
        return None
    return ours if ours == clients else None


def _pairs(text: str) -> list[tuple[str, str]] | None:
    """The ``name=value`` pairs of ``text``, separated by either ``&`` or ``;`` (drivers differ in
    which they take), each decoded. None for a part that is no pair."""
    found = []
    for part in re.split(r"[&;]", text):
        if not part.strip():
            continue
        name, equals, value = part.partition("=")
        if not equals:
            return None
        found.append((re.sub(r"\s+", " ", unquote_plus(name)).strip(), unquote_plus(value).strip()))
    return found


def _word(name: str) -> str:
    return re.sub(r"[ _]", "", name).lower()


def _named_hosts(pairs: Iterable[tuple[str, str]], harmless: frozenset[str]) -> list[str] | None:
    """The hosts among ``pairs``; None when one of them is not known to name none."""
    found: list[str] = []
    for name, value in pairs:
        if _word(name) in HOST_PARAMETERS:
            read_ = _authorities(value)
            if read_ is None:
                return None
            found += read_
        elif name.lower() not in harmless:
            return None
    return found


def _authorities(written: str, *, sql_server: bool = True) -> list[str] | None:
    """The hosts of a comma-separated list of ``host[:port]``. SQL Server's ``tcp:host``,
    ``host\\instance`` and ``host,port`` are read as their host."""
    found: list[str] = []
    for i, part in enumerate(p.strip() for p in written.split(",")):
        if sql_server:
            if i > 0 and part.isascii() and part.isdigit() and int(part) < 65536:
                continue
            part = re.sub(r"^tcp:(?=\D)", "", part)
            name, backslash, rest = part.partition("\\")
            if backslash and _INSTANCE.fullmatch(rest):
                part = name
        stands_in = _STAND_IN.fullmatch(part)
        one = stands_in.group(1) if stands_in else host(part)
        if one is None:
            return None
        found.append(one)
    return found


def _store(scheme: str, rest: str) -> list[str] | None:
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0].rpartition("@")[2]
    if not _HOST.fullmatch(authority.lower()):
        return None
    query = rest.partition("?")[2]
    # A "?" is also a file pattern's: without a "=" it names no parameter.
    pairs = _pairs(query) if "=" in query else []
    named = None if pairs is None else _named_hosts(pairs, _STORE)
    return None if named is None else [f"{scheme}://{authority}", *named]


def _http(rest: str) -> list[str] | None:
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    user, _, at = authority.rpartition("@")
    if "@" in user or "\\" in authority:
        return None
    stands_in = _STAND_IN.fullmatch(at)
    one = stands_in.group(1) if stands_in else host(at)
    return None if one is None else [one]


def _snowflake(authority: str, pairs: list[tuple[str, str]]) -> list[str] | None:
    """What Snowflake's own client makes of an account: its address under Snowflake's domain."""
    accounts = [v for name, v in pairs if name.lower() == "account"]
    sign_ins = [v for name, v in pairs if name.lower() == "authenticator"]
    if any(v.lower() not in _SNOWFLAKE_SIGN_INS for v in sign_ins):
        return None  # an address of its own to sign in at
    if authority and ":" not in authority and SNOWFLAKE_DOMAIN not in authority.lower():
        accounts.append(authority)
        authority = ""
    hosts = _authorities(authority, sql_server=False) if authority else []
    if hosts is None or any(not _HOST.fullmatch(a.lower()) for a in accounts):
        return None
    return hosts + [snowflake_host(a) for a in accounts]


def snowflake_host(account: str) -> str:
    """The host of a Snowflake account, whether its name or its whole address is given."""
    name = account.lower()
    return name if name.endswith(SNOWFLAKE_DOMAIN) else name + SNOWFLAKE_DOMAIN


def _driver(kind: str, rest: str, *, jdbc: bool) -> list[str] | None:
    """A database driver's address, or a client's whose grammar is a driver's."""
    authority = re.split(r"[/?#;]", rest, maxsplit=1)[0]
    after = rest[len(authority) :]
    user, _, at = authority.rpartition("@")
    if "@" in user or re.search(r"[@#\\]", after):
        return None  # one driver ends the user name there, and another does not
    path = re.split(r"[?;]", after, maxsplit=1)[0]
    query = re.sub(r"\?", ";", after[len(path) :])
    if kind in ("db2", "ibm_db_sa") and ":" in path:
        path, _, first = path.partition(":")
        query = f"{first};{query}"
    if path.startswith("//") or re.search(r"[;{}=@,\\#?]", unquote_plus(path)):
        return None
    sql_server = kind in ("mssql", "sqlserver")
    if sql_server and re.search(r"[;{}=]", unquote_plus(user)):
        return None
    pairs = _pairs(query)
    if pairs is None or any(re.search(r"[;{}@\x00-\x1f]", value) for _, value in pairs):
        return None
    harmless = _HARMLESS.get(kind, _GENERIC)
    if kind == "snowflake":
        own = _snowflake(at, [] if jdbc else pairs)
        pairs = [p for p in pairs if jdbc or p[0].lower() not in ("account", "authenticator")]
    else:
        own = _authorities(at, sql_server=sql_server) if at else []
    named = _named_hosts(pairs, harmless)
    return None if own is None or named is None else own + named


def _read(address: str) -> list[str] | None:
    """The hosts of ``address``, a reference among them as the character that stands for it."""
    if _CONTROL.sub("", address[:5]).lower().startswith("jdbc:"):
        inner = address[5:]
        if thin := _ORACLE_THIN.fullmatch(inner):
            return _authorities(thin.group(1), sql_server=False)
        found = _SCHEME.match(inner)
        if found is None or (kind := found.group(1).lower()) not in _JDBC:
            return None
        return _driver(kind, inner[found.end() :], jdbc=True)
    found = _SCHEME.match(address)
    if found is None:
        authority, _, path = address.partition("/")
        if re.search(r"[@?#=;]", address) or re.search(r"[^\w./~+\-:$ ]", path):
            return None
        return _authorities(authority)
    scheme, rest = found.group(1).lower(), address[found.end() :]
    if scheme in STORE_SCHEMES:
        return _store(scheme, rest)
    if scheme in _HTTP:
        return _http(rest)
    return _driver(scheme.partition("+")[0], rest, jdbc=False)


def read(address: str) -> list[str] | None:
    """The hosts ``address`` connects to, or None when they cannot be told for certain. A host that
    is one of the server's own settings (``${env:NAME}``) is given as that reference: another
    setting is another host, and what it holds is not said."""
    references: list[str] = []

    def stand_in(found: re.Match[str]) -> str:
        references.append(found.group())
        return chr(_STAND_INS[len(references) - 1])

    if any(ord(c) in _STAND_INS for c in address):
        return None
    if len(_REFERENCE.findall(address)) > len(_STAND_INS):
        return None
    found = _read(_REFERENCE.sub(stand_in, address))
    if not found:
        return None
    hosts = []
    for one in found:
        if ord(one[0]) in _STAND_INS:
            one = references[ord(one[0]) - _STAND_INS.start]
            if not _ENV_REFERENCE.fullmatch(one):
                return None
        hosts.append(one)
    return hosts


def is_readable(shown: str) -> bool:
    """Whether ``shown`` is a host or a store as :func:`read` gives one, and no other text."""
    if _ENV_REFERENCE.fullmatch(shown):
        return True
    scheme, separator, name = shown.partition("://")
    if separator:
        return scheme in STORE_SCHEMES and _HOST.fullmatch(name.lower()) is not None
    return host(f"[{shown}]" if ":" in shown else shown) == shown
