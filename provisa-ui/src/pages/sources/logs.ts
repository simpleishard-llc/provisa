// Copyright (c) 2026 Kenneth Stott
// Canary: 4428a9c1-20e1-48a2-923b-40eb0f0cb5ef
//
// This source code is licensed under the Business Source License 1.1

// REQ-1996: a Logs source's setup -- the files it reads, by a path or a glob, and the format
// their records are in; a regular-expression format names its pattern and, for records that
// span lines, what a record's first line starts with. All of it rides in the source's mapping
// (provisa/logs/settings.py).
//
// REQ-2451: a Logs source holds one log, read from files. The log of a registered source is that
// source's own: a switch and its few settings in that source's form (heldLog.ts).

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
  /** The type of source whose log it is. */
  source_type: string;
  /** Whether it is files; else the source keeps it as a table. */
  files: boolean;
  /** What its own credential may hold beside a login. */
  credential: string[];
}

/** One log's fields, by `logs_<key>`. */
export type LogFieldsOf = Record<string, string>;

/** What a log's mapping holds that the form has no field for (a mapping of its own), kept. */
const KEPT = field("kept");

const trimmed = (value: string | undefined) => (value ?? "").trim();

/** The fields still needed before the log can be saved. */
export function logsMissing(log: LogFieldsOf): string[] {
  const needed = [field(GLOB)];
  if (log.logs_preset) needed.push("logs_describes");
  else needed.push(field(FORMAT));
  if (log[field(FORMAT)] === LOGS_REGEX) needed.push(field(PATTERN));
  return needed.filter((key) => !trimmed(log[key]));
}

/** The source's mapping for what the fields say. */
export function logsMapping(log: LogFieldsOf): Record<string, unknown> {
  const mapping: Record<string, unknown> = {
    ...(log[KEPT] ? (JSON.parse(log[KEPT]) as Record<string, unknown>) : {}),
  };
  const put = (key: string, value: string) => {
    if (value) mapping[key] = value;
  };
  put("preset", trimmed(log.logs_preset));
  put("describes", trimmed(log.logs_describes));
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

/** The fields an existing source's mapping fills in. */
export function logsFieldsFromMapping(mappingJson: string): LogFieldsOf {
  const mapping = JSON.parse(mappingJson) as Record<string, unknown>;
  const own = Object.fromEntries(
    [GLOB, FORMAT, PATTERN, RECORD_START].map((key) => [
      field(key),
      (mapping[key] as string | undefined) ?? "",
    ]),
  );
  const rest = Object.fromEntries(
    ["preset", "describes", "line_prefix"]
      .filter((key) => mapping[key])
      .map((key) => [field(key), mapping[key] as string]),
  );
  const known = new Set(Object.keys({ ...own, ...rest }));
  const kept = Object.entries(mapping).filter(([key]) => !known.has(field(key)));
  return {
    ...own,
    ...rest,
    ...(kept.length > 0 && { [KEPT]: JSON.stringify(Object.fromEntries(kept)) }),
  };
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
