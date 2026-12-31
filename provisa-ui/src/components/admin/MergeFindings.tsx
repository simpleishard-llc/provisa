// Copyright (c) 2026 Kenneth Stott
// Canary: 8f26d313-4359-4d2e-af97-083f41c2d1e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Alert, List, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { CopyReport } from "../../api/environments";

/** What a merge preview found: its counts, whose work it overwrites, and what it writes itself. */
export function MergeFindings({ preview }: { preview: CopyReport }) {
  const { t } = useTranslation();
  return (
    <>
      <Alert color="gray" data-testid="env-merge-preview">
        {t("environmentsTab.reportCounts", {
          added: preview.added,
          changed: preview.changed,
          removed: preview.removed,
        })}
      </Alert>
      {/* REQ-1555: the objects this merge would carry away from whoever changed them in the
          target. Named, not offered: there is nothing to choose here, because the merge applies
          the source either way — what was missing was the sentence saying whose work went. */}
      {preview.compared === false && (
        <Alert color="gray" data-testid="env-merge-not-compared">
          {t("environmentsTab.conflictsNotCompared")}
        </Alert>
      )}
      {preview.conflicts && preview.conflicts.length > 0 && (
        <Alert color="yellow" data-testid="env-merge-conflicts">
          <Text size="sm" fw={600}>
            {t("environmentsTab.conflictsTitle", { count: preview.conflicts.length })}
          </Text>
          <List size="sm" withPadding>
            {preview.conflicts.map((c) => (
              <List.Item key={c.path} data-testid="env-merge-conflict">
                {t("environmentsTab.conflictLine", {
                  path: c.path,
                  source: t(`environmentsTab.conflictSide.${c.source}`),
                  target: t(`environmentsTab.conflictSide.${c.target}`),
                })}
              </List.Item>
            ))}
          </List>
        </Alert>
      )}
      {/* REQ-2281: a generated view's SQL is the target's own, not the source's. */}
      {preview.regenerated && preview.regenerated.length > 0 && (
        <Alert color="blue" data-testid="env-merge-regenerated">
          <Text size="sm">{t("environmentsTab.regenerated")}</Text>
          <List size="sm" withPadding>
            {preview.regenerated.map((view) => (
              <List.Item key={view}>{view}</List.Item>
            ))}
          </List>
        </Alert>
      )}
    </>
  );
}
