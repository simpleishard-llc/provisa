// Copyright (c) 2026 Kenneth Stott
// Canary: 4428a9c1-20e1-48a2-923b-40eb0f0cb5ef
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996: a Logs source's setup -- the files it reads, by a path or a glob, and the format
// their records are in; a regular-expression format names its pattern and, for records that
// span lines, what a record's first line starts with. All of it rides in the source's mapping
// (provisa/logs/settings.py).
//
// REQ-2451: a source holds many logs, each its own table. The form holds each log as a set of
// fields; a source of one log holds them at its top, and one that lists its logs holds the list
// in one field, as JSON. A log is files, or, by its preset, a table a registered source keeps.

import { requestFailed, serverMessage } from "../../i18n/serverMessage";
import { mappingKey, whenChoices } from "./descriptor";

export const LOGS = "logs";

// REQ-2114: the mapping keys, and the format that takes a pattern, are the descriptor's
// (provisa/api/admin/source_types.py). The form holds each as `logs_<key>`.
const GLOB = mappingKey(LOGS, "glob");
const FORMAT = mappingKey(LOGS, "format");
const PATTERN = mappingKey(LOGS, "pattern");
const RECORD_START = mappingKey(LOGS, "record_start");
const field = (key: string) => `logs_${key}`;

/** The format that is a pattern the source states (the one its pattern is stated for). */
export const LOGS_REGEX = ((): string => {
  const [regex, ...others] = whenChoices(LOGS, "mappingJson", FORMAT);
  if (!regex || others.length) throw new Error("the logs descriptor states no one pattern format");
  return regex;
})();

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A format the server reads, as its catalog lists it. */
export interface LogFormat {
  name: string;
  group: string;
  /** The format is a pattern the source states (the regular expression). */
  pattern: boolean;
}

export interface LogsPreview {
  files: { path: string; bytes: number; modified: string }[];
  columns: { name: string; type: string }[];
  rows: Record<string, unknown>[];
}

/** The row's own columns, which every Logs table has before its format's. */
export const LOGS_OWN_COLUMNS = new Set([
  "_file_id",
  "_file_name",
  "_line_offset",
  "_entry",
  "_raw",
  "_parse_error",
  "_landed_at",
]);

/** A log the server knows by name: what it reads, and what it asks for. */
export interface LogPreset {
  name: string;
  /** The formats its files are in; none for a log a source keeps. */
  formats: string[];
  /** The type of the registered source that keeps it, or null for files. */
  source_type: string | null;
  /** What its own credential may hold beside a login. */
  credential: string[];
}

/** One log's fields, by `logs_<key>`. */
export type LogFieldsOf = Record<string, string>;

const LIST = field(mappingKey(LOGS, "logs"));
/** What a log's mapping holds that the form has no field for (a mapping of its own), kept. */
const KEPT = field("kept");
const CREDENTIAL = ["username", "password", "warehouse", "role"];

const trimmed = (value: string | undefined) => (value ?? "").trim();

/** Whether the log signs in with a login of its own. */
export const hasOwnLogin = (log: LogFieldsOf): boolean => log.logs_own_login === "true";

/** The source's logs when it lists them; null for a source of one log, written on its own. */
export function listedLogs(fields: LogFieldsOf): LogFieldsOf[] | null {
  return fields[LIST] ? (JSON.parse(fields[LIST]) as LogFieldsOf[]) : null;
}

export function withListedLogs(logs: LogFieldsOf[]): LogFieldsOf {
  return { [LIST]: JSON.stringify(logs) };
}

/** The fields still needed before the log can be saved. */
export function logMissing(log: LogFieldsOf, viaSource: boolean): string[] {
  const needed: string[] = [];
  if (viaSource) needed.push("logs_via");
  else {
    needed.push(field(GLOB));
    if (!log.logs_preset) needed.push(field(FORMAT));
    if (log[field(FORMAT)] === LOGS_REGEX) needed.push(field(PATTERN));
  }
  if (log.logs_preset) needed.push("logs_describes");
  if (viaSource && hasOwnLogin(log)) needed.push("logs_username", "logs_password");
  return needed.filter((key) => !trimmed(log[key]));
}

/** The fields still needed before a source of one log can be saved. */
export const logsMissing = (fields: LogFieldsOf): string[] =>
  logMissing(fields, Boolean(fields.logs_via));

/** One log's settings for what its fields say. */
export function logMapping(log: LogFieldsOf): Record<string, unknown> {
  const mapping: Record<string, unknown> = {
    ...(log[KEPT] ? (JSON.parse(log[KEPT]) as Record<string, unknown>) : {}),
  };
  const put = (key: string, value: string) => {
    if (value) mapping[key] = value;
  };
  put("name", trimmed(log.logs_name));
  put("preset", trimmed(log.logs_preset));
  put("describes", trimmed(log.logs_describes));
  if (log.logs_via) {
    mapping.via = log.logs_via;
    if (hasOwnLogin(log)) {
      mapping.credential = Object.fromEntries(
        CREDENTIAL.map((key) => [key, trimmed(log[field(key)])]).filter(([, value]) => value),
      );
    }
    return mapping;
  }
  mapping[GLOB] = trimmed(log[field(GLOB)]);
  if (log.logs_preset) put(FORMAT, trimmed(log[field(FORMAT)]));
  else mapping[FORMAT] = trimmed(log[field(FORMAT)]);
  // As written: a prefix ends in the blank that keeps it apart from the message.
  put("line_prefix", log.logs_line_prefix ?? "");
  if (mapping[FORMAT] === LOGS_REGEX) {
    mapping[PATTERN] = trimmed(log[field(PATTERN)]);
    put(RECORD_START, trimmed(log[field(RECORD_START)]));
  }
  return mapping;
}

/** The source's mapping for what the fields say. */
export function logsMapping(fields: LogFieldsOf): Record<string, unknown> {
  const logs = listedLogs(fields);
  return logs ? { [mappingKey(LOGS, "logs")]: logs.map(logMapping) } : logMapping(fields);
}

function logFields(mapping: Record<string, unknown>): LogFieldsOf {
  const own = Object.fromEntries(
    [GLOB, FORMAT, PATTERN, RECORD_START].map((key) => [
      field(key),
      (mapping[key] as string | undefined) ?? "",
    ]),
  );
  const rest = Object.fromEntries(
    ["name", "preset", "describes", "via", "line_prefix"]
      .filter((key) => mapping[key])
      .map((key) => [field(key), mapping[key] as string]),
  );
  const login = mapping.credential as Record<string, string> | undefined;
  const known = new Set([...Object.keys({ ...own, ...rest }), "logs_credential"]);
  const kept = Object.entries(mapping).filter(([key]) => !known.has(field(key)));
  return {
    ...own,
    ...rest,
    ...(login && {
      logs_own_login: "true",
      ...Object.fromEntries(Object.entries(login).map(([key, value]) => [field(key), value])),
    }),
    ...(kept.length > 0 && { [KEPT]: JSON.stringify(Object.fromEntries(kept)) }),
  };
}

/** The fields an existing source's mapping fills in. */
export function logsFieldsFromMapping(mappingJson: string): LogFieldsOf {
  const mapping = JSON.parse(mappingJson) as Record<string, unknown>;
  const listed = mapping[mappingKey(LOGS, "logs")] as Record<string, unknown>[] | undefined;
  return listed ? withListedLogs(listed.map(logFields)) : logFields(mapping);
}

async function answered<T>(res: Response, op: string): Promise<T> {
  const said = await res.json();
  if (!res.ok) throw new Error(serverMessage(said, requestFailed(op, res.status)));
  return said as T;
}

/** The formats and the presets a log may name. */
export async function fetchLogFormats(): Promise<{ formats: LogFormat[]; presets: LogPreset[] }> {
  return answered<{ formats: LogFormat[]; presets: LogPreset[] }>(
    await fetch(`${API_BASE}/admin/logs/formats`),
    "fetchLogFormats",
  );
}

/** What a log holds, read as the mapping says: refused by name where they may not be read. */
export async function previewLogs(mapping: Record<string, unknown>): Promise<LogsPreview> {
  return answered<LogsPreview>(
    await fetch(`${API_BASE}/admin/logs/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mapping }),
    }),
    "previewLogs",
  );
}
