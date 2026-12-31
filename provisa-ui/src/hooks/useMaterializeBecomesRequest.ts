// Copyright (c) 2026 Kenneth Stott
// Canary: dc1dc2b3-e7a2-40f7-8319-935931dc8611
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useQuery } from "@apollo/client/react";
import { MaterializeViewBecomesRequest } from "./admin.graphql";

/** REQ-2516: a materialized view as a form holds it: its SQL, its metrics, or the tables a form
 *  whose SQL the server writes will read. `tableId`: the view being changed. */
export interface MaterializedViewDraft {
  domainId: string;
  viewSql?: string | null;
  viewMetrics?: { metrics: string[]; dimensions: string[]; filters: string[] } | null;
  reads?: string[];
  tableId?: number | null;
}

/** The code a save answers when it became a request: nothing of it is stored yet. */
export const REQUEST_QUEUED = "schema.creation_request_queued";

/** Whether the caller's save of `view` would wait as a request, as the server decides it. */
export function useMaterializeBecomesRequest(view: MaterializedViewDraft) {
  const { data, error } = useQuery<{ materializeViewBecomesRequest: boolean }>(
    MaterializeViewBecomesRequest,
    { variables: { ...view }, skip: !view.domainId, fetchPolicy: "network-only" },
  );
  return {
    becomesRequest: data?.materializeViewBecomesRequest === true,
    problem: error === undefined ? null : error.message,
  };
}
