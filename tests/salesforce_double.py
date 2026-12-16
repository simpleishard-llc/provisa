# Copyright (c) 2026 Kenneth Stott
# Canary: b1d9a22a-8586-444d-b8cd-01ef740bfe63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in Salesforce org (REQ-1946): the REST calls both Salesforce connectors read an org
through, answered over HTTP. An access-token source's ``instance_url`` names it, and the real
pgwire-salesforce server and the real trino-salesforce plugin both read it. Its query call answers
the SOQL both send (:func:`_records`)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

#: Each sObject of the org and its fields, named and typed as Salesforce describes them.
SOBJECTS: dict[str, dict[str, str]] = {
    "Account": {
        "Id": "id",
        "Name": "string",
        "Description": "textarea",
        "Description__c": "textarea",
        "Notes__c": "textarea",
    },
    "Case": {
        "Id": "id",
        "CaseNumber": "string",
        "Subject": "string",
        "Description": "textarea",
        "Resolution__c": "textarea",
    },
    "Task": {"Id": "id", "Status": "picklist", "Subject": "combobox", "Description": "textarea"},
    "Event": {"Id": "id", "Location": "string", "Subject": "combobox", "Description": "textarea"},
    "EmailMessage": {
        "Id": "id",
        "FromAddress": "email",
        "Subject": "string",
        "TextBody": "textarea",
        "HtmlBody": "textarea",
    },
    "CaseComment": {"Id": "id", "ParentId": "reference", "CommentBody": "textarea"},
    "FeedItem": {"Id": "id", "Title": "string", "Body": "textarea"},
    "FeedComment": {"Id": "id", "FeedItemId": "reference", "CommentBody": "textarea"},
    "ContentNote": {"Id": "id", "Title": "string", "TextPreview": "string"},
    "Visit__c": {
        "Id": "id",
        "Name": "string",
        "Subject__c": "string",
        "Description__c": "textarea",
    },
}

#: The fields registering each sObject tags as prose (REQ-1946, amended 2026-12-12); an sObject
#: not here has none.
PROSE: dict[str, set[str]] = {
    "Account": {"Description"},
    "Case": {"Subject", "Description"},
    "Task": {"Subject", "Description"},
    "Event": {"Subject", "Description"},
    "EmailMessage": {"Subject", "TextBody"},
    "CaseComment": {"CommentBody"},
    "FeedItem": {"Body"},
    "FeedComment": {"CommentBody"},
}

#: The org's records, by sObject; one not here has none.
RECORDS: dict[str, list[dict[str, str]]] = {
    "CaseComment": [
        {
            "Id": "00a000000000001AAA",
            "ParentId": "500000000000001AAA",
            "CommentBody": "The courier never came",
        },
        {
            "Id": "00a000000000002AAA",
            "ParentId": "500000000000002AAA",
            "CommentBody": "Please send the invoice again",
        },
    ],
}

_LENGTHS = {"id": 18, "reference": 18, "textarea": 32000}
_DESCRIBE = re.compile(r"^/services/data/[^/]+/sobjects/([^/]+)/describe$")
_LIST = re.compile(r"^/services/data/[^/]+/sobjects/?$")
_QUERY = re.compile(r"^/services/data/[^/]+/query/?$")


def _describe(sobject: str) -> dict:
    return {
        "name": sobject,
        "label": sobject,
        "queryable": True,
        "fields": [
            {
                "name": name,
                "label": name,
                "type": kind,
                "length": _LENGTHS.get(kind, 255),
                "nillable": name != "Id",
                "createable": name != "Id",
                "updateable": name != "Id",
            }
            for name, kind in SOBJECTS[sobject].items()
        ],
    }


_SOQL = re.compile(r"^SELECT (?P<fields>.+?) FROM (?P<sobject>\w+)(?P<rest>.*)$", re.DOTALL)


def _records(soql: str) -> list[dict]:
    """The records ``soql`` selects. Both connectors send one sObject's fields with comparisons,
    an order and a limit: that much of SOQL is SQL but for its null, so SQLite runs it. A field
    the org does not have is an error, as it is to Salesforce."""
    asked = _SOQL.match(soql)
    assert asked is not None, soql
    sobject = asked["sobject"]
    fields = [name.strip() for name in asked["fields"].split(",")]
    rest = asked["rest"].replace("!= null", "IS NOT NULL").replace("= null", "IS NULL")
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f'CREATE TABLE "{sobject}" ({", ".join(SOBJECTS[sobject])})')
        for record in RECORDS.get(sobject, []):
            row = [record.get(name) for name in SOBJECTS[sobject]]
            db.execute(f'INSERT INTO "{sobject}" VALUES ({", ".join("?" * len(row))})', row)
        rows = db.execute(f'SELECT {", ".join(fields)} FROM "{sobject}"{rest}').fetchall()
    return [
        {"attributes": {"type": sobject}, **dict(zip(fields, row, strict=True))} for row in rows
    ]


def _answer(path: str, query: str) -> dict | None:
    if _LIST.match(path):
        return {"sobjects": [{"name": n, "label": n, "queryable": True} for n in SOBJECTS]}
    described = _DESCRIBE.match(path)
    if described and described[1] in SOBJECTS:
        return _describe(described[1])
    if _QUERY.match(path):
        records = _records(parse_qs(query)["q"][0])
        return {"totalSize": len(records), "done": True, "records": records}
    return None


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        asked = urlsplit(self.path)
        answer = _answer(asked.path, asked.query)
        body = json.dumps(answer if answer is not None else [{"errorCode": "NOT_FOUND"}]).encode()
        self.send_response(200 if answer is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
        return None


@contextmanager
def serving(host: str = "127.0.0.1") -> Iterator[int]:
    """The org served on ``host``; yields its port."""
    server = ThreadingHTTPServer((host, 0), _Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
