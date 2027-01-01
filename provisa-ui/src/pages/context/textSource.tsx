// Copyright (c) 2026 Kenneth Stott
// Canary: f0fe91ad-73fc-49b5-97ed-2fe213cbcb86
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-27, A TEXT ENTITY IS A TERM): what an entity whose names are found in
// text says of it, on its panel, its records and its term.

import { useTranslation } from "react-i18next";
import { Badge } from "@mantine/core";
import { EntityPageLink } from "../../components/EntityLink";

/** The definition beside it was generated with the term; a steward may edit it. */
export function GeneratedBadge({ testId }: { testId: string }) {
  const { t } = useTranslation();
  return (
    <Badge variant="light" data-testid={testId}>
      {t("entitiesPage.definitionGenerated")}
    </Badge>
  );
}

/** To the handling of each type of name found in text, on the Settings tab. */
export function TextHandlingLink({ testId }: { testId: string }) {
  const { t } = useTranslation();
  return (
    <EntityPageLink href="/context/entities?tab=settings" inherit testId={testId}>
      {t("entitiesPage.textHandling")}
    </EntityPageLink>
  );
}
