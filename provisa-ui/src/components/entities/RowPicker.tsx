// Copyright (c) 2026 Kenneth Stott
// Canary: e4b7309f-58c2-4d1a-8f05-a3c96d2e71b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Stack, Text } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { findHubRows, type HubRow } from "../../api/entityInstances";
import { Select } from "../Select";
import { rowName } from "./instanceGraph";

const messageOf = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** A row's name where another row listed has the same one: with its key. */
const namedApart = (row: HubRow): string => `${rowName(row)} (${row.key})`;

/** The Find a record box (REQ-2450): finds one record of ``entity`` by name, alias or identifier,
 * as the server reads the text, and says what refused the search. */
export function RowPicker({
  entity,
  row,
  onPick,
  testId = "entity-instance-record",
}: {
  entity: string;
  /** The record shown, whose name the box holds; null for none. */
  row: HubRow | null;
  onPick: (row: HubRow | null) => void;
  testId?: string;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState(row === null ? "" : rowName(row));
  // The box holding the name of the row shown is no search of its own.
  const own = row !== null && (search === rowName(row) || search === namedApart(row));
  const asked = own ? "" : search.trim();
  const [text] = useDebouncedValue(asked, 250);
  const [found, setFound] = useState<{ rows: HubRow[]; more: boolean } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    findHubRows(entity, text).then(
      (answer) => {
        if (!live) return;
        setProblem(null);
        setFound(answer);
      },
      (e: unknown) => {
        if (live) setProblem(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, [entity, text]);
  const rows = found?.rows ?? [];
  // The row shown is an option whatever the search finds, so the box says its name.
  const options = row !== null && !rows.some((r) => r.key === row.key) ? [row, ...rows] : rows;
  return (
    <Stack gap={2} maw={360} w="100%">
      <Select
        label={t("entityGraph.instance.record")}
        placeholder={t("entityGraph.instance.recordPlaceholder")}
        searchable
        clearable
        data={options.map((r) => ({
          value: r.key,
          label: options.some((o) => o.key !== r.key && rowName(o) === rowName(r))
            ? namedApart(r)
            : rowName(r),
        }))}
        value={row === null ? null : row.key}
        searchValue={search}
        onSearchChange={setSearch}
        // The server has already matched the names, aliases and identifiers.
        filter={({ options: all }) => all}
        nothingFoundMessage={
          found === null ? t("entityGraph.instance.searching") : t("entityGraph.instance.noRecord")
        }
        onChange={(key) => onPick(options.find((r) => r.key === key) ?? null)}
        data-testid={testId}
      />
      {found?.more && (
        <Text size="xs" c="dimmed" role="status">
          {t("entityGraph.instance.recordMore")}
        </Text>
      )}
      {problem !== null && (
        <Alert color="red" data-testid={`${testId}-problem`}>
          {problem}
        </Alert>
      )}
    </Stack>
  );
}
