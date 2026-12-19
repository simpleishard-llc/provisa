# Copyright (c) 2026 Kenneth Stott
# Canary: 6c0b2f4e-8a1d-4f7e-9b3a-5d2e71c4a910
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Release review 10 of what an audit row and a log line keep of a SQL statement (REQ-2087, amended
2026-12-15: whatever the value, everywhere; every dialect's forms; log lines read SQL too, with one
reader for statements, log lines and spans; an unclosed literal hides to the end everywhere; hiding
costs time in proportion to the statement's length). Every value here is made up and none is held:
a statement that sets a credential is the first time the server sees it."""

# Requirements: REQ-2087

from __future__ import annotations

import gc
import time

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Zq7reviewTen"
SHORT = "q7z"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _kept(sql: str) -> str:
    return redaction.redact_statement(sql, "acme", "sql")


def _every_reading(sql: str) -> list[str]:
    """The statement as an audit row keeps it, and as a log line, an error or a span carries it."""
    return [_kept(sql), redaction.redact(sql, "acme"), redaction.client_redact(sql, "acme")]


def _timed(texts: list[str]) -> list[float]:
    """The CPU time this thread spends hiding each text: the work done, not the wall clock, which
    counts the time other workers and processes on a loaded runner take from it (review 15's
    doubling check failed in Unit run 50422645674 on a load spike). A first, short text compiles
    the patterns, so the first measured text pays no setup."""
    took = []
    _kept(texts[0][:1_000])
    redaction.redact(texts[0][:1_000], "acme")
    gc.collect()
    gc.freeze()
    try:
        for text in texts:
            start = time.thread_time()
            _kept(text)
            redaction.redact(text, "acme")
            took.append(time.thread_time() - start)
    finally:
        gc.unfreeze()
    return took


# High: a time cost that grows with the square of the statement's length. Each literal joined to a
# value (``|| 'b'`` after a join, MySQL's adjacent ``'b'``) copies the list of spans read so far.


@pytest.mark.parametrize(
    "build",
    [
        lambda n: "x password = 'a'" + " || 'b'" * n,
        lambda n: "SET PASSWORD = 'a' " + "'b' " * n,
        lambda n: "ALTER USER u IDENTIFIED BY 'a' " + "'b' " * n,
    ],
    ids=["concatenated", "mysql_adjacent_set_password", "mysql_adjacent_identified"],
)
def test_joined_literals_cost_time_in_proportion(build):
    """320 kB of ``'b' `` after SET PASSWORD took 8.5 s; 160 kB took 2.2 s."""
    took = _timed([build(20_000), build(40_000)])
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took


# High: a DO block's body written as a plain or E string (``DO 'BEGIN ... END'``) is SQL Postgres
# runs, exactly as a dollar-quoted one is. The amendment names statements inside DO bodies.


@pytest.mark.parametrize(
    "sql",
    [
        f"DO 'BEGIN ALTER ROLE bob PASSWORD {TYPED}; END'",
        f"DO E'BEGIN ALTER ROLE bob PASSWORD {TYPED}; END'",
        f"DO 'BEGIN EXECUTE ''ALTER ROLE bob PASSWORD {TYPED}''; END'",
        f"DO LANGUAGE plpgsql 'BEGIN ALTER ROLE bob PASSWORD {TYPED}; END'",
    ],
)
def test_a_do_body_in_a_plain_literal_is_read_as_sql(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# High: a backslash-escaped quote inside the value (MySQL's CHANGE MASTER, Snowflake's CREATE USER,
# Spark's OPTIONS all read ``\'`` as a quote). The log line hides the whole value; the kept
# statement hides only what comes before the backslash, so the two readers disagree.


@pytest.mark.parametrize(
    "sql",
    [
        f"CHANGE MASTER TO MASTER_PASSWORD='ab\\'{TYPED}', MASTER_HOST='h'",
        f"CREATE USER u PASSWORD = 'ab\\'{TYPED}' LOGIN_NAME = 'u'",
        f"CREATE TABLE t USING jdbc OPTIONS (password 'ab\\'{TYPED}')",
    ],
)
def test_a_backslash_escaped_quote_in_a_password_hides_the_whole_value(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# High: MySQL reads ``"a\"b"`` as one string. After IDENTIFIED BY and SET PASSWORD the kept
# statement stops the value at the escaped double quote and keeps the rest.


@pytest.mark.parametrize(
    "sql",
    [
        f'CREATE USER u IDENTIFIED BY "a\\"{TYPED}"',
        f'SET PASSWORD = "a\\"{TYPED}"',
        f'SET PASSWORD FOR u = "a\\"{TYPED}"',
    ],
)
def test_a_mysql_double_quoted_password_with_an_escaped_quote_is_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# High: a log line's own words before the SQL hold an apostrophe. The apostrophe opens a literal
# that never closes, so the reader stops there and the bare role password after it is kept.


@pytest.mark.parametrize(
    "line",
    [
        f"can't execute ALTER ROLE bob PASSWORD {TYPED}",
        f"user's statement: CREATE USER bob WITH PASSWORD {TYPED}",
    ],
)
def test_a_bare_role_password_after_an_apostrophe_in_a_log_line_is_hidden(line):
    for out in (redaction.redact(line, "acme"), redaction.client_redact(line, "acme")):
        assert TYPED not in out, out


# High: whatever its length. A short password inside a connection string or an address in a
# literal is kept; in an address the user is hidden in its place.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT dblink_connect('host=h password={SHORT}')",
        f"ATTACH 'host=h password={SHORT}' AS p (TYPE postgres)",
        f"SELECT * FROM postgres_scan('host=h user=u password={SHORT}', 'public', 't')",
        f"ATTACH 'postgres://u:{SHORT}@h/db' AS p (TYPE postgres)",
        f"SELECT * FROM OPENROWSET('SQLNCLI', 'Server=s;Uid=u;Pwd={SHORT};', 'select 1')",
        f"CREATE SECRET s (TYPE azure, CONNECTION_STRING 'AccountName=a;AccountKey={SHORT}')",
    ],
)
def test_a_short_password_in_a_literal_connection_string_is_hidden(sql):
    for out in _every_reading(sql):
        assert SHORT not in out, out


# Medium: Postgres's ALTER ROLE, ALTER DATABASE and ALTER SYSTEM take ``SET name TO value`` as SET
# does; the amendment hides the value after TO of a setting that names a credential.


@pytest.mark.parametrize(
    "sql",
    [
        f"ALTER ROLE bob SET app.api_key TO '{TYPED}'",
        f"ALTER DATABASE d SET app.token TO '{TYPED}'",
        f"ALTER SYSTEM SET app.secret TO '{TYPED}'",
    ],
)
def test_a_credential_setting_after_alter_set_to_is_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Medium: a setting or option key names a credential in a part that is not its last (Hadoop's
# ABFS keys end in the account's host), or is written as a string literal with no = (Spark's
# OPTIONS ('password' 'x')).


@pytest.mark.parametrize(
    "sql",
    [
        f"SET spark.hadoop.fs.azure.account.key.acct.dfs.core.windows.net = '{TYPED}'",
        f"SET spark.hadoop.fs.azure.account.key.acct.dfs.core.windows.net={TYPED}",
        f"SET fs.azure.account.oauth2.client.secret.acct.dfs.core.windows.net = '{TYPED}'",
        f"CREATE TABLE t USING jdbc OPTIONS ('password' '{TYPED}', url 'jdbc:x')",
    ],
)
def test_a_spark_credential_key_is_read(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Medium: Trino catalog properties that hold a credential: Provisa itself writes the base64 key
# file into bigquery.credentials-key (provisa/federation/trino_connectors.py).


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE CATALOG bq USING bigquery WITH (\"bigquery.credentials-key\" = '{TYPED}')",
        f"CREATE CATALOG h USING hive WITH (\"hive.gcs.json-key\" = '{TYPED}')",
        "CREATE CATALOG ic USING iceberg WITH "
        f"(\"iceberg.rest-catalog.oauth2.credential\" = 'client:{TYPED}')",
    ],
)
def test_a_trino_catalog_credential_property_is_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out


# Low: a CREATE SECRET value concatenated (``SECRET 'a' || 'b'``) keeps every part after the first;
# an option key written as a U& name (``U&"pass\0077ord"`` is password); ClickHouse's s3() secret
# and remote() password where the database and table are names.


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE SECRET s (TYPE s3, SECRET 'a' || '{TYPED}')",
        f"CREATE SERVER s FOREIGN DATA WRAPPER postgres_fdw OPTIONS (U&\"pass\\0077ord\" '{TYPED}')",
        "SELECT * FROM s3('https://b.s3.amazonaws.com/x.csv', 'AKIAIOSFODNN7EXAMPLE', "
        f"'{TYPED}', 'CSV')",
        f"SELECT * FROM remote('h:9000', db.t, 'u', '{TYPED}')",
        f"SELECT * FROM remote('h:9000', db, t, 'u', '{TYPED}')",
    ],
)
def test_other_credential_forms_are_hidden(sql):
    for out in _every_reading(sql):
        assert TYPED not in out, out
