// Copyright (c) 2026 Kenneth Stott
// Canary: f47de8bb-b62f-43b4-9869-74f7bc7c2af4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23): a term's row in the Ontology list: its kind's icon and its name,
// then its definition's first line, its status, what it is grounded to and the number of its
// relationships. Beside an open term the list is its names, so the name stands alone.

import type { MouseEvent } from "react";
import { Group, Table, Text } from "@mantine/core";
import type { ListedGlossaryTerm } from "../../api/glossary";
import { ListRow } from "../list/ListTable";
import { LIST_WRAP_MIN_CHARS } from "../list/listCellLimits";
import { TermGroundedTo } from "./TermGroundedTo";
import { TermKindIcon, TermListBadges, TermStatusBadge } from "./TermRoleBadge";
import { definitionLine } from "./termListText";

export function TermRow({
  term,
  label,
  namesOnly,
  selected,
  onClick,
  onClickCapture,
}: {
  term: ListedGlossaryTerm;
  /** The term's name, told apart from another domain's term of the same name (REQ-1591). */
  label: string;
  namesOnly: boolean;
  selected: boolean;
  onClick: () => void;
  onClickCapture: (e: MouseEvent<HTMLElement>) => void;
}) {
  return (
    // The cells are the row's own children: the list caps and hides its columns by them. The row
    // carries its term's name, by which a demo tour finds it (REQ-2010).
    <ListRow
      testId={`glossary-item-${term.id}`}
      data-glossary-term={term.name}
      selected={selected}
      onClick={onClick}
      onClickCapture={onClickCapture}
    >
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <TermKindIcon term={term} />
          <Text
            size="sm"
            fw={600}
            // A short name is whole on its line: the definition gives way.
            miw={term.name.length <= LIST_WRAP_MIN_CHARS ? "max-content" : undefined}
          >
            {label}
          </Text>
          <TermListBadges term={term} columns={!namesOnly} />
        </Group>
      </Table.Td>
      {!namesOnly && (
        <>
          <Table.Td data-list-one-line>
            <Text size="xs">{definitionLine(term)}</Text>
          </Table.Td>
          <Table.Td>
            <TermStatusBadge status={term.status} testId={`glossary-status-${term.id}`} />
          </Table.Td>
          <Table.Td>
            <TermGroundedTo term={term} />
          </Table.Td>
          <Table.Td>
            <Text size="xs" data-testid={`glossary-relationships-${term.id}`}>
              {term.relationships}
            </Text>
          </Table.Td>
        </>
      )}
    </ListRow>
  );
}
