// Copyright (c) 2026 Kenneth Stott
// Canary: c1211a85-60ba-47b0-9462-a1eaf143f501
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2192, REQ-1923: the services an SAP system's catalog service lists, asked from the SAP
// source's form (provisa/api/admin/sap_source_admin.py). It saves nothing.

import { gql } from "@apollo/client";
import { useMutation } from "@apollo/client/react";

const LIST_SAP_SERVICES = gql`
  mutation ListSapServices($input: SapServicesInput!) {
    listSapServices(input: $input) {
      id
      name
      version
      title
      description
      url
    }
  }
`;

export interface SapService {
  id: string;
  /** The technical service name (API_SALES_ORDER_SRV). */
  name: string;
  version: number;
  title: string;
  description: string;
  /** The service root: the source's URL when picked. */
  url: string;
}

export interface SapServicesInput {
  systemUrl: string;
  sapClient: string;
  authType: string;
  username: string;
  password: string;
  token: string;
  header: string;
  tokenUrl: string;
  clientId: string;
  clientSecret: string;
}

export function useSapServices() {
  const [list, { loading }] = useMutation<{ listSapServices: SapService[] }>(LIST_SAP_SERVICES);
  return {
    list: async (input: SapServicesInput) => {
      const result = await list({ variables: { input } });
      if (!result.data) throw new Error("listSapServices answered nothing");
      return result.data.listSapServices;
    },
    loading,
  };
}
