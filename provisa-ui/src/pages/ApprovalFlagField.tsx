// Copyright (c) 2026 SimpleIsHard LLC
// Canary: a3c4b2da-fdf2-40dd-bdf1-7cfe240a5b71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-204: the approval flag of a table and of a source, the same in both forms: the switch, and
// beneath it what already decides whether the hook is asked whatever the switch says.

// Requirements: REQ-204, REQ-247

import { Checkbox, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { FormChecks, FormField } from "../components/form/FormLayout";
import { useFormRead } from "../components/form/formRead";
import { useApprovalHook } from "../hooks/useApprovalHook";

export function ApprovalFlagField({
  of,
  checked,
  onChange,
  flaggedSource = null,
}: {
  of: "table" | "source";
  checked: boolean;
  onChange: (checked: boolean) => void;
  /** The table's source, when that source's own flag is set. */
  flaggedSource?: string | null;
}) {
  const { t } = useTranslation();
  const read = useFormRead();
  const { status, error } = useApprovalHook(read);
  const notes: [id: string, text: string][] = [];
  if (status?.configured === false) notes.push(["unconfigured", t("approvalFlag.notConfigured")]);
  if (status?.coversAll) notes.push(["covers-all", t("approvalFlag.coversAll")]);
  if (flaggedSource !== null)
    notes.push(["source", t("approvalFlag.sourceCovers", { source: flaggedSource })]);
  if (error) notes.push(["unknown", t("approvalFlag.unknown", { message: error.message })]);
  return (
    <>
      <FormChecks>
        <FormField
          size="short"
          docs="security/#abac-approval-hook"
          help={t(of === "table" ? "approvalFlag.tableHelp" : "approvalFlag.sourceHelp")}
        >
          <Checkbox
            checked={checked}
            onChange={(e) => onChange(e.currentTarget.checked)}
            label={t("approvalFlag.label")}
            data-testid="approval-flag"
          />
        </FormField>
      </FormChecks>
      {!read && notes.length > 0 && (
        <FormField size="full">
          {notes.map(([id, text]) => (
            <Text key={id} size="sm" c="dimmed" data-testid={`approval-flag-${id}`}>
              {text}
            </Text>
          ))}
        </FormField>
      )}
    </>
  );
}
