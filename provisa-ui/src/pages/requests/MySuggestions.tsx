// Copyright (c) 2026 Kenneth Stott
// Canary: d4e0b6b1-eb39-49be-92a8-f2096ac9c9c1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: the data products the reader suggested, each with what came of it.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { EntityLink } from "../../components/EntityLink";
import { Loader, Table } from "@mantine/core";
import { mySuggestions, type Suggestion } from "../../api/productSuggestions";
import {
  ListEmpty,
  ListHead,
  ListItems,
  ListPager,
  ListRow,
  ListTable,
} from "../../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../../components/list/useListSortGroup";
import { SuggestionOutcomeView } from "../tables/SuggestionOutcome";
import { errorText } from "../tables/suggestionCounts";

const NO_ROWS: Suggestion[] = [];
const NO_COLUMNS: ListColumn<Suggestion>[] = [];

export function MySuggestions({ onError }: { onError: (message: string) => void }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Suggestion[] | null>(null);
  const state = useListSortGroup(rows ?? NO_ROWS, NO_COLUMNS, "my-suggestions");
  useEffect(() => {
    let live = true;
    mySuggestions().then(
      (found) => live && setRows(found),
      (e: unknown) => live && onError(errorText(e)),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read once, not on a new callback.
  }, []);
  if (rows === null) return <Loader size="sm" data-testid="my-suggestions-loading" />;
  return (
    <>
      <ListTable testId="my-suggestions-list" minWidth={640}>
        <ListHead
          columns={[
            t("suggestProduct.colWhen"),
            t("suggestProduct.colDomain"),
            t("suggestProduct.colTables"),
            t("suggestProduct.colReason"),
            t("suggestProduct.outcome"),
          ]}
        />
        <Table.Tbody>
          {rows.length === 0 ? (
            <ListEmpty colSpan={5} testId="my-suggestions-empty">
              {t("suggestProduct.noneMine")}
            </ListEmpty>
          ) : (
            <ListItems
              state={state}
              colSpan={5}
              rowKey={(s) => s.id}
              render={(s) => (
                <ListRow key={s.id} itemKey={s.id} testId={`my-suggestion-${s.id}`}>
                  <Table.Td style={{ whiteSpace: "nowrap" }}>
                    {new Date(s.created_at).toLocaleString()}
                  </Table.Td>
                  <Table.Td>
                    <EntityLink kind="domain" id={s.domain_id}>
                      {s.domain_id}
                    </EntityLink>
                  </Table.Td>
                  <Table.Td style={{ fontFamily: "monospace" }}>{s.tables.join(", ")}</Table.Td>
                  <Table.Td style={{ whiteSpace: "pre-wrap" }}>{s.reason}</Table.Td>
                  <Table.Td>
                    <SuggestionOutcomeView suggestion={s} />
                  </Table.Td>
                </ListRow>
              )}
            />
          )}
        </Table.Tbody>
      </ListTable>
      <ListPager state={state} />
    </>
  );
}
