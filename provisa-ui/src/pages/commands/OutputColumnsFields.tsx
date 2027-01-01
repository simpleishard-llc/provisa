// Copyright (c) 2026 Kenneth Stott
// Canary: 1d6a93f8-7c42-4e5b-9b10-f27c84e3a65d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1159: a command's canonical IR-typed output dataset contract (returnSchema is its GraphQL
// projection). Who sees each column and how it is masked is set on the Columns tab. REQ-205: a
// routine's OUT and INOUT values are filled in when it is chosen, and a form that would save none
// of them says the command will answer nothing.

import React from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Button, TextInput, Title } from "@mantine/core";
import { X } from "lucide-react";
import type { TableMetadata } from "../../api/admin";
import { FieldGroup, FormEntry, FormField, FormLayout } from "../../components/form/FormLayout";
import { Select } from "../../components/Select";
import { EMPTY_DATASET_COLUMN, IR_TYPES, dropsItsAnswer } from "./types";
import type { FormState } from "./types";

export function OutputColumnsFields({
  essential,
  form,
  setForm,
  offered,
}: {
  /** The short step that creates a command: it shows the columns only where it would save some,
   *  or would drop the routine's answer. */
  essential: boolean;
  form: FormState;
  setForm: React.Dispatch<React.SetStateAction<FormState>>;
  offered: TableMetadata[];
}): React.ReactElement {
  const { t } = useTranslation();
  const setColumns = (outputColumns: FormState["outputColumns"]) =>
    setForm({ ...form, returnSchemaMode: "dataset", outputColumns });
  const change = (ci: number, field: "name" | "type", value: string) =>
    setColumns(form.outputColumns.map((c, i) => (i === ci ? { ...c, [field]: value } : c)));
  const answersNothing = dropsItsAnswer(form, offered);
  const shown = essential
    ? form.returns === "" && (form.outputColumns.length > 0 || answersNothing)
    : form.returnSchemaMode === "dataset";
  return (
    <FormLayout>
      {shown && (
        // The output dataset's columns: each an entry of its row.
        <FormLayout data-testid="output-columns">
          <Title order={5}>{t("commandFormFields.outputColumnsTitle")}</Title>
          {form.outputColumns.map((col, ci) => (
            <FormEntry key={ci} data-testid={`output-column-${ci}`}>
              {/* Its boxes carry no label, so the remove sits level with them. */}
              <FieldGroup row className="form-field-group--bare">
                <FormField size="medium">
                  <TextInput
                    value={col.name}
                    onChange={(e) => change(ci, "name", e.currentTarget.value)}
                    placeholder={t("commandFormFields.datasetColumnPlaceholder")}
                  />
                </FormField>
                <FormField size="medium">
                  <Select
                    value={col.type}
                    onChange={(val) => change(ci, "type", val ?? "text")}
                    data={IR_TYPES.includes(col.type) ? IR_TYPES : [...IR_TYPES, col.type]}
                    allowDeselect={false}
                  />
                </FormField>
                <ActionIcon
                  variant="subtle"
                  color="red"
                  aria-label={t("commandFormFields.removeOutputColumn", {
                    name: col.name || ci + 1,
                  })}
                  onClick={() => setColumns(form.outputColumns.filter((_, i) => i !== ci))}
                >
                  <X size={14} />
                </ActionIcon>
              </FieldGroup>
            </FormEntry>
          ))}
          <FormField size="full">
            <Button
              variant="subtle"
              size="xs"
              onClick={() => setColumns([...form.outputColumns, { ...EMPTY_DATASET_COLUMN }])}
            >
              {t("commandFormFields.addOutputColumn")}
            </Button>
          </FormField>
        </FormLayout>
      )}
      {answersNothing && (
        <FormField size="full">
          <Alert color="yellow" data-testid="command-answers-nothing">
            {t("commandFormFields.answersNothing", { name: form.functionName })}
          </Alert>
        </FormField>
      )}
    </FormLayout>
  );
}
