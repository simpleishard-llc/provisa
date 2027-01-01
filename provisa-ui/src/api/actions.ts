// Copyright (c) 2026 Kenneth Stott
// Canary: c543c04b-a6b6-4082-beef-b38df177f30a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { MutationResult } from "../types/admin";
import type { MaskEntry } from "../lib/masks";
import { serverMessage, requestFailed } from "../i18n/serverMessage";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface DatasetColumn {
  name: string;
  // REQ-1159: canonical IR type name (provisa.core.ir_types), NOT a GraphQL scalar.
  type: string;
  // REQ-1679: per-column governance of the response, stored on the column as posted (wire keys).
  visible_to?: string[] | null;
  masks?: MaskEntry[]; // REQ-2059: the ordered mask list
  // REQ-1159 (amended 2026-11-25): the SQL alias consumers query the column by, and its description.
  alias?: string | null;
  description?: string | null;
}

export interface ActionArg {
  name: string;
  type: string;
  // REQ-885: relation-argument kind for Provisa-hosted functions.
  //   column_value (default) | table_ref (lazy) | result_set (eager, materialized).
  argKind?: string;
  // REQ-1159: for a dataset arg (table_ref/result_set), the declared IR-typed column contract of
  // the input relation, validated on the way in. Absent for a column_value scalar.
  columns?: DatasetColumn[];
  // REQ-2168: the value a call that leaves the argument out passes; absent, it is required.
  default?: unknown;
}

export interface InlineField {
  name: string;
  type: string;
  // REQ-1679: per-field governance of the webhook's response — see DatasetColumn.
  visible_to?: string[] | null;
  masks?: MaskEntry[]; // REQ-2059: the ordered mask list
}

/** The page a command's result is shown in (REQ-2466): one HTML file, by its name and its text, and
 *  the output columns it needs. */
export interface ResultTemplate {
  name: string;
  html: string;
  columns: string[];
}

/** A command's name in one language (REQ-2168): renamed by `name`, or left out by `exclude`. Its
 *  MCP binding may name a template for its result (REQ-2466). */
export interface LanguageBinding {
  name?: string;
  exclude?: boolean;
  template?: ResultTemplate;
}

export interface TrackedFunction {
  name: string;
  sourceId: string;
  schemaName: string;
  functionName: string;
  returns: string;
  arguments: ActionArg[];
  visibleTo: string[];
  domainId: string;
  description: string | null;
  kind: string;
  returnSchema?: Record<string, unknown> | null;
  // REQ-1159: canonical IR-typed output dataset contract; returnSchema is its GraphQL projection.
  outputColumns?: DatasetColumn[] | null;
  // REQ-885: implementation kind + swappable binding + identity model.
  implKind?: string;
  binding?: Record<string, unknown>;
  materialize?: boolean;
  // REQ-1924: each call is approved by the deployment's approval hook before it runs.
  requiresApproval?: boolean;
  // REQ-1924, REQ-871: "schema.table" of the registered table it writes, where known.
  writesTable?: string | null;
  // REQ-1634: the products the command is a member of, read-only: set on the product.
  productIds?: string[];
  // REQ-2001: a statement command's contract, derived from its statement at every build.
  contract?: StatementContract;
  // REQ-2168: the command's name per language.
  languageBindings?: Record<string, LanguageBinding>;
  // REQ-1986: whether a source operation that reads rows is also exposed as a parameterized
  // table derived from it; null for a function with no table form.
  exposedAsTable?: boolean | null;
  hints?: CommandHints;
  // REQ-858: set on a command that answers whether a table is fresh; null for any other.
  freshnessContract?: FreshnessContract | null;
  known?: KnownHints;
  // REQ-1008: a system command Provisa ships (provisa.<name>); its definition is not editable.
  system?: boolean;
  // REQ-1008 (amended 2026-12-02): a system command's shipped grant, and whether this org
  // grants it otherwise (visibleTo is then the org's grant).
  defaultVisibleTo?: string[];
  grantOverridden?: boolean;
}

/** What the author of a command declares of it (REQ-2478): null, or left out, is not declared. */
export interface CommandHints {
  deterministic?: boolean | null;
  idempotent?: boolean | null;
  reversible?: boolean | null;
  reachesOutside?: boolean | null;
}

/** What a command that answers for a table's freshness declares of its calls (REQ-858): the least
 *  time between two calls and the longest one may take, in seconds, and the role it is called as. */
export interface FreshnessContract {
  minInterval: number;
  timeLimit: number;
  role: string;
}

/** What Provisa knows of a command from its calls (REQ-2478): null until it has answered one. */
export interface KnownHints {
  usesModel: boolean;
  usualSeconds: number | null;
  usualCostUsd: number | null;
}

/** What a statement command's statement declares (REQ-2001), as the server derived it. */
export interface StatementContract {
  version: string;
  statement_hash: string;
  kind: string | null;
  writes: string | null;
  upsert: boolean;
  reads: string[];
  outputs: { name: string; type: string }[];
  arguments: { name: string; type: string }[];
  lineage: Record<string, string[]>;
  write_select: string | null;
  broken: string | null;
}

export interface TrackedWebhook {
  name: string;
  url: string;
  method: string;
  timeoutMs: number;
  returns: string | null;
  inlineReturnType: InlineField[];
  arguments: ActionArg[];
  visibleTo: string[];
  domainId: string;
  description: string | null;
  kind: string;
  // REQ-209, REQ-1924: each call is approved by the deployment's approval hook before it is made.
  requiresApproval: boolean;
  // REQ-209: false when registered but not yet steward-approved — the webhook is absent from
  // the GraphQL schema and every other surface until its latest creation_request is executed.
  approved?: boolean;
  hints?: CommandHints;
  // REQ-858: set on a command that answers whether a table is fresh; null for any other.
  freshnessContract?: FreshnessContract | null;
  known?: KnownHints;
}

export async function fetchActions(): Promise<{
  functions: TrackedFunction[];
  webhooks: TrackedWebhook[];
}> {
  const resp = await fetch(`${API_BASE}/admin/actions`);
  if (!resp.ok) throw new Error(requestFailed("Fetch actions", resp.status));
  return resp.json();
}

function actionUrl(kind: "functions" | "webhooks", existingName: string | null): string {
  const base = `${API_BASE}/admin/actions/${kind}`;
  return existingName === null ? base : `${base}/${encodeURIComponent(existingName)}`;
}

/** The Error for a save the server answered with an error status: its refusal as the reader's
 *  language words it (an existing name, a domain not reached), else the status. */
async function refusedSave(resp: Response, op: string): Promise<Error> {
  const body = await resp.json().catch(() => null);
  return new Error(serverMessage(body, requestFailed(op, resp.status)));
}

export async function saveFunction(
  input: {
    name: string;
    sourceId: string;
    schemaName: string;
    functionName: string;
    returns: string;
    arguments: ActionArg[];
    visibleTo: string[];
    domainId: string;
    description?: string | null;
    kind?: string;
    returnSchema?: Record<string, unknown> | null;
    outputColumns?: DatasetColumn[] | null;
    implKind?: string;
    binding?: Record<string, unknown>;
    materialize?: boolean;
    // REQ-1924: each call is approved by the deployment's approval hook before it runs.
    requiresApproval?: boolean;
    // REQ-1924, REQ-871: "schema.table" of the registered table it writes, where known.
    writesTable?: string | null;
    // REQ-2168: the command's name per language.
    languageBindings?: Record<string, LanguageBinding>;
    // REQ-1986: left out, the server keeps it, or at registration takes its default.
    exposedAsTable?: boolean;
    hints?: CommandHints;
    freshnessContract?: FreshnessContract | null;
  },
  /** The name of the command saved over (an update), or null for a new one (a create, which
   *  refuses a name that exists). */
  existingName: string | null,
): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(actionUrl("functions", existingName), {
      method: existingName === null ? "POST" : "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
  if (!resp.ok) throw await refusedSave(resp, "Save function");
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

export async function saveWebhook(
  input: {
    name: string;
    url: string;
    method: string;
    timeoutMs: number;
    returns?: string;
    inlineReturnType: InlineField[];
    arguments: ActionArg[];
    visibleTo: string[];
    domainId: string;
    description?: string | null;
    kind?: string;
    // REQ-209, REQ-1924: each call is approved by the deployment's approval hook before it is made.
    requiresApproval?: boolean;
    hints?: CommandHints;
    freshnessContract?: FreshnessContract | null;
  },
  /** The name of the webhook saved over (an update), or null for a new one. */
  existingName: string | null,
): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(actionUrl("webhooks", existingName), {
      method: existingName === null ? "POST" : "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
  if (!resp.ok) throw await refusedSave(resp, "Save webhook");
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

export async function deleteFunction(name: string): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(`${API_BASE}/admin/actions/functions/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  );
  if (!resp.ok) throw new Error(requestFailed("Delete function", resp.status));
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

/** REQ-1008 (amended 2026-12-02): grant a system command to `visibleTo` in this org, in place of
 *  its shipped grant. Its definition is not touched. */
export async function setSystemGrant(name: string, visibleTo: string[]): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(`${API_BASE}/admin/actions/functions/${encodeURIComponent(name)}/grant`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visibleTo }),
    }),
  );
  if (!resp.ok) throw await refusedSave(resp, "Save grant");
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

/** REQ-1008 (amended 2026-12-02): drop this org's grant of a system command: its shipped grant
 *  applies again. */
export async function removeSystemGrant(name: string): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(`${API_BASE}/admin/actions/functions/${encodeURIComponent(name)}/grant`, {
      method: "DELETE",
    }),
  );
  if (!resp.ok) throw await refusedSave(resp, "Reset grant");
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

export async function deleteWebhook(name: string): Promise<MutationResult> {
  const resp = await changesTables(
    fetch(`${API_BASE}/admin/actions/webhooks/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  );
  if (!resp.ok) throw new Error(requestFailed("Delete webhook", resp.status));
  const result: MutationResult = await resp.json();
  return { ...result, message: serverMessage(result, result.message) };
}

export async function testAction(
  actionType: "function" | "webhook",
  name: string,
  roleId: string,
): Promise<unknown> {
  // The role is required: a test call runs as a role, governed as that role's own call.
  const resp = await fetch(`${API_BASE}/admin/actions/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ actionType, name, role_id: roleId }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("testAction", resp.status)));
  }
  return resp.json();
}
