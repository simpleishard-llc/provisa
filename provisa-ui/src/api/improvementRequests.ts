// Copyright (c) 2026 Kenneth Stott
// Canary: 85978252-3d25-400a-ae5b-99667e862d69
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2467: a request to fix what gave a wrong or missing answer, on the Requests page.

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export const IMPROVEMENT = "improvement";

/** What a request may say needs to change; the server's own list, in its order. */
export const IMPROVEMENT_KINDS = [
  "description",
  "term",
  "metric",
  "relationship",
  "command",
  "agent_instructions",
  "skill",
  "template",
  "data",
  "not_sure",
] as const;

export interface ImprovementObject {
  type: string;
  name: string;
  uri: string;
}

export interface ImprovementPayload {
  text: string;
  kind: string;
  object: ImprovementObject | null;
  domains: string[];
  context: {
    question: string | null;
    answer: string | null;
    statements: { language: string; text: string }[];
    commands: { name: string; arguments: Record<string, unknown> }[];
    objects: ImprovementObject[];
    agent: string | null;
  };
}

/** One entry of a request's thread: a referral with its note, or a change of its kind. */
export interface ImprovementNote {
  by: string;
  at: string;
  text: string;
  referred_to?: string;
  kind_was?: string;
  kind?: string;
}

export interface LinkedChange {
  sha: string;
  message: string;
  committed_at: number;
}

/** A model change the decider made since the request; `names` when it is to what it is about. */
export interface OwnChange extends LinkedChange {
  names: boolean;
}

async function call<T>(op: string, path: string, method = "GET", body?: unknown): Promise<T> {
  const resp = await fetch(`${API_BASE}/admin/improvement-requests/${path}`, {
    method,
    ...(body !== undefined && {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

/** Sends the caller's own draft. */
export const sendDraft = (id: number) => call<unknown>("sendDraft", `${id}/send`, "POST");

export const referRequest = (id: number, domain: string, note: string) =>
  call<unknown>("referRequest", `${id}/refer`, "POST", { domain_id: domain, note });

export const setRequestKind = (id: number, kind: string) =>
  call<unknown>("setRequestKind", `${id}/kind`, "PUT", { kind });

export const ownChanges = (id: number) =>
  call<{ changes: OwnChange[] }>("ownChanges", `${id}/changes`).then((r) => r.changes);

export const acceptRequest = (id: number, changes: string[]) =>
  call<unknown>("acceptRequest", `${id}/accept`, "POST", { changes });
