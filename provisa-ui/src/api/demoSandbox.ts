// Copyright (c) 2026 Kenneth Stott
// Canary: a3d1ed48-6bfa-4639-9e46-89b1b78c6e3c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: opening a demo sandbox, and the limits every demo sandbox runs under.

import { serverMessage, requestFailed } from "../i18n/serverMessage";
import { anonymousFetch } from "../lib/authFetch";
import { uuid } from "../lib/uuid";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface OpenedSandbox {
  org_id: string;
  demo: string;
  token: string;
}

/** A refusal the page shows as it is (unknown demo, a full house, a demo still being prepared). */
export class SandboxRefused extends Error {
  readonly code: string | null;
  /** The response's status: a 502 with no code is a gateway's, not the server's refusal. */
  readonly status: number | null;
  /** The refusal's own values (``params``): a waiting demo's place in line among them. */
  readonly params: Record<string, unknown>;

  constructor(
    message: string,
    code: string | null,
    status: number | null = null,
    params: Record<string, unknown> = {},
  ) {
    super(message);
    this.code = code;
    this.status = status;
    this.params = params;
  }
}

/** Where a visitor's demo waits for a demo server to start it: 1 is next. ``estimated_seconds``
 * until its start begins, from the recent starts' average; null until there are enough of them. */
export interface QueuePlace {
  position: number;
  estimated_seconds: number | null;
}

/** The ticket a page sends with its open and with each status ask while it waits for it: the
 * status then says where that open's demo waits in line. */
export function newOpenTicket(): string {
  return uuid();
}

/** Open a visitor's sandbox of the published demo ``name``: no sign-in, and a login held in this
 * browser is not sent. ``from``: the link the visit is counted by (lib/demoVisit.ts). */
export async function openDemoSandbox(
  name: string,
  ticket: string,
  from: string,
): Promise<OpenedSandbox> {
  const res = await anonymousFetch(
    `${API_BASE}/public/demos/${encodeURIComponent(name)}?${new URLSearchParams({ ticket, from })}`,
    { method: "POST" },
  );
  if (res.ok) return res.json();
  throw await refusedBy(res, "openDemoSandbox");
}

async function refusedBy(res: Response, op: string): Promise<SandboxRefused> {
  // A body that is not JSON (a gateway's page) is worded by its status alone.
  const body = await res.json().catch(() => null);
  return new SandboxRefused(
    serverMessage(body, requestFailed(op, res.status)),
    body?.code ?? null,
    res.status,
    body?.params ?? {},
  );
}

export interface DemoStatus {
  demo: string;
  ready: boolean;
  state: string;
  places_free: number;
  /** Where the open sent with the same ticket waits for a demo server to start it; null when it
   * is not waiting (none under way, or its start has begun). */
  queued: QueuePlace | null;
}

/** Whether the published demo ``name`` can be opened now: a probe that opens nothing. With the
 * ``ticket`` of an open under way, where that open waits in line. */
export async function fetchDemoStatus(name: string, ticket: string): Promise<DemoStatus> {
  const res = await anonymousFetch(
    `${API_BASE}/public/demos/${encodeURIComponent(name)}/status?ticket=${encodeURIComponent(ticket)}`,
  );
  if (res.ok) return res.json();
  throw await refusedBy(res, "fetchDemoStatus");
}

/** What the server answers of an org's address: the demo a visitor's sandbox is or was of, and
 * whether the sandbox has ended. ``demo`` is null for any other org, existing or not. */
export interface SandboxAddress {
  demo: string | null;
  ended: boolean;
}

/** Asked as nobody: no login or visit this browser holds is sent, and the ask does not reach the
 * sandbox, so it neither keeps one open nor starts one that has ended. */
export async function fetchSandboxAddress(orgId: string): Promise<SandboxAddress> {
  const res = await anonymousFetch(`${API_BASE}/public/sandboxes/${encodeURIComponent(orgId)}`);
  if (!res.ok) throw new Error(requestFailed("fetchSandboxAddress", res.status));
  return res.json();
}

export interface SandboxLimits {
  engine: string;
  memory_limit: number;
  disk_limit: number;
  idle_ttl: number;
  max_concurrent: number;
}

/** The limits read from the settings that enforce them. */
export async function fetchSandboxLimits(): Promise<SandboxLimits> {
  const res = await fetch(`${API_BASE}/sandboxes/limits`);
  if (!res.ok) throw new Error(requestFailed("fetchSandboxLimits", res.status));
  return res.json();
}

/** Whether ``orgId`` is a visitor's or a named demo sandbox, not a demo's template org: the ids the
 * server gives them (provisa/core/org_ids.py: ``sbx`` and hex, never ``sbxtpl``). */
export function isDemoSandbox(orgId: string | null): boolean {
  return orgId !== null && orgId.startsWith("sbx") && !orgId.startsWith("sbxtpl");
}
