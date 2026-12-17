# Rust drivers for relational sources: survey

The order in which relational database sources move to a Rust driver under REQ-2415. Scope
(maintainer, 2026-12-16): relational databases, where performance is expected. APIs, files, SaaS
sources and warehouses already read as Arrow keep their drivers.

Crate figures were read from the crates.io API on 2026-12-16: latest stable release, total and
90-day downloads, number of published versions, owners, and the count of crates that depend on it.
What each Python driver signs in with was read from `provisa/executor/drivers/` and the
`source_descriptor.py` files on `origin/main` at 5e3a955a7e.

## How the rows are ranked

Expected gain comes first. A source whose rows a Python client decodes into Python objects today
gains the most: PyMySQL's decoding was measured at about 6.8 ms of the 12.7 ms of Provisa CPU a
1,000-row MySQL request costs. A source read as Arrow, in process, or through the Rust execute that
already runs PostgreSQL statements (`rust/ops/pgexec`) gains little. Maturity comes second: a
driver with several maintainers, regular releases and many dependent crates ranks above a newer one.
Sign-in coverage comes third. A Rust driver may replace a Python driver only when it covers every
sign-in method and TLS mode the Python driver supports today.

Licences were checked against the dependency rules. Every crate named below is MIT, Apache-2.0 or
UPL-1.0, all compatible with BSL 1.1. Choose rustls's `ring` provider where a crate offers one
(`default-rustls-ring` in mysql_async, `rustls-tls-ring` in clickhouse). The default `aws-lc-rs`
provider compiles a C library into the build.

## Ranked table

| # | Source | Python driver today, result form | Rust driver | Maturity | rustls | Sign-in: Python today, Rust coverage | C client library | Gain |
|---|---|---|---|---|---|---|---|---|
| 1 | mysql | PyMySQL, rows decoded in Python | mysql_async 0.37.1 (mysql_common for the protocol) | 10.0M downloads, 2.5M in 90 days, 75 versions, 181 dependents; one owner (blackbeam) | yes, `rustls-tls` | Password with optional TLS on the system CAs. Covered: native, caching_sha2, sha256 and cleartext password plugins | none | large |
| 2 | mariadb | PyMySQL (MySQLDriver), rows decoded in Python | mysql_async | as row 1 | yes | Password. Covered; MariaDB's ed25519 plugin is the `client_ed25519` feature | none | large |
| 3 | singlestore | PyMySQL with TLS required, rows decoded in Python | mysql_async | as row 1 | yes | Password over TLS that verifies against the system CAs. Covered with rustls's native or webpki roots | none | large |
| 4 | tidb | PyMySQL (MySQLDriver), rows decoded in Python | mysql_async | as row 1 | yes | Password. Covered | none | large |
| 5 | sqlserver | pyodbc on ODBC Driver 18, rows decoded in Python | tiberius 0.13.0 | 6.6M downloads, 1.4M in 90 days, 86 versions, 145 dependents; six owners (Prisma) | yes, `rustls`; `tds80` for strict encryption | SQL login over TLS with `TrustServerCertificate=yes`. Covered by tiberius's `trust_cert()` | none (pyodbc needs unixODBC and Microsoft's ODBC driver today) | large |
| 6 | fabric | pyodbc on ODBC Driver 18, Azure AD token per connection, rows decoded in Python | tiberius | as row 5 | yes | Azure AD access token. Covered by `AuthMethod::AADToken`; the token still comes from azure-identity | none | large |
| 7 | synapse | as fabric | tiberius | as row 5 | yes | as fabric | none | large |
| 8 | redshift | psycopg2 through SQLAlchemy (`redshift+psycopg2`), rows decoded in Python | the existing Rust execute over libpq (pgexec), or tokio-postgres 0.7.19 | tokio-postgres: 103M downloads, 39 versions, 1,031 dependents; two owners | tokio-postgres-rustls 0.14.0 | Password. Covered by both | libpq, already loaded by psycopg | large |
| 9 | saphana | hdbcli through SQLAlchemy (`hana+hdbcli`), rows decoded in Python | hdbconnect 0.33.0 / hdbconnect_async | 173k downloads, 23k in 90 days, 87 versions, 1 dependent; three owners | yes, built on rustls | Password. Covered by SCRAM-SHA256 and SCRAM-PBKDF2-SHA256 | none (hdbcli is SAP's binary today) | large |
| 10 | exasol | pyexasol, JSON over WebSocket decoded in Python | sqlx-exasol 0.9.2 | 12.6k downloads, 797 in 90 days, 15 versions, 1 dependent; one owner; last release 2026-01 | yes, `tls-rustls` | Password, with optional TLS pinned to a certificate fingerprint. Fingerprint pinning not found in sqlx-exasol's README | none | large |
| 11 | trino | trino client through SQLAlchemy, JSON over HTTP decoded in Python | trino-rust-client 0.13.0 | 821k downloads, 14 versions, 0 dependents; one owner; started 2024-12 | yes | User and password in the SQLAlchemy URL. Covered for basic sign-in | none | large |
| 12 | hiveserver2 | impyla, Thrift rows decoded in Python | none; would be written on the `thrift` crate | `thrift` 0.25.0 is mature, but no HiveServer2 client is published | would need writing | PLAIN or GSSAPI (Kerberos). Kerberos would need libgssapi | libgssapi for Kerberos | large |
| 13 | clickhouse | clickhouse-connect, Arrow over HTTP, converted with Arrow compute | clickhouse 0.15.3 (ClickHouse's own, RowBinary over HTTP); clickhouse-arrow 0.2.1 (native protocol to Arrow) | clickhouse: 19.4M downloads, 47 versions, 91 dependents, two owners. clickhouse-arrow: 10 versions, one owner | yes, `rustls-tls-ring` | Password with optional TLS (`secure`). Covered | none | small |
| 14 | oracle | python-oracledb thin, Arrow through its data-frame fetch | oracle 0.6.3 (ODPI-C); oracle-rs 0.1.7 (pure Rust, thin) | oracle: 4.0M downloads, last release 2025-01, one owner. oracle-rs: 33k downloads, first release 2025-12, one owner | oracle-rs: yes; oracle: through Oracle's client | Password over the thin DSN. Both cover password; oracle-rs also reads wallets | oracle needs Oracle Instant Client; oracle-rs none | small |
| 15 | postgresql | psycopg 3 opens connections; statements already run in Rust over its libpq (pgexec) | tokio-postgres 0.7.19 | as row 8 | tokio-postgres-rustls | Any libpq parameter today, so GSSAPI, client certificates, `sslmode`, a service file and a password file all work. tokio-postgres has password, MD5 and SCRAM, and no GSSAPI | libpq today | small |
| 16 | cockroachdb | as postgresql | tokio-postgres | as row 8 | yes | as postgresql | libpq today | small |
| 17 | yugabytedb | as postgresql | tokio-postgres | as row 8 | yes | as postgresql | libpq today | small |
| 18 | greenplum | as postgresql | tokio-postgres | as row 8 | yes | as postgresql | libpq today | small |
| 19 | firebird | firebird-driver, materialized only (copied into a replica, off the request path) | rsfbclient 0.30.0 with `pure_rust` | 131k downloads, 39 versions, 3 dependents; one owner | no; Firebird encrypts its own wire protocol | Password (SRP). Covered by `pure_rust` | fbclient today; none with `pure_rust` | small |
| 20 | duckdb | duckdb in process, Arrow export | duckdb 1.20001.0 (duckdb-rs) | 7.5M downloads, 307 dependents; DuckDB's own repository | not needed | no network sign-in | builds DuckDB's C++ library | small |
| 21 | spark | Spark Connect over gRPC, Arrow IPC batches | spark-connect-rs 0.0.2 | 14k downloads, last release 2025-02, one owner | yes | Bearer token over TLS. Covered | none | small |

## Reasons

1. **mysql.** The measured case, and the most mature pure-Rust driver here. Only one person
   publishes mysql_async, which is the main risk. Use the text protocol (`query_iter`). PyMySQL
   reads results through it, so the server writes each value's text and byte-for-byte equality is
   checked against the same bytes. `KILL QUERY` on a second connection cancels a statement, as the
   Python driver does today.
2. **mariadb.** Same driver and the same job as MySQL. Turn on `client_ed25519` only once a source
   needs it.
3. **singlestore.** Same driver. SingleStore Cloud refuses a connection without TLS, so this source
   checks the rustls root store first.
4. **tidb.** Same driver; TiDB speaks the MySQL protocol.
5. **sqlserver.** Large gain, and it drops the ODBC driver the customer installs. Six owners,
   but releases have slowed. Byte-for-byte risk sits in types ODBC maps itself
   (`datetimeoffset`, `money`, `sql_variant`, `time(7)`), so each needs a parity case.
   Windows integrated sign-in is not used today.
6. **fabric.** A warehouse, but read as rows today, so the Arrow exclusion does not cover it.
   REQ-2415 says the Rust driver owns sign-in. Here the Azure AD token is minted in Python
   (azure-identity). Either the token is handed to Rust per connection, or Rust takes the
   `azure_identity` crate. That choice is open.
7. **synapse.** As fabric, on the same Python driver.
8. **redshift.** Large gain without a new driver. Redshift speaks the PostgreSQL protocol, so it can
   move onto the PostgreSQL driver and its Rust execute. Redshift is built on PostgreSQL 8.0, and
   whether psycopg 3 and pgexec's exchange work against it is untested; that is the first test of the
   job.
9. **saphana.** Pure Rust, rustls, and the password methods hdbcli uses. Few users, so parity tests
   carry the weight. It also drops SAP's binary client.
10. **exasol.** Large gain, but the only maintained crate has one owner and few users, and the older
    `exasol` crate stopped in 2023. The fingerprint pin the Python driver honours is missing.
    Hold this one until the crate gains users, or write the WebSocket client in our own tree.
11. **trino.** Trino's client protocol is JSON, so decoding moves wholesale to Rust. The crate is
    active but has no dependents yet.
12. **hiveserver2.** Large gain, but nobody publishes a Rust HiveServer2 client. Writing one
    (Thrift plus SASL, Kerberos through libgssapi) is a project of its own. Last of the large-gain
    rows.
13. **clickhouse.** Read as Arrow already; Rust would save the Arrow-compute conversion and the
    pyarrow round trip. The official crate is mature. clickhouse-arrow reads the native protocol
    straight into Arrow but has one owner.
14. **oracle.** Read as Arrow already. The mature crate needs Oracle Instant Client, a sideload under
    Oracle's terms, which the Python thin driver avoids. The pure-Rust crate is a year old with one
    owner. Revisit when oracle-rs has users.
15. **postgresql.** Statements already run in Rust and hand the encoders the raw result; Python
    only opens and ages connections. Moving connection ownership to tokio-postgres would lose GSSAPI
    and every libpq-only parameter sources use today. Keep libpq; a Rust connect on the same libpq
    keeps coverage.
16. **cockroachdb.** As postgresql.
17. **yugabytedb.** As postgresql.
18. **greenplum.** As postgresql.
19. **firebird.** Materialized only, so no request reads it live.
20. **duckdb.** In process and read as Arrow; there is no wire protocol to replace.
21. **spark.** Spark Connect already answers in Arrow IPC, and the Rust crate is early.

## Out of scope

- Warehouses read as Arrow today: snowflake, bigquery, databricks, athena.
- File sources, sqlite included (`file_source`, SQLAlchemy `sqlite`).
- Sources reached only through a federation engine or the JDBC bridge: jdbc, hive (lake), iceberg,
  delta_lake, hive_s3, motherduck.
- Analytic stores read by their own HTTP adapters and materialized only: pinot, druid.
- APIs and SaaS sources.
- db2, monetdb, opengauss and vertica are landing-engine kinds with no source descriptor of their
  own.

## Open questions

- Fabric and Synapse: does Rust mint the Azure AD token, or does Python hand it over per
  connection? REQ-2415 has Rust own sign-in.
- Exasol: wait for sqlx-exasol to gain users, or write the client in this tree?
- PostgreSQL family: does "Rust owns its connections" apply where the execute already runs in Rust
  over libpq? If it does, connect through libpq from Rust to keep GSSAPI and the libpq parameters.
