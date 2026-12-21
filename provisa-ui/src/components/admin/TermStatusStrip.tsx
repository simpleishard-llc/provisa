// Copyright (c) 2026 Kenneth Stott
// Canary: 0d5b7e3a-91c4-4f26-8b3e-5a2f6c9d1e84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-20, A LIST'S STATUS COUNTS): the Ontology page's term list status
// strip. It counts the terms under every filter but Status, and a chip is the Status filter
// (termListFilters), which the URL and the remembered filters hold. Several statuses picked in the
// Status filter check no chip.

import { Box } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { GlossaryTermSummary, TermStatus } from "../../api/glossary";
import { STATUS_COLOUR } from "../../types/lifecycle";
import { CountStrip } from "../list/CountStrip";
import { matchesTermFilters, TERM_STATUSES, type TermListFilters } from "./termListFilters";

export function TermStatusStrip({
  terms,
  filters,
  onSelect,
}: {
  /** The terms read for the search and the domains in view. */
  terms: readonly GlossaryTermSummary[];
  filters: TermListFilters;
  onSelect: (status: TermStatus[]) => void;
}) {
  const { t } = useTranslation();
  return (
    <Box px="xs">
      <CountStrip
        items={terms.filter((term) => matchesTermFilters(term, { ...filters, status: [] }))}
        status={{
          of: (term) => term.status,
          values: TERM_STATUSES.map((st) => ({
            value: st,
            label: t(`glossaryTab.status_${st}`),
            color: STATUS_COLOUR[st],
          })),
          active: filters.status.join(","),
          onSelect: (status) => onSelect(status ? [status as TermStatus] : []),
        }}
        testId="glossary-counts"
      />
    </Box>
  );
}
