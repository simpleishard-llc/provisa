// Copyright (c) 2026 Kenneth Stott
// Canary: f4ea2739-dc1d-4953-86a5-39c0da8fdc0b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-318: the table's Paging section. A paged REST endpoint: its paging type and the parameters
// that type reads (each placeholder is the name used when the field is left empty), page size and
// max pages. A connection table: max rows only — its page arguments come from its schema — which
// may lower the operator's graphql_remote.max_rows, never raise it.

import { useTranslation } from "react-i18next";
import { NumberInput, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import type { Paging, PagingKind, PagingType } from "../../types/admin";
import { FieldLabel } from "./FieldLabel";
import { PAGING_READS as READS, NO_PAGING, pagingProblem } from "./paging";
import { FormField, FormLayout } from "../../components/form/FormLayout";

interface PagingFieldProps {
  kind: PagingKind;
  paging: Paging | null;
  onChange: (paging: Paging) => void;
  ceilingRows: number | null;
  // REQ-316: where a REST answer's rows are is set when the table is registered and shown,
  // not edited, afterwards (the table's columns are those of the objects there).
  rowsFieldEditable?: boolean;
}

const TYPES: PagingType[] = ["offset", "page_number", "cursor", "last_row", "link_header"];

const NUMERIC = new Set<keyof Paging>(["pageSize", "maxPages", "maxRows"]);

export function PagingField({
  kind,
  paging,
  onChange,
  ceilingRows,
  rowsFieldEditable = false,
}: PagingFieldProps) {
  const { t } = useTranslation();
  const staged = paging ?? NO_PAGING;
  const problem = pagingProblem(kind, paging, ceilingRows);
  const error = problem ? t(problem.key, problem.params) : undefined;
  const set = (patch: Partial<Paging>) => onChange({ ...staged, ...patch });
  const number = (field: keyof Paging) => (v: string | number) =>
    set({ [field]: v === "" ? null : Number(v) } as Partial<Paging>);

  if (kind === "connection") {
    return (
      <FormField size="full" data-testid="paging-field">
        <FieldLabel
          text={t("tableEditForm.pagingLabel")}
          docs="sources/#api-sources"
          help={t("tableEditForm.pagingConnectionHelp")}
        />
        <FormLayout>
          <FormField size="short">
            <NumberInput
              aria-label={t("tableEditForm.pagingMaxRows")}
              label={t("tableEditForm.pagingMaxRows")}
              min={1}
              allowDecimal={false}
              allowNegative={false}
              value={staged.maxRows ?? ""}
              placeholder={
                ceilingRows === null
                  ? undefined
                  : t("tableEditForm.pagingMaxRowsDefault", { ceiling: ceilingRows })
              }
              onChange={number("maxRows")}
              error={error}
            />
          </FormField>
        </FormLayout>
      </FormField>
    );
  }

  // Changing the type keeps only what the new type reads.
  const pickType = (value: string | null) => {
    const type = value as PagingType | null;
    const kept: Partial<Paging> = { maxPages: staged.maxPages, rowsField: staged.rowsField };
    for (const { field } of type ? READS[type] : []) kept[field] = staged[field] as never;
    onChange({ ...NO_PAGING, ...kept, type });
  };

  return (
    <FormField size="full" data-testid="paging-field">
      <FieldLabel
        text={t("tableEditForm.pagingLabel")}
        docs="sources/#api-sources"
        help={t("tableEditForm.pagingEndpointHelp")}
      />
      <FormLayout>
        <FormField size="medium">
          <Select
            aria-label={t("tableEditForm.pagingType")}
            label={t("tableEditForm.pagingType")}
            data={TYPES.map((type) => ({
              value: type,
              label: t(`tableEditForm.pagingTypes.${type}`),
            }))}
            value={staged.type}
            onChange={pickType}
            clearable
            placeholder={t("tableEditForm.pagingNone")}
            comboboxProps={{ withinPortal: true }}
            error={error}
          />
        </FormField>
        {staged.type !== null && (
          <>
            {READS[staged.type].map(({ field, fallback, label = field }) =>
              NUMERIC.has(field) ? (
                <FormField size="short" key={field}>
                  <NumberInput
                    aria-label={t(`tableEditForm.pagingFields.${label}`)}
                    label={t(`tableEditForm.pagingFields.${label}`)}
                    min={1}
                    allowDecimal={false}
                    allowNegative={false}
                    value={(staged[field] as number | null) ?? ""}
                    placeholder="100"
                    onChange={number(field)}
                  />
                </FormField>
              ) : (
                <FormField size="medium" key={field}>
                  <TextInput
                    aria-label={t(`tableEditForm.pagingFields.${label}`)}
                    label={t(`tableEditForm.pagingFields.${label}`)}
                    value={(staged[field] as string | null) ?? ""}
                    placeholder={fallback}
                    onChange={(e) =>
                      set({ [field]: e.currentTarget.value || null } as Partial<Paging>)
                    }
                  />
                </FormField>
              ),
            )}
            <FormField size="short">
              <NumberInput
                aria-label={t("tableEditForm.pagingFields.maxPages")}
                label={t("tableEditForm.pagingFields.maxPages")}
                min={1}
                allowDecimal={false}
                allowNegative={false}
                value={staged.maxPages ?? ""}
                placeholder="10"
                onChange={number("maxPages")}
              />
            </FormField>
          </>
        )}
        {staged.type !== null && (
          <FormField size="full">
            <Text size="xs" c="dimmed" data-testid="paging-cut-note">
              {t("tableEditForm.pagingCutNote")}
            </Text>
          </FormField>
        )}
        {(rowsFieldEditable || staged.rowsField !== null) && (
          <FormField
            hint={t(
              rowsFieldEditable
                ? "tableEditForm.pagingRowsFieldHelp"
                : "tableEditForm.pagingRowsFieldFixed",
            )}
            size="medium"
          >
            <TextInput
              mt={4}
              aria-label={t("tableEditForm.pagingFields.rowsField")}
              label={t("tableEditForm.pagingFields.rowsField")}
              value={staged.rowsField ?? ""}
              readOnly={!rowsFieldEditable}
              onChange={(e) => set({ rowsField: e.currentTarget.value || null })}
            />
          </FormField>
        )}
      </FormLayout>
    </FormField>
  );
}
