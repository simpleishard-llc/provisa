// Copyright (c) 2026 Kenneth Stott
// Canary: 1c8b47d0-3e5a-4f92-b6c1-7a0d95e2f318
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { requestFailed } from "../i18n/serverMessage";
import type { ProseReason, TextProposal } from "./admin";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

// --- Interactive Hasura v2 / DDN import (REQ-1483) ---
//
// Two calls, because the import is an approval flow: preview converts and returns what the
// conversion produced, apply loads the YAML the administrator approved. The server keeps nothing
// between them — what apply receives is exactly what was reviewed, including any hand edits.

/** The products a project can be migrated from (REQ-1483); a later one is one more entry. */
export const MIGRATION_TYPES = ["hasura_v2", "ddn"] as const;
export type MigrationType = (typeof MIGRATION_TYPES)[number];

export interface ImportSummary {
  sources: number;
  domains: number;
  tables: number;
  columns: number;
  roles: number;
  relationships: number;
  rls_rules: number;
  source_ids: string[];
  domain_ids: string[];
  role_ids: string[];
}

export interface ImportWarning {
  category: string;
  message: string;
  source_path: string;
}

/** REQ-1687: a converted SQL source and the connection the conversion guessed (never a password). */
export interface DiscoveredSource {
  id: string;
  type: string;
  host: string;
  port: number;
  database: string;
  username: string;
}

/** REQ-1687: the connection the administrator supplies for a discovered source. */
export interface SourceOverride {
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
}

/** What one object of the upload became: carried as, or mapped to a Provisa feature and why. */
export interface ImportReportItem {
  category: string;
  item: string;
  detail: string;
}

export interface ImportPreview {
  flavor: string;
  config_yaml: string;
  carried?: ImportReportItem[];
  mapped?: ImportReportItem[];
  /** What has no Provisa equivalent and is redone by hand, each saying what to do. */
  warnings: ImportWarning[];
  summary: ImportSummary;
  /** Schema (v2), subgraph (DDN) or remote schema names carried by the upload, before any mapping. */
  discovered_domains: string[];
  discovered_sources?: DiscoveredSource[];
}

export interface ImportPreviewRequest {
  filename: string;
  content_b64: string;
  flavor: MigrationType;
  domain_map: Record<string, string>;
  source_overrides: Record<string, unknown>;
}

/** Base64 a picked file without blowing the stack on a large archive. */
export async function fileToBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    binary += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
  }
  return btoa(binary);
}

export async function previewImport(body: ImportPreviewRequest): Promise<ImportPreview> {
  const resp = await fetch(`${API_BASE}/admin/import/hasura/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(requestFailed("Import preview", resp.status));
  return resp.json();
}

/** REQ-2282: what a sample of a table the apply registered says of one of its text columns, by the
 *  server's field names. */
export interface ImportTextColumnProposal {
  name: string;
  prose: boolean;
  /** Whether a registration through the form would tick it natural_language. */
  ticked: boolean;
  reason: ProseReason;
  values: number;
  words: number | null;
  different: number | null;
  found: string | null;
}

/** REQ-2282: what registering one table proposes for its text; nothing is tagged by it. */
export interface ImportTextProposal {
  source_id: string;
  schema_name: string;
  table_name: string;
  proposal: {
    status: TextProposal["status"];
    error: string | null;
    columns: ImportTextColumnProposal[];
    key: string[];
    suggested_key: string | null;
    updates_followed: boolean;
    suggested_timestamp: string | null;
  };
}

export interface ImportApplied {
  summary: ImportSummary;
  /** One for each table the apply registered for the first time (REQ-2282). */
  text_proposals: ImportTextProposal[];
}

/** An import is always a merge into what the organization already has (REQ-1919): what the
 *  imported model does not mention is not the import's to remove. */
export async function applyImport(configYaml: string): Promise<ImportApplied> {
  const resp = await changesTables(
    fetch(`${API_BASE}/admin/import/hasura/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ config_yaml: configYaml }),
    }),
  );
  if (!resp.ok) throw new Error(requestFailed("Import apply", resp.status));
  return resp.json();
}
