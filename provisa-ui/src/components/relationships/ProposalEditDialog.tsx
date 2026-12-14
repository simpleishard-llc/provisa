// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8a1d62-7c4e-4b95-a0d3-9e61b2c85f47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2262: a candidate's edit dialog in the relationship review. Before accepting it a person
// sets the name its relationship takes and, where the proposal is a plain one, its cardinality.
// A proposal accepted through a junction or a shared dimension has its cardinality fixed by what
// accepting it makes, so the dialog offers its name only. REQ-2192: a proposal naming its two
// tables and no columns (an OData navigation property with no referential constraint) has its
// columns chosen here, one from each table, before it can be saved and accepted.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { TextInput } from "@mantine/core";
import { Select } from "../Select";
import { ModalLayout } from "../modal/ModalLayout";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import type { RowEdit } from "./useRunProposals";
import type { ListedTable } from "../../types/admin";
import { KeyColumnSizes } from "./KeyColumnSizes";
import type { KeyEnd } from "./keySizes";
import type { KeySizes } from "./relationship-types";

const CARDINALITIES = ["many-to-one", "one-to-many", "one-to-one"] as const;

/** One end of a proposal naming no columns: its table's name and the columns to choose from. */
export interface ColumnChoice {
  table: string;
  columns: string[];
}

interface ProposalEditDialogProps {
  /** The name accepting the row gives its relationship when left as it is. */
  name: string;
  /** The row's measured cardinality, where it can be changed; null where accepting fixes it. */
  cardinality: string | null;
  /** REQ-2192: the two ends whose columns the reviewer supplies; null where the row names its
   *  own. */
  columns: { source: ColumnChoice; target: ColumnChoice } | null;
  tables: ListedTable[];
  /** REQ-826: the tables the row joins with the columns it names there, source then target. */
  ends: KeyEnd[];
  /** What was already edited for the row. */
  edit: RowEdit | undefined;
  onSave: (edit: RowEdit | null) => void;
  onClose: () => void;
}

export function ProposalEditDialog({
  name,
  cardinality,
  columns,
  tables,
  ends,
  edit,
  onSave,
  onClose,
}: ProposalEditDialogProps) {
  const { t } = useTranslation();
  const [nameValue, setNameValue] = useState(edit?.name ?? name);
  const [cardinalityValue, setCardinalityValue] = useState(edit?.cardinality ?? cardinality);
  const [sourceColumn, setSourceColumn] = useState<string | null>(edit?.source_column ?? null);
  const [targetColumn, setTargetColumn] = useState<string | null>(edit?.target_column ?? null);
  const [keySizes, setKeySizes] = useState<KeySizes>(edit?.key_sizes ?? {});
  // The two ends with the columns the reviewer supplies for a row that names none.
  const supplied = [sourceColumn, targetColumn];
  const keyed =
    columns === null ? ends : ends.map((end, i) => ({ ...end, columns: supplied[i] ?? "" }));
  const trimmed = nameValue.trim();
  // REQ-1968: the name, and the two columns where the reviewer supplies them, are required; Save
  // marks what is missing instead of being disabled.
  const required = useRequiredFields({
    name: nameValue,
    ...(columns !== null ? { sourceColumn, targetColumn } : {}),
  });

  const save = () => {
    if (!required.validate()) return;
    const next: RowEdit = {};
    if (trimmed !== name) next.name = trimmed;
    if (cardinality !== null && cardinalityValue !== null && cardinalityValue !== cardinality) {
      next.cardinality = cardinalityValue;
    }
    if (columns !== null && sourceColumn !== null && targetColumn !== null) {
      next.source_column = sourceColumn;
      next.target_column = targetColumn;
    }
    if (Object.keys(keySizes).length > 0) next.key_sizes = keySizes;
    onSave(Object.keys(next).length === 0 ? null : next);
    onClose();
  };

  return (
    <ModalLayout opened onClose={onClose} title={t("proposalEdit.title")} centered>
      <FormLayout>
        <FormField size="medium">
          <TextInput
            label={t("proposalEdit.name")}
            data-testid="proposal-edit-name"
            value={nameValue}
            onChange={(e) => setNameValue(e.currentTarget.value)}
            {...required.field("name")}
          />
        </FormField>
        {columns !== null && (
          <>
            <FormField size="medium">
              <Select
                label={t("proposalEdit.sourceColumn", { table: columns.source.table })}
                data-testid="proposal-edit-source-column"
                data={columns.source.columns.map((c) => ({ value: c, label: c }))}
                value={sourceColumn}
                onChange={setSourceColumn}
                searchable
                {...required.field("sourceColumn")}
              />
            </FormField>
            <FormField size="medium">
              <Select
                label={t("proposalEdit.targetColumn", { table: columns.target.table })}
                data-testid="proposal-edit-target-column"
                data={columns.target.columns.map((c) => ({ value: c, label: c }))}
                value={targetColumn}
                onChange={setTargetColumn}
                searchable
                {...required.field("targetColumn")}
              />
            </FormField>
          </>
        )}
        {keyed.map((end) => (
          <KeyColumnSizes
            key={end.table}
            tables={tables}
            end={end}
            sizes={keySizes}
            onChange={setKeySizes}
          />
        ))}
        {cardinality !== null && (
          <FormField size="short">
            <Select
              label={t("proposalEdit.cardinality")}
              data-testid="proposal-edit-cardinality"
              data={CARDINALITIES.map((c) => ({ value: c, label: c }))}
              value={cardinalityValue}
              onChange={setCardinalityValue}
              allowDeselect={false}
            />
          </FormField>
        )}
        <FormFooter
          onSave={save}
          onCancel={onClose}
          saveProps={{ "data-testid": "proposal-edit-save" }}
          cancelProps={{ "data-testid": "proposal-edit-cancel" }}
        />
      </FormLayout>
    </ModalLayout>
  );
}
