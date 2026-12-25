// Copyright (c) 2026 Kenneth Stott
// Canary: c41b8e07-2f9a-4d63-b5c8-90e7a1f3d624
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Badge } from "@mantine/core";
import { Tip } from "../Tip";

/** "Generated", beside the name of a relationship the schema build makes (REQ-2281). */
export function GeneratedBadge() {
  const { t } = useTranslation();
  return (
    <Tip text={t("relationshipRow.generatedBadgeTitle")}>
      <Badge size="xs" color="gray" variant="filled" style={{ flexShrink: 0 }}>
        {t("relationshipRow.generatedBadge")}
      </Badge>
    </Tip>
  );
}
