// Copyright (c) 2026 Kenneth Stott
// Canary: 799e3c27-6a40-4e79-8d3a-f45fc53b8bcd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Code, Stack, Table, Text, Title } from "@mantine/core";
import type { ImportTextProposal } from "../../api/importer";
import { matchesQuery } from "../../lib/searchItems";
import { CountStrip } from "../list/CountStrip";
import { FilterLine } from "../list/FilterLine";
import { ListHead, ListItems, ListPager, ListRow, ListTable } from "../list/ListTable";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { FilterInput } from "./FilterInput";

const proposalKey = (p: ImportTextProposal) => `${p.source_id}.${p.schema_name}.${p.table_name}`;

/**
 * REQ-2282: what a sample of each table an apply registered for the first time proposes for its
 * text, as the registration form proposes it. Nothing is tagged by it. The import page and the
 * configuration file section both list it.
 */
export function TextProposals({ proposals }: { proposals: ImportTextProposal[] }) {
  const { t, i18n } = useTranslation();
  const number = (n: number | null, options: Intl.NumberFormatOptions = {}) =>
    n?.toLocaleString(i18n.language, { maximumFractionDigits: 1, ...options });
  // Why a table that was not sampled proposes nothing: a failed sample says its error.
  const unsampled = (said: ImportTextProposal["proposal"]) =>
    said.status === "failed"
      ? t("importTab.textProposalFailed", { error: said.error })
      : said.status === "not_read"
        ? t("importTab.textProposalNotRead")
        : t("importTab.textProposalSourceDeclares");
  // What a table's row shows for its text: the ticked columns and why each is, or a note of why
  // there is none. The row draws it and the filter searches it.
  const shows = ({ proposal: said }: ImportTextProposal) => {
    if (said.status !== "sampled") return { note: unsampled(said), columns: [] };
    if (said.key.length === 0) {
      const suggestion =
        said.suggested_key === null
          ? t("proseColumns.noKeySuggested")
          : t("importTab.textProposalSuggestsKey", { column: said.suggested_key });
      return { note: `${t("proseColumns.noKey")} ${suggestion}`, columns: [] };
    }
    const ticked = said.columns.filter((c) => c.ticked);
    if (ticked.length === 0) return { note: t("proseColumns.none"), columns: [] };
    return {
      note: null,
      columns: ticked.map((c) => ({
        name: c.name,
        why: t(`proseColumns.reason.${c.reason}`, {
          words: number(c.words),
          different: number(c.different, { style: "percent" }),
          values: number(c.values),
          found: c.found,
        }),
      })),
    };
  };
  const texts = (p: ImportTextProposal) => {
    const { note, columns: named } = shows(p);
    return [proposalKey(p), note, ...named.flatMap((c) => [c.name, c.why])];
  };
  const columns: ListColumn<ImportTextProposal>[] = [
    { key: "table", label: t("importTab.textProposalTable"), sortValue: proposalKey },
    {
      key: "columns",
      label: t("importTab.textProposalColumns"),
      sortValue: (p) => p.proposal.columns.filter((c) => c.ticked).length,
    },
  ];
  // REQ-2277 rule 12: a management list's count strip, on its filter box's line (amended
  // 2026-12-22). A proposal has no status, so the strip counts the tables shown.
  const [query, setQuery] = useState("");
  const shown = proposals.filter((p) => matchesQuery(texts(p), query));
  const sortGroup = useListSortGroup(shown, columns, "import-text-proposals");
  return (
    <Stack gap="xs" data-testid="import-text-proposals">
      <Title order={4}>{t("importTab.textProposalsHeading", { count: proposals.length })}</Title>
      <Text size="xs" c="dimmed">
        {t("importTab.textProposalsHelp")}
      </Text>
      <FilterLine
        filter={
          <FilterInput
            value={query}
            onChange={setQuery}
            testId="import-text-proposals-filter"
            remember={false}
          />
        }
        counts={<CountStrip items={shown} testId="import-text-proposals-counts" />}
      />
      <ListTable testId="import-text-proposals-list">
        <ListHead sortGroup={sortGroup} columns={[{ col: "table" }, { col: "columns" }]} />
        <Table.Tbody>
          <ListItems
            state={sortGroup}
            colSpan={2}
            rowKey={proposalKey}
            render={(p) => {
              const { note, columns: named } = shows(p);
              return (
                <ListRow testId={`import-text-proposal-${proposalKey(p)}`}>
                  <Table.Td>
                    <Code>{proposalKey(p)}</Code>
                  </Table.Td>
                  <Table.Td>
                    {note !== null ? (
                      <Text fz="sm" c={p.proposal.status === "failed" ? "red" : "dimmed"}>
                        {note}
                      </Text>
                    ) : (
                      <Stack gap={4}>
                        {named.map((c) => (
                          <Stack gap={0} key={c.name}>
                            <Text fz="sm">{c.name}</Text>
                            <Text fz="xs" c="dimmed">
                              {c.why}
                            </Text>
                          </Stack>
                        ))}
                      </Stack>
                    )}
                  </Table.Td>
                </ListRow>
              );
            }}
          />
        </Table.Tbody>
      </ListTable>
      <ListPager state={sortGroup} />
    </Stack>
  );
}
