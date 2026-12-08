// Copyright (c) 2026 SimpleIsHard LLC
// Canary: c1a0f0d6-ae89-42ea-9bd7-2ba7cc7ae370
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-08, A TABLE THAT NEEDS A PARAMETER IS NOT AN ENTITY SOURCE): an entity
// build scans each source table whole, so a table that cannot be read without a parameter (a code
// or API export such as get_user_by_name) mines no names. Make an entity and an entity's grounding
// list show its grounded columns here, under lookups, labelled with the parameters it needs: a way
// to fetch one known record, never a source.

import { useTranslation } from "react-i18next";
import { TextInput } from "@mantine/core";
import type { GroundingLookup } from "../../api/entities";
import { FormField, FormFold, FormFolds } from "../form/FormLayout";

export function GroundingLookups({
  lookups,
  testPrefix,
}: {
  lookups: GroundingLookup[];
  testPrefix: string;
}) {
  const { t } = useTranslation();
  if (lookups.length === 0) return null;
  return (
    <FormFolds id={`${testPrefix}-lookups`}>
      <FormFold
        value="lookups"
        title={t("groundingRoles.lookupsTitle")}
        note={t("groundingRoles.lookupsNote")}
        defaultOpen
      >
        {lookups.map((l) => (
          <FormField
            key={l.table_id}
            size="long"
            hint={t("groundingRoles.lookupNeeds", { parameters: l.parameters.join(", ") })}
          >
            <TextInput
              label={`${l.domain_id}.${l.table_name}`}
              value={l.columns.map((c) => c.column_name).join(", ")}
              readOnly
              variant="filled"
              data-testid={`${testPrefix}-lookup-${l.table_id}`}
            />
          </FormField>
        ))}
      </FormFold>
    </FormFolds>
  );
}
