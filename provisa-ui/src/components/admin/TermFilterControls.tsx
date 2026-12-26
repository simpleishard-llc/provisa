// Copyright (c) 2026 Kenneth Stott
// Canary: 0bbc0cc4-6a67-487e-9c51-fd7792beed13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Ontology list's filters that are no pill (REQ-1387), on one line above it (REQ-2277, amended
// 2026-12-23). A status and To review are chosen by the count strip's pills and nowhere else
// (amended 2026-12-24).

import { useTranslation } from "react-i18next";
import { Checkbox, Group } from "@mantine/core";
import type { TermGrounding } from "../../api/glossary";
import { Select } from "../Select";
import { RelatedToFilter } from "./relTypeGuide";
import type { TermListFilters } from "./termListFilters";

export function TermFilterControls({
  filters,
  onGrounding,
  onAgentVisible,
  onRelatedTo,
}: {
  filters: TermListFilters;
  onGrounding: (grounding: TermGrounding | null) => void;
  onAgentVisible: (on: boolean) => void;
  onRelatedTo: (on: boolean) => void;
}) {
  const { t } = useTranslation();
  const groundingOptions = (["grounded", "grounded_pending", "not_grounded"] as const).map((g) => ({
    value: g,
    label: t(`glossaryTab.groundingValue_${g}`),
  }));
  return (
    <Group gap="sm" mb="xs" wrap="nowrap" data-testid="glossary-filters">
      <Select
        size="xs"
        style={{ flex: "0 1 13rem", minWidth: "6rem" }}
        placeholder={t("glossaryTab.filterGrounding")}
        aria-label={t("glossaryTab.filterGrounding")}
        data={groundingOptions}
        value={filters.grounding}
        onChange={(v) => onGrounding(v as TermGrounding | null)}
        clearable
        comboboxProps={{ withinPortal: true, width: "max-content" }}
        data-testid="glossary-grounding-filter"
      />
      <Checkbox
        size="xs"
        label={t("glossaryTab.agentVisibleOnly")}
        checked={filters.agentVisible}
        onChange={(e) => onAgentVisible(e.currentTarget.checked)}
        styles={{ label: { whiteSpace: "nowrap" } }}
        data-testid="glossary-agent-visible-only"
      />
      <RelatedToFilter checked={filters.relatedTo} onChange={onRelatedTo} />
    </Group>
  );
}
