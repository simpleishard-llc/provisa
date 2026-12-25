// Copyright (c) 2026 Kenneth Stott
// Canary: 07f1fb0d-39b8-46f3-a66f-764d3adc1f6e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-23, THE GLOSSARY SAYS WHAT THINGS MEAN, THE TABLES SAY HOW THEY
// CONNECT): the relationships a term's tables take part in, by their own names and with the table
// or junction each comes from. They come from the data: there is nothing here to approve.

import { Anchor, Badge, Group, Stack, Table, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { TableRelationship, TableRelationshipEnd } from "../../api/glossary";
import { servedTableName } from "../../lib/servedNames";
import { EntityLink } from "../EntityLink";
import { BreakableName } from "../list/BreakableName";
import { ListPager } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";
import { detailHref } from "../list/useDetailParam";

export function TermTableRelationships({
  termId,
  relationships,
  navigateToTerm,
}: {
  termId: number;
  relationships: TableRelationship[];
  navigateToTerm: (termId: number) => void;
}) {
  const { t } = useTranslation();
  const page = useListPage(relationships, "glossary-table-relationships", { of: termId });

  // An end reads as the term its table grounds; one that grounds none is its table's name.
  const endName = ({ term, ...table }: TableRelationshipEnd) => {
    if (term === null)
      return (
        <EntityLink kind="table" id={table.table_id}>
          <BreakableName name={servedTableName(table)} />
        </EntityLink>
      );
    if (term.id === termId) return term.name;
    return (
      <Anchor
        component="a"
        href={detailHref("ontology", term.id)}
        inherit
        onClick={(e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          navigateToTerm(term.id);
        }}
      >
        {term.name}
      </Anchor>
    );
  };

  return (
    <Stack gap={4} mt="md" data-testid="glossary-table-relationships">
      <Group gap="xs">
        <Badge size="sm" variant="light" color="gray">
          {t("glossaryTab.tableRelationshipsTitle")}
        </Badge>
        <Text size="xs" c="dimmed">
          {t("glossaryTab.tableRelationshipsHint")}
        </Text>
      </Group>
      <Table
        withTableBorder={false}
        withRowBorders={false}
        verticalSpacing={4}
        horizontalSpacing="xs"
        style={{ width: "fit-content", maxWidth: "100%" }}
      >
        <Table.Tbody>
          {page.rows.map((r) => (
            <Table.Tr key={r.id} data-testid={`glossary-table-relationship-${r.id}`}>
              <Table.Td>
                <Text size="sm">{endName(r.source)}</Text>
              </Table.Td>
              <Table.Td>
                <Text size="sm">
                  <EntityLink kind="relationship" id={r.id}>
                    <BreakableName name={r.name} />
                  </EntityLink>
                </Text>
              </Table.Td>
              <Table.Td>
                <Text size="sm">{endName(r.target)}</Text>
              </Table.Td>
              <Table.Td>
                <Text size="xs" c="dimmed">
                  {t("glossaryTab.tableRelationshipFrom")}{" "}
                  <EntityLink kind="table" id={r.from.table_id}>
                    <BreakableName name={servedTableName(r.from)} />
                  </EntityLink>
                </Text>
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
    </Stack>
  );
}
