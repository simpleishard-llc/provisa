// Copyright (c) 2026 Kenneth Stott
// Canary: 1df80b47-e2ba-4b9f-b3db-fd7c2cdcdb78
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2192: an OData source's Detect, the small real requests per table the admin runs from the
// form against the service (provisa/api/admin/odata_source_admin.py). It saves nothing.

import { gql } from "@apollo/client";
import { useMutation } from "@apollo/client/react";
import type { ODataCapability } from "../pages/sources/odataSource";

const DETECT_ODATA_SOURCE = gql`
  mutation DetectODataSource($input: ODataSourceDetectInput!) {
    detectOdataSource(input: $input) {
      version
      tables {
        table
        checks {
          capability
          column
          passed
          reason
        }
        capability {
          filterable
          top
          skip
        }
        paging
      }
    }
  }
`;

export interface ODataSourceCheck {
  /** filter, orderby, top, skip, count, select or nextlink. */
  capability: string;
  /** The column a filter check is on; null for every other check. */
  column: string | null;
  passed: boolean;
  reason: string;
}

export interface ODataTableDetection {
  table: string;
  checks: ODataSourceCheck[];
  /** The capability settings the checks give. */
  capability: ODataCapability;
  /** Whether the table pages: by the service's next-page link, or by $top and $skip. */
  paging: boolean;
}

export interface ODataSourceDetection {
  version: string;
  tables: ODataTableDetection[];
}

export interface ODataSourceDetectInput {
  uri: string;
  authType: string;
  username: string;
  password: string;
  token: string;
  header: string;
  tokenUrl: string;
  clientId: string;
  clientSecret: string;
  /** The source's brand (sap), empty for a plain OData source, and its client setting. */
  brand: string;
  sapClient: string;
}

export function useDetectODataSource() {
  const [detect, { loading }] = useMutation<{ detectOdataSource: ODataSourceDetection }>(
    DETECT_ODATA_SOURCE,
  );
  return {
    detect: async (input: ODataSourceDetectInput) => {
      const result = await detect({ variables: { input } });
      if (!result.data) throw new Error("detectOdataSource answered nothing");
      return result.data.detectOdataSource;
    },
    loading,
  };
}
