// Copyright (c) 2026 Kenneth Stott
// Canary: c911ecc5-d29c-4b29-bf77-c2ce59f41d24
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23): the table or column a term is grounded to, in the Ontology
// page's term list.

import { useTranslation } from "react-i18next";
import { Group, Text } from "@mantine/core";
import type { ListedGlossaryTerm } from "../../api/glossary";
import { EntityLink } from "../EntityLink";
import { groundedLabel, groundedName, moreGrounded } from "./termListText";

/** ``groundedLabel`` as the list draws it: a link to the table or column, and how many more. */
export function TermGroundedTo({ term }: { term: ListedGlossaryTerm }) {
  const { t } = useTranslation();
  const to = term.grounded_to;
  const testId = `glossary-grounded-to-${term.id}`;
  if (to === null) {
    return (
      <Text size="xs" c="dimmed" data-testid={testId}>
        {groundedLabel(term, t)}
      </Text>
    );
  }
  const more = moreGrounded(term);
  return (
    <Group gap={4} wrap="nowrap" fz="xs" data-testid={testId}>
      {to.column_name === null ? (
        <EntityLink kind="table" id={to.table_id}>
          {groundedName(to)}
        </EntityLink>
      ) : (
        <EntityLink kind="column" id={to.column_name} table={to.table_id}>
          {groundedName(to)}
        </EntityLink>
      )}
      <Text span size="xs" c="dimmed" data-testid={`${testId}-edge`}>
        {t(`glossaryTab.groundingEdge_${to.edge_kind}`)}
      </Text>
      {more !== "" && (
        <Text span size="xs" c="dimmed">
          {more}
        </Text>
      )}
    </Group>
  );
}
