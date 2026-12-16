// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 95c347a6-2b61-49ad-9c80-501ac2d80a19
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Requirements: REQ-204, REQ-247

import { useQuery } from "@apollo/client/react";
import { ApprovalHook } from "./admin.graphql";

/** Whether the deployment has an approval hook, and whether its scope is every table. */
export interface ApprovalHookStatus {
  configured: boolean;
  coversAll: boolean;
}

/** What the table and source forms say beside their approval flag; null until it is known. */
export function useApprovalHook(skip: boolean) {
  const { data, error } = useQuery<{ approvalHook: ApprovalHookStatus }>(ApprovalHook, { skip });
  return { status: data?.approvalHook ?? null, error };
}
