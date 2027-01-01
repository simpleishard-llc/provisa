// Copyright (c) 2026 Kenneth Stott
// Canary: 2c9f6a17-8e4d-4b53-a1d0-5f7b3e9c6248
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Fragment } from "react";
import { Checkbox, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { TextColumnProposal } from "../../api/admin";
import { FormChecks, FormField, LabelWithHelp } from "../../components/form/FormLayout";
import { MultiSelect } from "../../components/MultiSelect";
import { EmbeddingEstimateLine } from "./EmbeddingEstimateLine";
import { useEstimateReads, type EstimateWhere } from "./useEstimateReads";
import {
  isProse,
  isTimestamp,
  lacksKey,
  listedColumns,
  pickedColumns,
  showsText,
  type TextChange,
  type TextTable,
} from "./proseColumns";

const DOCS = "ontology/#text-scanning";

/** A column among every listed table's. */
const columnId = (table: string, column: string) => JSON.stringify([table, column]);

interface ProseColumnsFieldProps {
  /** The tables being registered. */
  tables: TextTable[];
  onChange: (table: string, change: TextChange) => void;
  /** Whether the samples of some tables are still being read. */
  reading?: boolean;
  /** One table's own form: its columns are not named with it. */
  single?: boolean;
  /** Where the tables are read from, to estimate what embedding them takes; none: no estimate (a
   * table over several files is not counted file by file). */
  where?: EstimateWhere;
}

/** REQ-2282 (ESTIMATE): the columns of a table the person may tick, and those ticked now that
 * would be embedded (a table with no key embeds nothing). */
function embedded(table: TextTable): { candidates: string[]; ticked: string[] } {
  const listed = listedColumns(table.proposal).filter((c) => c.reason !== "sensitive");
  const ticked = lacksKey(table.columns, table.proposal)
    ? []
    : table.columns.filter(isProse).map((c) => c.name);
  const names = [...listed.map((c) => c.name), ...pickedColumns(table).map((c) => c.name)];
  return { candidates: [...new Set([...names, ...ticked])].sort(), ticked };
}

/** REQ-1923, REQ-2282 (amended 2026-12-12): the columns the registration tags natural_language. A
 * sampled table lists those its sample proposes, ticked, and those that just missed, each with
 * its reason; the columns a source supplies, and those of a table no sample was read of, are
 * picked. */
export function ProseColumnsField({
  tables,
  onChange,
  reading = false,
  single = false,
  where,
}: ProseColumnsFieldProps) {
  const { t } = useTranslation();
  const shown = tables.filter(showsText);
  const read = useEstimateReads(where);
  const picked = shown.flatMap((table) =>
    pickedColumns(table).map((c) => ({
      table: table.table,
      column: c.name,
      prose: isProse(c),
      id: columnId(table.table, c.name),
      label: single ? c.name : `${table.table}.${c.name}`,
    })),
  );
  const value = picked.filter((p) => p.prose).map((p) => p.id);
  // REQ-2282 (ESTIMATE): under each table's columns, once its sample is in and a column is ticked.
  const estimateOf = (x: TextTable) => {
    const columns = embedded(x);
    if (read === undefined || x.proposal === null || columns.ticked.length === 0) return null;
    return (
      <EmbeddingEstimateLine
        key={`estimate-${x.table}`}
        read={read}
        table={x.table}
        named={!single}
        {...columns}
      />
    );
  };
  const unread = shown.filter((x) => x.proposal?.status === "not_read").map((x) => x.table);
  const pick = (kept: string[]) => {
    for (const { table } of shown) {
      const changed = picked.filter((p) => p.table === table && p.prose !== kept.includes(p.id));
      if (changed.length > 0)
        onChange(table, {
          prose: Object.fromEntries(changed.map((p) => [p.column, !p.prose])),
        });
    }
  };
  return (
    <>
      {reading && (
        <FormField size="full" role="status" data-testid="register-prose-reading">
          <Text size="sm" c="dimmed">
            {t("proseColumns.reading")}
          </Text>
        </FormField>
      )}
      {unread.length > 0 && (
        <FormField size="full" data-testid="register-prose-not-read">
          <Text size="sm">{t("proseColumns.notRead", { tables: unread.join(", ") })}</Text>
        </FormField>
      )}
      {shown
        .filter((x) => x.proposal?.status === "failed")
        .map((x) => (
          <FormField key={x.table} size="full" data-testid={`register-prose-failed-${x.table}`}>
            <Text size="sm" c="orange">
              {t("proseColumns.failed", { table: x.table, error: x.proposal?.error })}
            </Text>
          </FormField>
        ))}
      {picked.length > 0 && (
        <FormField
          size="long"
          hint={t("proseColumns.hint")}
          docs={DOCS}
          data-testid="register-prose-columns"
        >
          <MultiSelect
            label={t("proseColumns.label")}
            options={picked.map(({ id, label }) => ({ id, label }))}
            value={value}
            onChange={pick}
            placeholder={value.length === 0 ? t("proseColumns.none") : undefined}
          />
        </FormField>
      )}
      {shown
        .filter((x) => listedColumns(x.proposal).length > 0)
        .map((x) => (
          <Fragment key={x.table}>
            <SampledColumns {...x} onChange={(change) => onChange(x.table, change)} />
            {estimateOf(x)}
          </Fragment>
        ))}
      {shown.filter((x) => listedColumns(x.proposal).length === 0).map(estimateOf)}
    </>
  );
}

/** A sampled table's columns, ticked or not, each with its reason; the key it lacks; and how an
 * edited text is found. */
function SampledColumns({
  table,
  columns,
  proposal,
  onChange,
}: TextTable & { onChange: (change: TextChange) => void }) {
  const { t } = useTranslation();
  const reasonOf = useReason();
  if (proposal === null) return null;
  const { suggestedKey, suggestedTimestamp, updatesFollowed } = proposal;
  const keyless = lacksKey(columns, proposal);
  const keyUsed = columns.some((c) => c.name === suggestedKey && c.isPrimaryKey);
  const timestampUsed = columns.some(isTimestamp);
  const ticked = (name: string) => !keyless && columns.some((c) => c.name === name && isProse(c));
  const listed = listedColumns(proposal);
  const anyTicked = listed.some((c) => ticked(c.name));
  return (
    <>
      <FormField size="full" data-testid={`register-prose-table-${table}`}>
        <Text component="div" size="sm" fw={500}>
          <LabelWithHelp
            label={t("proseColumns.tableLabel", { table })}
            help={t("proseColumns.help")}
            docs={DOCS}
          />
        </Text>
        {keyless && (
          <Text size="sm" c="orange">
            {t("proseColumns.noKey")}
            {suggestedKey === null && ` ${t("proseColumns.noKeySuggested")}`}
          </Text>
        )}
      </FormField>
      <FormChecks
        column
        role="group"
        aria-label={t("proseColumns.tableLabel", { table })}
        data-testid={`register-prose-ticks-${table}`}
      >
        {suggestedKey !== null && (keyless || keyUsed) && (
          <Checkbox
            label={t("proseColumns.useKey", { column: suggestedKey })}
            checked={keyUsed}
            onChange={(e) => onChange({ key: e.currentTarget.checked })}
          />
        )}
        {listed.map((c) => (
          <Checkbox
            key={c.name}
            label={
              <Text span size="sm" fw={500}>
                {c.name}:{" "}
                <Text span size="sm" fw={400} c="dimmed">
                  {reasonOf(c)}
                </Text>
              </Text>
            }
            checked={ticked(c.name)}
            // A sensitive column's text never goes to the embedding service.
            disabled={keyless || c.reason === "sensitive"}
            onChange={(e) => onChange({ prose: { [c.name]: e.currentTarget.checked } })}
          />
        ))}
      </FormChecks>
      {anyTicked && !updatesFollowed && (
        <>
          {!timestampUsed && (
            <FormField size="full" data-testid={`register-prose-updates-${table}`}>
              <Text size="sm" c="orange">
                {t("proseColumns.updates")}
              </Text>
            </FormField>
          )}
          {suggestedTimestamp !== null && (
            <FormChecks>
              <Checkbox
                label={t("proseColumns.useTimestamp", { column: suggestedTimestamp })}
                checked={timestampUsed}
                onChange={(e) => onChange({ timestamp: e.currentTarget.checked })}
              />
            </FormChecks>
          )}
        </>
      )}
    </>
  );
}

/** Why a column is ticked or not, in words. */
function useReason(): (c: TextColumnProposal) => string {
  const { t, i18n } = useTranslation();
  const number = (n: number | null, options: Intl.NumberFormatOptions = {}) =>
    n?.toLocaleString(i18n.language, { maximumFractionDigits: 1, ...options });
  return (c) =>
    t(`proseColumns.reason.${c.reason}`, {
      words: number(c.words),
      different: number(c.different, { style: "percent" }),
      values: number(c.values),
      found: c.found,
    });
}
