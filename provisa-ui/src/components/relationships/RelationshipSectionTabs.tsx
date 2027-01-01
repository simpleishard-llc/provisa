// Copyright (c) 2026 Kenneth Stott
// Canary: a6eacfca-1e04-4f99-97fc-03cf131ce5f6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Badge, Tabs } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { DetailTabList } from "../detail/DetailTabList";
import { RELATIONSHIP_SECTIONS, type RelationshipSection } from "./relationshipSections";

/**
 * The relationship's four sections, one tab each. `errors` counts, per section, what Save will
 * refuse that the form itself can tell: a section not in view shows its count on its label.
 */
export function RelationshipSectionTabs({
  value,
  onChange,
  errors = {},
}: {
  value: RelationshipSection;
  onChange: (section: RelationshipSection) => void;
  errors?: Partial<Record<RelationshipSection, number>>;
}) {
  const { t } = useTranslation();
  return (
    <Tabs value={value} onChange={(v) => v && onChange(v as RelationshipSection)}>
      <DetailTabList aria-label={t("relationshipSections.label")}>
        {RELATIONSHIP_SECTIONS.map((section) => {
          const count = errors[section] ?? 0;
          return (
            <Tabs.Tab
              key={section}
              value={section}
              data-testid={`relationship-section-${section}`}
              rightSection={
                count > 0 ? (
                  <Badge
                    size="xs"
                    color="red"
                    circle
                    aria-label={t("tableSections.errors", { count })}
                    data-testid={`relationship-section-${section}-errors`}
                  >
                    {count}
                  </Badge>
                ) : undefined
              }
            >
              {t(`relationshipSections.${section}`)}
            </Tabs.Tab>
          );
        })}
      </DetailTabList>
    </Tabs>
  );
}
