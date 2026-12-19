// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8b2d61-7a4e-4c19-b05d-9e6c1a7f2b48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2400 (amended 2026-12-18, a single URI field): a connection-string source's create form
// offers one URI field beside its detail fields. On blur the URI is read into the detail fields
// (host, port, username, password, database and the type's options) and the source's id is
// proposed from its database. One parser serves every form; each type states only its URI
// schemes and where the URI's parts go (URI_SPECS). A type with no standard URI has no entry and
// shows no URI field. A URI that cannot be read whole is refused with what is wrong; nothing of
// it is applied. A part the URI leaves out (its sign-in, its database) keeps what its field holds;
// a port it leaves out is the type's default.

import { descriptorFields, hintKey } from "./descriptor";
import { SOURCE_TYPES } from "./constants";
import type { SourceFormState } from "./SourceFormFields";

/** Where one path segment of a type's URI goes: the database field, or one of its hints. */
type PathTarget = "database" | { hint: string };

interface UriSpec {
  /** The schemes the type's URI is written with, its own first. */
  schemes: string[];
  /** Where each path segment goes, in order. */
  path: PathTarget[];
  /** The query options the type takes: option name to its hint. */
  options?: Record<string, string>;
  /** REQ-1985: the host is the whole connection string without its sign-in, and there is no
   * port (MongoDB, whose string may name several hosts and its own options). */
  wholeHost?: boolean;
  /** A type whose sign-in is one of its auth choices (held in its auth fields), not the form's
   * username and password. */
  signInAuthType?: string;
}

const PG = ["postgresql", "postgres"];
const MYSQL = ["mysql"];

/** Each type with a standard connection URI. */
const URI_SPECS: Record<string, UriSpec> = {
  postgresql: { schemes: PG, path: ["database"] },
  cockroachdb: { schemes: ["cockroachdb", ...PG], path: ["database"] },
  yugabytedb: { schemes: ["yugabytedb", ...PG], path: ["database"] },
  greenplum: { schemes: ["greenplum", ...PG], path: ["database"] },
  redshift: { schemes: ["redshift", ...PG], path: ["database"] },
  mysql: { schemes: MYSQL, path: ["database"] },
  mariadb: { schemes: ["mariadb", ...MYSQL], path: ["database"] },
  singlestore: { schemes: ["singlestoredb", "singlestore", ...MYSQL], path: ["database"] },
  tidb: { schemes: ["tidb", ...MYSQL], path: ["database"] },
  sqlserver: { schemes: ["sqlserver", "mssql"], path: ["database"] },
  oracle: { schemes: ["oracle"], path: ["database"] },
  saphana: { schemes: ["hana", "saphana"], path: ["database"] },
  hiveserver2: { schemes: ["hive2", "hive", "hiveserver2"], path: ["database"] },
  clickhouse: { schemes: ["clickhouse"], path: ["database"] },
  trino: { schemes: ["trino", "presto"], path: ["database"] },
  redis: { schemes: ["redis"], path: ["database"] },
  mongodb: { schemes: ["mongodb", "mongodb+srv"], path: ["database"], wholeHost: true },
  snowflake: {
    schemes: ["snowflake"],
    path: ["database", { hint: "schema" }],
    options: { warehouse: "warehouse", role: "role" },
    signInAuthType: "password",
  },
};

/** The input fields a type is given, by name (the server's descriptor). */
const inputNames = (type: string): Set<string> =>
  new Set(descriptorFields(type, "input").map((f) => f.name));

// Each spec is held to the descriptor at load: a field or hint it names that the type does not
// take is refused by name.
for (const [type, spec] of Object.entries(URI_SPECS)) {
  const names = inputNames(type);
  if (!names.has("host")) throw new Error(`source type ${type} has no input field host`);
  for (const target of spec.path) {
    if (target === "database" && !names.has("database")) {
      throw new Error(`source type ${type} has no input field database`);
    }
    if (target !== "database") hintKey(type, target.hint);
  }
  for (const hint of Object.values(spec.options ?? {})) hintKey(type, hint);
}

/** Whether a type's create form shows the URI field. */
export const hasSourceUri = (type: string): boolean => type in URI_SPECS;

/** An example URI of the type, its own scheme first, for the field's placeholder. */
export function sourceUriExample(type: string): string {
  const spec = URI_SPECS[type];
  const tail = spec.path.length > 1 ? "/database/schema" : "/database";
  const port = inputNames(type).has("port") && !spec.wholeHost ? `:${defaultPort(type)}` : "";
  return `${spec.schemes[0]}://user:password@host${port}${tail}`;
}

/** The type's port where its URI leaves it out. */
function defaultPort(type: string): number {
  const offer = SOURCE_TYPES.find((s) => s.value === type);
  if (!offer) throw new Error(`source type ${type} is not in the picker`);
  return offer.defaultPort;
}

function labelOf(type: string): string {
  const offer = SOURCE_TYPES.find((s) => s.value === type);
  if (!offer) throw new Error(`source type ${type} is not in the picker`);
  return offer.label;
}

/** What a URI sets in the create form. */
export interface SourceUriPatch {
  form: Partial<SourceFormState>;
  /** Hints and sign-in the type holds in its auth fields; merged over the form's. */
  authFields: Record<string, string>;
  /** The auth choice the URI's sign-in is, for a type whose sign-in is one. */
  authType?: string;
  /** The id the source is proposed under: its database (else its host), as a free source id. */
  id: string;
}

/** Why a URI is refused: a message key under sourceFormFields and its values. */
export interface SourceUriRefusal {
  key: string;
  values: Record<string, string>;
}

export type SourceUriResult = { patch: SourceUriPatch } | { refused: SourceUriRefusal };

const refuse = (key: string, values: Record<string, string> = {}): SourceUriResult => ({
  refused: { key, values },
});

/** A source id from a name: the source id's rule (a letter, then letters, digits, _ and -). */
export function idFrom(name: string): string {
  const safe = name.replace(/[^a-zA-Z0-9_-]+/g, "-").replace(/^[^a-zA-Z]+/, "");
  return safe.replace(/-+$/, "");
}

/** An id no source has yet: the name, else the name with the first free -2, -3, ... */
export function freeSourceId(name: string, taken: ReadonlySet<string>): string {
  if (!taken.has(name)) return name;
  for (let n = 2; ; n++) {
    const candidate = `${name}-${n}`;
    if (!taken.has(candidate)) return candidate;
  }
}

/** A URI part's escapes read, or null when an escape is malformed. */
function decoded(part: string): string | null {
  try {
    return decodeURIComponent(part);
  } catch {
    return null;
  }
}

/** Reads `text` as a URI of `type` into the create form, or refuses it whole with the reason.
 * `taken` is the ids of the sources there are. */
export function parseSourceUri(
  type: string,
  text: string,
  taken: ReadonlySet<string>,
): SourceUriResult {
  const spec = URI_SPECS[type];
  if (!spec) throw new Error(`source type ${type} has no URI`);
  const label = labelOf(type);
  const schemes = spec.schemes.map((s) => `${s}://`).join(", ");
  const trimmed = text.trim().replace(/^jdbc:/i, "");
  const head = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\//.exec(trimmed);
  if (!head) return refuse("uriNotUri", { type: label, schemes });
  const scheme = head[1].toLowerCase();
  // A driver suffix (postgresql+psycopg) is read past; a scheme that is the type's own with a
  // suffix (mongodb+srv) is kept whole.
  if (!spec.schemes.includes(scheme) && !spec.schemes.includes(scheme.split("+")[0])) {
    return refuse("uriScheme", { scheme: `${head[1]}://`, type: label, schemes });
  }
  const rest = trimmed.slice(head[0].length);
  // The authority ends at the first /, ? or #; its sign-in at its last @.
  const authorityEnd = rest.search(/[/?#]/);
  const authority = authorityEnd < 0 ? rest : rest.slice(0, authorityEnd);
  const tail = authorityEnd < 0 ? "" : rest.slice(authorityEnd);
  const at = authority.lastIndexOf("@");
  const userInfo = at < 0 ? "" : authority.slice(0, at);
  const hostPort = at < 0 ? authority : authority.slice(at + 1);
  if (!hostPort) return refuse("uriNoHost");
  const colon = userInfo.indexOf(":");
  const username = decoded(colon < 0 ? userInfo : userInfo.slice(0, colon));
  const password = decoded(colon < 0 ? "" : userInfo.slice(colon + 1));
  if (username === null || password === null) return refuse("uriEscape");

  const hashAt = tail.indexOf("#");
  if (hashAt >= 0) return refuse("uriFragment", { fragment: tail.slice(hashAt) });
  const queryAt = tail.indexOf("?");
  const pathText = queryAt < 0 ? tail : tail.slice(0, queryAt);
  const queryText = queryAt < 0 ? "" : tail.slice(queryAt + 1);
  const segments: string[] = [];
  for (const raw of pathText.split("/").filter((s) => s !== "")) {
    const segment = decoded(raw);
    if (segment === null) return refuse("uriEscape");
    segments.push(segment);
  }
  if (segments.length > spec.path.length) {
    return refuse("uriPathExtra", {
      type: label,
      extra: segments.slice(spec.path.length).join("/"),
    });
  }

  const names = inputNames(type);
  const form: Partial<SourceFormState> = {};
  const authFields: Record<string, string> = {};
  let database = "";
  // The URI sets what it states: a part it leaves out keeps what the field holds.
  segments.forEach((value, i) => {
    const target = spec.path[i];
    if (target === "database") {
      database = value;
      form.database = value;
    } else {
      authFields[hintKey(type, target.hint)] = value;
    }
  });

  if (spec.wholeHost) {
    // REQ-1985: the whole string, its sign-in kept in the username and password fields.
    const query = queryText ? `?${queryText}` : "";
    form.host = `${head[1]}://${hostPort}${pathText}${query}`;
    form.port = 0;
  } else {
    const options = spec.options ?? {};
    for (const pair of queryText.split("&").filter((p) => p !== "")) {
      const eq = pair.indexOf("=");
      const name = decoded(eq < 0 ? pair : pair.slice(0, eq));
      const value = decoded(eq < 0 ? "" : pair.slice(eq + 1));
      if (name === null || value === null) return refuse("uriEscape");
      if (!(name in options)) {
        const taken = Object.keys(options);
        return taken.length
          ? refuse("uriOption", { type: label, option: name, options: taken.join(", ") })
          : refuse("uriNoOptions", { type: label, option: name });
      }
      authFields[hintKey(type, options[name])] = value;
    }
    const bracket = /^\[([^\]]+)\](?::(.*))?$/.exec(hostPort);
    const lastColon = hostPort.lastIndexOf(":");
    const host = bracket ? bracket[1] : lastColon < 0 ? hostPort : hostPort.slice(0, lastColon);
    const portText = bracket
      ? (bracket[2] ?? "")
      : lastColon < 0
        ? ""
        : hostPort.slice(lastColon + 1);
    if (!host) return refuse("uriNoHost");
    form.host = host;
    if (names.has("port")) {
      if (portText === "") form.port = defaultPort(type);
      else {
        const port = /^\d+$/.test(portText) ? Number(portText) : NaN;
        if (!(port >= 1 && port <= 65535)) return refuse("uriPort", { port: portText });
        form.port = port;
      }
    } else if (portText !== "") {
      return refuse("uriNoPort", { type: label, port: portText });
    }
  }

  let authType: string | undefined;
  if (userInfo) {
    if (spec.signInAuthType) {
      authType = spec.signInAuthType;
      authFields.username = username;
      authFields.password = password;
    } else {
      if (!names.has("username") && username) return refuse("uriNoSignIn", { type: label });
      if (!names.has("password") && password) return refuse("uriNoSignIn", { type: label });
      form.username = username;
      form.password = password;
    }
  }

  const hostName = (form.host ?? "").replace(/^[a-z+]+:\/\//i, "").split(/[.:,/]/)[0];
  const base = idFrom(database) || idFrom(hostName) || type;
  return { patch: { form, authFields, authType, id: freeSourceId(base, taken) } };
}
