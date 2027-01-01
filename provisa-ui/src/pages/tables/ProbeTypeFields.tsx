// Copyright (c) 2026 Kenneth Stott
// Canary: 3431a16c-1072-4d93-945c-e035657e8d34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Alert, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import { FormField } from "../../components/form/FormLayout";
import { useFreshnessCommands } from "../../hooks/useFreshnessCommands";
import { sourceProbeTypes } from "../../liveCapability";
import type { RegisteredTable, Source } from "../../types/admin";

/** REQ-858: why it is not known whether the table is fresh, as its command last failed. */
export function FreshnessUnknownNotice({ reason }: { reason: string }) {
  const { t } = useTranslation();
  return (
    <Alert
      color="orange"
      title={t("freshnessCommand.unknown")}
      data-testid="table-freshness-unknown"
    >
      {reason}
    </Alert>
  );
}

/** How a probed table's change is detected (REQ-982), and the command asked where a command answers
 *  for it (REQ-858). Only a command that declares the freshness contract is offered. */
export function ProbeTypeFields({
  table,
  source,
  isView,
  onChange,
}: {
  table: RegisteredTable;
  source: Source | undefined;
  isView: boolean;
  onChange: (change: Pick<RegisteredTable, "probeType" | "freshnessCommand">) => void;
}) {
  const { t } = useTranslation();
  const { commands, error } = useFreshnessCommands();
  const caps = sourceProbeTypes(source?.type);
  if (caps.length === 0) return null;
  const byCommand = table.probeType === "command";
  const offersCommand = byCommand || (!isView && (commands?.length ?? 0) > 0);
  return (
    <>
      <FormField
        docs="configuration/#freshness-and-load-who-decides"
        help={t("tableEditForm.probeTypeHelp")}
        size="medium"
      >
        <Select
          label={t("tableEditForm.probeTypeLabel")}
          data={[
            { value: "", label: t("tableEditForm.probeTypeAuto") },
            ...caps.map((pt) => ({
              value: pt,
              label:
                pt +
                (pt === "watermark"
                  ? t("tableEditForm.probeAppendSuffix")
                  : t("tableEditForm.probeReplaceSuffix")),
            })),
            ...(offersCommand
              ? [{ value: "command", label: t("freshnessCommand.probeTypeOption") }]
              : []),
          ]}
          value={table.probeType ?? ""}
          onChange={(v) =>
            onChange({
              probeType: v || null,
              freshnessCommand: v === "command" ? table.freshnessCommand : null,
            })
          }
          comboboxProps={{ withinPortal: true }}
          allowDeselect={false}
          data-testid="table-probe-type"
        />
      </FormField>
      {byCommand && (
        <FormField
          size="medium"
          docs="replicas/#a-freshness-command"
          help={t("freshnessCommand.commandHelp")}
        >
          <Select
            label={t("freshnessCommand.command")}
            data={commands ?? []}
            value={table.freshnessCommand}
            onChange={(v) => onChange({ probeType: "command", freshnessCommand: v })}
            placeholder={t("freshnessCommand.commandPlaceholder")}
            required
            searchable
            allowDeselect={false}
            comboboxProps={{ withinPortal: true }}
            data-testid="table-freshness-command"
          />
        </FormField>
      )}
      {error && (
        <FormField size="full">
          <Text size="xs" c="red" data-testid="table-freshness-commands-error">
            {error}
          </Text>
        </FormField>
      )}
      {byCommand && table.freshnessUnknown && (
        <FormField size="full">
          <FreshnessUnknownNotice reason={table.freshnessUnknown} />
        </FormField>
      )}
    </>
  );
}
