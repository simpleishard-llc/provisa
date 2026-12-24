// Copyright (c) 2026 Kenneth Stott
// Canary: 0bbc0cc4-6a67-487e-9c51-fd7792beed13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Ontology list's own filters (REQ-2144, REQ-2146, REQ-1387), on one line above it
// (REQ-2277, amended 2026-12-23).

import { useTranslation } from "react-i18next";
import { Checkbox, Group } from "@mantine/core";
import type { TermGrounding, TermStatus } from "../../api/glossary";
import { DataMultiSelect as MultiSelect, Select } from "../Select";
import { Tip } from "../Tip";
import { RelatedToFilter } from "./relTypeGuide";
import { TERM_STATUSES, type TermListFilters } from "./termListFilters";

export function TermFilterControls({
  filters,
  onStatus,
  onGrounding,
  onToReview,
  onAgentVisible,
  onRelatedTo,
}: {
  filters: TermListFilters;
  onStatus: (status: TermStatus[]) => void;
  onGrounding: (grounding: TermGrounding | null) => void;
  onToReview: (on: boolean) => void;
  onAgentVisible: (on: boolean) => void;
  onRelatedTo: (on: boolean) => void;
}) {
  const { t } = useTranslation();
  const statusOptions = TERM_STATUSES.map((st) => ({
    value: st,
    label: t(`glossaryTab.status_${st}`),
  }));
  const groundingOptions = (["grounded", "grounded_pending", "not_grounded"] as const).map((g) => ({
    value: g,
    label: t(`glossaryTab.groundingValue_${g}`),
  }));
  return (
    <Group gap="sm" mb="xs" wrap="nowrap" data-testid="glossary-filters">
      <Tip text={t("glossaryTab.filterStatusHint")}>
        <div style={{ flex: "0 1 16rem", minWidth: "6rem" }}>
          <MultiSelect
            size="xs"
            placeholder={filters.status.length === 0 ? t("glossaryTab.filterStatus") : undefined}
            aria-label={t("glossaryTab.filterStatus")}
            data={statusOptions}
            value={filters.status}
            onChange={(v) => onStatus(v as TermStatus[])}
            clearable
            comboboxProps={{ withinPortal: true, width: "max-content" }}
            data-testid="glossary-status-filter"
          />
        </div>
      </Tip>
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
        label={t("glossaryTab.toReview")}
        checked={filters.toReview}
        onChange={(e) => onToReview(e.currentTarget.checked)}
        styles={{ label: { whiteSpace: "nowrap" } }}
        data-testid="glossary-to-review-only"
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
