// Copyright (c) 2026 Kenneth Stott
// Canary: cec47904-b169-4dd0-8674-c2fc5b2c9cbc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Checkbox, NumberInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { FreshnessContract } from "../../api/actions";
import { FormChecks, FormField } from "../../components/form/FormLayout";
import { Select } from "../../components/Select";
import { NEW_CONTRACT } from "./freshnessContract";

/** REQ-858: whether the command answers for a table's freshness, and the contract it then keeps. */
export function FreshnessContractFields({
  contract,
  roles,
  onChange,
}: {
  contract: FreshnessContract | null;
  roles: readonly string[];
  onChange: (contract: FreshnessContract | null) => void;
}) {
  const { t } = useTranslation();
  const seconds = (key: "minInterval" | "timeLimit") =>
    contract && (
      <FormField
        size="short"
        docs="replicas/#a-freshness-command"
        help={t(`freshnessCommand.${key}Help`)}
      >
        <NumberInput
          label={t(`freshnessCommand.${key}`)}
          value={contract[key]}
          min={1}
          allowNegative={false}
          required
          onChange={(v) => onChange({ ...contract, [key]: Number(v) })}
          data-testid={`freshness-contract-${key}`}
        />
      </FormField>
    );
  return (
    <>
      <FormChecks>
        <FormField
          size="long"
          docs="replicas/#a-freshness-command"
          help={t("freshnessCommand.declaresHelp")}
        >
          <Checkbox
            label={t("freshnessCommand.declares")}
            checked={contract !== null}
            onChange={(e) => onChange(e.currentTarget.checked ? NEW_CONTRACT : null)}
            data-testid="freshness-contract-declares"
          />
        </FormField>
      </FormChecks>
      {contract && (
        <>
          {seconds("minInterval")}
          {seconds("timeLimit")}
          <FormField
            size="medium"
            docs="replicas/#a-freshness-command"
            help={t("freshnessCommand.roleHelp")}
          >
            <Select
              label={t("freshnessCommand.role")}
              data={[...roles]}
              value={contract.role || null}
              required
              allowDeselect={false}
              searchable
              onChange={(v) => onChange({ ...contract, role: v ?? "" })}
              data-testid="freshness-contract-role"
            />
          </FormField>
        </>
      )}
    </>
  );
}
