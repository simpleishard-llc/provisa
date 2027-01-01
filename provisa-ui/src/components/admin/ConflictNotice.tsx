// Copyright (c) 2026 Kenneth Stott
// Canary: 5ec701e6-e104-495e-b43e-69f96da04a95
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { List, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { Conflict } from "../../api/environments";

/**
 * The objects a pull collided on, inside the notification that reports it (REQ-1556).
 *
 * A pull has no preview to have named them in, so this is the only place they are said. Named and
 * not offered: the refused pull applied nothing and the fast-forward already applied everything,
 * so there is nothing here to choose.
 *
 * ``keptGenerated`` (REQ-2281): the generated views the remote gave SQL of its own, not used here.
 */
export function ConflictNotice({
  head,
  conflicts,
  keptGenerated = [],
}: {
  head: string;
  conflicts: Conflict[];
  keptGenerated?: string[];
}) {
  const { t } = useTranslation();
  return (
    <div data-testid="env-pull-conflicts">
      <Text size="sm">{head}</Text>
      {conflicts.length > 0 && (
        <List size="sm" withPadding>
          {conflicts.map((c) => (
            <List.Item key={c.path} data-testid="env-pull-conflict">
              {t("environmentsTab.conflictLine", {
                path: c.path,
                source: t(`environmentsTab.conflictSide.${c.source}`),
                target: t(`environmentsTab.conflictSide.${c.target}`),
              })}
            </List.Item>
          ))}
        </List>
      )}
      {keptGenerated.length > 0 && (
        <div data-testid="env-pull-kept-generated">
          <Text size="sm">{t("environmentsTab.keptGenerated")}</Text>
          <List size="sm" withPadding>
            {keptGenerated.map((view) => (
              <List.Item key={view}>{view}</List.Item>
            ))}
          </List>
        </div>
      )}
    </div>
  );
}
