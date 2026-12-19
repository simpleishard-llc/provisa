# Copyright (c) 2026 Kenneth Stott
# Canary: 3d9e6b1a-0f4c-4e27-8a5d-c71b2f9e4a63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""OneDrive, Google Drive and SharePoint as File Crawler transports (REQ-2280, REQ-2389).

Three fsspec filesystems, registered under ``onedrive://``, ``gdrive://`` and ``sharepoint://``, so
every place the
File Crawler lists, globs, stats or reads a remote path (``files_glob``, ``crawler``) reaches a
drive exactly as it reaches ``s3://`` or ``sftp://``. Each lists a folder and reads a file by
path. A library document's Markdown file is written back on its drive when the source's sign-in
may write it (REQ-2185, amended 2026-12-19): :meth:`_DriveFileSystem.write_refusal` says why it
may not, and :meth:`_DriveFileSystem.write_if_unchanged` writes it only while it is the version
its editor opened -- Graph's ``If-Match`` on the item's eTag, the Drive file's version checked
before ``files.update`` -- else :class:`DriveFileChanged`.

- ``onedrive://<user>/<folder>/<glob>``: the drive of ``<user>`` (a user principal name or object
  id) through the Microsoft Graph drive API, signed in as the SharePoint source signs in: an app
  registration's client credentials in the source's tenant (OneDrive for Business is a SharePoint
  drive). The app needs the Graph ``Files.Read.All`` application permission; a file is written
  back when it holds one of :data:`GRAPH_WRITE_ROLES`.
- ``gdrive://<folder id>/<folder>/<glob>``: the files under a Drive folder (or shared drive)
  through the Google Drive API, signed in as the Google Sheets source signs in: a service
  account, or a person's OAuth approval (a refresh token). A service account with domain-wide
  delegation acts as the Workspace user the source's ``mapping.gdrive_subject`` names and reads
  that user's Drive; with no subject it reads as itself, and owns no storage, so the folder must
  be shared with it. Files are read under the ``drive.readonly`` scope; a file is written back
  under the ``drive`` scope, when the sign-in is granted it and Drive says it may edit the file.
- ``sharepoint://<host>/sites/<site>/<library>/<folder>/<glob>`` (REQ-2389, amended 2026-12-18):
  a document library of a SharePoint site (``/teams/<site>`` too) through the Microsoft Graph
  drive API, signed in as ``onedrive://`` is. The library is found by its name among the site's
  drives.

A source's credentials are its own fields, secrets resolved (:func:`drive_storage_options`): the
filesystem is built with them for the one call, never cached across sources.
"""

# Requirements: REQ-2280, REQ-2389
from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote

import fsspec
import httpx
from fsspec.spec import AbstractFileSystem

from provisa.file_source.drive_operand import (
    _field,
    gdrive_sign_in,
    onedrive_sign_in,
)
from provisa.file_source.drive_schemes import GDRIVE, ONEDRIVE, SHAREPOINT, sign_in_scheme_of

GRAPH = "https://graph.microsoft.com/v1.0"
MICROSOFT_LOGIN = "https://login.microsoftonline.com"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
DRIVE_API = "https://www.googleapis.com/drive/v3"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"

#: The Microsoft Graph application permissions under which an app registration writes a drive's
#: files. ``Sites.Selected`` grants a site read or write by its own grant, which the token does not
#: say: a write it does not allow is refused by Graph at the save (:class:`DriveWriteRefused`).
GRAPH_WRITE_ROLES = frozenset(
    {
        "Files.ReadWrite.All",
        "Sites.ReadWrite.All",
        "Sites.Manage.All",
        "Sites.FullControl.All",
        "Sites.Selected",
    }
)

_FOLDER_MIME = "application/vnd.google-apps.folder"
_GOOGLE_NATIVE = "application/vnd.google-apps."
_DRIVE_FIELDS = "id,name,mimeType,size,modifiedTime,version"
_TIMEOUT = 30.0

Token = Callable[[], str]


class DriveNameAmbiguous(ValueError):
    """A Google Drive folder holding more than one item of the name a path segment gives."""

    def __init__(self, path: str, name: str) -> None:
        super().__init__(
            f"gdrive path {path!r}: the folder holds more than one item named {name!r}, so the "
            "path names no single file; rename one of them"
        )


class DriveFileChanged(Exception):
    """A drive's file whose version moved since its editor opened it: it was not written."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"{path!r} changed on its drive since it was opened; it was not written")


class DriveWriteRefused(PermissionError):
    """A drive's file the source's sign-in may not write: the reason it is read-only."""


class DriveFileNotReadable(ValueError):
    """A Google Docs, Sheets or Slides file: it has no bytes of its own to read as a file."""

    def __init__(self, path: str, mime: str) -> None:
        super().__init__(
            f"gdrive path {path!r} is a Google {mime.removeprefix(_GOOGLE_NATIVE)} file, which "
            "has no file content to read; save it as CSV or Excel in the folder, or register a "
            "Google Sheets source for a sheet"
        )


def _epoch(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


class _DriveFileSystem(AbstractFileSystem):
    """What the drives share: a filesystem over an HTTP API, signed in by ``token`` (called for
    each request; the token helpers hold a token until it lapses), sent through ``client``. It
    is opened for reading only; a file is written only by :meth:`write_if_unchanged`."""

    cachable = False  # built per source with its own credentials (module docstring)

    def __init__(self, *, token: Token, client: httpx.Client, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._token = token
        self._client = client

    def _get(self, url: str, path: str, **params: Any) -> httpx.Response:
        return self._send("GET", url, path, self._token, params=params or None)

    def _send(
        self,
        method: str,
        url: str,
        path: str,
        token: Token,
        *,
        headers: dict[str, str] | None = None,
        **kw: Any,
    ) -> httpx.Response:
        """One request signed by ``token``: a missing file is FileNotFoundError, a write the
        sign-in may not make :class:`DriveWriteRefused`, a precondition that failed
        :class:`DriveFileChanged`."""
        resp = self._client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {token()}", **(headers or {})},
            follow_redirects=True,
            **kw,
        )
        if resp.status_code == 404:
            raise FileNotFoundError(path)
        if resp.status_code == 412:
            raise DriveFileChanged(path)
        if method != "GET" and resp.status_code in (401, 403):
            raise DriveWriteRefused(
                f"{self.protocol}:// refused writing {path!r}: {_api_error(resp)}"
            )
        resp.raise_for_status()
        return resp

    def write_refusal(self, path: str) -> str | None:
        """Why the source's sign-in may not write the file at ``path``, or None when it may."""
        raise NotImplementedError

    def write_if_unchanged(self, path: str, data: bytes, info: dict) -> None:
        """Write ``data`` to the file at ``path`` if it is still the version ``info`` (what
        :meth:`info` gave of it) states, else :class:`DriveFileChanged` and nothing is written."""
        raise NotImplementedError

    def _path(self, path: str) -> str:
        """``path`` without its scheme: the filesystem's own name for it."""
        return cast(str, self._strip_protocol(path))

    def _open(
        self,
        path: str,
        mode: str = "rb",
        block_size: Any = None,
        autocommit: bool = True,
        cache_options: Any = None,
        **kwargs: Any,
    ) -> Any:  # a read-only in-memory file, not one of fsspec's buffered files
        if mode != "rb":
            raise PermissionError(
                f"{self.protocol}:// is read-only: cannot open {path!r} as {mode!r}"
            )
        return io.BytesIO(self.cat_file(path))

    def cat_file(
        self, path: str, start: int | None = None, end: int | None = None, **kw: Any
    ) -> bytes:
        data = self._content(self._path(path))
        return data[start:end]

    def _content(self, path: str) -> bytes:
        raise NotImplementedError

    def ls(self, path: str, detail: bool = True, **kwargs: Any) -> list[Any]:
        path = self._path(path)
        entry = self.info(path)
        entries = list(self._children(path)) if entry["type"] == "directory" else [entry]
        return entries if detail else [e["name"] for e in entries]

    def _children(self, path: str) -> Iterator[dict]:
        raise NotImplementedError


def _api_error(resp: httpx.Response) -> str:
    """A drive API's reason for refusing a request: its error message where it answered with
    one (Graph's ``error.message``, Drive's ``error.message``), else the status alone."""
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and error.get("message"):
        return f"HTTP {resp.status_code}: {error['message']}"
    return f"HTTP {resp.status_code}"


def _sign_in_refusal(scheme: str, sign_in: Token) -> str | None:
    """Why ``sign_in`` gives no token, said as a read-only reason; None when it gives one."""
    from provisa.api_source.caller import ApiCallError

    try:
        sign_in()
    except DriveWriteRefused as exc:
        return str(exc)
    except ApiCallError as exc:
        return f"{scheme}:// could not sign in to write: {exc}"
    return None


class OneDriveFileSystem(_DriveFileSystem):
    """``onedrive://<user>/<path>``: a user's drive through the Microsoft Graph drive API."""

    protocol = ONEDRIVE

    def _item_url(self, path: str) -> str:
        owner, _, rest = path.partition("/")
        if not owner:
            raise ValueError("onedrive:// path names no drive owner: onedrive://<user>/<folder>")
        base = f"{GRAPH}/users/{quote(owner, safe='')}/drive/root"
        return f"{base}:/{quote(rest)}:" if rest else base

    def _entry(self, parent: str, item: dict) -> dict:
        is_folder = "folder" in item
        return {
            "name": f"{parent}/{item['name']}" if parent else item["name"],
            "size": 0 if is_folder else int(item.get("size", 0)),
            "type": "directory" if is_folder else "file",
            "mtime": _epoch(item["lastModifiedDateTime"]),
            "eTag": item["eTag"],
        }

    def info(self, path: str, **kwargs: Any) -> dict:
        path = self._path(path)
        item = self._get(self._item_url(path), path).json()
        entry = self._entry("", item)
        entry["name"] = path
        return entry

    def _children(self, path: str) -> Iterator[dict]:
        url: str | None = f"{self._item_url(path)}/children"
        while url is not None:
            page = self._get(url, path).json()
            for item in page.get("value", []):
                yield self._entry(path, item)
            url = page.get("@odata.nextLink")

    def _content(self, path: str) -> bytes:
        return self._get(f"{self._item_url(path)}/content", path).content

    def write_refusal(self, path: str) -> str | None:
        """The app registration's sign-in writes when its token holds one of
        :data:`GRAPH_WRITE_ROLES`: Graph grants an app's permissions tenant-wide, as the token's
        ``roles`` claim lists them."""
        import jwt

        refused = _sign_in_refusal(cast(str, self.protocol), self._token)
        if refused is not None:
            return refused
        try:
            claims = jwt.decode(self._token(), options={"verify_signature": False})
        except jwt.PyJWTError as exc:
            return f"{self.protocol}:// gave a token whose permissions cannot be read: {exc}"
        # Entra ID leaves out the roles claim when the app holds no application permission.
        roles = set(claims["roles"]) if "roles" in claims else set()
        if roles & GRAPH_WRITE_ROLES:
            return None
        return (
            f"{self.protocol}:// is read with a read-only sign-in: its app registration holds "
            f"none of the Microsoft Graph application permissions that write files "
            f"({', '.join(sorted(GRAPH_WRITE_ROLES))})"
        )

    def write_if_unchanged(self, path: str, data: bytes, info: dict) -> None:
        """Graph's simple upload, sent with ``If-Match`` on the item's eTag: Graph refuses it
        (412) when the item changed since."""
        path = self._path(path)
        self._send(
            "PUT",
            f"{self._item_url(path)}/content",
            path,
            self._token,
            headers={"If-Match": info["eTag"], "Content-Type": "application/octet-stream"},
            content=data,
        )


#: The site collections a SharePoint site's path is under.
_SITE_KINDS = ("sites", "teams")


class SharePointFileSystem(OneDriveFileSystem):
    """``sharepoint://<host>/sites/<site>/<library>/<path>``: a SharePoint document library
    through the Microsoft Graph drive API (REQ-2389). The site is found by its host and path, the
    library by its name among the site's drives, once per filesystem."""

    protocol = SHAREPOINT

    def __init__(self, *, token: Token, client: httpx.Client, **kwargs: Any) -> None:
        super().__init__(token=token, client=client, **kwargs)
        self._drives: dict[tuple[str, str, str, str], str] = {}

    def _drive_id(self, host: str, kind: str, site: str, library: str, path: str) -> str:
        key = (host, kind, site, library)
        if key not in self._drives:
            site_url = f"{GRAPH}/sites/{quote(host, safe='')}:/{kind}/{quote(site, safe='')}"
            site_id = self._get(site_url, path).json()["id"]
            drives = self._get(f"{GRAPH}/sites/{quote(site_id, safe='')}/drives", path).json()
            found = [d["id"] for d in drives.get("value", []) if d.get("name") == library]
            if not found:
                raise FileNotFoundError(
                    f"sharepoint path {path!r}: the site {host}/{kind}/{site} has no document "
                    f"library named {library!r}"
                )
            self._drives[key] = found[0]
        return self._drives[key]

    def _item_url(self, path: str) -> str:
        parts = path.split("/")
        if len(parts) < 4 or parts[1] not in _SITE_KINDS or not all(parts[:4]):
            raise ValueError(
                f"sharepoint path {path!r} names no document library: "
                "sharepoint://<host>/sites/<site>/<library>/<folder>"
            )
        host, kind, site, library = parts[:4]
        rest = "/".join(parts[4:])
        drive = self._drive_id(host, kind, site, library, path)
        base = f"{GRAPH}/drives/{quote(drive, safe='')}/root"
        return f"{base}:/{quote(rest)}:" if rest else base


class GoogleDriveFileSystem(_DriveFileSystem):
    """``gdrive://<folder id>/<path>``: the files under a Drive folder through the Drive API.
    Drive addresses files by id, so each segment of the path is found by name in its folder."""

    protocol = GDRIVE

    def __init__(
        self, *, token: Token, write_token: Token, client: httpx.Client, **kwargs: Any
    ) -> None:
        """``write_token`` signs a write in under the ``drive`` scope; it raises
        :class:`DriveWriteRefused` when the sign-in is not granted that scope."""
        super().__init__(token=token, client=client, **kwargs)
        self._write_token = write_token

    def _file(
        self, file_id: str, path: str, fields: str = _DRIVE_FIELDS, token: Token | None = None
    ) -> dict:
        return self._send(
            "GET",
            f"{DRIVE_API}/files/{quote(file_id, safe='')}",
            path,
            self._token if token is None else token,
            params={"fields": fields, "supportsAllDrives": "true"},
        ).json()

    def _listing(self, parent_id: str, path: str, name: str | None = None) -> Iterator[dict]:
        query = f"'{parent_id}' in parents and trashed = false"
        if name is not None:
            escaped = name.replace("\\", "\\\\").replace("'", "\\'")
            query += f" and name = '{escaped}'"
        token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": query,
                "fields": f"nextPageToken,files({_DRIVE_FIELDS})",
                "pageSize": 1000,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if token is not None:
                params["pageToken"] = token
            page = self._get(f"{DRIVE_API}/files", path, **params).json()
            yield from page.get("files", [])
            token = page.get("nextPageToken")
            if token is None:
                return

    def _resolve(self, path: str) -> dict:
        root, _, rest = path.partition("/")
        if not root:
            raise ValueError("gdrive:// path names no folder: gdrive://<folder id>/<path>")
        item = self._file(root, path)
        for name in (seg for seg in rest.split("/") if seg):
            found = list(self._listing(item["id"], path, name))
            if not found:
                raise FileNotFoundError(path)
            if len(found) > 1:
                raise DriveNameAmbiguous(path, name)
            item = found[0]
        return item

    @staticmethod
    def _entry(name: str, item: dict) -> dict:
        is_folder = item["mimeType"] == _FOLDER_MIME
        return {
            "name": name,
            "size": 0 if is_folder else int(item.get("size", 0)),
            "type": "directory" if is_folder else "file",
            "mtime": _epoch(item["modifiedTime"]),
            "id": item["id"],
            "mimeType": item["mimeType"],
            "version": item["version"],
        }

    def info(self, path: str, **kwargs: Any) -> dict:
        path = self._path(path)
        return self._entry(path, self._resolve(path))

    def _children(self, path: str) -> Iterator[dict]:
        folder = self._resolve(path)
        for item in self._listing(folder["id"], path):
            yield self._entry(f"{path}/{item['name']}", item)

    def _content(self, path: str) -> bytes:
        item = self._resolve(path)
        if item["mimeType"].startswith(_GOOGLE_NATIVE):
            raise DriveFileNotReadable(path, item["mimeType"])
        return self._get(
            f"{DRIVE_API}/files/{quote(item['id'], safe='')}",
            path,
            alt="media",
            supportsAllDrives="true",
        ).content

    def write_refusal(self, path: str) -> str | None:
        """The sign-in writes when it is granted the ``drive`` scope and Drive says it may edit
        the file (``capabilities.canEdit``): a folder shared with it for reading only is not."""
        refused = _sign_in_refusal(cast(str, self.protocol), self._write_token)
        if refused is not None:
            return refused
        path = self._path(path)
        item = self._resolve(path)
        meta = self._file(item["id"], path, "capabilities/canEdit", self._write_token)
        if meta["capabilities"]["canEdit"]:
            return None
        return (
            f"{self.protocol}:// is read with a read-only sign-in: {path!r} is shared with it "
            "for reading only"
        )

    def write_if_unchanged(self, path: str, data: bytes, info: dict) -> None:
        """``files.update`` of the file's content, refused when its version or modification
        time moved from what ``info`` states. Drive takes no precondition on an update, so the
        file is read again just before it is written."""
        path = self._path(path)
        now = self._file(info["id"], path, "version,modifiedTime", self._write_token)
        if now["version"] != info["version"] or _epoch(now["modifiedTime"]) != info["mtime"]:
            raise DriveFileChanged(path)
        self._send(
            "PATCH",
            f"{DRIVE_UPLOAD_API}/files/{quote(info['id'], safe='')}",
            path,
            self._write_token,
            params={"uploadType": "media", "supportsAllDrives": "true"},
            headers={"Content-Type": "application/octet-stream"},
            content=data,
        )


def register() -> None:
    """Register the transports with fsspec, so ``fsspec.core.url_to_fs`` resolves them."""
    fsspec.register_implementation(ONEDRIVE, OneDriveFileSystem, clobber=True)
    fsspec.register_implementation(GDRIVE, GoogleDriveFileSystem, clobber=True)
    fsspec.register_implementation(SHAREPOINT, SharePointFileSystem, clobber=True)


register()


def _graph_token(source: Any, scheme: str) -> Token:
    from provisa.api_source.caller import _fetch_oauth2_token
    from provisa.core.auth_models import ApiAuthOAuth2ClientCredentials

    sign_in = onedrive_sign_in(source, scheme)
    auth = ApiAuthOAuth2ClientCredentials(
        client_id=sign_in["clientId"],
        client_secret=sign_in["clientSecret"],
        token_url=f"{MICROSOFT_LOGIN}/{quote(sign_in['tenantId'], safe='')}/oauth2/v2.0/token",
        scope=GRAPH_SCOPE,
    )
    return lambda: _fetch_oauth2_token(auth)


def _gdrive_token(source: Any, scope: str) -> Token:
    from provisa.api_source.oauth_grants import access_token, service_account_token
    from provisa.core.auth_models import ApiAuthGoogleServiceAccount, ApiAuthOAuth2RefreshToken

    sign_in = gdrive_sign_in(source)
    if "serviceAccountKey" in sign_in:
        key = sign_in["serviceAccountKey"]
        if "subject" in sign_in:
            # Domain-wide delegation: the token reads the Drive of the user the source names.
            delegated = ApiAuthGoogleServiceAccount(
                key=key, subject=sign_in["subject"], scopes=[scope]
            )
            return lambda: access_token(delegated)
        return lambda: service_account_token(key, [scope])
    auth = ApiAuthOAuth2RefreshToken(
        client_id=sign_in["clientId"],
        client_secret=sign_in["clientSecret"],
        refresh_token=sign_in["refreshToken"],
        token_url=GOOGLE_TOKEN_URL,
        scope=scope,
    )
    return lambda: access_token(auth)


def _gdrive_write_token(source: Any) -> Token:
    """The token a gdrive:// file is written with, under the ``drive`` scope. An issuer that
    refuses the scope -- a person who approved reading only, a domain that delegated reading
    only -- makes the sign-in read-only (:class:`DriveWriteRefused`)."""
    from provisa.api_source.oauth_grants import CredentialRefused

    token = _gdrive_token(source, DRIVE_SCOPE)

    def write_token() -> str:
        try:
            return token()
        except CredentialRefused as exc:
            raise DriveWriteRefused(
                f"{GDRIVE}:// is read with a read-only sign-in: it is not granted Drive's write "
                f"scope ({exc.reason})"
            ) from None

    return write_token


def drive_storage_options(source: Any) -> dict[str, Any]:
    """The fsspec storage options a files source's drive path (or a library crawl's, REQ-2389) is
    opened with: its sign-in and an HTTP client whose requests the organization's egress rules
    check (REQ-2006). Empty for a path in no drive, which needs none here."""
    from provisa.core.secrets import resolve_secrets
    from provisa.security import sandbox_egress

    scheme = sign_in_scheme_of(resolve_secrets(_field(source, "path") or ""))
    if scheme is None:
        return {}
    client = httpx.Client(timeout=_TIMEOUT, event_hooks=sandbox_egress.http_sync_event_hooks())
    if scheme == GDRIVE:
        return {
            "token": _gdrive_token(source, DRIVE_READONLY_SCOPE),
            "write_token": _gdrive_write_token(source),
            "client": client,
        }
    return {"token": _graph_token(source, scheme), "client": client}
