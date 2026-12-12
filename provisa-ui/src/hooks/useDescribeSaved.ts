// Copyright (c) 2026 Kenneth Stott
// Canary: 22d5709d-8458-4467-8322-b203fd602401
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useLazyQuery } from "@apollo/client/react";
import { selectedDomainsList } from "../api/selectedDomains";
import { useViewDomains } from "../lib/viewDomains";
import { GenerateColumnDescription, GenerateTableDescription } from "./admin.graphql";

/** The AI describe of a saved table's column, within the navbar's selected domains (REQ-2357). */
export function useGenerateColumnDescription() {
  const domains = selectedDomainsList(useViewDomains());
  const [run, { loading }] = useLazyQuery<{ generateColumnDescription: string }>(
    GenerateColumnDescription,
    { fetchPolicy: "network-only" },
  );
  return {
    generateColumnDescription: async (tableId: number, columnName: string): Promise<string> => {
      const { data, error } = await run({
        variables: { tableId: String(tableId), columnName, domains },
      });
      if (error) throw error;
      if (data === undefined) throw new Error("generateColumnDescription answered nothing");
      return data.generateColumnDescription;
    },
    loading,
  };
}

/** The AI describe of a saved table, within the navbar's selected domains (REQ-2357). */
export function useGenerateTableDescription() {
  const domains = selectedDomainsList(useViewDomains());
  const [run, { loading }] = useLazyQuery<{ generateTableDescription: string }>(
    GenerateTableDescription,
    { fetchPolicy: "network-only" },
  );
  return {
    generateTableDescription: async (tableId: number): Promise<string> => {
      const { data, error } = await run({ variables: { tableId: String(tableId), domains } });
      if (error) throw error;
      if (data === undefined) throw new Error("generateTableDescription answered nothing");
      return data.generateTableDescription;
    },
    loading,
  };
}
