// Copyright (c) 2026 Kenneth Stott
// Canary: 0e7b3c58-1f2d-4a96-8c4e-5d9a2b6f1e37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The approval hook's remembered approvals (REQ-203).

import { requestFailed } from "../i18n/serverMessage";

const API_BASE_RAW = import.meta.env.VITE_API_BASE || "";

export interface ApprovalHookState {
  /** Whether an approval hook is configured (auth.approval_hook). */
  configured: boolean;
  /** How long the service's answers to queries are remembered, in whole seconds; 0 is off.
   * The operator setting auth.approval_hook.remember_s: a save holds on the next query. */
  remember_s: number;
  /** The time remembering is turned on with. */
  remember_on_s: number;
  /** The most it may be set to. */
  remember_max_s: number;
}

export async function fetchApprovalHook(): Promise<ApprovalHookState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/approval-hook`);
  if (!resp.ok) throw new Error(requestFailed("Approval hook fetch", resp.status));
  return resp.json();
}

export async function setApprovalHook(body: {
  remember_s: number;
}): Promise<{ success: boolean; remember_s: number }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/approval-hook`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(requestFailed("Approval hook update", resp.status));
  return resp.json();
}
