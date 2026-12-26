// Copyright (c) 2026 Kenneth Stott
// Canary: 3802e5bf-ff69-4812-969c-c883d28948eb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Table, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { toResultRedirect } from "../../api/admin";
import { ResultRedirectNotice } from "../../components/ResultRedirectNotice";
import { redirectOf, rowsOf } from "./answer";
import { TOP_LIMIT, formatCell } from "./bars";

/** The rows shown from the end of a long result. */
const BOTTOM_LIMIT = 3;

/** A result: its rows as a table, where it was delivered to, or the document it is. */
export function ResultTable({ result }: { result: unknown }) {
  const { t } = useTranslation();
  const redirect = redirectOf(result);
  if (redirect) return <ResultRedirectNotice redirect={toResultRedirect(redirect)} />;
  const table = rowsOf(result);
  if (!table)
    return (
      <Text
        component="pre"
        size="xs"
        c="dimmed"
        className="nl-scroll"
        style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word" }}
      >
        {JSON.stringify(result, null, 2)}
      </Text>
    );
  const { columns, rows } = table;
  if (!rows.length)
    return (
      <Text size="sm" c="dimmed" fs="italic">
        {t("nlPage.noRowsReturned")}
      </Text>
    );

  const truncated = rows.length > TOP_LIMIT;
  const topRows = rows.slice(0, TOP_LIMIT);
  const bottomRows = truncated ? rows.slice(Math.max(TOP_LIMIT, rows.length - BOTTOM_LIMIT)) : [];

  const renderRow = (row: Record<string, unknown>, key: string | number) => (
    <Table.Tr key={key}>
      {columns.map((c, j) => (
        <Table.Td key={j}>{formatCell(row[c])}</Table.Td>
      ))}
    </Table.Tr>
  );

  return (
    <div>
      <div className="nl-scroll">
        <Table striped stickyHeader fz="xs">
          <Table.Thead>
            <Table.Tr>
              {columns.map((c) => (
                <Table.Th key={c}>{c}</Table.Th>
              ))}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {topRows.map((row, i) => renderRow(row, i))}
            {truncated && (
              <Table.Tr>
                <Table.Td colSpan={columns.length} style={{ textAlign: "center" }}>
                  …
                </Table.Td>
              </Table.Tr>
            )}
            {bottomRows.map((row, i) => renderRow(row, `bottom-${i}`))}
          </Table.Tbody>
        </Table>
      </div>
      {truncated && (
        <Text size="xs" c="dimmed" px="xs" py={4}>
          {t("nlPage.showingRows", { shown: TOP_LIMIT, total: rows.length })}
        </Text>
      )}
    </div>
  );
}
