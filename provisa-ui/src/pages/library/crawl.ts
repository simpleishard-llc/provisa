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

/** Why a URI cannot start a crawl: the i18n key under referenceLibrary and its values. */
export interface UriRefusal {
  key: "uriNotUri" | "uriScheme";
  scheme?: string;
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
