// Copyright (c) 2026 Kenneth Stott
// Canary: f9a1de98-bafd-4f4c-84f2-1546608ab307
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: a graph's link with a value it cannot have is refused by the value's name, in place of
// the graph: nothing is drawn in its stead, and the address stays as it was given.

import { Alert, List } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { Refused } from "./graphLink";

export function LinkRefused({ refused, testId }: { refused: Refused[]; testId: string }) {
  const { t } = useTranslation();
  return (
    <Alert
      color="red"
      title={t("graph3d.linkRefused")}
      data-testid={`${testId}-link-refused`}
      style={{ alignSelf: "flex-start" }}
    >
      <List size="sm">
        {refused.map(({ param, value }) => (
          <List.Item key={`${param}=${value}`}>
            {t("graph3d.linkRefusedValue", { param, value })}
          </List.Item>
        ))}
      </List>
    </Alert>
  );
}
