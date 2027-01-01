// Copyright (c) 2026 Kenneth Stott
// Canary: c6b2a98b-c44f-4323-bc03-12d9cf13fee9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Checkbox } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { RegisteredTable, Source } from "../../types/admin";
import { FormChecks, FormField, FormLayout } from "../../components/form/FormLayout";
import { ApprovalFlagField } from "../ApprovalFlagField";
import { ParametersPanel } from "./ParametersPanel";
import type { UpdateEditCol } from "./tableEditTypes";

/** The Query section of a table's form: its aggregates, group-by, MDM mapping, approval
 * flag and parameters. */
export function TableQuerySection({
  editingTable,
  setEditingTable,
  editSource,
  updateEditCol,
}: {
  editingTable: RegisteredTable;
  setEditingTable: React.Dispatch<React.SetStateAction<RegisteredTable | null>>;
  /** The table's source, whose own approval flag may already cover it (REQ-204). */
  editSource: Source | undefined;
  updateEditCol: UpdateEditCol;
}) {
  const { t } = useTranslation();
  return (
    <>
      <FormLayout className="form-card" data-testid="table-section-query-panel">
        <FormChecks>
          <FormField
            size="short"
            docs="modeling/#measures-and-aggregations"
            help={t("tableEditForm.enableAggregatesDesc")}
          >
            <Checkbox
              checked={editingTable.enableAggregates}
              onChange={(e) =>
                setEditingTable({
                  ...editingTable,
                  enableAggregates: e.currentTarget.checked,
                })
              }
              label={t("tableEditForm.enableAggregatesLabel")}
            />
          </FormField>
          <FormField
            size="short"
            docs="modeling/#measures-and-aggregations"
            help={t("tableEditForm.enableGroupByDesc")}
          >
            <Checkbox
              checked={editingTable.enableGroupBy}
              onChange={(e) =>
                setEditingTable({
                  ...editingTable,
                  enableGroupBy: e.currentTarget.checked,
                })
              }
              label={t("tableEditForm.enableGroupByLabel")}
            />
          </FormField>
          {/* REQ-2281: the table's shape is checked by the save, which names a missing column. */}
          <FormField
            size="short"
            docs="entity-resolution/#the-canonical-mdm-crosswalk-table"
            help={t("tableEditForm.mdmMappingDesc")}
          >
            <Checkbox
              checked={editingTable.mdmMapping}
              onChange={(e) =>
                setEditingTable({
                  ...editingTable,
                  mdmMapping: e.currentTarget.checked,
                })
              }
              label={t("tableEditForm.mdmMappingLabel")}
              data-testid="table-mdm-mapping"
            />
          </FormField>
        </FormChecks>
        <ApprovalFlagField
          of="table"
          checked={editingTable.approvalHook}
          onChange={(approvalHook) => setEditingTable({ ...editingTable, approvalHook })}
          flaggedSource={editSource?.approvalHook ? editSource.id : null}
        />
      </FormLayout>
      {/* REQ-1986: the table's parameters, and the steward's required switch. */}
      <ParametersPanel
        columns={editingTable.columns}
        onRequiredChange={(i, required) => updateEditCol(i, "requiredBySteward", required)}
      />
    </>
  );
}
