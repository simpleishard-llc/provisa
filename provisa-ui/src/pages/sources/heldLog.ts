// Copyright (c) 2026 Kenneth Stott
// Canary: e1c4a7d3-58b2-4f96-8a0d-c73b92f1e604
//
// This source code is licensed under the Business Source License 1.1

// REQ-2451: the log a registered source holds -- a switch, the files its server writes it to or,
// for a log the source keeps as a table, a login of its own -- under `log` in the source's mapping
// (provisa/logs/settings.py). What the log is follows from the source's type.

import { requestFailed, serverMessage } from "../../i18n/serverMessage";
import { descriptorFields, mappingKeys, typesWithMappingKey } from "./descriptor";
import type { LogFieldsOf } from "./logs";

const KIND = "query";
const FILE_KEYS = ["glob", "format", "line_prefix"];
const API_BASE = import.meta.env.VITE_API_BASE || "";

/** What a source's form holds of its log: its fields; none for one never set. */
export interface WithHeldLog {
  log?: LogFieldsOf;
}

/** What the form is given for it. */
export interface OfHeldLog {
  /** Opens a source at the section that holds its log, in place of the form. */
  onOpenHolder: (sourceId: string) => void;
  /** Starts a new source of `type`, in place of the form. */
  onNewSource: (type: string) => void;
}

const trimmed = (value: string | undefined) => (value ?? "").trim();

/** The settings a source of `type` has for its log, by name; none where it keeps no log Provisa
 *  reads. */
function settings(type: string): string[] {
  const under = `log.${KIND}.`;
  return mappingKeys(type)
    .filter((name) => name.startsWith(under))
    .map((name) => name.slice(under.length));
}

const HOLDERS = typesWithMappingKey(`log.${KIND}.on`);

export const holdsLog = (type: string): boolean => HOLDERS.has(type);

/** Whether the log is files its server writes; else the source keeps it as a table. */
export const heldInFiles = (type: string): boolean => settings(type).includes("glob");

/** The formats the files may be in. */
export const heldFormats = (type: string): string[] =>
  descriptorFields(type, "mappingJson").find((f) => f.name === `log.${KIND}.format`)?.choices ?? [];

/** The type of source whose own log is files in `format`; none for a format of no such log. */
export const typeHoldingFormat = (format: string | undefined): string | undefined =>
  format ? [...HOLDERS].find((type) => heldFormats(type).includes(format)) : undefined;

/** What a login of the log's own holds: a user name, a password, and the type's own settings. */
export const heldLoginKeys = (type: string): string[] =>
  settings(type)
    .filter((name) => name.startsWith("credential."))
    .map((name) => name.slice("credential.".length));

export const heldLogOn = (log: LogFieldsOf): boolean => log.logs_on === "true";
export const hasOwnLogin = (log: LogFieldsOf): boolean => log.logs_own_login === "true";

/** The log's settings as the source's mapping holds them. */
function heldLogMapping(type: string, log: LogFieldsOf): Record<string, unknown> {
  const entry: Record<string, unknown> = { on: heldLogOn(log) };
  if (heldInFiles(type)) {
    for (const key of FILE_KEYS) {
      // As written: a prefix ends in the blank that keeps it apart from the message.
      const value = key === "line_prefix" ? log.logs_line_prefix : trimmed(log[`logs_${key}`]);
      if (value) entry[key] = value;
    }
  } else if (hasOwnLogin(log)) {
    entry.credential = Object.fromEntries(
      heldLoginKeys(type)
        .map((key) => [key, trimmed(log[`logs_${key}`])])
        .filter(([, value]) => value),
    );
  }
  return entry;
}

/** The mapping a source of `type` is saved with: what it held, and its log as the form has it;
 *  undefined for one that holds nothing. */
export function mappingWithHeldLog(
  type: string,
  stored: string | null,
  log: LogFieldsOf | undefined,
): string | undefined {
  const mapping = stored ? (JSON.parse(stored) as Record<string, unknown>) : {};
  if (log && Object.keys(log).length > 0) {
    mapping.log = {
      ...(mapping.log as Record<string, unknown> | undefined),
      [KIND]: heldLogMapping(type, log),
    };
  }
  return Object.keys(mapping).length > 0 ? JSON.stringify(mapping) : undefined;
}

/** The fields a registered source's mapping fills in; none for a log never set. */
export function heldLogFields(mappingJson: string | null | undefined): LogFieldsOf {
  const mapping = mappingJson ? (JSON.parse(mappingJson) as Record<string, unknown>) : {};
  const entry = (mapping.log as Record<string, Record<string, unknown>> | undefined)?.[KIND];
  if (!entry) return {};
  const login = entry.credential as Record<string, string> | undefined;
  const fields = (of: Record<string, unknown>, keys: string[]) =>
    Object.fromEntries(keys.filter((k) => of[k]).map((k) => [`logs_${k}`, of[k] as string]));
  return {
    logs_on: entry.on === true ? "true" : "",
    ...fields(entry, FILE_KEYS),
    ...(login && { logs_own_login: "true", ...fields(login, Object.keys(login)) }),
  };
}

/** How a log a source holds stands. */
export interface HeldLogStatus {
  kind: string;
  table_id: number;
  table: string;
  read_at: string | null;
  rows: number | null;
  error: string | null;
}

/** A log a Logs source reads that is of this source, and may be attached to it. */
export interface HeldLogOffer {
  logs_source: string;
  kind: string;
}

export async function fetchHeldLogs(
  source: string,
): Promise<{ logs: HeldLogStatus[]; offers: HeldLogOffer[] }> {
  const res = await fetch(`${API_BASE}/admin/logs/held?source=${encodeURIComponent(source)}`);
  const said = await res.json();
  if (!res.ok) throw new Error(serverMessage(said, requestFailed("fetchHeldLogs", res.status)));
  return said as { logs: HeldLogStatus[]; offers: HeldLogOffer[] };
}
