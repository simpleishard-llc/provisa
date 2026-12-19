// Copyright (c) 2026 Kenneth Stott
// Canary: 563354ee-99b2-434d-b70c-f1bec43bf6b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-18): a crawl starts from a URI on one of the crawl transports and
// follows links on the schemes it allows (provisa/reference_library/readers.py CRAWL_SCHEMES,
// FOLLOW_SCHEMES). onedrive://, sharepoint:// and gdrive:// sign in with a files source's own
// fields (provisa/reference_library/folders.py check_sign_in); ftp://, sftp:// and s3:// take
// their credentials from the server's environment, so the form asks for none.

import type { CrawlSignIn } from "../../api/referenceLibrary";

/** The schemes a crawl starts from, in the order the requirement names them. */
export const CRAWL_SCHEMES = [
  "file",
  "sharepoint",
  "ftp",
  "sftp",
  "onedrive",
  "gdrive",
  "s3",
  "s3a",
] as const;

/** The schemes a crawl's links may be followed on; s3a is s3, so it is not offered apart. */
export const FOLLOW_SCHEMES = [
  "file",
  "ftp",
  "sftp",
  "s3",
  "onedrive",
  "gdrive",
  "sharepoint",
  "http",
  "https",
] as const;

/** The deepest a crawl follows links (readers.MAX_DEPTH). */
export const MAX_DEPTH = 10;

/** How a crawl's start signs in: a Microsoft app registration, a Google sign-in, or none here. */
export type SignInKind = "microsoft" | "google" | null;

/** Why an address cannot start a crawl: the i18n key under referenceLibrary and its values. */
export interface UriRefusal {
  key: "uriNotUri" | "uriScheme" | "notInConnection";
  scheme?: string;
  folder?: string;
}

/** The scheme `uri` is on, lower case; null when it is not a URI. */
export function schemeOf(uri: string): string | null {
  const at = uri.trim().indexOf("://");
  return at > 0 ? uri.trim().slice(0, at).toLowerCase() : null;
}

/** Why `uri` cannot start a crawl, or null when it can (the server checks the rest). */
export function uriRefusal(uri: string): UriRefusal | null {
  const scheme = schemeOf(uri);
  if (scheme === null) return { key: "uriNotUri" };
  if (!(CRAWL_SCHEMES as readonly string[]).includes(scheme)) return { key: "uriScheme", scheme };
  return null;
}

/** How a crawl from `uri` signs in. */
export function signInKind(uri: string): SignInKind {
  const scheme = schemeOf(uri);
  if (scheme === "onedrive" || scheme === "sharepoint") return "microsoft";
  if (scheme === "gdrive") return "google";
  return null;
}

export const GDRIVE_SERVICE_ACCOUNT = "service_account";
export const GDRIVE_OAUTH = "oauth";

/** The sign-in fields as typed. */
export interface SignInFields {
  tenant: string;
  client: string;
  secret: string;
  gdriveAuth: typeof GDRIVE_SERVICE_ACCOUNT | typeof GDRIVE_OAUTH;
  key: string;
  subject: string;
  refresh: string;
}

export const NO_SIGN_IN: SignInFields = {
  tenant: "",
  client: "",
  secret: "",
  gdriveAuth: GDRIVE_SERVICE_ACCOUNT,
  key: "",
  subject: "",
  refresh: "",
};

/** The sign-in a crawl of `kind` is added with, or the i18n key of what is missing from it. */
export function crawlSignIn(
  kind: SignInKind,
  f: SignInFields,
): { signIn: CrawlSignIn | null } | { missing: string } {
  const v = (s: string) => s.trim();
  if (kind === null) return { signIn: null };
  if (kind === "microsoft") {
    if (!v(f.tenant) || !v(f.client) || !v(f.secret)) return { missing: "signInMicrosoftRequired" };
    return { signIn: { database: v(f.tenant), username: v(f.client), password: v(f.secret) } };
  }
  if (f.gdriveAuth === GDRIVE_SERVICE_ACCOUNT) {
    if (!v(f.key)) return { missing: "signInKeyRequired" };
    return {
      signIn: {
        password: v(f.key),
        mapping: {
          gdrive_auth: GDRIVE_SERVICE_ACCOUNT,
          ...(v(f.subject) ? { gdrive_subject: v(f.subject) } : {}),
        },
      },
    };
  }
  if (!v(f.client) || !v(f.secret) || !v(f.refresh)) return { missing: "signInOauthRequired" };
  return {
    signIn: {
      username: v(f.client),
      password: v(f.secret),
      mapping: { gdrive_auth: GDRIVE_OAUTH, refresh_token: v(f.refresh) },
    },
  };
}

/** Glob characters, as Python's glob.has_magic reads them. */
const GLOB = /[*?[]/;

/** The folder a saved files connection reads: its path up to the first segment holding a glob
 * character (provisa/file_source/files_glob.py split_source_path), with no trailing slash. */
export function connectionFolder(sourcePath: string): string {
  let prefix = "";
  let rest = sourcePath;
  const at = sourcePath.indexOf("://");
  if (at > 0) {
    prefix = sourcePath.slice(0, at + 3);
    rest = sourcePath.slice(at + 3);
  }
  const parts = rest.split("/");
  const first = parts.findIndex((part) => GLOB.test(part));
  const folder = first < 0 ? rest : parts.slice(0, first).join("/");
  return `${prefix}${folder}`.replace(/\/+$/, "");
}

/** The folder inside a saved connection that `address` names, as the path under the connection's
 * own folder the API takes (`root`): a path typed as is, or a full address inside the folder.
 * A full address outside it is refused with the folder it must be inside. */
export function rootInConnection(
  address: string,
  sourcePath: string,
): { root: string } | { refusal: UriRefusal } {
  const typed = address.trim();
  const folder = connectionFolder(sourcePath);
  const full = schemeOf(typed) !== null || typed.startsWith("/");
  if (!full) return { root: typed.replace(/^\/+|\/+$/g, "") };
  const local = folder.includes("://") ? folder : `file://${folder}`;
  const asUri = typed.includes("://") ? typed : `file://${typed}`;
  const trimmed = asUri.replace(/\/+$/, "");
  for (const base of new Set([folder, local])) {
    if (trimmed === base) return { root: "" };
    if (trimmed.startsWith(`${base}/`)) return { root: trimmed.slice(base.length + 1) };
  }
  return { refusal: { key: "notInConnection", folder } };
}
