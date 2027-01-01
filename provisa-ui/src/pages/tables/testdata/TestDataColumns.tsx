// Copyright (c) 2026 Kenneth Stott
// Canary: 6c8e6d5d-73e7-487b-b889-8dc251d0fe8b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { MaskEntry } from "../../../lib/masks";
import { ActionIcon, Badge, Button, Checkbox, Group, Table, Text, TextInput } from "@mantine/core";
import { Dices, SlidersHorizontal } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { fetchFakeCatalog, proposeFakes, type FakeCatalog } from "../../../api/fakes";
import { ListPager } from "../../../components/list/ListTable";
import { useListPage } from "../../../components/list/useListSortGroup";
import type { RegisteredTable } from "../../../types/admin";
import { ColumnFakeDialog } from "./ColumnFakeDialog";
import { Tip } from "../../../components/Tip";
import { stableBlock, stableReasonKey } from "./declaration";

type Update = (i: number, key: string, value: string | string[] | boolean | MaskEntry[]) => void;

// REQ-1494: per column its fake (blank shows the real value), its synthetic rule, whether the fake
// is stable, and a marker on a pii column with no fake. A simple fake is typed in its cell; the
// column dialog picks kinds and methods by name with their arguments. Stable is offered only for a
// fake that can be stable, with the reason as its tip; typing one that cannot turns it off.
export function TestDataColumns({
  table,
  updateEditCol,
  refusedColumn,
}: {
  table: RegisteredTable;
  updateEditCol: Update;
  /** The column the last Save was refused over, a new object per refusal: its page opens. */
  refusedColumn?: { column: string } | null;
}) {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<FakeCatalog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [filled, setFilled] = useState<string | null>(null);
  // REQ-2367: one page of the columns is drawn. Fill from profile acts on every one of them.
  const page = useListPage(table.columns, "testdata-columns", {
    of: table.id,
    open: refusedColumn && {
      key: refusedColumn,
      index: table.columns.findIndex((c) => c.columnName === refusedColumn.column),
    },
  });
  // REQ-1494: Fill from profile proposes for every column that declares neither a fake nor a rule;
  // the proposals fill the form, which saves as any edit.
  const fill = () => {
    setError(null);
    proposeFakes(table.id)
      .then((p) => {
        let n = 0;
        table.columns.forEach((c, i) => {
          const proposal = p.columns[c.columnName];
          if (!proposal || c.fake || c.syntheticRule) return;
          if (proposal.fake) updateEditCol(i, "fake", proposal.fake);
          if (proposal.syntheticRule) updateEditCol(i, "syntheticRule", proposal.syntheticRule);
          n += 1;
        });
        setFilled(
          t("testData.filled", { count: n, run: p.runId }) +
            (p.unmatchedPii.length
              ? " " + t("testData.unmatchedPii", { columns: p.unmatchedPii.join(", ") })
              : ""),
        );
      })
      .catch((e: Error) => setError(e.message));
  };
  // The catalog is asked with the table's column types, so the server names each one's family.
  const dataTypes = [...new Set(table.columns.map((c) => c.dataType ?? ""))];
  const typesKey = JSON.stringify(dataTypes);
  useEffect(() => {
    fetchFakeCatalog(JSON.parse(typesKey) as string[])
      .then(setCatalog)
      .catch((e: Error) => setError(e.message));
  }, [typesKey]);
  const dialogButton = (i: number, label: string) => (
    <ActionIcon
      variant="subtle"
      size="sm"
      aria-label={label}
      disabled={catalog === null}
      onClick={() => setOpen(i)}
      data-testid={`testdata-open-${table.columns[i].columnName}`}
    >
      <SlidersHorizontal size={14} />
    </ActionIcon>
  );
  return (
    <>
      <Group justify="space-between">
        <Button
          data-changes="true"
          size="xs"
          variant="light"
          leftSection={<Dices size={14} />}
          onClick={fill}
          data-tour="fill-from-profile"
          data-testid="testdata-fill"
        >
          {t("testData.fillFromProfile")}
        </Button>
        {filled && (
          <Text size="sm" c="dimmed" data-testid="testdata-filled">
            {filled}
          </Text>
        )}
      </Group>
      {error && <div className="error">{error}</div>}
      <Table className="data-table" data-testid="testdata-columns">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("tableEditForm.columnHeader")}</Table.Th>
            <Table.Th>{t("testData.fake")}</Table.Th>
            <Table.Th>{t("testData.syntheticRule")}</Table.Th>
            <Table.Th>{t("testData.stable")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {page.rows
            .map((c, at) => ({ c, i: page.first + at }))
            .map(({ c, i }) => (
              <Table.Tr key={c.id} data-testid={`testdata-row-${c.columnName}`}>
                <Table.Td>
                  {c.columnName}
                  {c.isPii && !c.fake && (
                    <Badge
                      ml="xs"
                      size="xs"
                      color="red"
                      variant="light"
                      data-testid={`testdata-pii-${c.columnName}`}
                    >
                      {t("testData.piiNoFake")}
                    </Badge>
                  )}
                </Table.Td>
                <Table.Td>
                  <TextInput
                    size="xs"
                    aria-label={t("testData.fake")}
                    placeholder={t("testData.realValue")}
                    value={c.fake || ""}
                    onChange={(e) => {
                      updateEditCol(i, "fake", e.target.value);
                      if (c.fakeStable && catalog && stableBlock(catalog, e.target.value))
                        updateEditCol(i, "fakeStable", false);
                    }}
                    rightSection={dialogButton(i, t("testData.openDialog"))}
                    data-testid={`testdata-fake-${c.columnName}`}
                  />
                </Table.Td>
                <Table.Td>
                  <TextInput
                    size="xs"
                    aria-label={t("testData.syntheticRule")}
                    value={c.syntheticRule || ""}
                    onChange={(e) => updateEditCol(i, "syntheticRule", e.target.value)}
                    rightSection={dialogButton(i, t("testData.openDialog"))}
                    data-testid={`testdata-rule-${c.columnName}`}
                  />
                </Table.Td>
                <Table.Td>
                  {(() => {
                    // Unknown until the catalog is read: held until then.
                    const blocked = catalog ? stableBlock(catalog, c.fake) : null;
                    return (
                      <Tip text={blocked && t(...stableReasonKey(blocked))}>
                        <span data-testid={`testdata-stable-tip-${c.columnName}`}>
                          <Checkbox
                            aria-label={t("testData.stable")}
                            checked={!!c.fakeStable && catalog !== null && blocked === null}
                            disabled={catalog === null || blocked !== null}
                            onChange={(e) =>
                              updateEditCol(i, "fakeStable", e.currentTarget.checked)
                            }
                            data-testid={`testdata-stable-${c.columnName}`}
                          />
                        </span>
                      </Tip>
                    );
                  })()}
                </Table.Td>
              </Table.Tr>
            ))}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
      {open !== null && catalog && (
        <ColumnFakeDialog
          table={table}
          column={table.columns[open]}
          catalog={catalog}
          onClose={() => setOpen(null)}
          onSave={(fake, rule, stable) => {
            updateEditCol(open, "fake", fake);
            updateEditCol(open, "syntheticRule", rule);
            updateEditCol(open, "fakeStable", stable);
            setOpen(null);
          }}
        />
      )}
    </>
  );
}
