// Copyright (c) 2026 Kenneth Stott
// Canary: 3d44fc32-108a-4474-a294-2b2c4c2bcf58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2467: the fields of a request to fix what gave a wrong or missing answer, as its panel reads
// them. What people wrote is shown as text; nothing in it is a link or a command.

import { useTranslation } from "react-i18next";
import { Code, Stack, Text } from "@mantine/core";
import {
  IMPROVEMENT_KINDS,
  type ImprovementNote,
  type ImprovementObject,
  type ImprovementPayload,
  type LinkedChange,
} from "../../api/improvementRequests";
import type { DetailField } from "../detail/DetailFields";
import { FormField, FormLayout } from "../form/FormLayout";
import { Select } from "../Select";
import { subject } from "./changeSubject";

export interface ImprovementRow {
  id: number;
  payload: ImprovementPayload;
  notes: ImprovementNote[];
  changes: LinkedChange[];
}

const written = (text: string, testId?: string) => (
  <Text size="sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }} data-testid={testId}>
    {text}
  </Text>
);

/** `onKind`: its decider may name another kind. */
export function useImprovementFields(): (
  row: ImprovementRow,
  onKind: ((kind: string) => void) | null,
) => DetailField[] {
  const { t } = useTranslation();
  const kindLabel = (kind: string) => t(`improvementRequests.kind_${kind}`);
  const named = (o: ImprovementObject) =>
    t("improvementRequests.object", {
      type: t(`improvementRequests.type_${o.type}`),
      name: o.name,
    });
  const said = (n: ImprovementNote) =>
    n.referred_to !== undefined
      ? t("improvementRequests.referredTo", { by: n.by, domain: n.referred_to, note: n.text })
      : t("improvementRequests.kindChanged", {
          by: n.by,
          was: kindLabel(String(n.kind_was)),
          kind: kindLabel(String(n.kind)),
        });

  return (row, onKind) => {
    const { payload } = row;
    const { context } = payload;
    return [
      {
        label: t("improvementRequests.text"),
        value: written(payload.text, `improvement-text-${row.id}`),
      },
      {
        label: t("improvementRequests.kind"),
        value: onKind ? (
          <FormLayout>
            <FormField size="medium">
              <Select
                aria-label={t("improvementRequests.kind")}
                data={IMPROVEMENT_KINDS.map((k) => ({ value: k, label: kindLabel(k) }))}
                value={payload.kind}
                allowDeselect={false}
                onChange={(kind) => kind !== null && onKind(kind)}
                data-testid={`improvement-kind-${row.id}`}
              />
            </FormField>
          </FormLayout>
        ) : (
          kindLabel(payload.kind)
        ),
      },
      {
        label: t("improvementRequests.about"),
        value: payload.object && named(payload.object),
        testId: `improvement-about-${row.id}`,
      },
      {
        label: t("improvementRequests.question"),
        value: context.question && written(context.question),
      },
      {
        label: t("improvementRequests.answer"),
        value: context.answer && written(context.answer),
      },
      {
        label: t("improvementRequests.ran"),
        value: context.statements.length + context.commands.length > 0 && (
          <Stack gap={4} data-testid={`improvement-ran-${row.id}`}>
            {context.statements.map((s, i) => (
              <Code block key={`s${i}`} style={{ whiteSpace: "pre-wrap" }}>
                {s.text}
              </Code>
            ))}
            {context.commands.map((c, i) => (
              <Code block key={`c${i}`} style={{ whiteSpace: "pre-wrap" }}>
                {`${c.name}(${JSON.stringify(c.arguments)})`}
              </Code>
            ))}
          </Stack>
        ),
      },
      {
        label: t("improvementRequests.used"),
        value: context.objects.length > 0 && (
          <Stack gap={0} data-testid={`improvement-used-${row.id}`}>
            {context.objects.map((o) => (
              <span key={o.uri}>{named(o)}</span>
            ))}
          </Stack>
        ),
      },
      { label: t("improvementRequests.agent"), value: context.agent },
      {
        label: t("improvementRequests.thread"),
        value: row.notes.length > 0 && (
          <Stack gap={4} data-testid={`improvement-thread-${row.id}`}>
            {row.notes.map((n) => (
              <div key={n.at}>{written(said(n))}</div>
            ))}
          </Stack>
        ),
      },
      {
        label: t("improvementRequests.changes"),
        value: row.changes.length > 0 && (
          <Stack gap={0} data-testid={`improvement-changes-${row.id}`}>
            {row.changes.map((c) => (
              <span key={c.sha}>
                <Code>{c.sha.slice(0, 8)}</Code> {subject(c.message)}
              </span>
            ))}
          </Stack>
        ),
      },
    ].map((f) => ({ ...f, value: f.value === false ? null : f.value }));
  };
}
