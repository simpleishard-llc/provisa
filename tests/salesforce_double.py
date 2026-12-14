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
pgwire-salesforce server and the real trino-salesforce plugin both read it."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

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


def _answer(path: str) -> dict | None:
    if _LIST.match(path):
        return {"sobjects": [{"name": n, "label": n, "queryable": True} for n in SOBJECTS]}
    described = _DESCRIBE.match(path)
    if described and described[1] in SOBJECTS:
        return _describe(described[1])
    if _QUERY.match(path):
        return {"totalSize": 0, "done": True, "records": []}
    return None


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        answer = _answer(urlsplit(self.path).path)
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
